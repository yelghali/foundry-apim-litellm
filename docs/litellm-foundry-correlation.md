# Correlating LiteLLM requests with Azure Foundry logs

How do you trace a developer's request from LiteLLM to Azure Foundry, including
successful calls, blocked prompts and filtered responses?

Scope: Azure OpenAI **model APIs** in Foundry, through LiteLLM. Hosted-agent,
A2A and MCP APIs have different contracts and are not generalized here.

**Keep a mapping in LiteLLM between the authenticated consumer, a gateway
request ID and the request IDs returned by Azure.** Export the gateway records
and native Foundry diagnostics to a searchable log destination.

This design does not require a customer-owned Azure API Management instance.
It works whether LiteLLM authenticates to Foundry using an Azure API key or a
managed identity. Our Azure live tests used managed identity; the API-key
authentication variant was not separately exercised.

The `gateway.audit.v1` records and `x-gateway-request-id` header below come
from this repository's **custom audit extension**, not stock LiteLLM defaults.
It adds success/error/stream correlation and filter-aware records while native
LiteLLM continues to authenticate the virtual keys. Use the linked
[deployment guide](logging.md) to enable it before running these queries.

## What each side captures

Observed in this demo's native diagnostics and custom gateway audit:

| Information | Foundry native diagnostics | LiteLLM with our extension |
|---|---|---|
| Azure request ID | `CorrelationId` | `apim-request-id` and other named backend IDs |
| Gateway/client IDs | Not observed in diagnostic records | Both retained |
| Developer identity | Shared Azure caller, not the developer's virtual key | Authenticated key alias; user/team IDs when configured |
| Model, deployment, time, usage | Native metadata | Alias, deployment, timestamp, duration and API-returned usage |
| Client HTTP status | Native result fields can differ | Actual status |
| Filter outcome/details | Insufficient detail in tested records | `prompt_blocked` / `completion_filtered` and API-returned annotations |
| Prompt/response text | Not observed in tested records | Off by default; explicit bounded, redacted capture |
| Rejection before calling Azure | No Azure request | Gateway event with no fabricated backend ID |

For a filtered completion, Azure can return **200** with
`finish_reason=content_filter`. LiteLLM records that as `completion_filtered`,
not ordinary success, together with the key alias, gateway ID and Azure ID.
Foundry records its own correlation and request/usage metadata.

**Foundry confirms the Azure call; LiteLLM retains consumer attribution and the
mapping.** Join `LiteLLM.backend_request_id` to `Foundry.CorrelationId`.
Echoing `x-ms-client-request-id` in a response does not mean Azure stores it in
diagnostic logs.

Content capture sees the prompt and API-visible response, not output Azure
removed. Each text value is capped at **2,048 characters**; this is not a full
conversation archive. These observations do not generalize to every Azure API
or logging feature.

## 1. The flow

```mermaid
flowchart LR
    C["Client / developer"] -->|"LiteLLM virtual key"| L["LiteLLM"]
    L -->|"Azure API key OR Entra token"| F["Azure Foundry model endpoint"]
    F -->|"Response + Azure request IDs"| L
    L -->|"Response + gateway request ID"| C
    L -.->|"Structured audit events"| G["Gateway logs"]
    F -.->|"Diagnostic settings"| A["Azure diagnostics"]
    G --> J["Join using the Azure request ID"]
    A --> J
```

There are **two different credentials**:

| Hop | Credential | What it identifies |
|---|---|---|
| Client to LiteLLM | Restricted LiteLLM virtual key | The consumer/key owner known to LiteLLM |
| LiteLLM to Foundry | Azure API key **or** Entra access token | The gateway's Azure credential/identity |

A shared Azure credential does not identify individual developers to Foundry.
Assign distinct, administrator-owned opaque key aliases/user IDs in LiteLLM
and record that authenticated association. Do not trust a model request's
caller-supplied `user` field as proof of identity.

### Does API-key authentication change correlation?

No. In the Azure OpenAI model API used here, the outgoing authentication is:

```http
api-key: <Azure API key>
```

**or**, with managed identity:

```http
Authorization: Bearer <Entra token for the model service>
```

Do not send both as a workaround for failed authentication. Neither credential
is a correlation ID, and neither belongs in logs. Prefer managed identity
where the hosting environment supports it; using a shared Azure key does not
remove the need to capture the Azure response IDs.

## 2. Understand the headers

| Header | Created by | Purpose |
|---|---|---|
| `Authorization: Bearer <LiteLLM key>` | Client, in a typical direct LiteLLM setup | Authenticate to LiteLLM, not to Foundry |
| `x-litellm-api-key: Bearer <LiteLLM key>` | Client, in this demo's configured key-header scheme | Same virtual-key role; use the header configured on your gateway |
| `api-key` **or** Azure `Authorization` | LiteLLM's backend configuration | Authenticate the outgoing Azure model request |
| `x-ms-client-request-id` | Client/gateway | Caller-controlled trace identifier; not an authenticated user ID |
| `x-gateway-request-id` | This demo's custom gateway extension | Return the gateway-generated logical request ID to the client |
| `apim-request-id` | Azure response | Azure-generated request ID retained for native-log correlation |
| `x-request-id`, `request-id`, `x-ms-request-id` | Backend, when returned | Additional named IDs; retain separately rather than assuming equality |

