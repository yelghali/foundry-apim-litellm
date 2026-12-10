# Walkthrough: LiteLLM on AKS or on-premises

Read the [main article](litellm-foundry-correlation.md) for concepts, headers
and the Foundry/LiteLLM/match KQL. This page contains only hosting-specific
steps. Our extra audit fields do **not** automatically appear in the native
LiteLLM database API.

## Scenario 1: LiteLLM on AKS

### 1. Access the running demo

| Resource | Name |
|---|---|
| Subscription | `292e62e6-54a8-4c6a-b996-0c83f8cc29d0` |
| LiteLLM Deployment / namespace | `litellm` / `gateway-shared` |
| AKS / resource group | `fagr1130-aks` / `fagr1130-aks` |
| Foundry / project / model deployment | `fagr1130` / `gateway` / `gpt-4o-mini` |
| Foundry resource group | `fagr1130-foundry` |
| Workspace | `fagr1130-gateway-logs` in `fagr1130-aks` |
| PostgreSQL / database | `fagr1130-pg` / `litellm_shared` |

Run from the repo root with the documented Python environment/tools:

```powershell
kubectl --kubeconfig .local\kubeconfig -n gateway-shared port-forward `
  --address=127.0.0.1 service/litellm 6041:443
```

Keep the tunnel running. In another terminal securely set:
- `GATEWAY_ENDPOINT=https://localhost:6041`.
- `GATEWAY_CA_CERTIFICATE`: absolute path of `.local/tls/gateway-shared/tls.crt`.
- `LITELLM_VIRTUAL_KEY`: your restricted shared-profile consumer key.

Use the standalone deployment's credentials, not the older accelerator's key.
Loopback does not need an APIM caller token; LiteLLM still authenticates keys.

### 2. Send a request, then inspect the custom/Foundry logs

```powershell
python .\examples\inference_logging.py --case success --output .local\new-chat.json
python .\examples\inference_logging.py --protocol responses --case success --output .local\new-responses.json
```

