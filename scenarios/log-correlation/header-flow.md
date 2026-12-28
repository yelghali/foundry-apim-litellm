# LiteLLM and Azure model: correlation header flow

There are **two joins**: the client joins to LiteLLM using the LiteLLM call
ID, then the operator joins to Azure using the Azure provider request ID.
No custom correlation header is required from the client.

| Hop | Header or field | What happens in the audited gateway |
|---|---|---|
| Client → LiteLLM | `x-litellm-api-key` | Authenticates inference in this scenario. The audit row records the authenticated `caller.key_alias`, not the key. The log API uses a separate operator credential. |
| Client → LiteLLM (optional) | `x-ms-client-request-id` | A valid, single client ID is recorded as `gateway_audit.client_request_id`. It is not the LiteLLM lookup key and does not replace the ID LiteLLM allocates. Client-supplied `x-litellm-call-id` is stripped on the audited inference routes. |
| LiteLLM → Azure model | `x-ms-client-request-id` | The audit transport sets this outbound header to the **LiteLLM call ID**, not the optional ID the client sent. The Azure model credential is configured separately. |
| Azure model → LiteLLM | `apim-request-id`, `x-request-id`, `request-id`, `x-ms-request-id` | LiteLLM captures the provider headers that are present under their original names in `gateway_audit.backend_request_ids`. In this lab, Azure model diagnostics matched the provider's `apim-request-id`. A front-door API Management service can emit its own ID; do not substitute it. |
| LiteLLM → Client | `x-litellm-call-id` | Save this response header. Pass it as `request_id` to `GET /spend/logs/v2`, then confirm it against `metadata.spend_logs_metadata.gateway_audit.litellm_call_id`. The row's top-level `request_id` can be a different `chatcmpl-` or `resp_` ID. |
| LiteLLM → Client | `x-gateway-request-id` | On the audited successful calls it equaled `x-litellm-call-id` and was recorded as `gateway_audit.correlation_id`. On early failure it can be a gateway-only ID with no native SpendLogs row. |
| Operator → Azure Monitor | `AzureDiagnostics.CorrelationId` | Match this column against the **provider** `apim-request-id` from the LiteLLM row. It is not the LiteLLM call ID, optional client ID, or Application Insights `OperationId` from a direct Foundry agent trace. |

## One real request, followed across the hops

| Where | Value |
|---|---|
| Optional client `x-ms-client-request-id` (also recorded as `client_request_id`) | `7b5c1a9d-fbbe-4c84-bded-5a66cbfae0ca` |
| `x-litellm-call-id` and `x-gateway-request-id` returned to client | `11678aa0-433c-452a-b56d-bf8b8413f21d` |
| Outbound `x-ms-client-request-id` set by the [audit transport](../../extensions/audit.py) | `11678aa0-433c-452a-b56d-bf8b8413f21d` |
| Provider `apim-request-id` recorded in the LiteLLM log API | `b79f676b-a728-497c-8bd0-d883f8bd5460` |

The client ID and response headers above were captured live. The outbound
header value is how the audit transport is implemented; it was not captured
from the Azure wire. See the [actual responses and queries](README.md#captured-live-responses)
and the [Azure join query](README.md#verify).

LiteLLM can be hosted outside Azure. The same joins apply when the audited
LiteLLM instance can reach Azure, persists SpendLogs to PostgreSQL, and the
Azure model has request diagnostics enabled. SpendLogs and Azure diagnostics
are ingested separately; a successful inference response does not imply both
records are immediately visible.
