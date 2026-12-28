---
published: false
type: workshop
title: Compare model, agent and LiteLLM logging
short_title: AI request logging
description: Compare verified logging options and configure caller-to-filter correlation through LiteLLM.
level: intermediate
authors:
  - Lab maintainers
contacts:
  - https://github.com/yelghali/foundry-apim-litellm/issues
duration_minutes: 25
tags: azure, litellm, foundry, observability
sections_title:
  - Compare
  - Configure LiteLLM
  - Query
  - Verify
  - Limits
---

# Compare

## Start here: which IDs join which logs?

| From | To | Match |
|---|---|---|
| Client's LiteLLM response | LiteLLM `GET /spend/logs/v2` | Pass response `x-litellm-call-id` as the **query parameter** `request_id`; confirm it matches `gateway_audit.litellm_call_id` in the row. The row's top-level `request_id` can be a different ID (for example `chatcmpl-…`). |
| LiteLLM log row | Azure model diagnostics (if enabled) | A **named** ID in `azure_request_ids` → the same provider ID in the Azure diagnostic record. For the Azure OpenAI configuration tested here, compare the Azure `apim-request-id` to `AzureDiagnostics.CorrelationId`. |
| Direct Foundry agent call | Foundry agent traces in Application Insights | Use the agent trace's `OperationId` (`operation_Id` when querying the Application Insights resource). This is a separate trace, not a LiteLLM call ID or an Azure model request ID. |

Use the LiteLLM row for **which key**, **which provider request**, and **what
the provider reported**. You do not need KQL for that lookup. Query Azure
separately only if you need to verify the matching diagnostic row. An Azure
`apim-request-id` captured by LiteLLM is from its provider response; do not
substitute an ID returned by a separate client-facing API Management gateway.

