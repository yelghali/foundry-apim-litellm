# LiteLLM to Foundry: logging and correlation

This is the main article. Use the [AKS/on-premises walkthrough](logging-walkthrough.md)
to configure access and send a request. Scope: Azure OpenAI model APIs through
LiteLLM; no customer-owned APIM is required.

## 1. What the three logs contain

| Log | What it tells you | Where to query |
|---|---|---|
| **Foundry native** | Azure request ID, deployment and request/usage metadata | `AzureDiagnostics` in the configured workspace |
| **LiteLLM native** | LiteLLM call ID, model, tokens, cost and status, when database persistence is enabled | Native `/spend/logs/v2` API or its UI backing API |
| **Our custom audit** | Authenticated key alias, LiteLLM/gateway/Azure ID mapping and API-returned filter outcomes | Gateway stdout; AKS collects it into `ContainerLogV2` |

These are separate records. The native LiteLLM database API does **not**
automatically read our custom stdout records. In our tests its row lacked the
Azure ID; the custom audit supplied the bridge.

Foundry's tested native logs lacked full prompts/responses, the developer's
LiteLLM identity and detailed filter outcomes. Native LiteLLM has configurable
logging integrations; we add a tested audit schema, not a replacement for every
native feature. See [native LiteLLM logging](https://docs.litellm.ai/docs/proxy/logging).

## 2. The correlation flow

```mermaid
sequenceDiagram
    participant C as Client
    participant L as LiteLLM
    participant F as Foundry model endpoint
    C->>L: Request and restricted virtual key
    Note over L: Authenticate key alias and generate gateway UUID
    L->>F: Model request with Azure credential
    F-->>L: Response and apim-request-id
    Note over L: Audit maps LiteLLM and gateway IDs to Azure ID
    L-->>C: Response and x-gateway-request-id
```

**Investigation:** client gateway ID -> custom audit -> Azure ID -> Foundry
`CorrelationId`. If starting in LiteLLM's native API, use its `litellm_call_id`
to find that same audit record.

| Field/header | Meaning |
|---|---|
| `caller.key_alias` | Who called: authenticated LiteLLM key alias, not a caller-supplied body `user` |
| `litellm_call_id` / `x-litellm-call-id` | LiteLLM's native call ID; use it for its log API |
| `gateway_request_id` / `x-gateway-request-id` | Our extension's unique incoming-request ID returned to the client |
| `apim-request-id` | Azure-generated response ID; captured as `backend_request_id` and matched to native Foundry `CorrelationId` |
| `azure_id`, `foundry_id` in KQL | Column aliases we choose for the captured Azure ID and native `CorrelationId`; not additional generated IDs |

Azure can also return a different `x-request-id`; retain named IDs separately.
`apim-request-id` does not require your own APIM.

`x-ms-client-request-id` is **optional trace propagation, not needed for this
join**. Our extension records a valid incoming client ID separately and sends
its gateway UUID upstream. Azure echoed it, but we did not observe it stored in
native diagnostics. Do not use a fixed user/app ID as a unique request ID.

Client -> LiteLLM uses a virtual key (normally `Authorization`; this demo
configures `x-litellm-api-key`). LiteLLM -> Azure uses an **Azure API key or
managed-identity token**. Authentication changes; the mapping does not.
A shared Azure credential identifies the gateway, not each developer.

## 3. Required custom setup

Our integration is tested against **LiteLLM 1.110.2**:

1. Package [audit.py](../extensions/audit.py) on the gateway's `PYTHONPATH`.
2. Append `audit:install` to `LITELLM_WORKER_STARTUP_HOOKS`.
3. Append `audit.logger` to `litellm_settings.callbacks`.
4. Restart workers and collect JSON stdout.
5. Enable supported Foundry diagnostics into a workspace.

Keep existing callbacks, guardrails and authentication. Both activation points
are required; neither AKS hosting nor Azure diagnostics installs this mapping.

Already configured: [image](../images/Dockerfile.litellm),
[Deployment hook](../platform/base/workloads.yaml),
[callback](../platform/base/litellm-config.yaml),
[full registry configs](../lifecycle/registration/README.md),
[AKS collection](../infra/aks/observability.tf) and
[Foundry diagnostics](../infra/foundry/observability.tf).

Normal audit is **metadata-only**. Approved `AUDIT_LOG_CONTENT=true` captures
bounded, redacted API-visible text (2,048 characters per value), not Azure's
removed output or a complete conversation archive. It is not a PII guarantee.

## 4. Queries: Foundry, LiteLLM, then their match

Run each separately in **Log Analytics `fagr1130-gateway-logs` -> Logs**.
Foundry resource: **`fagr1130`**, resource group **`fagr1130-foundry`**.
AKS: **`fagr1130-aks`**, namespace **`gateway-shared`**.
Set the portal time range to include December 4-9, 2026; replace filters for
your own deployment. Historical rows remain only within retention.

### A. Foundry-side records

```kusto
AzureDiagnostics
| where TimeGenerated > ago(30d)
| where ResourceProvider == "MICROSOFT.COGNITIVESERVICES"
| where Resource =~ "fagr1130"
| where Category == "RequestResponse"
| project TimeGenerated, CorrelationId,
    native_result_signature=ResultSignature, properties_s
| order by TimeGenerated desc
```

This shows Azure request metadata. **Do not identify blocks solely by native
status:** a verified blocked400 had `ResultSignature="200"`. These records
did not reliably expose guardrail reasons in our tests.

### B. LiteLLM callers, statuses and filter outcomes

```kusto
ContainerLogV2
| where TimeGenerated > ago(30d)
| extend a=parse_json(tostring(LogMessage))
| where tostring(a.schema) == "gateway.audit.v1"
| project TimeGenerated, caller=tostring(a.caller.key_alias),
    litellm_id=tostring(a.litellm_call_id),
    gateway_id=tostring(a.gateway_request_id),
    azure_id=tostring(a.backend_request_id),
    http_status=toint(a.status_code), outcome=tostring(a.outcome),
    filters=a.content_filter
| order by TimeGenerated desc
```

To list captured blocks/filtered responses, insert before `project`:
`| where tostring(a.outcome) in ("prompt_blocked", "completion_filtered")`.
Expand `filters` for returned annotations. `completion_filtered` can be HTTP200.
This is **custom stdout**, not the native database API.

### C. Match LiteLLM requests to Foundry

```kusto
let litellm =
    ContainerLogV2
    | where TimeGenerated > ago(30d)
    | extend a=parse_json(tostring(LogMessage))
    | where tostring(a.schema) == "gateway.audit.v1"
    | where tostring(a.caller.key_alias) == "consumer-shared-iq"
    | project litellm_time=TimeGenerated,
        caller=tostring(a.caller.key_alias),
        litellm_id=tostring(a.litellm_call_id),
        azure_id=tostring(a.backend_request_id),
        http_status=toint(a.status_code), outcome=tostring(a.outcome),
        filters=a.content_filter
    | where isnotempty(azure_id);
litellm
| join kind=leftouter (
    AzureDiagnostics
    | where TimeGenerated > ago(30d)
    | where ResourceProvider == "MICROSOFT.COGNITIVESERVICES"
    | where Resource =~ "fagr1130"
    | where Category == "RequestResponse"
    | project foundry_time=TimeGenerated, CorrelationId, ResultSignature
) on $left.azure_id == $right.CorrelationId
| project litellm_time, foundry_time, caller, litellm_id,
    azure_id, foundry_id=CorrelationId, http_status, outcome,
    native_result_signature=ResultSignature,
    filters, matched=isnotempty(CorrelationId)
| order by litellm_time desc
```

Read left to right: **caller -> LiteLLM call -> captured Azure ID -> native
Foundry ID**. `azure_id == foundry_id` gives the match.

### Actual scenario results

These IDs/results were verified from real calls and log queries:

| Scenario | LiteLLM call ID | Captured Azure ID = native Foundry ID | Client result |
|---|---|---|---|
| Success, December 9 | `4f36a82f-7e58-402e-913e-b05d4bb88bfc` | `be7ff029-6670-4bd5-b17e-441cc76942c6` | 200 / `success` |
| Prompt block, December 4 | `1d2112fb-a60f-4bcf-bc23-647047e44b5c` | `78560dcb-26c7-4ebc-8652-3e87c63b3b6e` | 400 / `prompt_blocked` |
| Response filter, December 4 | `b910721a-ac84-4c14-be15-f7316e1f4a3a` | `aae8189c-a603-4a36-b339-c1479dfebeab` | 200 / `completion_filtered` |

Filter either source by its corresponding ID to inspect one scenario.
The blocked/filtered tests used harmless native custom blocklists; they are
not verified Prompt Shields attack scenarios. Our extension retains `jailbreak`
annotations but not `indirect_attack`; no returned annotation is not proof
that no detection occurred.

## 5. Limits to keep in mind

Native diagnostics can arrive minutes later. Missing matches can reflect
ingestion/retention, or a request rejected before Azure. Never invent an Azure
ID. Retries/fallbacks can have multiple IDs: inspect `backend_request_ids`.

Live tests covered native LiteLLM API records, success, real harmless filtering,
Chat/Responses streaming and native Azure joins. API-key authentication,
on-premises collectors, every retry, immutable/lossless audit and full
prompt/response retrieval in LiteLLM's UI were not separately verified.

Continue with the [two hosting walkthroughs](logging-walkthrough.md).
[Detailed validation](validation.md) and [implementation/test procedures](logging.md)
retain the supporting evidence.
