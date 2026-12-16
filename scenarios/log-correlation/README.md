---
published: false
type: workshop
title: Trace developer requests and content-filter decisions with LiteLLM
short_title: Gateway log correlation
description: Attribute Foundry model calls to virtual keys and query blocked requests through LiteLLM.
level: intermediate
authors:
  - Lab maintainers
contacts:
  - https://github.com/yelghali/foundry-apim-litellm/issues
duration_minutes: 25
tags: azure, litellm, foundry, observability
sections_title:
  - Design
  - Enable
  - Query
  - Test
  - Limits
---

# Design

![Correlation flow diagram](assets/correlation-flow.svg)

Goal: answer **who was blocked, why, and how many** using LiteLLM native logs.

## Results summary

| Path | Persisted logs verified | Request/response bodies and blocking reasons | Protocol |
|---|---|---|---|
| Direct Azure OpenAI model | **Yes:** native RequestResponse diagnostic metadata, including four exact request-ID matches | **Not in the diagnostics tested:** no bodies or detailed filter reasons. The API response itself does contain filter details. Do not summarize this as "no persisted logs." | Model Chat Completions; model Responses is also a distinct model API |
| Foundry agent as a model wrapper | **Yes in the user-selected project:** native Application Insights `invoke_agent` and `chat` spans | Actual synthetic input/output and blocked prompt with `content_filter` / jailbreak detected and filtered | **Verified Responses API with `agent_reference`**. Agent name used as a Chat Completions model returned **404** in the tested project |
| LiteLLM AI gateway to Azure model | **Yes:** native `/spend/logs/v2`, enriched by the custom audit hook | Verified authenticated key alias, logical call/Azure IDs, blocklist or shield reason. Normal configuration is **metadata-only**, not a prompt archive | Chat Completions and Responses; stream and non-stream verified |

These are different architectures, not interchangeable logging switches.
The successful agent test used `demologsagent/demologagents-proj`, `demologs:2`,
and `appi-demologsagent-5040`; the earlier project's missing traces do not
invalidate that positive result. An agent adds execution, latency, cost and
potential tools/instructions: it is not guaranteed to be a transparent HTTP
pass-through or to reproduce every model parameter.

### Can I call the agent as if it were a model?

**Use the familiar OpenAI Responses request shape, but target the Foundry
project endpoint and supply an agent reference**, rather than putting the
agent name in `model`:

```http
POST https://demologsagent.services.ai.azure.com/api/projects/demologagents-proj/openai/responses?api-version=2025-11-15-preview
Authorization: Bearer <Foundry-audience user/application token>
Content-Type: application/json

{
  "agent_reference": {
    "type": "agent_reference",
    "name": "demologs",
    "version": "2"
  },
  "input": "Reply exactly AGENT_LOGGING_CONTROL_OK"
}
```

The normal call completed; the harmless instruction-override probe was blocked,
and both appeared in Application Insights after about four minutes.
On 2026-12-16, `POST .../openai/chat/completions` with `model: "demologs"`
returned **404**: that is not a verified drop-in Chat Completions route for
this agent. The model-level `chat` span in telemetry does **not** mean the
client used Chat Completions; our client used Responses.

### LiteLLM as the AI gateway: exact native/custom boundary

Use the isolated [configuration](litellm-config.yaml) and
[deployment](deployment.yaml), not a newly invented proxy. The important
settings are:

```yaml
litellm_settings:
  callbacks: [audit.logger]       # append to existing callbacks
  turn_off_message_logging: true
  num_retries: 0
general_settings:
  disable_spend_logs: false
```

The worker also requires:

```text
LITELLM_WORKER_STARTUP_HOOKS=audit:install
AUDIT_LOG_CONTENT=false
AUDIT_AZURE_POLICIES={"<resource>.openai.azure.com":{"<deployment>":"<policy>"}}
```

- **Native LiteLLM:** virtual-key authentication, model/provider routing,
  Azure provider credentials, PostgreSQL SpendLogs persistence and
  `/spend/logs/v2`.
- **Our custom `extensions/audit.py`:** binds authenticated key alias and
  native call ID, observes provider request IDs/filter responses, and writes
  allowlisted correlation metadata to
  `metadata.spend_logs_metadata.gateway_audit`. Both callback and startup
  hook must be loaded; the audited image pins **LiteLLM 1.108.27**.