Follow [one live call from client to Azure and back](#header-flow-for-one-call).

## Results summary

| Option | Persisted evidence verified | Blocking and caller information | Protocols and limits | Main limitation |
|---|---|---|---|---|
| **Direct Azure OpenAI model** | Native `RequestResponse` diagnostics: model, token counts, timing and Azure request ID | The **API response** contains filter details; the diagnostic records tested did not contain bodies or detailed block reasons | Direct diagnostic comparison verified with **Chat Completions**. Model Responses is a separate API; calling the underlying model does not invoke an agent. | Not "no logs." The observed diagnostics cannot explain the blocked prompt. Their `ResultSignature` was `"200"` even for actual HTTP 400 blocks. |
| **Foundry prompt agent wrapping a model** | Native Application Insights spans with synthetic input/output bodies | Blocked input persisted with `error.type=content_filter`, `blocked=true` and jailbreak detected/filtered | **Responses + `agent_reference` verified**. Chat Completions with `model: "demologs"` at the tested project endpoint returned **404**. A Chat Completions facade would need an additional adapter, not configured/tested here. | Requires working agent tracing. Adds agent execution/possible tools, latency and cost; not a transparent model proxy. Bodies can contain sensitive data. |
| **LiteLLM between caller and model** | Native PostgreSQL SpendLogs enriched by **our custom audit extension**, queried through `/spend/logs/v2` | Authenticated key alias, logical call ID, named Azure IDs and provider-returned filter/blocklist reasons | Model **Chat Completions and Responses**, stream/non-stream verified. This does not certify translating Chat Completions into Foundry agent calls or classifying agent-specific filter responses. | Version-pinned custom code; both activation points below are required. Metadata-only by default; a key alias is not automatically a person. |

A `chat` span inside an agent trace does **not** mean the client used Chat
Completions. The tested client used Responses; calling the model directly
would bypass the agent's instructions, tools and execution traces.

## Correct correlation flow

![Separate inference, database persistence and operator log-query flows](assets/correlation-flow.svg)

[Editable diagram](assets/correlation-flow.excalidraw)

The client exchanges inference traffic with **LiteLLM**, which calls the model.
The model never sends SpendLogs to the operator. **Native LiteLLM writes
PostgreSQL asynchronously**; the operator separately queries LiteLLM's log API.
A returned inference response does not guarantee its row is already persisted.

## What exactly are `audit.logger` and `audit:install`?

Both are implemented in [our audit.py](../../extensions/audit.py).

| Activation | What it does |
|---|---|
| `callbacks: [audit.logger]` | LiteLLM calls our `AuditLogger` object during request processing. After key authentication it binds the trusted key alias/user/team and native call ID, initializes the server-owned metadata namespace, and observes non-stream successful responses. |
| `LITELLM_WORKER_STARTUP_HOOKS=audit:install` | LiteLLM calls our `install()` function once per worker. It installs middleware and a **custom in-process patch of `httpx.AsyncClient.send`** to observe provider IDs, original filter/error metadata and stream frames. |

`audit:install` is startup-hook syntax; `audit.install()` is the Python call.
`audit.logger` is a callback object, not a standard-library logging logger.
The helper named `persist()` **updates metadata in memory, not SQL**. Native
LiteLLM subsequently persists `metadata.spend_logs_metadata.gateway_audit`
(using the `litellm_metadata` request carrier for Responses).

**Native:** key authentication, model/provider routing, Azure credentials,
SpendLogs storage and log-query API. **Custom:** trusted caller-to-provider
mapping, filter extraction and its allowlisted metadata schema. Neither hook
enables Foundry agent tracing or exports agent traces to Application Insights.

---

# Configure LiteLLM

This isolated AKS scenario pins **LiteLLM 1.108.27**. It is not a standalone
infrastructure deployment or a drop-in hook for arbitrary LiteLLM versions.
The [shared gateway config](../../platform/base/litellm-config.yaml) disables
SpendLogs. On that gateway, a successful API query can return no rows for
successful calls. Its audit stdout is separate from `/spend/logs/v2`; use the
isolated scenario to verify database-backed correlation without changing
logging for shared traffic.

| File | Purpose / values to supply |
|---|---|
| [litellm-config.yaml](litellm-config.yaml) | Model alias, provider settings, callback, native database logging and content controls |
| [deployment.yaml](deployment.yaml) | Worker hook, explicit content flags, private TLS service and readiness probes |
| [kustomization.yaml](kustomization.yaml) | ConfigMap generation and image replacement; replace the registry placeholder and pin the audited image digest |
| [Gateway image](../../images/Dockerfile.litellm) | Packages the pinned LiteLLM distribution and `extensions` on `PYTHONPATH` |

Prerequisites: existing `gateway-shared` namespace, `gateway-settings`
ConfigMap, `litellm` workload-identity service account, model RBAC/private network
access, `litellm-tls` Secret, and **separate PostgreSQL database**. Do not
downgrade/reuse another gateway's database.

- `gateway-settings` supplies `MODEL_ALIAS`, `AZURE_MODEL`, `AZURE_API_BASE`
  and `AZURE_API_VERSION`. Examples assume `MODEL_ALIAS=enterprise-chat`.
- `correlation-10827-auth` Secret supplies `DATABASE_URL` and `LITELLM_MASTER_KEY`.
  Provision privately; never print or commit values.

Required settings already present in the scenario:

```yaml
litellm_settings:
  callbacks: [audit.logger]
  turn_off_message_logging: true
  num_retries: 0
general_settings:
  disable_spend_logs: false
  store_prompts_in_spend_logs: false
```

Required worker environment:

```text
LITELLM_WORKER_STARTUP_HOOKS=audit:install
AUDIT_LOG_CONTENT=false
STORE_PROMPTS_IN_SPEND_LOGS=false
```

Append callback/hook entries if adapting an existing deployment; do not replace
other required hooks. Restart all workers after changes. An inherited
`STORE_PROMPTS_IN_SPEND_LOGS=true` can enable native content storage despite the
YAML false value; the Deployment explicitly overrides it.

Optional `AUDIT_AZURE_POLICIES`:
`{"<resource>.openai.azure.com":{"<deployment>":"<policy-name>"}}`.
An empty map is valid. This names an operator-configured binding, **not an
Azure-confirmed filter decision**; correlation works without the annotation.

Prepare a **new ignored** live overlay, copy only the three YAML files, set
the actual audited image/digest and review effective model/env/network values:

```powershell
$live = ".local\correlation-live"
if (Test-Path $live) { throw "Review the existing overlay; do not overwrite it." }
New-Item -ItemType Directory $live | Out-Null
Copy-Item scenarios\log-correlation\*.yaml $live
# Edit the private copy and provision the prerequisites listed above.
kubectl kustomize $live
if ($LASTEXITCODE) { throw "Rendering failed" }
kubectl --kubeconfig .local\kubeconfig apply -k $live
if ($LASTEXITCODE) { throw "Apply failed" }
kubectl --kubeconfig .local\kubeconfig -n gateway-shared `
  rollout status deployment/correlation-10827 --timeout=300s
if ($LASTEXITCODE) { throw "Gateway is not ready" }
```

### If LiteLLM runs outside Azure

The **log API is the same**. Use the private HTTPS URL of your LiteLLM
instance, its TLS CA if needed, and an operator credential for that instance.
PostgreSQL can run anywhere reachable from LiteLLM. To get Azure request IDs
and filter outcomes, install both audit hooks in a compatible gateway image;
enabling native SpendLogs alone does not add those fields. Keep prompt storage
off and restart the workers, then generate fresh traffic. SpendLogs does not
backfill old calls.

The checked-in Deployment uses AKS workload identity. On another host,
configure a supported Azure model credential and network access to the Azure
model endpoint (including private DNS/routing if the model is private).
Azure diagnostics still land in the **model resource's** Log Analytics
workspace, not on the LiteLLM host. Non-AKS hosting was not live-tested.

---

# Query

Use separate credentials: a **restricted model key** for inference, an
authorized **operator/read-only credential** for log inspection. Do not expose
the management API publicly.

With the restricted key, call LiteLLM `/v1/chat/completions` normally:

```http
x-litellm-api-key: Bearer <restricted-key>
Content-Type: application/json

{"model":"enterprise-chat","messages":[{"role":"user","content":"Reply exactly CORRELATION_OK"}],"max_tokens":32}
```

No custom correlation header is needed. Capture the response's
`x-litellm-call-id`, including on a provider error if present. The database
write is asynchronous; an empty first result is not proof of missing logs.
Open a private operator tunnel in another terminal:

```powershell
kubectl --kubeconfig .local\kubeconfig -n gateway-shared `
  port-forward service/correlation-10827 4408:4000 --address 127.0.0.1
```

Run [the native API query helper](../../examples/query_inference_logs.py):

```powershell
$env:LITELLM_ADMIN_URL = "https://localhost:4408"
$env:LITELLM_CA_CERTIFICATE = (Resolve-Path .local\tls\gateway-shared\tls.crt).Path
$env:LITELLM_LOG_QUERY_KEY = Read-Host "Scenario log-query credential" -MaskInput
$callId = Read-Host "x-litellm-call-id from the inference response"
$end = [DateTime]::UtcNow
$start = $end.AddMinutes(-15)
try {
  python examples\query_inference_logs.py `
    --start $start.ToString("yyyy-MM-ddTHH:mm:ssZ") `
    --end $end.ToString("yyyy-MM-ddTHH:mm:ssZ") `
    --request-id $callId --key-header x-litellm-api-key
  if ($LASTEXITCODE) { throw "Native log query failed" }
} finally {
  Remove-Item Env:LITELLM_LOG_QUERY_KEY
}
```

If the call is not yet visible, retry with a fresh `$end` and a UTC window
that still includes the call. Confirm the returned `litellm_call_id` equals
the captured ID; then check `key_alias`, `azure_request_ids` and `outcome`.
For a batch, omit `--request-id` and add `--summary`; `--key-alias` and
`--outcome` narrow the results. Use the certificate for your endpoint;
TLS verification is never disabled. Admin/view-only access is required for
global counts; other credentials see only their authorized scope.

## Raw API examples

Use the header configured on your gateway: `x-litellm-api-key` in this
scenario, or `Authorization` if your proxy uses the default. These examples
assume your endpoint's certificate is already trusted; for a private CA file
use the helper above instead. Do not send an operator key to inference clients.

```powershell
# Set LITELLM_ADMIN_URL to the private HTTPS base for YOUR gateway.
# Set LITELLM_LOG_QUERY_KEY privately to your operator credential.
$base = $env:LITELLM_ADMIN_URL.TrimEnd('/')
$headers = @{'x-litellm-api-key' = "Bearer $env:LITELLM_LOG_QUERY_KEY"}
$end = [DateTime]::UtcNow
$window = @{
  start_date = $end.AddMinutes(-15).ToString('yyyy-MM-dd HH:mm:ss')
  end_date   = $end.ToString('yyyy-MM-dd HH:mm:ss')
  page = 1
  page_size = 100
}