Use new output filenames on reruns. The [consumer](../examples/inference_logging.py)
verifies actual output and prints `gateway_request_id`. In
**`fagr1130-gateway-logs` -> Logs**, run the [main article's queries](litellm-foundry-correlation.md#4-queries-foundry-litellm-then-their-match).
Filter `gateway_id` to that value, read its `azure_id`, and match Foundry.

Already installed in the demo:
[audit code](../extensions/audit.py),
[image](../images/Dockerfile.litellm),
[startup hook](../platform/base/workloads.yaml),
[callback](../platform/base/litellm-config.yaml),
[managed-identity collector](../infra/aks/observability.tf) and
[Foundry diagnostics](../infra/foundry/observability.tf).

### 3. Query native LiteLLM history, if enabled

Native persistence is independent of our audit:

```yaml
# Merge into existing configuration and restart; preserve other settings.
general_settings:
  disable_spend_logs: false
litellm_settings:
  turn_off_message_logging: true
```

Normal demo profiles keep native spend logs **disabled**. We enabled metadata
persistence only in isolated test gateways, then removed them. New requests
on normal profiles do not acquire native database rows, but previously
persisted rows remain queryable.

With an authorized operator credential and `curl`/`jq`, query a real retained
December 9 test row through the normal shared gateway:

```bash
LITELLM_URL="https://localhost:6041"
LITELLM_CALL_ID="4f36a82f-7e58-402e-913e-b05d4bb88bfc"
curl --silent --show-error --fail-with-body --get \
  --cacert "$LITELLM_CA_CERT" "$LITELLM_URL/spend/logs/v2" \
  -H "x-litellm-api-key: Bearer $LITELLM_ADMIN_KEY" \
  --data-urlencode "request_id=$LITELLM_CALL_ID" \
  --data-urlencode "start_date=2026-12-09 00:00:00" \
  --data-urlencode "end_date=2026-12-10 00:00:00" \
  --data-urlencode "page=1" --data-urlencode "page_size=10" \
  | jq '.data[] | {request_id,litellm_call_id,model,total_tokens,status}'
```

Selected actual native API result:

```json
{
  "request_id": "chatcmpl-EtD1kJLC42y0lx37jtaMPIdeFfay4",
  "litellm_call_id": "4f36a82f-7e58-402e-913e-b05d4bb88bfc",
  "model": "azure/gpt-4o-mini",
  "total_tokens": 27,
  "status": "success"
}
```

The custom audit for that call supplied:
`gateway_request_id=0cfda371-3828-4d02-8170-1b75312bbbd4` ->
`backend_request_id=be7ff029-6670-4bd5-b17e-441cc76942c6`.
Foundry RequestResponse and usage records contained that same `CorrelationId`.
The native row itself lacked those custom fields. Retention can remove old rows.

`/spend/logs/v2` is request-history metadata despite its name, not an inference
endpoint or complete transcript. The tested API accepts native record/call-ID
filters; native `/spend/logs/ui` also returned the matching row. Admin queries
succeeded; invalid/ordinary consumer keys received 401. Other delegated
permissions can depend on edition/version. Raw API metadata can be sensitive;
only display selected fields.

## Scenario 2: LiteLLM on-premises

This hosting scenario was **not deployed/tested on-premises**. The same
extension and native API were verified in the AKS runtime.

### 1. Enable the same correlation code

Copy [audit.py](../extensions/audit.py) into an administrator-owned directory
on `PYTHONPATH`. On the tested LiteLLM 1.110.2 runtime, merge these settings:

```bash
# If hooks already exist, append audit:install instead of replacing them.
export PYTHONPATH="/opt/litellm/extensions${PYTHONPATH:+:$PYTHONPATH}"
export LITELLM_WORKER_STARTUP_HOOKS="audit:install"
export AUDIT_LOG_CONTENT="false"
litellm --config /etc/litellm/config.yaml
```

```yaml
litellm_settings:
  callbacks: [audit.logger]  # Preserve existing callbacks as well.
```

Restart all workers. Do not copy unrelated demo MCP/AKS hooks. Keep the
customer's Azure API-key or managed-identity model credentials, key-auth
scheme, database and guardrails. None of those credentials belongs in logs.

### 2. Send requests and query native history

Call your private approved HTTPS LiteLLM URL with a restricted virtual key.
Save `x-litellm-call-id` and `x-gateway-request-id` from the response.

If native DB logging is enabled as above, the **same `/spend/logs/v2` query**
works with your URL, actual call ID and UTC dates. Standard LiteLLM usually
uses `Authorization: Bearer $LITELLM_ADMIN_KEY` instead of this demo's
`x-litellm-api-key`. Use an authorized operator/log-reader credential and
trusted CA; never `curl -k`. The API does not require Azure Monitor.

### 3. Find the Azure mapping in the custom audit

Configure your approved collector to capture the JSON stdout events. If it
writes one event per line to `gateway-audit.jsonl`:

```bash
jq --arg call "$LITELLM_CALL_ID" \
  'select(.schema=="gateway.audit.v1" and .litellm_call_id==$call)
   | {gateway_request_id,litellm_call_id,backend_request_id,caller,status_code,outcome}' \
  gateway-audit.jsonl
```

Read `backend_request_id`, then search Azure's `AzureDiagnostics.CorrelationId`
for that value. Foundry diagnostics are unchanged by on-premises hosting.

If your collector ingests a custom Azure table `GatewayAudit_CL` containing
JSON in `RawData`, replace the gateway query's extraction with:

```kusto
GatewayAudit_CL
| where TimeGenerated > ago(30d)
| extend a=parse_json(RawData)
```

Retain the main article's schema filter/projection and Azure-ID join. These
table/column names are examples, not provisioned resources. If logs remain in
Splunk/Elasticsearch/local files, query/join in that system instead.

**No native API automatically searches our stdout audit.** The collector is
the queryable storage for those custom fields. Content remains off by default;
approved bounded opt-in does not recover output Azure removed or guarantee
PII removal. Validate the actual customer version/network/collector before use.
