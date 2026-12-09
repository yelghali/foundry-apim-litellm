# Follow one request through LiteLLM and Foundry logs

## What does "a separate audit stream" mean?

There are **three different records**, not one log that every tool can read:

| Record | Where it is stored | How to query it | What you see |
|---|---|---|---|
| Native LiteLLM request log | LiteLLM's PostgreSQL database, when enabled | LiteLLM `/spend/logs/v2`; its UI uses the same native data path | Model, tokens, cost, status, native call ID |
| Our custom audit record | JSON printed by our extension to stdout; collected by a log system | AKS: `ContainerLogV2` KQL. On-premises: your collector or local logs | Key alias and the mapping between LiteLLM, gateway and Azure IDs; observed filter outcomes |
| Native Foundry diagnostic record | Azure Monitor, when diagnostic settings are enabled | `AzureDiagnostics` KQL | Azure correlation ID and native request/deployment/usage metadata |

**"Native records do not contain our custom fields" means:** asking LiteLLM's
database API does not also read the JSON printed by our extension. In the
tested native API row there was no `gateway_request_id`, `backend_request_id`
or `apim-request-id`. The custom audit record contains the missing bridge.

```text
LiteLLM database row       Custom audit record          Foundry diagnostic row
litellm_call_id ---------> litellm_call_id
                          backend_request_id --------> CorrelationId
```

You can query native LiteLLM logs without Azure Monitor. To correlate with
Foundry, you also need the audit record. Hosting LiteLLM on-premises does not
change this distinction. API keys versus managed identity change backend
authentication, not the ID mapping.

## Instances used for the live test

| Resource | Name |
|---|---|
| Azure subscription | `292e62e6-54a8-4c6a-b996-0c83f8cc29d0` |
| Foundry resource / resource group | `fagr1130` / `fagr1130-foundry` |
| Foundry project / model deployment | `gateway` / `gpt-4o-mini` |
| AKS cluster / resource group | `fagr1130-aks` / `fagr1130-aks` |
| Normal LiteLLM Deployment / namespace | `litellm` / `gateway-shared` |
| Isolated test Deployment | `logging-walkthrough` in `gateway-shared` |
| Managed PostgreSQL / test's database | `fagr1130-pg` / `litellm_shared` |
| Log Analytics workspace | `fagr1130-gateway-logs` in `fagr1130-aks` |

These are demo names, not values to copy into another deployment. Use the
workspace's **Logs** page for KQL, and the private LiteLLM endpoint for its API.
Do not expose administration through the public inference API.

## Prerequisites

- Query tools used below: `curl` and `jq`; use your approved CA certificate.
- Native database logging: `general_settings.disable_spend_logs: false`.
- Native content capture off: `litellm_settings.turn_off_message_logging: true`.
- Our extension enabled with both `audit:install` and `audit.logger`;
  `AUDIT_LOG_CONTENT=false`.
- Gateway stdout collected; Foundry diagnostic settings enabled.

The normal demo disables native spend logs. For this test only, an isolated
gateway used the existing database with native **metadata** persistence enabled.
The normal Deployment/config was not changed. Its native database row remains
available subject to the database's retention policy after the test pod is gone.

Setup/code: [native log API](native-litellm-log-queries.md),
[extension activation](enable-litellm-correlation.md),
[implementation](../extensions/audit.py), and
[collection/query configuration](logging.md).

## New test: inference, then three log queries

The steps below use one real request on **2026-12-09**. Selected response fields
are shown; raw keys, user/IP metadata and prompt archives are not published.
IDs are historical examples; your new request produces different IDs.

### Step 1: send a normal inference

The test used private TLS at `https://localhost:6040`, forwarded to the isolated
gateway, with a restricted consumer key. Neither Azure Monitor nor an admin key
is involved in sending this inference:

```bash
# Trust the approved CA. Use the normal gateway URL for another installation.
curl --silent --show-error --fail-with-body --include \
  --cacert "$LITELLM_CA_CERT" "$LITELLM_URL/v1/chat/completions" \
  -H "x-litellm-api-key: Bearer $LITELLM_VIRTUAL_KEY" \
  -H "x-ms-client-request-id: aa0e3064-fe10-431c-8370-95e8f93fba1c" \
  -H "Content-Type: application/json" \
  -d '{"model":"enterprise-chat","messages":[{"role":"user","content":"Reply exactly LOG_WALKTHROUGH_20261209_OK"}],"max_tokens":64,"temperature":0}'
```