function Show-Correlation($row) {
  $meta = $row.metadata
  if ($meta -is [string]) { $meta = $meta | ConvertFrom-Json }
  $audit = $meta.spend_logs_metadata.gateway_audit
  [pscustomobject]@{
    native_request_id = $row.request_id
    call_id = $audit.litellm_call_id
    key_alias = $audit.caller.key_alias
    outcome = $audit.provider_outcome
    azure_ids = $audit.backend_request_ids
  }
}

# 1. Find the row for the response's x-litellm-call-id ($callId).
$one = Invoke-RestMethod "$base/spend/logs/v2" -Method Get -Headers $headers `
  -Body ($window + @{request_id = $callId})
$one.data | ForEach-Object { Show-Correlation $_ } | ConvertTo-Json -Depth 6

# 2. Browse the first page of recent rows.
$recent = Invoke-RestMethod "$base/spend/logs/v2" -Method Get -Headers $headers `
  -Body ($window + @{sort_by = 'startTime'; sort_order = 'desc'})
$recent.data | ForEach-Object { Show-Correlation $_ } | ConvertTo-Json -Depth 6
```

If a row exists but `call_id` or `azure_ids` is missing, the gateway did not
record that audit metadata. For exact alias filtering, provider outcomes
such as `prompt_blocked`, or complete paginated counts, use the helper's
`--key-alias`, `--outcome` and `--summary` flags. Native `status` is not a
content-filter verdict.

## Captured live responses

On **2026-12-28**, the isolated gateway returned **HTTP 200** for all four
synthetic calls to `enterprise-chat`. These are exact response values; the
JSON excerpt omits unrelated fields and does not reproduce raw prompts,
credentials, or the long opaque Responses IDs.

### Header flow for one call

```mermaid
sequenceDiagram
    participant C as App or Codex developer
    participant L as LiteLLM
    participant A as Foundry model + Prompt Shields
    participant O as Log reader (you or a script)

    C->>L: Inference with per-app or per-developer credential
    Note over L: Authenticate caller and assign call ID
    L->>A: x-ms-client-request-id = LiteLLM call ID
    A-->>L: Allow or block, filter details, apim-request-id
    L-->>C: Result or error, x-litellm-call-id
    Note over L: Audit extension adds details; LiteLLM saves the row

    Note over O: Runs outside LiteLLM, after inference
    O->>L: GET /spend/logs/v2 with a log-query credential
    L-->>O: Authenticated caller and provider evidence in the same row