- **Not automatic:** deploying LiteLLM alone does not install this enrichment.
  The policy-name map is a configuration annotation, not an observed Azure
  policy decision. Content logging is not enabled by these settings.
- **Agent routing is separate:** the lab's agent Responses aliases use
  `extensions/agent_responses.py` for fixed published endpoints and preview
  compatibility. The model audit scenario does not automatically certify
  agent filter shapes or import native Application Insights agent traces.
  The new `demologs` agent was tested directly, not registered behind LiteLLM.

### What exactly are `audit.logger` and `audit:install`?

Both belong to **our `extensions/audit.py`**, not to Azure or a built-in
LiteLLM audit product. They use different extension mechanisms:

| Setting | Meaning | When it runs | Responsibility |
|---|---|---|---|
| `callbacks: [audit.logger]` | Import module `audit`, use its `logger` object, an instance of `AuditLogger(CustomLogger)` | LiteLLM's native per-request callback lifecycle | After authentication, collect the trusted key alias/user/team and native call ID; attach our server-owned `gateway_audit` metadata namespace. Observe non-stream successful responses through the success callback. |
| `LITELLM_WORKER_STARTUP_HOOKS=audit:install` | Import module `audit`, call its `install()` function | Once per worker at startup, before serving requests | Install request middleware and wrap the asynchronous HTTP transport to capture provider IDs, original filter metadata/errors and streaming frames. |

`audit:install` uses **colon syntax for the startup hook**.
`audit.install()` is the Python function call; `audit.logger` is an object
reference, not a call. Neither is Python's standard `logging` logger.

The sequence is:

```text
Worker startup: audit:install
  -> verifies LiteLLM 1.108.27; installs middleware + HTTP transport observer

Incoming inference request
  -> middleware creates request-local state (ContextVar)
  -> native LiteLLM authenticates the virtual key
  -> audit.logger pre-call callback binds trusted caller + native call ID
  -> provider HTTP observer captures Azure IDs, status and filter annotations
  -> success callback / stream observers complete the metadata
  -> persist() refreshes the allowlisted native metadata namespace
  -> native LiteLLM writes its SpendLogs row to PostgreSQL
  -> query /spend/logs/v2
```

**Why both?** The callback knows the authenticated LiteLLM caller, while the
HTTP observer sees raw provider headers/errors and filter-only streaming
frames before SDK normalization can discard details. The middleware also
adds `x-gateway-request-id`, tracks final client status/completion and emits a
bounded stdout audit event. A callback alone does not provide all that raw
transport evidence; installation alone does not bind the authenticated caller
or initialize native logging metadata.

