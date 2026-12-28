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

## Header flow for one call

**LiteLLM creates and stores the correlated log.** You retrieve it with
`GET /spend/logs/v2`. **Operator** means whoever reads the logs, not a
LiteLLM component. The optional [query script](../../examples/query_inference_logs.py)
just calls that API and filters the results. It is not required for inference.
PowerShell or curl can call the same API.

```mermaid
sequenceDiagram
    participant C as App or Codex developer
    participant L as LiteLLM
    participant A as Foundry model + Prompt Shields
    participant P as PostgreSQL
    participant R as You or the optional query script

    Note over C,A: Inference creates the log
    C->>L: Request with a per-app or per-developer key
    Note over L: Audit callback records key alias and LiteLLM call ID
    L->>A: x-ms-client-request-id = LiteLLM call ID
    A-->>L: Result or block, optional filter details, apim-request-id
    Note over L: Audit transport captures provider IDs and filter details
    L-->>C: Result or error, x-litellm-call-id
    L->>P: LiteLLM writes the enriched SpendLogs row asynchronously
    Note over L,R: Later, read the log
    R->>L: GET /spend/logs/v2 with a separate log-query credential
    L->>P: Read matching rows
    L-->>R: Caller alias, LiteLLM call ID, Azure IDs and filter evidence
```

- **Who called?** Map the authenticated `caller.key_alias` to the app or
  developer that owns the key. A shared key identifies the app, not the
  human. A client-supplied user header is not proof of identity. For that
  design, a trusted gateway must authenticate the user, strip any
  client-supplied copy, and inject the verified ID. That mapping is not
  configured in this lab.
- **Who was blocked by Prompt Shields?** Query with
  `--outcome prompt_blocked`, then look for `jailbreak` or `indirect_attack`
  in `shield_detections` with `filtered` or `blocked` set to `true`.
  Detection alone, or a generic filter error, does not prove a shield block.
- **Which request?** Pass the response header `x-litellm-call-id` as
  the log API's `request_id` parameter. Confirm it against
  `gateway_audit.litellm_call_id`, not the row's top-level `request_id`.
  For optional Azure verification, match the **model's** `apim-request-id`
  (not a front-door APIM ID) to `AzureDiagnostics.CorrelationId`. An optional
  `x-ms-client-request-id` from the client is recorded separately as
  `client_request_id`; it is not the lookup key or a caller identity.

## Results summary

| Option | What the tests showed |
|---|---|
| **LiteLLM in front of a Foundry model** | `/spend/logs/v2` returns the authenticated key alias, call ID and provider evidence together. Requires both audit hooks and SpendLogs enabled. Verified with model Chat Completions and Responses, with and without streaming. |
| **Direct Azure OpenAI model** | `RequestResponse` diagnostics contain Azure request IDs, timing and usage, but the tested rows lacked detailed block reasons. The API response had those details. `ResultSignature` was `"200"` even for tested HTTP 400 blocks. |
| **Direct Foundry prompt agent** | Application Insights traces use `OperationId` and can persist content and filter evidence. Verified with Responses + `agent_reference`; Chat Completions at the tested project endpoint returned 404. This is separate from the LiteLLM model flow. |

A `chat` span inside an agent trace does **not** mean the client used Chat
Completions. The tested client used Responses; calling the model directly
would bypass the agent's instructions, tools and execution traces.

## What runs inside LiteLLM?

Both hooks live in [audit.py](../../extensions/audit.py). They run in the
LiteLLM worker; they are **not HTTP webhooks**.

- `audit.logger` records the authenticated caller and call ID in request metadata.
- `audit:install` installs the middleware and transport hook that capture
  provider IDs, filter metadata and stream frames.

The extension updates metadata; built-in LiteLLM writes it to PostgreSQL at
`metadata.spend_logs_metadata.gateway_audit` and serves `/spend/logs/v2`.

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

Use the same log API at your private LiteLLM HTTPS URL. The host needs
reachable PostgreSQL, a supported Azure model credential, and network access
to the model endpoint. **Enable both audit hooks and disable prompt storage**
as above. Restart workers and generate fresh traffic;
SpendLogs does not backfill old calls. Azure diagnostics still land in the
model's Log Analytics workspace. Non-AKS hosting was not live-tested.

