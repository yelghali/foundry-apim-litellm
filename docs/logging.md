# Correlated inference logs: LiteLLM and Foundry

For a first read, use the [end-to-end logging walkthrough](logging-walkthrough.md).
It explains where the three records live and queries the same actual request.

For the concise customer explanation, diagrams, headers and KQL, start with
[Correlating LiteLLM requests with Azure Foundry logs](litellm-foundry-correlation.md).
This page contains the detailed demo deployment and verification procedure.
See [what the three logs contain](litellm-foundry-correlation.md#1-what-the-three-logs-contain)
for the concise comparison.

## Customer requirement

The target pattern is a developer client -> LiteLLM (one virtual
key per developer, guardrails) -> Azure Foundry model endpoint.
The requirement is to relate **every model call**, including success, prompt
blocks and filtered completions, across gateway and Azure telemetry. The
customer also wants authorized prompt/response inspection and the filter
details, not just status/latency/token totals.

An API key or shared service identity authenticates the gateway, not each
developer, to Foundry. Foundry cannot infer the original virtual-key owner
from that shared credential. LiteLLM must retain the authenticated consumer
association and map it to the upstream request IDs.

Assign each developer a distinct, administrator-owned **opaque key alias** or
user ID. The demo logs allowlisted identifier characters rather than arbitrary
PII/display strings; an unnamed key or unsupported alias is not automatically
converted into a developer identity. Do not send an email address in the model
request's `user` field and treat it as authenticated attribution.

APIM is **not required** for this design. This demo retains its existing public
APIM route, but the logging path also works when calling LiteLLM directly
through its private TLS endpoint. Customer-specific network intermediaries are
not required for the design and were not certified by these tests.

## Two log sources, different responsibilities

| Source | Purpose |
|---|---|
| LiteLLM structured audit events | Authenticated key/user association, gateway/client/upstream IDs, outcome, duration/usage, observed filter details, optional bounded prompt/response text |
| Native Foundry diagnostics | Azure-side request metadata and the correlation fields actually emitted by the service |
| Azure Monitor container collection | Collect the gateway's JSON stdout into Log Analytics using managed identity |

Do not assume a diagnostic category named `RequestResponse` means it contains
full request/response bodies. Inspect the actual workspace schema and sample
records. Similarly, platform abuse-monitoring retention is not the customer's
queryable audit trail and must not be presented as one.

**Observed on this account:** native `RequestResponse` properties included
API/deployment/model, request/response lengths, object/caller IDs, stream type
and token counts. Exact synthetic prompt/response strings, client UUIDs,
gateway UUIDs, a `clientRequestId` field, and body/filter-detail fields were not
observed in the tested native rows. This is measured behavior of this account/
API setup, not a claim that no Azure tracing/storage product can ever capture
content.

Some APIs have separate opt-in **stateful storage** features (for example
stored completions or Responses storage). Those features are not the same as
diagnostic settings exporting every request to Log Analytics/Event Hubs, and
they do not automatically supply an authenticated developer identity or a
record for a prompt rejected before completion. Assess their retention/API
semantics separately; do not silently enable storage as an audit workaround.

The Azure demo's collection path is:

```text
LiteLLM JSON stdout -> Azure Monitor Agent / managed identity -> Log Analytics
Foundry diagnostic settings -------------------------------> Log Analytics
```

The supplied [KQL queries](logging-queries.kql) inspect/join these separate
sources. This is not a new inference hop and does not change model credentials.
The demo's monitoring ingestion connectivity is not a claim that Azure Monitor
Private Link or the customer's on-premises collector has been deployed.
An on-premises deployment must supply its own approved stdout/OTel/syslog
collection path, identity, network connectivity and retention controls.

### Deploy and query the Azure collection

The standard AKS Terraform root creates the workspace, AMA/DCR/DCRA collection
path and exports its ARM ID and nonsecret customer/query GUID. The Foundry root
takes `log_analytics_workspace_id` from that AKS contract and enables the actual
supported `Audit`, `RequestResponse` and `AzureOpenAIRequestUsage` categories.
`Trace` is not enabled speculatively for body capture.

After AKS creation, apply the collection-side ConfigMap explicitly:

```powershell
kubectl --kubeconfig .local\kubeconfig apply -f infra\aks\container-azm-ms-agentconfig.yaml
```

It belongs in `kube-system`, not the per-profile Kustomize overlays. The permanent
DCR sink filter admits only `gateway.audit.v1` JSON on stdout from containers
named `litellm` in the three gateway namespaces; no inventory/environment
streams or unfiltered duplicate association were observed. This sink filter
also protects initial bootstrap before the ConfigMap is present.

Use the [infrastructure guide](infrastructure.md) for the exact root inputs,
then query the exported workspace using Entra authentication:

```powershell
$infra = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$workspace = $infra.aks.log_analytics_workspace_customer_id
az monitor log-analytics query --workspace $workspace `
  --subscription $infra.data.subscription_id `
  --analytics-query "ContainerLogV2 | where TimeGenerated > ago(1h) | extend audit=parse_json(tostring(LogMessage)) | where tostring(audit.schema)=='gateway.audit.v1' | project TimeGenerated, gateway_request_id=tostring(audit.gateway_request_id), backend_request_id=tostring(audit.backend_request_id), status_code=toint(audit.status_code), outcome=tostring(audit.outcome)"
```

Workspace local/key authentication is disabled. The demo retains logs for
30 days with an explicit 1-GB/day ingestion cap by default. A cap is not a
hard monetary ceiling and reaching it interrupts audit visibility. Use an
authorized workspace reader for queries and monitor the collection-health/
quota queries supplied with the join examples.

Native Azure diagnostic settings can be configured for an approved Event Hub/
SIEM destination separately; that destination was **not deployed or tested**
here. Do not copy optional prompt content to another sink without reviewing
its identity, network, retention and access controls.

## Correlation: keep the IDs separate

1. Generate a new unique gateway request ID for each incoming inference call.
   Return it as `x-gateway-request-id`; do not adopt an untrusted client ID as
   the gateway's unique identity.
2. Record a valid client-provided `x-ms-client-request-id` separately for the
   client trace chain. Do not let it forge authenticated user attribution.
3. Retain the native LiteLLM call ID.
4. Record the **named upstream response IDs on success and failure**:
   `apim-request-id`, `x-request-id`, `x-ms-request-id`, and `request-id`
   when available. They are not interchangeable with completion body IDs.
5. Join the returned Azure ID to the diagnostic correlation field verified in
   the actual workspace. Do not join only on timestamp and token count.

Live provider controls showed that Azure's `x-request-id` and `apim-request-id`
can have **different values**. A prompt block supplied `apim-request-id` without
the other ID, while successful and completion-filtered responses supplied both.
Azure also echoed the supplied `x-ms-client-request-id` in these tests. An echo
alone does **not** prove that this client ID is recorded in Foundry diagnostics.

The actual Log Analytics join passed on success, blocked400, filtered200 and
streaming calls:

```text
ContainerLogV2 audit.backend_request_id
  == Azure model response header apim-request-id
  == AzureDiagnostics.CorrelationId
```

In the tested native rows, the supplied client/gateway UUIDs were absent.
Keep the mapping in the gateway record; do not assume the provider's
`CorrelationId` can be overwritten with a customer-chosen value.

The header name `apim-request-id` is emitted by the Azure service even when
the caller does not deploy their own APIM. It must not be interpreted as proof
that a customer-owned APIM instance is necessary.

Retries and fallbacks can produce several upstream attempts for one logical
gateway request. Keep the logical ID and attempt/provider IDs distinct.
Never add POST retries merely to make a logging test pass. IDs are operational
correlation evidence, not an authorization decision or a contractual guarantee
about Azure's internal implementation.

The real provider checks exercise ordinary successful attempts and policy
outcomes; they do not certify every retry/fallback combination or internal Azure
retry. Review the retained named-ID list rather than assuming one backend ID
is a permanent logical transaction ID.

## Correctly classify content-filter outcomes

| Observed provider response | Audit meaning |
|---|---|
| 200, normal finish reason | Successful inference |
| 400 with native `content_filter` / policy violation detail | Prompt blocked before normal model completion |
| 200 with `finish_reason: content_filter` | Filtered completion; **not ordinary success** |
| Other provider/transport errors | Failed call, with the safe structured code and available backend ID |

Do not equate every native diagnostic result field with the client HTTP
status. One verified prompt-block call returned **400** to the client while its
matched `RequestResponse.ResultSignature` was **`200`**, with no native
error/status field in the properties bag. The queries intentionally label it
`native_result_signature`, keeping the observed gateway HTTP status separate.

Capture the actual API annotations where supplied:
`prompt_filter_results`, per-choice `content_filter_results`, finish reasons,
and blocked-error `innererror` filter details. Do not invent a category if
the API did not return it. Some outcomes expose category/severity/detection
flags, others expose a custom blocklist match or less detail.

Streaming needs final/chunk annotations and must not be marked successful just
because HTTP headers were 200. Partial output can precede the terminal outcome.
Report aborted/disconnected streams and missing provider annotations honestly.
Chat Completions, Responses and hosted-agent APIs are different surfaces; a
test on one does not certify every protocol.

Content capture means the prompt and the response **visible to the gateway**.
It cannot reconstruct text that Azure filtered before returning it, and it
does not bypass provider filtering to recover blocked output. A prompt block
can legitimately have a prompt record and no completion text.

## Content logging and credential protection

Normal audit events are **metadata only**. Prompt/response text requires an
explicit operator content-capture setting and an approved retention/access
policy. Do not silently enable content capture for the existing demo profiles
or customer traffic.

| Integration point | Exact setting / code | Role |
|---|---|---|
| Startup | `audit:install` in `LITELLM_WORKER_STARTUP_HOOKS` | Install the inference ASGI/transport correlation hooks |
| Native LiteLLM callback | `audit.logger` alongside `request_policy.policy` | Capture authenticated consumer metadata and native inference results |
| Implementation | [audit.py](../extensions/audit.py) | Allowlisted fields, named backend IDs, terminal outcome classification and text redaction |
| Content opt-in | Operator environment `AUDIT_LOG_CONTENT=true` | Adds bounded text; false/absent keeps content out |
| Native model config | [Base config](../platform/base/litellm-config.yaml) and [full registration configs](../lifecycle/registration/README.md) | Preserve the audit callback across every normal registry/profile |

Text capture is capped at **2,048 characters per text value**, with truncation
flags. It is not a full Codex conversation/tool/file archive or a guarantee of
complete request replay. If the customer requires complete large payloads,
design a separately approved bounded/encrypted content store and references;
that larger archival capability is not implemented here.

Even when content capture is enabled:

- Never log Authorization, virtual/admin/API keys, client secrets, OBO user
  assertions, Search query-source proof, raw HTTP headers or complete callback
  `kwargs` / native `secret_fields`.
- Capture bounded text only and mark truncation. Do not dump image/file bytes.
- Associate the authenticated virtual-key identity/alias, not a caller's
  self-asserted body `user` field, with the audit record.
- Treat text redaction as defense in depth, not a guarantee of PII/DLP removal.
  Prompts can contain personal/customer data that a generic redactor cannot
  recognize. Restrict access and assess legal/retention obligations.

The gateway can observe only what passes through its own process. If another
system changes or blocks a request outside LiteLLM, its own trusted telemetry
is needed to describe that event. A gateway log is not proof of unobserved
changes elsewhere in the network.
A missing Azure backend ID in a gateway-side rejection is expected—not a
reason to fabricate an Azure request.

The HTTP correlation field accepts UUID/32-hex request identifiers, not
arbitrary strings. Invalid values are not copied into the audit record. Keep
credentials and personal identifiers out of correlation headers as well as
out of log metadata.

## Harmless real-provider validation

The isolated [validation Terraform root](../infra/logging-validation/main.tf)
creates a **separate** `audit-validation` model deployment and stricter
custom-blocklist policy. It blocks only two inert demo markers. It does not
reconfigure the standard deployment or disable its category filters:

- Prompt marker: `AUDIT_PROMPT_BLOCK_20261204` -> actual Azure 400.
- Completion marker: `AUDIT_COMPLETION_BLOCK_20261204` -> actual Azure 200 with
  a content-filter finish reason.

This exercises the provider's real filtering path without requesting harmful
content. Blocklist propagation may take several minutes; first verify the
fixture directly, then run fixed assertions against the gateway.

From the repository root, use a reviewed local tfvars file with
`subscription_id`, `tenant_id`, `account_id`, and `location` for your existing
demo account.

The fixture root is deliberately separate from the five normal demo states.
Review its plan: it should add only the named validation lists/items/policy
and test deployment, not update the ordinary model. Its item PUT actions are
owned by their parent lists; the tested service accepted PUT/list but rejected
individual blocklist-item GET, so item writes do not rely on that unsupported
readback.

```powershell
terraform -chdir=infra\logging-validation init
terraform -chdir=infra\logging-validation plan `
  -var-file=..\..\.local\logging-validation.tfvars.json
if ($LASTEXITCODE -ne 0) { throw "Validation fixture plan failed" }
terraform -chdir=infra\logging-validation apply `
  -var-file=..\..\.local\logging-validation.tfvars.json
if ($LASTEXITCODE -ne 0) { throw "Validation fixture apply failed" }
```

In the recorded test environment, the AzAPI provider selected a different
cached operator account for tenant-scoped authentication and fixture apply
failed. The live harmless fixtures were instead created with the correctly
subscription-scoped, existing authorized operator credential using the
reviewed native ARM payloads; they were not falsely reported as a successful
Terraform apply. Individual item writes/list readback and actual inference
were verified. The fixtures were deleted afterward. Authenticate the intended
operator correctly before applying this root in another run; do not bypass
an interactive challenge or change another user's global Azure account.

Use the explicit native YAML fixture to keep content capture away from normal
traffic:

```powershell
Copy-Item platform\logging-validation.yaml .local\logging-validation-gateway.yaml
# Edit only the local copy's image to the audited image built in the platform step.
kubectl --kubeconfig .local\kubeconfig apply -f .local\logging-validation-gateway.yaml
kubectl --kubeconfig .local\kubeconfig -n gateway-shared rollout status `
  deployment/litellm-audit-validation --timeout=300s
kubectl --kubeconfig .local\kubeconfig -n gateway-shared port-forward `
  --address=127.0.0.1 deployment/litellm-audit-validation 5843:4000
```

In another terminal, set `GATEWAY_ENDPOINT=https://localhost:5843`,
`GATEWAY_CA_CERTIFICATE` to the absolute path of
`.local/tls/gateway-shared/tls.crt`, and `LITELLM_VIRTUAL_KEY` to a restricted
shared-profile consumer key with the `enterprise-chat` alias. No APIM caller
token or admin key is needed for this private fixture. The fixture retains
native LiteLLM key authentication and workload identity; it is not an
unauthenticated backend bypass.

Run the [independent consumer](../examples/inference_logging.py) against the isolated
validation gateway after setting its approved endpoint/consumer key. For
private loopback TLS set `GATEWAY_CA_CERTIFICATE` to the profile's actual
certificate; do not disable certificate verification.

```powershell
python .\examples\inference_logging.py --case success --output .local\audit-success.json
python .\examples\inference_logging.py --case prompt-block --output .local\audit-prompt-block.json
python .\examples\inference_logging.py --case completion-filter --output .local\audit-completion-filter.json
python .\examples\inference_logging.py --case stream --output .local\audit-stream.json
```

The public standard gateway has no synthetic blocklists. Do not run a
`prompt-block` assertion against the ordinary model and label its normal 200
response a logging failure. The validation gateway uses the same code and
authentication, but its own registered test backend.

After verification, stop the fixture port-forward, delete only
`deployment/litellm-audit-validation`, and review/destroy only the separate
validation Terraform state if Terraform owns the resources:

```powershell
kubectl --kubeconfig .local\kubeconfig -n gateway-shared delete `
  deployment/litellm-audit-validation
terraform -chdir=infra\logging-validation plan -destroy `
  -var-file=..\..\.local\logging-validation.tfvars.json
# Review the exact fixture resources, then use terraform destroy with that var file.
```

Resources created through a native ARM fallback are not magically owned by
Terraform. Track their exact IDs and remove only the owned validation model,
policy and parent blocklists, or reconcile state through the normal approved
import workflow. Never destroy the account, ordinary model, main AKS workload
or workspace to clean up synthetic tests.

For a Codex-style **direct model Responses** check on the ordinary gateway:

```powershell
python .\examples\inference_logging.py --protocol responses --case success `
  --output .local\audit-responses-success.json
python .\examples\inference_logging.py --protocol responses --case stream `
  --output .local\audit-responses-stream.json
```

These are not the hosted-agent Responses aliases. The consumer requires a
completed response/terminal stream event and the actual expected assistant
text, not just HTTP 200. The harmless blocklist assertions above use Chat
Completions; do not assume Responses reports filter outcomes in the same shape.

## Production/customer feedback

The architecture can address per-developer request attribution and reliable
cross-system correlation without a customer-owned APIM. It needs correctly
implemented gateway success/failure/stream logging, retained named Azure
response IDs, and a tested join to actual Azure diagnostics. A shared
Foundry API key does not prevent gateway-side user attribution, but it does
not make the user visible as the authenticated Azure caller.

This implementation includes **custom Python integration pinned to the tested
LiteLLM version**. Native LiteLLM authenticates/authorizes the virtual keys;
the additional correlation/structured logging is not presented as a
zero-configuration Azure feature or a vendor support guarantee. Re-run the
native callback/transport and live provider tests before upgrading LiteLLM.

For an on-premises proof of concept, place `extensions/audit.py` on that
LiteLLM process's `PYTHONPATH`, append `audit:install` to its existing worker
startup hooks, and append `audit.logger` to its existing callbacks. Preserve
the customer's guardrails, key-auth header, database and Azure backend
configuration; do not copy this demo's unrelated AKS/MCP identity hooks.
Keep content capture off until approved. Validate the same success/error/
stream cases through the actual deployment and confirm it preserves the correlation
and Azure response headers. That port is a recommended next test, not a claim
that this demo deployed into the customer's network.

A customer-controlled prompt/response audit should be implemented explicitly at
the gateway and protected as sensitive data. It should not depend on assuming
that native Foundry diagnostic settings export all content/filter internals.
Native platform annotations provide only the details the specific API returns;
they are not the complete reasoning of the safety system.

This demo is not a tamper-proof/compliance audit system. Container restarts,
collector outages, log rotation, ingestion quotas and retention can affect
delivery. Monitor ingestion gaps and quotas, restrict operator access, and
design an approved durable/immutable sink if the customer's policy requires
lossless records. A successful live query is evidence that the tested records
arrived, not a guarantee of zero loss under every failure mode.

## References

- [Azure OpenAI monitoring reference](https://learn.microsoft.com/azure/foundry/openai/monitor-openai-reference)
- [Native blocklists and real response shapes](https://learn.microsoft.com/azure/foundry/openai/how-to/use-blocklists)
- [Streaming and guardrail behavior](https://learn.microsoft.com/azure/foundry/openai/concepts/content-streaming)
- [Data privacy and service-managed storage](https://learn.microsoft.com/azure/foundry/responsible-ai/openai/data-privacy)
- [LiteLLM callback interfaces](https://docs.litellm.ai/docs/observability/custom_callback)

See the [validation receipt](validation.md) for what was actually observed,
including Azure collection/correlation results and remaining limitations.