`persist()` **does not execute SQL or call a log-ingestion API**. It updates
the dictionary under `metadata.spend_logs_metadata.gateway_audit` (using
LiteLLM's `litellm_metadata` carrier for Responses). Native SpendLogs logging
then persists it when `disable_spend_logs: false`. If that setting is true,
stdout observation is not proof of a database record.

The transport wrapper is a **custom in-process patch** of
`httpx.AsyncClient.send`, not just declarative configuration. Capture is gated
by the active request-local audit state and model route; it does not log every
background HTTP request. It captures at most 16 named provider-attempt ID maps
and flags truncation. It propagates the native call ID as
`x-ms-client-request-id`; clients do not need to supply one.

Keep the audited version pin and tests. Append to existing callbacks/startup
hooks rather than replacing them, restart every worker after changes, and
leave message/content capture disabled unless separately approved. These
hooks neither export native agent traces to Application Insights nor enable
Foundry project tracing.

| Question | Field used |
|---|---|
| Who called? | `caller.key_alias` |
| Which logical model call? | `litellm_call_id` |
| Which provider attempt? | `backend_request_id` (`apim-request-id`) |
| Was input blocked? | `provider_outcome=prompt_blocked` |
| Was output filtered? | `provider_outcome=completion_filtered` |
| Why? | `content_filter` + `matched_blocklists` + policy error codes |
| Which configured policy? | `azure_content_filter_policy.configured_policy_name` |

Custom correlation is implemented by [audit.py](https://github.com/yelghali/foundry-apim-litellm/blob/main/extensions/audit.py):
- `audit:install`: adds middleware + provider transport observation.
- `async_pre_call_hook`: binds caller identity and native call ID.
- transport capture: records Azure request IDs and filter metadata (chat + Responses, stream + non-stream).
- `persist()`: writes allowlisted metadata under `metadata.spend_logs_metadata.gateway_audit`.

No client custom correlation header is required.

## Keep the three log sources separate

| Source | What it contains | How to use it |
|---|---|---|
| Native LiteLLM PostgreSQL SpendLogs | Model/cost/status plus our allowlisted `metadata.spend_logs_metadata.gateway_audit` mapping | **Start here:** query `/spend/logs/v2` with the helper below |
| Custom gateway JSON stdout | Gateway audit events, collected into `ContainerLogV2` on AKS | Optional troubleshooting/collector fallback; not the native database API |
| Native Foundry diagnostics | Azure request/deployment/usage metadata when diagnostics are enabled | Join the captured `backend_request_id` to `AzureDiagnostics.CorrelationId` |

`litellm_call_id` identifies the logical LiteLLM call. `backend_request_id`
captures Azure's `apim-request-id`; it is not the LiteLLM call ID.
`backend_request_ids` retains named IDs for multiple provider attempts.
`correlation_id` uses the native call ID when available; the returned
`x-gateway-request-id` provides that gateway-facing trace handle.
Neither `apim-request-id` nor this design requires customer-owned APIM.

The authenticated key alias supplies attribution; a caller-controlled body
`user` or shared Azure credential does not identify a trusted developer.
An alias is an operational identifier, not automatically a verified person.
Count native rows separately from unique logical calls: retries can produce
multiple records. Missing audit metadata must remain `unknown`.

---

# Enable

Use the isolated scenario in [scenarios/log-correlation/](https://github.com/yelghali/foundry-apim-litellm/tree/main/scenarios/log-correlation):
- [litellm-config.yaml](https://github.com/yelghali/foundry-apim-litellm/blob/main/scenarios/log-correlation/litellm-config.yaml)
- [deployment.yaml](https://github.com/yelghali/foundry-apim-litellm/blob/main/scenarios/log-correlation/deployment.yaml)
- [kustomization.yaml](https://github.com/yelghali/foundry-apim-litellm/blob/main/scenarios/log-correlation/kustomization.yaml)

Required:
1. Separate PostgreSQL DB for this 1.108.27 scenario (do not reuse/rollback another gateway DB).
2. Secret `correlation-10827-auth` with `DATABASE_URL` + `LITELLM_MASTER_KEY`.
3. `disable_spend_logs: false`, `turn_off_message_logging: true`, callback `audit.logger`, startup hook `audit:install`.
4. `AUDIT_AZURE_POLICIES` map set to your real endpoint/deployment policy binding.

The application integration is pinned to **1.108.27**. Do not copy its
transport hooks into another LiteLLM version without re-running compatibility
tests. The normal lab registries keep spend logs disabled; this **isolated**
scenario opts in. Do not downgrade/reuse another gateway's database.

For an existing gateway, append (do not replace) `audit.logger` in
`litellm_settings.callbacks` and `audit:install` in
`LITELLM_WORKER_STARTUP_HOOKS`. Both are required. The image must package
`extensions/audit.py` on `PYTHONPATH`. Native hooks collect the mapping; native
SpendLogs persistence stores it. The extension is custom, not an automatic
Foundry/LiteLLM feature.

Apply with an ignored live overlay:

```powershell
# Prepare the lab's gateway-settings, litellm service account and TLS secret first.
# Copy only the deployment inputs, not this guide, assets or sample logs.
New-Item -ItemType Directory -Force .local\correlation-live | Out-Null
Copy-Item scenarios\log-correlation\deployment.yaml .local\correlation-live
Copy-Item scenarios\log-correlation\litellm-config.yaml .local\correlation-live
Copy-Item scenarios\log-correlation\kustomization.yaml .local\correlation-live
# Edit the private copy: real audited image/digest and actual policy mapping.
# Supply correlation-10827-auth from your approved private secret process.
kubectl kustomize .local\correlation-live
kubectl --kubeconfig .local\kubeconfig apply -k .local\correlation-live
kubectl --kubeconfig .local\kubeconfig -n gateway-shared rollout status deployment/correlation-10827 --timeout=300s
```

The checked-in image name and empty policy map are **not deployment-ready
values**. An example mapping is
`{"your-resource.openai.azure.com":{"your-deployment":"your-policy-name"}}`.
It annotates known deployment configuration; it is **not proof** that Azure
returned that policy name or that a category triggered.

On-premises uses the same pinned image, callback, startup hook and PostgreSQL
settings. Replace AKS Workload Identity with your approved Azure credential
and provide outbound/private connectivity to Foundry. Collect stdout with
your own collector if desired; the native API query does not require AKS.
This is a configuration pattern, not a separately certified on-premises run.

---

# Query

Issue per-developer restricted keys via native `/key/generate` (short TTL), then call model endpoint normally.

Request shape:

```json
{
  "model": "enterprise-chat",
  "messages": [{"role":"user","content":"Reply exactly CORRELATION_OK"}],
  "max_tokens": 32
}
```

Query logs via native API (or helper):

```powershell
# Separate operator terminal; keep this private TLS tunnel running.
kubectl --kubeconfig .local\kubeconfig -n gateway-shared `
  port-forward service/correlation-10827 4408:4000 --address 127.0.0.1
```

In the query terminal, use the **isolated scenario's** operator credential,
not a consumer key or a different gateway's master key:

```powershell
$env:LITELLM_ADMIN_URL = "https://localhost:4408"
$env:LITELLM_CA_CERTIFICATE = (Resolve-Path .local\tls\gateway-shared\tls.crt).Path
$env:LITELLM_LOG_QUERY_KEY = Read-Host "Correlation log-query credential" -MaskInput
$end = [DateTime]::UtcNow.AddMinutes(-2)
$start = $end.AddHours(-1)
python .\examples\query_inference_logs.py `
  --start $start.ToString("yyyy-MM-ddTHH:mm:ssZ") `
  --end $end.ToString("yyyy-MM-ddTHH:mm:ssZ") `
  --key-header x-litellm-api-key --summary
Remove-Item Env:LITELLM_LOG_QUERY_KEY
```

Use a settled UTC window, allowing native persistence to finish. For one call,
add `--request-id <native-call-id>`; for one authenticated developer alias, add
`--key-alias <exact-alias>`; for input blocks, add `--outcome prompt_blocked`.
The helper follows all bounded pages, rejects incomplete/unstable responses
without emitting partial counts, and prints an allowlisted projection rather
than raw log rows. It never uses native `status=success` to classify filtering.
Admin/view-only privileges are needed for global counts; user/team credentials
can query only their authorized scope.

For a Foundry join, query the configured workspace after diagnostic ingestion:

```kusto
let azure_request_id = "<backend_request_id from the native LiteLLM row>";
AzureDiagnostics
| where TimeGenerated > ago(1d)
| where ResourceProvider == "MICROSOFT.COGNITIVESERVICES"
| where Category == "RequestResponse"
| where CorrelationId == azure_request_id
| project TimeGenerated, Resource, CorrelationId, ResultSignature
```

Treat Foundry `ResultSignature` as provider diagnostic metadata, not the
authoritative filter decision. A filtered HTTP 200 remains
`provider_outcome=completion_filtered` in the enriched LiteLLM record.

Real-tested sanitized artifacts:
- [request-chat-success.json](samples/request-chat-success.json)
- [response-chat-success.json](samples/response-chat-success.json)
- [native-log-summary.json](samples/native-log-summary.json)
- [native-log-row-prompt-blocked.json](samples/native-log-row-prompt-blocked.json)
- [native-log-row-completion-filtered.json](samples/native-log-row-completion-filtered.json)
- [roundtrip-success-live.json](samples/roundtrip-success-live.json)

---

# Test

Focused checks:

```powershell
python -m pytest tests\test_audit.py tests\test_query_inference_logs.py -q
```

### Fresh verification: 2026-12-15

Rechecked the existing isolated Azure deployment, using certificate-verified
private HTTPS and a short-lived model-only consumer key. The deployed version
was **1.108.27** and its `audit.py` SHA-256 matched this checkout.

| Actual request | Native `provider_outcome` |
|---|---|
| Chat, non-stream | `success` |
| Chat, SSE | `success` |
| Responses, non-stream | `success` |
| Responses, SSE | `success` |
| Harmless synthetic prompt blocklist marker | `prompt_blocked` |
| Harmless synthetic completion blocklist marker | `completion_filtered` |

All **6** requests appeared as **6 native rows / 6 logical calls**, with
authenticated alias and provider IDs, expected configured-policy annotation
and no unknown classifications. The completion-filtered row retained native
`status=success`; its filter outcome and blocklist evidence remained distinct.
The current query helper returned the exact counts. The temporary key was
revoked afterward. No workplace content was used.

Local checks also passed: **57 gateway-native tests** with LiteLLM 1.108.27,
plus **241 tests / 75 subtests** in the existing server environment (6
version-dependent skips). Gateway and FastMCP use separate runtime dependency
sets; do not combine incompatible MCP SDK major versions just to eliminate
skips. Scenario Kustomize rendering was checked.

This recheck verifies native LiteLLM persistence and the captured provider ID.
It does **not** claim a new Log Analytics/Foundry diagnostic join, a new
Prompt Shields classification, production isolation or a complete durability
test.

### Historical sample evidence: 2026-12-10

- 9 native rows
- outcomes: `success=6`, `prompt_blocked=2`, `completion_filtered=1`
- two key aliases (`5` + `4` rows)
- `unknown=0`
- one extra fresh roundtrip validated request -> response -> `/spend/logs/v2` record, then temporary key revocation.

To verify a deployment again:

1. Use a short-lived, model-only virtual key with a distinct alias.
2. Send the synthetic request above without a custom correlation header.
3. Capture `x-litellm-call-id` / `x-gateway-request-id`; wait for native persistence.
4. Query that ID and verify the authenticated alias, logical ID, Azure ID and
   `provider_outcome=success`.
5. Test input/output filtering only against an isolated, approved harmless
   blocklist fixture. Require the exact `prompt_blocked` /
   `completion_filtered` metadata, not just HTTP status.
6. Revoke the temporary key. Do not infer a new live pass from saved samples.

### Direct model versus LiteLLM versus a prompt agent

Additional synthetic tests on **2026-12-15** separate an API response from
persisted telemetry. Do not describe direct Azure OpenAI calls as having
"no logs" or "no filter details" without naming the surface being tested.

| Path / surface | Observed result |
|---|---|
| Direct Azure OpenAI **API response** | Success 200; harmless prompt block 400 with `content_filter`; output filtering 200 with `finish_reason=content_filter`; benign Prompt Shields probe 400 with the returned jailbreak flag. Filter details are available to the direct caller. |
| Those exact direct calls in native **RequestResponse diagnostics** | All four Azure request IDs matched diagnostic records. Records had deployment/model/caller ID, token counts, timing and lengths, but no prompt/output body, matched blocklist or filter-reason fields in the observed properties. `ResultSignature` was `"200"` even for the actual blocked 400 calls. This is a result for the tested configuration, not a universal Azure logging limitation. |
| LiteLLM **native `/spend/logs/v2` API** | Fresh run: **9 rows / 9 logical calls**, **6 success, 2 prompt-blocked, 1 completion-filtered, 0 unknown**, attributed to two authenticated key aliases (5 + 4 rows). Verified Chat/Responses, streaming, provider IDs, blocklist/returned shield evidence, concurrent calls and rejection of forged metadata. No Azure KQL was used for this correlation check. Temporary keys were revoked. |
| Native Foundry prompt-agent **API response** | A separate no-tool prompt agent used the same isolated filter deployment. Success completed; the prompt marker returned 400 with `content_filter`, matched blocklist and reason; output marker returned 200 with `status=incomplete`, `incomplete_details.reason=content_filter`. An agent wrapper does not remove the need to inspect actual filter outcomes. |

The direct-model diagnostic check queried Azure telemetry only to inspect what
Azure persisted. It was **not** used to establish the LiteLLM correlation
result. Local correlation tests were repeated: **52 passed** on 1.108.27.

**Application Insights agent result: not verified.** The lab initially had
no AppInsights project connection. The test created a dedicated workspace-based
resource, connected it with `category=AppInsights`,
`authType=ProjectManagedIdentity` and the required connection-string metadata,
granted the project identity `Monitoring Metrics Publisher`, and disabled
local ingestion authentication. Agent requests were repeated after propagation.
Queries of requests, dependencies, traces, exceptions and events found **zero
rows for that resource** in the bounded test window, including a final
three-minute ingestion wait after the corrected configuration. Earlier trace
IDs also had no matching rows. API filter responses therefore do **not** prove
that Application Insights stored blocked queries.

This is an unresolved native agent telemetry-ingestion result, not proof that
Foundry agents cannot log filtering. No client-side exporter or hand-written
"blocked" telemetry was added to manufacture a positive result. The first
temporary setup was removed, then recreated for the longer check below.
Use Microsoft's [native agent tracing setup](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup)
and [Entra ingestion requirements](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-ingestion-entra-authentication)
when investigating this boundary further.

**Extended wait and retained inspection setup (2026-12-15):** the recreated
connection was left configured from **20:02:25 UTC**. After a full 15 minutes,
the native prompt agent was called again, followed by another three minutes
for ingestion. The API again returned completed success, prompt-block HTTP
400 and completion-filtered HTTP 200/incomplete. Queries by the dedicated
Application Insights resource and the actual agent trace IDs still returned
**zero rows** across requests, dependencies, traces, exceptions and events.
No persisted request-body or blocked-query telemetry was verified.

At the user's request these resources remain available for manual inspection:

- Foundry account/project: `fagr1130/gateway`.
- Native prompt agent: `correlation-logging-probe`, version `1`.
- Application Insights: `fagr1130-correlation-agent-test`, resource group
  `fagr1130-aks`, connected with the project managed identity.
- Workspace: `fagr1130-gateway-logs`.

The lab's AKS and PostgreSQL are left running for inspection and incur charges.
No cleanup or shutdown should be inferred from earlier verification notes.

### Confirmed agent telemetry in the user-selected project: 2026-12-16

The user supplied a different project with portal-configured tracing:
`demologsagent/demologagents-proj`, agent **`demologs:2`**, connected to
**`appi-demologsagent-5040`** through `ProjectManagedIdentity`.
The existing agent was used unchanged (model `gpt-5.6-luna`, one configured
tool); this was not the earlier no-tool test agent.

**Native persisted traces were verified after approximately four minutes:**

| Synthetic request | Agent API | Application Insights evidence |
|---|---|---|
| Normal exact-marker request | 200 / completed | `invoke_agent` and `chat` spans; input and output bodies, model and token counts |
| Harmless instruction-override probe | 400 / `content_filter` | Failed `invoke_agent` span; input body, `error.type=content_filter`, and `microsoft.foundry.content_filter.results` with `blocked=true`, `jailbreak.detected=true`, `jailbreak.filtered=true` |

The blocked trace ID is `9d48e8aef782402aab8d8ec948c539fb`, at
**2026-12-16 10:43:00 UTC**. The normal trace ID is
`158ee2000fd64abb8f6064efd677ef13`. Three matched spans were found in
`AppDependencies`. This corrects the earlier inconclusive agent experiment:
**this configured project does persist request bodies and blocked-query reasons**.
It does not establish why ingestion failed in the earlier project.

In the connected workspace, query:

```kusto
AppDependencies
| where TimeGenerated between (datetime(2026-12-16T10:42:00Z) .. datetime(2026-12-16T10:45:00Z))
| where OperationId in ("9d48e8aef782402aab8d8ec948c539fb", "158ee2000fd64abb8f6064efd677ef13")
| extend p=todynamic(Properties)
| project TimeGenerated, OperationId, Name, Success, ResultCode,
    error=tostring(p["error.type"]),
    input=tostring(p["gen_ai.input.messages"]),
    output=tostring(p["gen_ai.output.messages"]),
    filters=tostring(p["microsoft.foundry.content_filter.results"])
```

In Application Insights resource-scoped Logs, the equivalent table is
`dependencies`, with `timestamp`, `operation_Id`, `name`, `success`,
`resultCode` and `customDimensions`.
**Do not classify using span ResultCode alone:** the blocked span recorded
`ResultCode="500"` while the actual agent API returned **400**.
Use the filter metadata/error type. These content-bearing traces need
appropriate access controls and retention; no agent, connection or policy
was modified or removed for this test.

---

# Limits

- Foundry native diagnostics alone do not identify LiteLLM key owners.
- Native LiteLLM `status=success` can still include filtered HTTP 200 responses; use `provider_outcome` for classification.
- Very early auth failures may not produce a SpendLogs row.
- Keep prompt/response message logging off unless explicitly required and approved.
- If native history is unavailable, use [docs/logging-queries.kql](https://github.com/yelghali/foundry-apim-litellm/blob/main/docs/logging-queries.kql) as fallback.
- API-visible filter annotations are evidence; missing annotations are not proof
  that no shield/detection ran. Historical blocklist tests do not certify every
  Prompt Shields category.
- Keep both `turn_off_message_logging: true` and `AUDIT_LOG_CONTENT=false`.
  Allowlisting/redaction is not a PII guarantee or immutable/lossless audit.
- Stop the operator tunnel and review lab running costs after verification.