```

The **log reader** is the operator: you, or a script you run. It calls
LiteLLM's built-in log API; it is not LiteLLM server code or part of inference.

1. **Who called?** Give each app or developer a separate LiteLLM key and
   map its authenticated `caller.key_alias` to its owner. Codex can send
   that credential in the gateway's auth header, `x-litellm-api-key` here.
   A shared app key identifies the app, not the human behind it. If the app
   sends a separate user ID header, a trusted ingress must authenticate the
   user, strip any client-supplied copy, and inject the verified ID. Mapping
   such a header into the audit record is **not configured in this lab**.
2. **Who was blocked by Prompt Shields?** Query `/spend/logs/v2` with an
   operator credential. In the [helper output](../../examples/query_inference_logs.py),
   use `--outcome prompt_blocked`, then keep rows with a `shield_detections`
   entry for `jailbreak` or `indirect_attack` where `filtered` or `blocked`
   is `true`. Read `key_alias` from those rows. Detection alone, or a generic
   content-filter error without shield evidence, does not prove a shield block.
3. **Which request?** `x-litellm-call-id` finds the LiteLLM row;
   the model's `apim-request-id` matches Azure's `CorrelationId` if you need
   a second source. These IDs correlate requests, not people.

The flow applies to the Foundry model endpoint, not direct agent traces.
It works the same when LiteLLM runs outside Azure. The captured calls below
were successful; the diagram also shows how a provider block is recorded
when the provider returns the evidence.

| Inference route | Stream | Returned text (assembled from SSE for streams) | Both response IDs: `x-litellm-call-id` and `x-gateway-request-id` | Azure `apim-request-id` in the API row |
|---|---|---|---|---|
| `/v1/chat/completions` | No | `DOC_CHAT_OK` | `11678aa0-433c-452a-b56d-bf8b8413f21d` | `b79f676b-a728-497c-8bd0-d883f8bd5460` |
| `/v1/chat/completions` | Yes | `DOC_CHAT_STREAM_OK` | `28b78aa7-fa0e-4cce-abc3-f44baffd9abf` | `58e09fff-5da5-4970-a785-4dd9978b9c09` |
| `/v1/responses` | No | `DOC_RESPONSES_OK` | `7efde9be-bdf7-4172-8b2d-c56df1399596` | `e26fac13-c9ad-47ed-96df-f15172e51812` |
| `/v1/responses` | Yes | `DOC_RESPONSES_STREAM_OK` | `faa998fe-4729-45d4-b77e-7061d67ddc80` | `6148b693-306d-467c-bae9-f9475a4809cb` |

**Exact lookup:** `GET /spend/logs/v2` with `request_id` set to
`11678aa0-433c-452a-b56d-bf8b8413f21d`, `start_date=2026-12-28 14:35:52`,
`end_date=2026-12-28 14:36:30` (UTC), `page=1`, and `page_size=100`.
The first request sent the optional client ID shown below.

```json
{
  "total": 1,
  "total_is_capped": false,
  "data": [
    {
      "request_id": "chatcmpl-F067OWRStujPzelHYg7rMFSE0cfCy",
      "startTime": "2026-12-28T14:36:02.269+00:00",
      "status": "success",
      "metadata": {
        "spend_logs_metadata": {
          "gateway_audit": {
            "litellm_call_id": "11678aa0-433c-452a-b56d-bf8b8413f21d",
            "correlation_id": "11678aa0-433c-452a-b56d-bf8b8413f21d",
            "client_request_id": "7b5c1a9d-fbbe-4c84-bded-5a66cbfae0ca",
            "backend_request_ids": [
              {
                "x-request-id": "1e9a2419-1e7e-4ff1-9f60-6117298244f4",
                "apim-request-id": "b79f676b-a728-497c-8bd0-d883f8bd5460"
              }
            ],
            "provider_status_code": 200,
            "provider_outcome": "success",
            "caller": {"key_alias": "corr-doc-713a7544"}
          }
        }
      }
    }
  ]
}
```

**Recent calls:** same window, omit `request_id`, add `sort_by=startTime`
and `sort_order=desc`. The API returned `total: 4`, `total_is_capped: false`,
and the four call IDs in the reverse order of the table above. Each exact
lookup returned one row. All four recorded the same authenticated key alias
and `provider_outcome: "success"`.

**Azure confirmation:** all four provider `apim-request-id` values matched
`AzureDiagnostics.CorrelationId` in both `RequestResponse` and
`AzureOpenAIRequestUsage`. The streaming Chat Completions row appeared later
than the other `RequestResponse` rows.

**No match:** same window, with
`request_id=c961c81c-272d-4163-86f9-ae2179382755`. The API still returned
HTTP 200; these response fields were:

```json
{"total": 0, "total_is_capped": false, "data": []}
```

An empty result can also mean the UTC window misses the call or the row
has not arrived yet. The initial window ended at `14:36:03` and excluded
the two Responses rows; widening it to `14:36:30` returned both. The
temporary inference key was revoked after the run.

| Raw audit field / helper output | Interpretation |
|---|---|
| `caller.key_alias` / `key_alias` | Authenticated key alias, possibly shared or absent; not caller-supplied body `user` |
| `litellm_call_id` | Logical LiteLLM call ID; primary bridge to native logs |
| `backend_request_ids` / `azure_request_ids` | Named IDs per observed HTTP response: `apim-request-id`, `x-request-id`, `request-id`, or `x-ms-request-id`. Up to 16 maps, with a truncation flag |
| `backend_request_id` | Latest response's first available ID: `apim-request-id`, then `x-request-id`, `request-id`, `x-ms-request-id` |
| `provider_outcome` / `outcome` | Provider classification, independent of native log `status`; HTTP 200 can be `completion_filtered` |
| `content_filter`, `error` / projected reason fields | Helper derives `blocked_categories`, `matched_blocklists`, `shield_detections`, `policy_error_codes` |
| `azure_content_filter_policy` / `configured_policy` | Optional configured annotation, not provider-observed policy name |

---

# Verify

## Measured results

| Live test | Verified evidence |
|---|---|
| **2026-12-28: isolated LiteLLM API → Azure model** | **3/3** successful calls matched `/spend/logs/v2` by the response `x-litellm-call-id`; all three appeared in the recent-rows query. Each row recorded the authenticated key alias, provider outcome and Azure `apim-request-id`; all three provider IDs matched Azure `RequestResponse.CorrelationId`. The synthetic prompt/output markers were absent from the returned rows. The temporary model key was revoked. |
| **2026-12-28: shared LiteLLM → Azure model** | **3/3** successful client calls matched audit stdout by `litellm_call_id`. All three provider `apim-request-id` values matched Azure `RequestResponse.CorrelationId` in Log Analytics. `/spend/logs/v2` returned **0 rows** for the test window because this deployment has SpendLogs disabled. This verifies the stdout-to-Azure join, not a fresh SpendLogs-to-Azure join. |
| **2026-12-15: direct model** | Four exact Azure request IDs matched native diagnostics. API success, input block, output filter and benign jailbreak block behaved as expected. Diagnostic rows lacked bodies/detailed filter reasons in this configuration. |
| **2026-12-15: LiteLLM** | `/spend/logs/v2`: **9 rows / 9 logical calls**, **6 success, 2 prompt-blocked, 1 completion-filtered, 0 unknown**. Two authenticated aliases (5 + 4 rows); Chat/Responses, streaming, provider IDs, blocklist/returned shield evidence, concurrent calls and forged-metadata rejection. Temporary keys revoked. **No KQL used for this correlation check.** |
| **2026-12-16: user's agent** | `demologsagent/demologagents-proj`, `demologs:2`, connected to `appi-demologsagent-5040`: **three native spans** for a normal and a blocked request, visible after about four minutes. Bodies and jailbreak reason were persisted. Agent configuration was unchanged. |

The agent test used the **project Responses endpoint**, not LiteLLM:

```http
POST https://demologsagent.services.ai.azure.com/api/projects/demologagents-proj/openai/responses?api-version=2025-11-15-preview
Authorization: Bearer <Foundry-audience-token>
Content-Type: application/json