---

# Query

Use a **restricted model key** for inference and a **separate, authorized
log-query credential** to read logs. Keep the log API private.

With the restricted key, call LiteLLM `/v1/chat/completions` normally:

```http
x-litellm-api-key: Bearer <restricted-key>
Content-Type: application/json

{"model":"enterprise-chat","messages":[{"role":"user","content":"Reply exactly CORRELATION_OK"}],"max_tokens":32}
```

No custom correlation header is needed. Capture the response's
`x-litellm-call-id`, including on a provider error if present. The database
write is asynchronous; an empty first result is not proof of missing logs.
Open a private tunnel in another terminal:

```powershell
kubectl --kubeconfig .local\kubeconfig -n gateway-shared `
  port-forward service/correlation-10827 4408:4000 --address 127.0.0.1
```

Run [the optional query script](../../examples/query_inference_logs.py) to
call the log API and print a filtered view:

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

If the row is empty, retry with a fresh `$end` and a window that still covers
the call. For a batch, omit `--request-id` and add `--summary`. Use
`--key-alias` or `--outcome` to narrow the results. Only proxy-admin/view-only
access returns global counts; other credentials see their authorized scope.

## Raw API examples

No script is required. With an already-trusted TLS certificate, PowerShell
can call the same endpoint. Reuse `$callId`, `LITELLM_ADMIN_URL` and a
privately set `LITELLM_LOG_QUERY_KEY`. Set the auth header to
`Authorization` if your proxy uses the default instead of `x-litellm-api-key`.

```powershell
$url = $env:LITELLM_ADMIN_URL.TrimEnd('/') + '/spend/logs/v2'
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

# Find one call by its response header.
$one = Invoke-RestMethod $url -Method Get -Headers $headers `
  -Body ($window + @{request_id = $callId})
$one.data | ForEach-Object { Show-Correlation $_ } | ConvertTo-Json -Depth 6

# Or list the first page of recent rows.
$recent = Invoke-RestMethod $url -Method Get -Headers $headers `
  -Body ($window + @{sort_by = 'startTime'; sort_order = 'desc'})
$recent.data | ForEach-Object { Show-Correlation $_ } | ConvertTo-Json -Depth 6
```

If `call_id` or `azure_ids` is missing, the gateway did not record that audit
metadata. Use the script for paginated counts or shield evidence.

## Captured live responses

On **2026-12-28**, the isolated gateway returned **HTTP 200** for all four
synthetic calls to `enterprise-chat`. These are exact response values; the
JSON excerpt omits unrelated fields and does not reproduce raw prompts,
credentials, or the long opaque Responses IDs.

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

The initial window ended at `14:36:03` and missed both Responses rows.
Widening it to `14:36:30` returned them. The temporary key was revoked.

---

# Verify

## Measured results

| Live test | Verified evidence |
|---|---|
| **2026-12-28: isolated LiteLLM** | The [four captured calls](#captured-live-responses) matched in both `/spend/logs/v2` and Azure diagnostics. A separate three-call run matched both sources and confirmed synthetic prompt/output markers were absent from log API rows. |
| **2026-12-28: shared LiteLLM** | Three calls matched audit stdout and Azure diagnostics. The log API returned **0 rows** because SpendLogs was disabled. |
| **2026-12-15: direct model** | Four Azure IDs matched diagnostics. Filter details were in the API responses, not the tested diagnostic rows. |
| **2026-12-15: isolated LiteLLM** | **9 rows:** 6 success, 2 prompt-blocked, 1 completion-filtered. The API showed two authenticated aliases, provider IDs and returned filter evidence. This run queried LiteLLM only. |
| **2026-12-16: direct Foundry agent** | `demologs:2` produced three Application Insights spans for two requests. The blocked request included input and jailbreak filter evidence. |

<details>
<summary>Direct Foundry agent reproduction (separate from LiteLLM)</summary>

The test used the project Responses endpoint and `appi-demologsagent-5040`:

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

</details>

## Optional Azure diagnostic lookup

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
The LiteLLM API can record the provider ID before Azure diagnostics arrive.
Historical records may no longer be within retention.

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
