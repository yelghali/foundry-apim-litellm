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
duration_minutes: 30
tags: azure, litellm, foundry, observability
sections_title:
  - Design
  - Enable
  - Query
  - Test
  - Limits
---

# Log correlation: who was blocked, and why?

One operator guide for **LiteLLM 1.108.27** calling Foundry models. Clients
need only their own restricted virtual key: no application changes or custom
correlation headers. APIM is optional for this scenario.

## 1. Design

![Correlation flow diagram](assets/correlation-flow.svg)

| Question | Recorded evidence |
|---|---|
| Who? | Authenticated key alias, not a caller-supplied `user` or email |
| Which call? | Native `litellm_call_id`; no second UUID for ordinary model calls |
| Which Azure attempt? | Returned `apim-request-id`, with other named IDs kept separately |
| Blocked input? | `provider_outcome=prompt_blocked` and returned policy error/filter flags |
| Filtered output? | `completion_filtered`, including HTTP 200 with `finish_reason=content_filter` |
| Why? | Returned filtered categories, shield detection flags and matched custom blocklist IDs |
| Which policy? | Explicit host/deployment-to-policy configuration, not an inferred response field |

Use separate, opaque aliases such as `developer-a` and `developer-b`. A shared
key identifies a shared credential, not an individual. Never log the actual key
or use it as `x-ms-client-request-id`. Untrusted incoming `x-litellm-call-id`
is removed so clients cannot choose the native primary ID. An ingress fallback
ID exists only for requests rejected before a native model call exists.

### What the custom hook does

