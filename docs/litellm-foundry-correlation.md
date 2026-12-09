# LiteLLM to Foundry: logs and correlation

Start here for a concrete example: [one request, native LiteLLM log, custom audit
and Foundry log](logging-walkthrough.md), with instance names and real query responses.

Scope: Azure OpenAI model APIs through LiteLLM. No customer-owned APIM is
required. Azure API keys and managed identity change **authentication**, not
the correlation design; our live tests used managed identity.

## 1. Native versus custom

| Layer | What it provides |
|---|---|
| **Foundry native** | Azure response request IDs; with diagnostic settings enabled, request/deployment/timing/usage metadata in Azure Monitor. In our tested records, no full prompt/response, developer virtual-key identity or detailed filter annotations. |
| **LiteLLM native** | Virtual-key authentication and key/user/team associations, its own call ID (`x-litellm-call-id`), usage/spend tracking and configurable logging integrations/callbacks for input, output and exceptions. What is persisted depends on configuration/version. |
| **Our custom extension** | A consistent audit record linking authenticated key alias, client/gateway/LiteLLM IDs and named Azure response IDs on success/error/stream calls; explicit filter outcomes; bounded opt-in content capture. |

Stock LiteLLM is **not devoid of logging**. The addition here is the tested
Azure correlation mapping and audit schema, not a claim that every native
logging integration needs replacing. Demo spend logs are disabled separately.
See [native LiteLLM logging](https://docs.litellm.ai/docs/proxy/logging).

## 2. Communication and headers

```mermaid
sequenceDiagram
    participant C as Client
    participant L as LiteLLM
    participant F as Foundry model endpoint
    C->>L: Virtual key + optional x-ms-client-request-id
    Note over L: Authenticate key alias and generate gateway UUID
    L->>F: Azure credential + x-ms-client-request-id = gateway UUID
    F-->>L: Status/body + apim-request-id = Azure ID
    Note over L: Log key alias + client/gateway IDs + Azure ID + outcome
    L-->>C: Response + x-gateway-request-id = gateway UUID
```

| Header | Meaning |
|---|---|
| Client `Authorization: Bearer <LiteLLM key>` | Standard direct-gateway authentication. This demo instead configures `x-litellm-api-key: Bearer <key>`. |
| Outgoing `api-key: <Azure key>` **or** `Authorization: Bearer <Entra token>` | LiteLLM authenticates to Azure; never log this credential. |
| `x-ms-client-request-id` | Incoming client ID is recorded separately; our extension sends its new gateway UUID upstream. Azure echoed it, but we did **not** observe it stored in native diagnostics. |
| `apim-request-id` | Azure-generated response ID. Despite its name, no customer-owned APIM is needed. It matched native `AzureDiagnostics.CorrelationId` in our tests. |
| `x-request-id` and other backend IDs | Retained separately; can differ from `apim-request-id`. |
| `x-gateway-request-id` | Custom extension response header, not a stock LiteLLM guarantee. |

The mapping lives in LiteLLM:
**key alias -> gateway request ID -> Azure `apim-request-id` -> Foundry `CorrelationId`.**
A shared Azure credential does not identify individual developers to Foundry.
Do not treat the request body's `user` field as authenticated identity.

## 3. Required setup

Tested against **LiteLLM 1.110.2**. Keep the existing backend authentication,
virtual keys, database and guardrails. Add only:

1. Put [audit.py](../extensions/audit.py) on the runtime's `PYTHONPATH`.
2. Append `audit:install` to `LITELLM_WORKER_STARTUP_HOOKS`.
3. Append `audit.logger` to `litellm_settings.callbacks`.
4. Restart workers and collect their JSON stdout.
5. Enable supported Foundry diagnostic categories into a queryable workspace.

On the tested account: `Audit`, `RequestResponse`, `AzureOpenAIRequestUsage`
-> Log Analytics / `AzureDiagnostics`. Query access requires workspace-reader
permissions. Neither diagnostic settings nor installing on AKS enables the
custom LiteLLM mapping by itself.

Both hook and callback are required: the hook observes HTTP correlation and
terminal outcomes; the callback adds authenticated consumer/result metadata.

```yaml
# Merge into the existing config; preserve existing callbacks.
litellm_settings:
  callbacks: [audit.logger]
```

```bash
# Example when there are no existing worker hooks; otherwise append to them.
export PYTHONPATH="/opt/litellm/extensions${PYTHONPATH:+:$PYTHONPATH}"
export LITELLM_WORKER_STARTUP_HOOKS="audit:install"
export AUDIT_LOG_CONTENT="false"
litellm --config /etc/litellm/config.yaml
```

Already enabled in this demo:
[image](../images/Dockerfile.litellm),
[Deployment/startup hook](../platform/base/workloads.yaml),
[callback config](../platform/base/litellm-config.yaml),
[full registration configs](../lifecycle/registration/README.md),
[AKS log collection](../infra/aks/observability.tf), and
[Foundry diagnostics](../infra/foundry/observability.tf).

### AKS versus on-premises

| | AKS demo | On-premises |
|---|---|---|
| Correlation code/settings | Same extension and two activation settings | Same; no AKS dependency in the extension |
| Gateway collection | Managed-identity Azure Monitor Agent -> `ContainerLogV2` | Supply an approved collector/sink; stdout does not automatically enter Azure Monitor |
| Foundry diagnostics | `AzureDiagnostics` | Unchanged; enabled on the Azure resource |
| KQL change | Use `ContainerLogV2` below | Replace gateway table/JSON-column extraction with your ingestion schema; keep the Azure-ID join |

If on-premises logs stay outside Azure Monitor, join/export them in that log
system instead. We did not deploy an on-premises collector. Exact API-key
authentication and the customer's network path require their own acceptance
test; they were not separately exercised here.

## 4. Reproduce and inspect the logs

Set the normal consumer `GATEWAY_ENDPOINT`, `GATEWAY_ACCESS_TOKEN` (for this
demo's APIM route) and restricted `LITELLM_VIRTUAL_KEY`, then:

```powershell
python .\examples\inference_logging.py --case success --output .local\new-chat.json
python .\examples\inference_logging.py --protocol responses --case success --output .local\new-responses.json
```

The [consumer](../examples/inference_logging.py) checks actual output and prints
the gateway ID, not credentials. For direct private LiteLLM, trust its TLS
certificate using `GATEWAY_CA_CERTIFICATE`; no APIM token is needed on loopback.

Open **Log Analytics workspace -> Logs -> KQL mode**. Both queries assume our
`gateway.audit.v1` extension and the two log sources are collected there.

### LiteLLM-side query (no Foundry join)

**Want to query LiteLLM's own UI/API without Azure?** See the
[live-tested native log queries](native-litellm-log-queries.md): PostgreSQL
records via `/spend/logs/v2`. They are separate from the custom audit below.

These are **LiteLLM's JSON stdout audit events**, collected into
`ContainerLogV2`; this query does not read `AzureDiagnostics`. It is not a
PostgreSQL/spend-log query: this demo disables native spend logs separately.

```kusto
ContainerLogV2
| where TimeGenerated > ago(24h)
| extend a = parse_json(tostring(LogMessage))
| where tostring(a.schema) == "gateway.audit.v1"
| project TimeGenerated,
    gateway_id=tostring(a.gateway_request_id),
    client_id=tostring(a.client_request_id),
    litellm_call_id=tostring(a.litellm_call_id),
    azure_id=tostring(a.backend_request_id),
    key_alias=tostring(a.caller.key_alias),
    http_status=toint(a.status_code),
    outcome=tostring(a.outcome),
    capture_content=tobool(a.capture_content), filters=a.content_filter
| order by TimeGenerated desc
```

To find policy outcomes, insert before `project`:
`| where tostring(a.outcome) in ("prompt_blocked", "completion_filtered")`.

**Actual LiteLLM-side result**, queried independently on 2026-12-07:

```json
{
  "TimeGenerated": "2026-12-07T11:32:52.7808922Z",
  "gateway_id": "e38c9280-808f-4ae5-ba7e-3ce8e877105b",
  "client_id": "1be1b361-8e78-4ec2-b5c6-401b69f08bfe",
  "litellm_call_id": "5e222bd3-4095-4f8c-9a1c-adc905ae7698",
  "azure_id": "130e315e-2d01-4a58-b628-462a090e4315",
  "key_alias": "consumer-shared-iq",
  "http_status": 200,
  "outcome": "success",
  "capture_content": false
}
```

The query also returned API filter annotations for this Chat call; `filters`
is omitted from the sample for brevity. The tested Responses record had empty
filter metadata: do not infer "passed every filter" from an empty object.
The next query independently finds the Azure record using this `azure_id`.

### Join to Foundry

```kusto
let gateway =
    ContainerLogV2
    | where TimeGenerated > ago(24h)
    | extend a = parse_json(tostring(LogMessage))
    | where tostring(a.schema) == "gateway.audit.v1"
    | project gateway_time=TimeGenerated,
        gateway_id=tostring(a.gateway_request_id),
        azure_id=tostring(a.backend_request_id),
        key_alias=tostring(a.caller.key_alias),
        http_status=toint(a.status_code), outcome=tostring(a.outcome)
    | where isnotempty(azure_id);
AzureDiagnostics
| where TimeGenerated > ago(24h)
| where ResourceProvider == "MICROSOFT.COGNITIVESERVICES"
| where Category == "RequestResponse"
| join kind=inner gateway on $left.CorrelationId == $right.azure_id
| project gateway_time, gateway_id, azure_id, CorrelationId,
    key_alias, http_status, outcome,
    native_result_signature=ResultSignature
| order by gateway_time desc
```

On-premises example **only if your collector creates** a custom table
`GatewayAudit_CL` with JSON in `RawData`: replace the first three lines of the
gateway source with the following, then retain the schema filter/projection:

```kusto
GatewayAudit_CL
| where TimeGenerated > ago(24h)
| extend a = parse_json(RawData)
```

That table is not provisioned by this demo. Adapt names/types to your actual
collector schema. More queries: [filter triage and collection health](logging-queries.kql).

### Actual KQL result sample

The following rows were read from the live workspace on **2026-12-07** using
the join query above, not fabricated examples:

| UTC time | Gateway ID | `azure_id` = native `CorrelationId` | HTTP / outcome |
|---|---|---|---|
| 11:32:52 | `e38c9280-808f-4ae5-ba7e-3ce8e877105b` | `130e315e-2d01-4a58-b628-462a090e4315` | 200 / success |
| 11:32:54 | `4ce837b3-1d7b-40dc-a5aa-06f98bbe9dae` | `3d4f891d-dd05-4caf-a0a4-41a77dfc9a19` | 200 / success |

The sample's `azure_id` and native `CorrelationId` match. The key alias is
`consumer-shared-iq`; the two calls used Chat Completions and Responses.
Historical rows age out of retention; new calls generate new IDs.

## 5. Interpret correctly

- **400 prompt block:** audit `prompt_blocked`, including returned policy details.
- **200 filtered completion:** audit `completion_filtered`; do not classify by HTTP status alone.
- Native `ResultSignature` is not always client HTTP status: one verified
  blocked400 joined a native row with `"200"`.
- Gateway-side rejections can have no Azure ID. Retries/fallbacks can have
  multiple named backend IDs; expand `backend_request_ids` for those cases.
- Wait for diagnostic ingestion before investigating missing joins. An inner
  join omits unmatched calls; an empty result is not proof of success.
- Content is **off by default**. Approved opt-in capture is redacted and bounded
  to 2,048 characters per text value; it cannot recover Azure-filtered output
  and is not a full conversation archive or PII guarantee.

Live tests covered success, real harmless prompt/completion filtering,
Chat/Responses streaming, key attribution and native joins. Hosted-agent/MCP/
A2A body auditing, every retry and lossless crash recovery are not certified.
See [safe filter tests and deployment details](logging.md) and
[measured results](validation.md).