`x-gateway-request-id` is our integration's header, not a universal LiteLLM
default. The demo creates a fresh gateway UUID even if a client reuses its own
ID. It stores a valid incoming client ID separately and sets the outgoing
`x-ms-client-request-id` to the gateway UUID.

Credentials are terminated/replaced at the appropriate hop: a client LiteLLM
key must not be forwarded to Azure as its model-service credential.

```mermaid
sequenceDiagram
    participant C as Client
    participant L as LiteLLM
    participant F as Foundry model endpoint
    C->>L: Virtual key + x-ms-client-request-id: CLIENT-ID
    Note over L: Authenticate key owner and generate GATEWAY-ID
    L->>F: Azure credential + x-ms-client-request-id: GATEWAY-ID
    F-->>L: Status/body + apim-request-id: AZURE-ID
    Note over L: Log key alias + CLIENT-ID + GATEWAY-ID + AZURE-ID
    L-->>C: Status/body + x-gateway-request-id: GATEWAY-ID
```

`CLIENT-ID`, `GATEWAY-ID` and `AZURE-ID` are explanatory placeholders, not real
tokens or valid example request UUIDs.

### Why is it called `apim-request-id` without APIM?

Azure's model endpoint emits that header. The name does **not** mean the
customer must deploy their own APIM.

In our tested account:

```text
Azure response header:       apim-request-id
Gateway audit field:        backend_request_id
AzureDiagnostics field:     CorrelationId
                            (same value in these tests)
```

Azure also returned `x-request-id` with a different value. A completion body
`id` is another identifier again; do not substitute it for the verified
native diagnostic correlation value.

Keep all relevant IDs **with their names**. A retry or fallback can generate
several upstream request IDs for one logical gateway call. This observation
is not a contractual guarantee about every Azure API, retry or diagnostic
category: verify the mapping for the deployed endpoint.

### Can we put our own ID in Foundry logs?

We observed Azure echoing `x-ms-client-request-id` in responses, but the
injected client/gateway UUIDs were **not observed in the tested native
diagnostic records**. An echoed header does not prove diagnostic storage.

Keep the mapping in LiteLLM:

```text
authenticated key alias
    -> client request ID
    -> gateway request ID
    -> Azure apim-request-id
```

Do not assume a caller-chosen value replaces Azure's `CorrelationId`.

## 3. Capture outcomes, not only HTTP errors

| Actual API result | Audit outcome in this demo |
|---|---|
| Normal HTTP 200 | `success` |
| Prompt blocked with HTTP 400 and a policy violation | `prompt_blocked` |
| HTTP 200 with `finish_reason: content_filter` | `completion_filtered` |
| Other failure | `error`, or `incomplete` when appropriate |

Inspect the returned `prompt_filter_results`, per-choice
`content_filter_results`, finish reasons and blocked-error policy details.
Only record details the API actually supplied; do not invent a category.
Streaming needs terminal/chunk information, not just its initial HTTP 200.

The demo preserves the upstream `content_filter` and
`ResponsibleAIPolicyViolation` codes even when LiteLLM normalizes the public
error response's code to `"400"`.

Native diagnostics are a separate view. In one real blocked test, the client
received 400 while the matched native `ResultSignature` was `"200"`.
Keep the actual gateway HTTP status separate from native result fields.

## 4. Where the logs are

The demo collects:

- LiteLLM structured JSON into **`ContainerLogV2`** using Azure Monitor Agent
  and managed identity.
- Native Foundry diagnostics into **`AzureDiagnostics`** through diagnostic
  settings: the supported Audit, RequestResponse and usage categories.

Open the configured **Log Analytics workspace -> Logs -> KQL mode**.
You need workspace read/query permission. These queries assume both sources
are in that workspace and the demo's `gateway.audit.v1` schema is deployed.
An on-premises deployment needs its own approved collector and may use a
different gateway table; adapt the first query source, not the correlation
principle.

The demo workspace is `fagr1130-gateway-logs`; the Foundry resource is
`fagr1130`, project `gateway`. Other deployments must use their own resources.

### A. Find a request and its authenticated consumer

```kusto
ContainerLogV2
| where TimeGenerated > ago(24h)
| extend a = parse_json(tostring(LogMessage))
| where tostring(a.schema) == "gateway.audit.v1"
| project TimeGenerated,
    gateway_id=tostring(a.gateway_request_id),
    client_id=tostring(a.client_request_id),
    azure_id=tostring(a.backend_request_id),
    key_alias=tostring(a.caller.key_alias),
    deployment=tostring(a.deployment),
    http_status=toint(a.status_code),
    outcome=tostring(a.outcome),
    filters=a.content_filter
| order by TimeGenerated desc
```

To investigate one client-visible ID, add this before `project`:

```kusto
| where tostring(a.gateway_request_id) == "<gateway request UUID>"
```

### B. Find blocked prompts and filtered HTTP 200 responses