The correlation is implemented by [audit.py](https://github.com/yelghali/foundry-apim-litellm/blob/main/extensions/audit.py):

1. `audit:install` attaches middleware and transport observation after worker startup.
2. `async_pre_call_hook` binds authenticated caller identity (`key_alias`, `user_id`, `team_id`) and the native call ID.
3. Transport observation captures returned provider IDs and filter annotations from chat/Responses, including streaming frames.
4. `persist()` writes only the allowlisted correlation fields under
   `metadata.spend_logs_metadata.gateway_audit`.
5. `async_post_call_success_hook` finalizes non-stream observations before serialization.

This keeps custom attribution/reason fields queryable through LiteLLM native
history, without enabling prompt/response message logging.

---

# Enable the scenario

Use the [pinned image](https://github.com/yelghali/foundry-apim-litellm/blob/main/images/Dockerfile.litellm), which includes our
[audit extension](https://github.com/yelghali/foundry-apim-litellm/blob/main/extensions/audit.py). This is custom instrumentation,
not a claim that stock LiteLLM automatically persists Azure filter details.
On AKS retain the existing service account/workload identity and private
Foundry endpoint. PostgreSQL must be reachable over TLS.
For a separate model-only deployment, use the
[scenario configuration](https://github.com/yelghali/foundry-apim-litellm/blob/main/scenarios/log-correlation/litellm-config.yaml). Its model/endpoint settings come
from the existing gateway environment. When testing a downgrade, use a separate
database: never run old Prisma migrations against an existing newer gateway's
database without a verified migration plan.

The [Kustomize scenario](https://github.com/yelghali/foundry-apim-litellm/tree/main/scenarios/log-correlation)
creates only a separate gateway Deployment, private Service and configuration.
It reuses the already provisioned `gateway-shared` namespace, `litellm` workload
identity service account, `gateway-settings` and `litellm-tls`. Provision the
separate database and securely create `correlation-10827-auth` containing its
`DATABASE_URL` and `LITELLM_MASTER_KEY` before applying; do not copy credentials
into YAML. Copy the scenario to an ignored live directory, replace its registry
placeholder, review its model environment/policy map, then inspect and apply:

```powershell
Copy-Item -Recurse .\scenarios\log-correlation .\.local\correlation-live
# Edit the ignored live image/configuration for your own environment first.
kubectl kustomize .local\correlation-live
kubectl --kubeconfig .local\kubeconfig apply -k .local\correlation-live
kubectl --kubeconfig .local\kubeconfig -n gateway-shared `
  rollout status deployment/correlation-10827 --timeout=300s
```

Add these settings to the selected gateway's existing configuration; preserve
its model registry and authentication settings:

```yaml
litellm_settings:
  callbacks: [audit.logger] # retain other existing callbacks too
  turn_off_message_logging: true
  num_retries: 0
general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
  database_url: os.environ/DATABASE_URL
  disable_spend_logs: false
```

Add `audit:install` to `LITELLM_WORKER_STARTUP_HOOKS` and restart/roll out the
gateway after changing the image, startup hook or environment. Existing
manifests already activate the hook and callback; native database persistence
must also be enabled. For on-premises use the same image, settings, database
and audit activation with your approved Azure credential/network setup.

Set `AUDIT_LOG_CONTENT=false`. Do not enable native request/response message
logging. The custom annotation persists under:

```text
metadata.spend_logs_metadata.gateway_audit
```

For the policy name, an authorized operator reads the actual deployment binding:

```powershell
az cognitiveservices account deployment show `
  --subscription YOUR_SUBSCRIPTION --resource-group YOUR_RESOURCE_GROUP `
  --name YOUR_FOUNDRY_ACCOUNT --deployment-name YOUR_MODEL_DEPLOYMENT `
  --query properties.raiPolicyName --output tsv
```

Then configure the gateway environment with the exact endpoint host and
deployment name:

```text
AUDIT_AZURE_POLICIES={"account.openai.azure.com":{"deployment":"Microsoft.DefaultV2"}}
```

The recorded policy is labelled `source=deployment_config`; update this mapping
when the Azure binding changes. Unknown mappings stay unknown. A response code
such as `ResponsibleAIPolicyViolation` is **not** a policy name. Returned filter
flags explain the observed decision; detection alone is not blocking.

---

# Query LiteLLM directly

First issue two **restricted** keys from the private native `/key/generate`
operator API, using `{"key_alias":"developer-a","models":["enterprise-chat"],"duration":"1h"}`
and the equivalent `developer-b` body. Keep returned keys secret. Each caller
sets its own `LITELLM_VIRTUAL_KEY`; no correlation headers are needed:

```powershell
# GATEWAY_ENDPOINT is the approved inference endpoint.
$headers = @{"x-litellm-api-key" = "Bearer $env:LITELLM_VIRTUAL_KEY"}
# Only for APIM, add its separate Entra caller token:
# $headers.Authorization = "Bearer $env:GATEWAY_ACCESS_TOKEN"
$body = @{
  model = "enterprise-chat"
  messages = @(@{role = "user"; content = "Reply exactly CORRELATION_OK"})
  max_tokens = 32
} | ConvertTo-Json -Depth 5
$reply = Invoke-RestMethod "$env:GATEWAY_ENDPOINT/v1/chat/completions" `
  -Method Post -Headers $headers -ContentType application/json -Body $body
```

For private TLS, install/trust the approved CA in the client trust store;
never disable certificate verification.

Use a private/VNet-connected operator endpoint, not a public consumer route.
Authorize the operator for the intended scope. Global counts need proxy-admin
or appropriately scoped read-only operator access; team/user credentials
cannot prove totals outside their scope. Do not put an admin key in client apps.

Set securely in your shell:

```powershell
$env:LITELLM_ADMIN_URL = "https://YOUR_APPROVED_OPERATOR_ENDPOINT"
# Supply LITELLM_LOG_QUERY_KEY securely; do not paste it into this document.
# For a private CA:
$env:LITELLM_CA_CERTIFICATE = "C:\approved\gateway-ca.crt"
```

The [query client](https://github.com/yelghali/foundry-apim-litellm/blob/main/examples/query_inference_logs.py) requires `requests`.
It verifies TLS and queries only native `/spend/logs/v2`, never container logs.
Run from the repository root, using a settled UTC time window:

```powershell
# All outcomes, counts and per-request evidence.
python .\examples\query_inference_logs.py `
  --start 2026-12-10T00:00:00Z --end 2026-12-10T23:59:59Z `
  --key-header x-litellm-api-key --summary

# Who had blocked input?
python .\examples\query_inference_logs.py `
  --start 2026-12-10T00:00:00Z --end 2026-12-10T23:59:59Z `
  --key-header x-litellm-api-key --outcome prompt_blocked --summary

# One developer's records, including filtered output.
python .\examples\query_inference_logs.py `
  --start 2026-12-10T00:00:00Z --end 2026-12-10T23:59:59Z `
  --key-header x-litellm-api-key --key-alias developer-a --summary

# Investigate a native call ID returned by LiteLLM.
python .\examples\query_inference_logs.py `
  --start 2026-12-10T00:00:00Z --end 2026-12-10T23:59:59Z `
  --key-header x-litellm-api-key --request-id NATIVE_CALL_UUID
```

For stock deployments using `Authorization`, omit `--key-header`.
Raw endpoint: `GET /spend/logs/v2?start_date=2026-12-10%2000:00:00&end_date=2026-12-10%2023:59:59&page=1&page_size=1000`.

The client emits `counts_by_outcome`, `counts_by_authenticated_key_alias`,
`unique_logical_calls`, coverage and sanitized per-request reasons. It fetches
all pages, including when the server's advertised total caps at 10,000.
An incomplete query fails rather than emitting success-shaped partial totals.
Offset pagination is not a snapshot: query settled windows.

**Count correctly:** native `status=success` includes filtered HTTP 200s.
Use the recorded outcome, not HTTP/native success alone. Counts by outcome are
native log records; unique logical calls are separately identified by the
recorded native call ID. Old/missing annotations remain `unknown`, not success.
Very early authentication failures may have no native SpendLogs record; this
API is not a complete security/authentication-rejection ledger.

### Real-tested sample request/log/response artifacts

Sanitized artifacts from real Azure tests are included:

- [request-chat-success.json](samples/request-chat-success.json)
- [response-chat-success.json](samples/response-chat-success.json)
- [native-log-summary.json](samples/native-log-summary.json)
- [native-log-row-prompt-blocked.json](samples/native-log-row-prompt-blocked.json)
- [native-log-row-completion-filtered.json](samples/native-log-row-completion-filtered.json)
- [roundtrip-success-live.json](samples/roundtrip-success-live.json)

---

# Tests and verification

Focused tests cover native 1.108.27 chat/Responses success, filtering, failures,
streaming, metadata serialization before persistence, concurrent key attribution,
forged client IDs, bounded Azure attempts, pagination and unknown coverage:

```powershell
python -m pytest tests\test_audit.py tests\test_query_inference_logs.py -q
```

Run native audit tests inside the pinned LiteLLM image; a host environment
with another version is not equivalent.

### Verified live: 10 December 2026

The final built image ran LiteLLM **1.108.27** on AKS with workload identity
to Foundry, TLS-verified operator access and its own PostgreSQL database.
The actual query client retrieved **nine persisted native API records**:

| Observed outcome | Records |
|---|---:|
| Successful, unfiltered | 6 |
| Blocked input | 2 |
| Filtered completion, HTTP 200 | 1 |
| Unknown classification | 0 |

Two temporary authenticated key aliases accounted for **5 and 4** records.
Every row retained its native call ID, key alias, Azure request ID and configured
policy. Native status was unchanged: blocked input was failure; filtered output
was success, correctly distinguished by `provider_outcome`.

The returned reasons included prompt/completion blocklists
`corr10827-validation-prompt` / `corr10827-validation-completion` and, for the
benign shield probe, `jailbreak.detected=true, filtered=true`. The configured
policy was `corr10827-validation`, independently read back from ARM.
These are real harmless synthetic policy matches, not simulated HTTP errors.

Also passed: chat streaming, Responses normal/streaming, concurrent callers,
reused forged client call IDs producing distinct native IDs, and client metadata
unable to override server-owned attribution. **46 focused tests passed in the
final image** (15 audit + 31 query tests); the version compatibility suite
separately passed 108 tests. Both temporary keys were revoked and the test tunnel
stopped. The ordinary gateways/model deployment were not changed.

A fresh post-documentation roundtrip was also executed against the live
`correlation-10827` pod: request -> gateway response -> native `/spend/logs/v2`
record retrieval, then temporary key revocation. See
[roundtrip-success-live.json](samples/roundtrip-success-live.json).

### Inspect this isolated lab

The isolated Deployment/Service is `correlation-10827` in `gateway-shared`,
with database `litellm_correlation_10827`. It is not the ordinary APIM route.
On the existing approved operator machine, run:

```powershell
kubectl --kubeconfig .local\kubeconfig -n gateway-shared port-forward `
  --address=127.0.0.1 service/correlation-10827 14427:4000
```

In another terminal:

```powershell
$env:LITELLM_ADMIN_URL = "https://localhost:14427"
$env:LITELLM_CA_CERTIFICATE = (Resolve-Path .local\tls\gateway-shared\tls.crt).Path
$env:LITELLM_LOG_QUERY_KEY = (Get-Content .local\shared-admin-key -Raw).Trim()
python .\examples\query_inference_logs.py `
  --start 2026-12-10T17:04:40Z --end 2026-12-10T17:04:54Z `
  --key-header x-litellm-api-key --summary
```

The same nine rows were queried again **after key revocation and replacing the
pod with the source-based Kustomize deployment**; counts and attribution survived.
Retention still applies. For repeat filtering tests, use only the isolated
`corr10827-validation` model: input marker `CORR10827_BLOCK_INPUT`, or ask it to
reply exactly `CORR10827_BLOCK_OUTPUT`. Its separate policy/blocklists deliberately
match those harmless markers; the ordinary model policy is untouched.
The lab database, Deployment, Azure model/policy fixtures and existing AKS/data
services remain provisioned; normal Azure charges and retention apply.

---

# Foundry and KQL fallback

Foundry alone does not know the individual LiteLLM key owner. In this account's
direct-model diagnostic tests, native `RequestResponse` records lacked the
per-request filter annotations and even reported a success-shaped signature
for blocked calls. Do not infer blocked-request lists from those native rows.

The audit also emits metadata-only JSON stdout. If native history is unavailable
or an early rejection has no database record, use the existing collector and
[KQL queries](https://github.com/yelghali/foundry-apim-litellm/blob/main/docs/logging-queries.kql). Do not count the stdout and native
copies as separate calls. In the tested Foundry endpoint, Azure's returned
`apim-request-id` matched `AzureDiagnostics.CorrelationId`; `x-request-id` differed.

Protect audit/database access and configure retention. This is a controlled lab,
not a production-completeness or cross-version compatibility certification.