In a standard LiteLLM installation, use its configured authentication header
(usually `Authorization`) instead of this demo's `x-litellm-api-key`.
Selected actual response:

```text
HTTP 200
x-litellm-call-id: 33572e01-4681-471c-b810-843c3ca43c0e
x-gateway-request-id: c07bf6b3-4a7c-42da-a422-ea00cac504f7
assistant text: LOG_WALKTHROUGH_20261209_OK
```

The prompt/answer shown here were deliberately synthetic test input/output,
not captured content from the metadata-only logs.

### Step 2: ask LiteLLM for its native database log

This is an HTTP API request **to LiteLLM**, not a KQL query. Use an authorized
log-reader/admin credential in a private operator terminal, not the consumer
key. Never print or share the raw key. For this test:

```bash
LITELLM_CALL_ID="33572e01-4681-471c-b810-843c3ca43c0e"
curl --silent --show-error --fail-with-body --get \
  --cacert "$LITELLM_CA_CERT" "$LITELLM_URL/spend/logs/v2" \
  -H "x-litellm-api-key: Bearer $LITELLM_ADMIN_KEY" \
  --data-urlencode "request_id=$LITELLM_CALL_ID" \
  --data-urlencode "start_date=2026-12-09 10:25:40" \
  --data-urlencode "end_date=2026-12-09 12:25:40" \
  --data-urlencode "page=1" --data-urlencode "page_size=10" \
  | jq '.data[] | {request_id,litellm_call_id,model,model_group,prompt_tokens,completion_tokens,total_tokens,spend,status}'
```

Actual result (selected fields):

```json
{
  "request_id": "chatcmpl-EtA5l5pNapMu2a1s6M2qVIDkuADF5",
  "litellm_call_id": "33572e01-4681-471c-b810-843c3ca43c0e",
  "model": "azure/gpt-4o-mini",
  "model_group": "enterprise-chat",
  "prompt_tokens": 19,
  "completion_tokens": 10,
  "total_tokens": 29,
  "spend": 0.00000885,
  "status": "success"
}
```

Notice the native `request_id` differs from `litellm_call_id`. In the tested
version, the `request_id` API filter accepted the native LiteLLM call ID.
The row did **not** contain the custom gateway or Azure request ID. Invalid
and ordinary consumer keys were rejected with 401; the UI backing endpoint
`/spend/logs/ui` returned the matching native record with authorized access.

The test gateway has now been removed. We also queried this retained row
successfully through the **normal shared LiteLLM** after cleanup. To inspect
it yourself, open a private tunnel to the normal service:

```powershell
kubectl --kubeconfig .local\kubeconfig -n gateway-shared port-forward `
  --address=127.0.0.1 service/litellm 6041:443
```

In the query terminal use `LITELLM_URL=https://localhost:6041`, the approved
shared-profile CA and admin/log-reader credential, then run step 2. Disabled
spend logging stops **new writes**, not reads of retained database rows.
Do not use the older accelerator environment's admin key for this deployment.

### Step 3: find the matching custom audit record

Open **`fagr1130-gateway-logs` -> Logs**, then run:

```kusto
ContainerLogV2
| where TimeGenerated between (datetime(2026-12-09T00:00:00Z) .. datetime(2026-12-10T00:00:00Z))
| extend a=parse_json(tostring(LogMessage))
| where tostring(a.schema) == "gateway.audit.v1"
| where tostring(a.litellm_call_id) == "33572e01-4681-471c-b810-843c3ca43c0e"
| project TimeGenerated, gateway_request_id=tostring(a.gateway_request_id),
client_request_id=tostring(a.client_request_id), litellm_call_id=tostring(a.litellm_call_id),
azure_request_id=tostring(a.backend_request_id), key_alias=tostring(a.caller.key_alias),
status_code=toint(a.status_code), outcome=tostring(a.outcome),
capture_content=tobool(a.capture_content), has_content=bag_has_key(a,"content")
```