```kusto
ContainerLogV2
| where TimeGenerated > ago(24h)
| extend a = parse_json(tostring(LogMessage))
| where tostring(a.schema) == "gateway.audit.v1"
| where toint(a.status_code) >= 400
    or tostring(a.outcome) in ("prompt_blocked", "completion_filtered", "incomplete")
    or tostring(a.content_filter.finish_reason) == "content_filter"
| project TimeGenerated,
    gateway_id=tostring(a.gateway_request_id),
    azure_id=tostring(a.backend_request_id),
    http_status=toint(a.status_code),
    outcome=tostring(a.outcome),
    error_code=tostring(a.error.code),
    policy_code=tostring(a.error.innererror_code),
    filters=a.content_filter
| order by TimeGenerated desc
```

### C. Join to the actual native Azure records

```kusto
let gateway =
    ContainerLogV2
    | where TimeGenerated > ago(24h)
    | extend a = parse_json(tostring(LogMessage))
    | where tostring(a.schema) == "gateway.audit.v1"
    | project gateway_time=TimeGenerated,
        gateway_id=tostring(a.gateway_request_id),
        key_alias=tostring(a.caller.key_alias),
        azure_id=tostring(a.backend_request_id),
        gateway_http_status=toint(a.status_code),
        outcome=tostring(a.outcome), filters=a.content_filter
    | where isnotempty(azure_id);
AzureDiagnostics
| where TimeGenerated > ago(24h)
| where ResourceProvider == "MICROSOFT.COGNITIVESERVICES"
| where Category in ("RequestResponse", "Audit", "AzureOpenAIRequestUsage")
| join kind=inner gateway on $left.CorrelationId == $right.azure_id
| project gateway_time, native_time=TimeGenerated, Category,
    gateway_id, azure_id, key_alias, gateway_http_status,
    native_result_signature=ResultSignature, outcome, filters
| order by gateway_time desc
```

Expect multiple rows when multiple diagnostic categories record the same Azure
request. This query uses the primary observed backend ID; inspect
`backend_request_ids` and expand all attempts for retry/fallback investigations.
An inner join intentionally omits calls with no native match.

If a join is missing, check ingestion delay, enabled categories, workspace and
time range. A gateway-side rejection or connection failure before Azure may
legitimately have no Azure ID. Never manufacture one or infer success from an
empty query.

## 5. Prompts and responses: an explicit privacy choice

The tested native diagnostic rows contained request metadata, not full
prompt/response bodies or all filter annotations. Separate stateful features
such as stored completions/Responses storage are not equivalent to exporting
every request as an audit log, particularly rejected requests.

This demo defaults to **metadata only**. Operators can explicitly enable
bounded text capture with `AUDIT_LOG_CONTENT=true` after approving access,
retention and sensitive-data handling. It captures the API-visible text, not
output Azure removed before returning it.

- Text is capped at 2,048 characters per value, with truncation flags.
- Keys, bearer tokens and raw headers are not audit fields; text redaction is
  defense in depth, not a complete PII/DLP guarantee.
- The identity is from authenticated key metadata, not the request body's `user`.
- This is not a full conversation/tool/file archive or immutable compliance sink.

Keep content out of shared dashboards. The KQL above deliberately projects
metadata/filter flags, not prompts or responses.

## 6. What was verified, and what still needs customer validation

**Verified live:** Chat and direct-model Responses, streaming/nonstreaming,
harmless real prompt-block 400 and completion-filter 200, per-key attribution,
credential redaction, and native Azure correlation. All six final private-path
test requests joined native RequestResponse and usage logs without a
customer-owned APIM hop.

The three complete KQL queries in this article were also executed against
the demo workspace on 2026-12-04 and returned actual records. Counts change
with traffic/time range. Historical tests eventually age out of retention;
generate new requests when validating a later deployment.

**Not separately tested:** the customer's API-key-authenticated environment,
its network intermediaries, every retry/fallback, Responses filter parity,
or lossless logging under crash/collector failure. API keys do not change the
correlation design, but validate the actual customer path before production.

Our integration is custom Python pinned/tested against LiteLLM 1.110.2, not a
universal built-in LiteLLM logging guarantee. Preserve existing guardrails and
configuration when adding `audit:install` and `audit.logger`; do not copy this
demo's unrelated identity/MCP hooks into another environment.

**Bottom line:** retain developer attribution and the ID mapping in LiteLLM;
use native Azure diagnostics as the Azure-side confirmation, not as the only
source of content, user identity or filter outcomes.

## Further reading

- [Enable the extension on AKS or on-premises](enable-litellm-correlation.md)

- [Demo deployment, logging settings and safe test commands](logging.md)
- [Reusable KQL and collection-health queries](logging-queries.kql)
- [Measured live results and limitations](validation.md)
- [Implementation](../extensions/audit.py)
- [Azure OpenAI monitoring reference](https://learn.microsoft.com/azure/foundry/openai/monitor-openai-reference)
- [Azure content-filter/blocklist response examples](https://learn.microsoft.com/azure/foundry/openai/how-to/use-blocklists)