{"agent_reference":{"type":"agent_reference","name":"demologs","version":"2"},"input":"Reply exactly AGENT_LOGGING_CONTROL_OK"}
```

To inspect the actual successful/blocked agent traces in its connected
workspace (these queries are **not** LiteLLM log queries):

```kusto
AppDependencies
| where TimeGenerated between (datetime(2026-12-16T10:42:00Z) .. datetime(2026-12-16T10:45:00Z))
| where OperationId in ("9d48e8aef782402aab8d8ec948c539fb", "158ee2000fd64abb8f6064efd677ef13")
| extend p=todynamic(Properties)
| project TimeGenerated, OperationId, Name, Success, ResultCode,
    error=tostring(p["error.type"]), input=tostring(p["gen_ai.input.messages"]),
    output=tostring(p["gen_ai.output.messages"]),
    filters=tostring(p["microsoft.foundry.content_filter.results"])
```

Application Insights resource-scoped equivalent: `dependencies`, `timestamp`,
`operation_Id` and `customDimensions`. The blocked agent span recorded
`ResultCode="500"` while its API returned **400**; use filter metadata, not
status alone. Agent tracing setup: [Microsoft guidance](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-setup)
and [Entra ingestion requirements](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-ingestion-entra-authentication).

To check the Azure model side, use its configured Log Analytics workspace.
Replace the placeholder with the **provider** `apim-request-id` from
`azure_request_ids` and select a time range that covers the call:

```kusto
AzureDiagnostics
| where Category == "RequestResponse"
| where CorrelationId =~ "<provider apim-request-id>"
| project TimeGenerated, Resource, CorrelationId, ResultSignature
```

If no row is present, check diagnostic settings, time range and ingestion.
LiteLLM can record the provider ID without Azure persisting a diagnostic row.
The historical direct-model check matched Azure IDs to Azure diagnostics;
the historical LiteLLM check verified the mapping in LiteLLM's API, not a
same-call join against Azure Monitor.

These are dated results, not promises that telemetry remains within retention
or that all resources are running. Earlier unsuccessful tracing experiments
on another project do not characterize the verified agent above.

## Reproduce the checks

Run with **LiteLLM 1.108.27 and its gateway dependencies**, not FastMCP's
separate server environment:

```powershell
python -m pytest tests\test_audit.py tests\test_query_inference_logs.py `
  tests\test_logging_consumer.py tests\test_extensions_native_schema.py -q
```