Actual result:

```json
{
  "TimeGenerated": "2026-12-09T11:25:42.2686916Z",
  "gateway_request_id": "c07bf6b3-4a7c-42da-a422-ea00cac504f7",
  "client_request_id": "aa0e3064-fe10-431c-8370-95e8f93fba1c",
  "litellm_call_id": "33572e01-4681-471c-b810-843c3ca43c0e",
  "azure_request_id": "5f21d4f4-8676-4c94-a31b-3c8237d51e0d",
  "key_alias": "consumer-shared-iq",
  "status_code": 200,
  "outcome": "success",
  "capture_content": false,
  "has_content": false
}
```

**This is the bridge:** it contains both the native LiteLLM call ID and the
Azure ID. The `azure_request_id` projection renames our stored
`backend_request_id`, captured from Azure's `apim-request-id` response header.
`has_content=false` confirms this event contains no prompt/answer content.

### Step 4: find the native Foundry record

In the same workspace, query the Azure ID obtained in step 3:

```kusto
AzureDiagnostics
| where TimeGenerated between (datetime(2026-12-09T00:00:00Z) .. datetime(2026-12-10T00:00:00Z))
| where ResourceProvider == "MICROSOFT.COGNITIVESERVICES"
| where CorrelationId == "5f21d4f4-8676-4c94-a31b-3c8237d51e0d"
| where Category in ("RequestResponse","AzureOpenAIRequestUsage")
| extend p=parse_json(tostring(column_ifexists("properties_s","")))
| project TimeGenerated, Category, CorrelationId, deployment=tostring(p.modelDeploymentName),
native_result_signature=ResultSignature
```

Actual rows:

| UTC time on 2026-12-09 | Category | CorrelationId | Deployment | Native result signature |
|---|---|---|---|---|
| 11:25:42.181 | RequestResponse | `5f21d4f4-8676-4c94-a31b-3c8237d51e0d` | gpt-4o-mini | 200 |
| 11:26:58.8689877 | AzureOpenAIRequestUsage | `5f21d4f4-8676-4c94-a31b-3c8237d51e0d` | gpt-4o-mini | empty |

Both queries were executed against real logs; the rows refer to the **same
inference**, not separate examples. The native Foundry record does not need
to contain the LiteLLM/gateway ID: the audit record supplies that association.
Set the portal time range to include 2026-12-09. These sample queries use that
fixed day so they remain reproducible while the records are in retention.
For a new request, replace the IDs and date range with its actual values.

## AKS versus on-premises

| Action | AKS demo | On-premises |
|---|---|---|
| Native LiteLLM API query | Private gateway -> PostgreSQL | Same API, using your LiteLLM URL and PostgreSQL |
| Custom audit query | Azure Monitor Agent collects stdout into `ContainerLogV2` | Capture stdout into your approved collector; query its schema or use the local example below |
| Foundry query | Azure `AzureDiagnostics` | Same Azure-side query, independent of LiteLLM hosting |

Example local lookup, **if** your process/collector writes one JSON event per
line to `gateway-audit.jsonl`:

```bash
jq --arg call "$LITELLM_CALL_ID" \
  'select(.schema == "gateway.audit.v1" and .litellm_call_id == $call)
   | {litellm_call_id, gateway_request_id, backend_request_id, caller, status_code, outcome}' \
  gateway-audit.jsonl
```

The extension does not create that file or a query database by itself. Configure
collection, rotation, access and retention; the Azure KQL table does not exist
automatically on-premises. No on-premises collector was deployed in this test.

## What this does not prove

This verifies the native LiteLLM API and our custom-to-Foundry log bridge, not
that our extra fields appear in LiteLLM's UI. The UI backing API is tested,
not a visual click-through. Native log APIs return sensitive metadata beyond
the examples: restrict access and project only needed fields.

Missing/late records can reflect asynchronous writes, disabled logging,
retention or ingestion delay. Prompt blocks, filtered200 and streaming were
tested separately in the [logging validation](validation.md); this walkthrough
does not manufacture new filter results from an ordinary success request.
Native Azure results are not always the client HTTP status. No complete
conversation archive, immutable audit guarantee or customer on-premises
installation is claimed.