**58 focused tests passed on 2026-12-16**, including the effective native
content-storage override. Version-dependent skips are not compatibility proof.
For live acceptance: create a short-lived model-only key, send a unique
synthetic request, capture its ID, poll the native API and require the matching
authenticated alias/provider ID/outcome. Test filtering only on an isolated
approved harmless fixture; revoke the temporary key afterward.

---

# Limits

- **Attribution:** a key alias identifies a credential, not necessarily a
  developer. Use individual keys and an approved identity mapping.
- **Provider versus client:** native `provider_outcome` describes the observed
  provider response; stdout's final `outcome` can differ after a disconnect or
  truncated stream. HTTP-200 success is not proof every safety check ran.
- **Coverage:** the model hook does not generally classify native agent
  `error.content_filters` or `status=incomplete` / `incomplete_details`.
  The verified agent was called directly, not registered behind LiteLLM.
- **Retries/counts:** scalar status/ID/outcome reflects the latest observed
  response. The bounded ID list is not a full attempt-outcome history.
  Native rows are not guaranteed unique requests/people. Cache hits or
  transport failures without provider observations can remain unknown.
- **Persistence/query:** asynchronous database writes can fail or arrive late.
  Early authentication failures may have no SpendLogs row. The helper detects
  certain count changes/duplicate IDs/incomplete pages, but `complete=true`
  is authorized-row traversal, not snapshot consistency or lossless auditing.
- **Privacy:** keep native message/prompt storage and custom content capture
  disabled. `AUDIT_LOG_CONTENT=true` controls bounded custom stdout text, not
  body persistence in `gateway_audit`. Other exporters/agent traces have
  independent controls; redaction is not a PII guarantee.
- **Scope:** LiteLLM alone does not install this custom correlation. Do not
  generalize the tested direct-model diagnostic fields or agent 404 to every
  Azure logging configuration or invocation API.
- **Operations:** keep management private; stop your tunnel when finished.
  Review running Azure resource costs. This guide does not delete the user's
  retained agent or Application Insights resources.
