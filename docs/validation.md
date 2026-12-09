# Fresh-checkout Azure validation

## 2026-12-09: same request across all three log stores

A new real request returned `LOG_WALKTHROUGH_20261209_OK`. Its native LiteLLM
call ID `33572e01-4681-471c-b810-843c3ca43c0e` retrieved the PostgreSQL record
through `/spend/logs/v2` and `/spend/logs/ui` (200). Invalid and ordinary
consumer log queries returned 401.

The matching custom audit event had gateway ID
`c07bf6b3-4a7c-42da-a422-ea00cac504f7` and backend ID
`5f21d4f4-8676-4c94-a31b-3c8237d51e0d`. Real KQL then returned native
RequestResponse and usage rows with that exact Foundry `CorrelationId`.
The native database row lacked the custom gateway/backend fields; the audit
record supplied the bridge, with no prompt/response content.

Only the isolated `logging-walkthrough` Deployment enabled native metadata
persistence. The normal profiles were unchanged; content stayed disabled.
The test workload/ConfigMap and tunnel were removed afterward, while the
database/collected evidence remain subject to retention.
See [instance names, exact queries and actual responses](logging-walkthrough.md).

## 2026-12-04: customer inference logging and correlation

Implemented/deployed audited gateway image `audit-20261204-r7` with normal
profiles **metadata-only**. The validation workload alone enabled synthetic
prompt/response capture; it and its separate Azure model/blocklist fixtures
were removed after testing. No ordinary deployment's content-filter policy was
changed. The customer's F5/on-premises environment was not accessed or certified.

### Real end-to-end results

| Test | Actual result |
|---|---|
| Public APIM Chat Completions | Nonstream and stream returned exact expected assistant text and unique gateway IDs |
| Public APIM direct-model Responses | Nonstream and stream completed with exact text; not confused with hosted-agent Responses |
| Direct private LiteLLM, no customer-owned APIM hop | Six real Chat/Responses success/stream/filter cases passed with restricted consumer keys and workload-identity model auth |
| Harmless native prompt block | Client 400, audit `prompt_blocked`, native `content_filter` / `ResponsibleAIPolicyViolation`, actual prompt blocklist match |
| Harmless native completion filter | Client 200 with `finish_reason=content_filter`, audit `completion_filtered`, actual completion blocklist match |
| Per-request logs | One terminal audit event for every tested request, including filter/error cases |
| Developer attribution | Two concurrent distinct valid keys retained their authenticated aliases; forged body `user`/key-alias metadata did not impersonate another developer |
| Correlation uniqueness | Reusing a client UUID did not collapse independently generated gateway UUIDs |
| Gateway rejections | Invalid key/backend override rejected; audit preserved actual 401 and did not invent an Azure backend ID |
| Content privacy | Default events had no content; opt-in contained the synthetic text with no invented completion for a blocked prompt |
| Credential protection | Actual keys/tokens absent from tested audit events; a synthetic credential embedded in opt-in prompt text was redacted |
| Azure collection | All six final private test events collected in `ContainerLogV2`; managed-identity AMA, no ingestion key |
| Native Azure join | All six join real `RequestResponse` and `AzureOpenAIRequestUsage` rows using the returned Azure `apim-request-id` |

Real harmless custom blocklists exercised Azure's filtering; no harmful prompts,
mocked provider outcomes or arbitrary-400-as-filter shortcuts were used.
The LiteLLM client error body normalizes a blocked call's public code to `"400"`;
the audit preserves the upstream `content_filter` and policy code rather than
losing the reason during SDK normalization.

Example measured joins from the final deployed code:

| Client outcome | Gateway request ID | Azure `apim-request-id` / native `CorrelationId` |
|---|---|---|
| Success 200 | `08bf1613-2a65-4a6e-b1ac-d0d48ae1ab54` | `a9138947-d24d-47fc-9987-b1938d23e97c` |
| Prompt block 400 | `142d9a40-95a2-46cc-8457-11cf98253754` | `78560dcb-26c7-4ebc-8652-3e87c63b3b6e` |
| Filtered completion 200 | `6ba5b834-25c2-4ca9-9305-327d30e9df2d` | `aae8189c-a603-4a36-b339-c1479dfebeab` |

Azure's `x-request-id` was separately retained and differed from
`apim-request-id`; it was **not** the matched native correlation value.
The actual injected client/gateway UUIDs and exact synthetic text were not
observed in the tested native diagnostic rows. Native `RequestResponse`
provided metadata, not a complete customer prompt/response/filter-detail audit.
One actual client-400 prompt block had native `ResultSignature="200"`:
that native result field is not mislabeled as the client HTTP status.

### Collection and reproducibility

The AKS root owns the Log Analytics workspace, managed-identity AMA/DCR/DCRA
path, 30-day retention and explicit daily cap (default 1 GB/day, not a monetary
ceiling). Workspace local authentication is disabled. A single verified DCRA
and permanent DCR filter admit only stdout `gateway.audit.v1` events from
`litellm` containers in the three gateway namespaces; no inventory/environment
streams or duplicate unfiltered association was present. The `kube-system`
collector ConfigMap is an explicit post-AKS/pre-overlay step.

The Foundry root enables only the actual supported Audit/RequestResponse/usage
categories into that workspace. Trace and Event Hub were not enabled as
speculative content-capture paths. All seven supplied
[KQL blocks](logging-queries.kql) executed against the real workspace.
Collected records from replaced/deleted rollout pods remained queryable.

The isolated validation Terraform configuration validates, but its AzAPI apply
hit the existing cached-operator/tenant authentication mismatch. Real fixtures
were instead created from the reviewed native ARM payloads with the correctly
subscription-scoped authorized operator credential, then removed by exact
owned IDs. This is not represented as a successful fixture Terraform apply.
AKS monitoring applied/converged; Foundry diagnostic configuration was verified
live, but a full refresh of existing AzAPI-backed Foundry resources remains
subject to the previously documented operator authentication issue.

### Regression and verification environment

- **187 passed, 4 skipped, 75 subtests passed** in the canonical operator
  environment; dependency integrity passed.
- **14 native audit/schema tests passed** in an ephemeral copy of the exact
  deployed gateway image, using its actual LiteLLM 1.110.2 / MCP 2.3.0
  dependencies. No production container packages were modified.
- A temporary undeclared host LiteLLM probe install exposed an incompatible
  MCP 1.x/2.x combination with operator FastMCP. It was removed, not hidden by
  weakening tests. Operator manifests are restored; native checks belong in
  the gateway image and account for the local skips.
- Both complete service profiles passed existing model, Blob identity,
  hosted/prompt Responses, blocking/background A2A, IQ and native document-ACL
  consumers after the logging rollout.

Limits: this is scoped inference auditing, not complete MCP/A2A body auditing
or a full Codex tool/file archive. Content text is bounded/redacted, not a
generic PII/DLP guarantee. Responses filter parity, every retry/fallback,
network-disconnect/crash losslessness, customer F5 behavior, Event Hub export,
immutable compliance retention and fully private Azure Monitor ingestion are
not certified. Existing dependency alerts still apply.

See [deployment, customer feedback and exact logging commands](logging.md).

## 2026-12-01: separate native document-ACL scenario

The existing service-only IQ flow was retested successfully through both public
APIM profiles before adding ACLs. Actual Search operation RBAC was independently
verified: a valid Search-audience workload token from the unprivileged Blob seed
writer received **403**, while the gateway query identities have **Search Index
Data Reader**, not document-contributor/elevated-read roles.

The separate `/iq-acl/mcp` scenario uses native **`2026-10-01`** Search, KB
retrieve and MCP APIs. Its fixed source is `demo-acl-source`, pointing only to
`demo-knowledge-acl`. Native permission filtering is enabled on that index.
The same real delegated Search user was tested with workload-identity operation
authentication, without Search keys, confidential-client secrets, fake user
claims, elevated reads or application-side document filtering.

| Native grant state, same user | `ACL-ALLOW-742` | `ACL-DENY-913` | Excluded `ACL-OUTSIDE-628` |
|---|---|---|---|
| Initial | Present | Absent | Absent |
| Grants swapped | Absent | Present | Absent |
| Original grants restored | Present | Absent | Absent |

Every row passed on **direct Search, KB retrieve and native MCP**. A separate
direct-index positive control returned the same-user-granted excluded sentinel
from `demo-knowledge-acl-excluded`; the scoped KB never returned it. This
distinguishes KB index scoping from document ACL enforcement and from a missing
or unsearchable control document. Both indexes were restored to their original
demo grants after verification.

### Public APIM/LiteLLM acceptance

- Both **shared** and **dedicated** endpoints passed the standalone
  [ACL consumer](../examples/foundry_iq_acl.py), using newly issued restricted
  keys with `--include-iq-acl`, an app-only gateway caller token and an actual
  delegated Search user token.
- Allowed fact/source evidence was returned; denied-topic and excluded-index
  queries never returned their forbidden markers. Semantic retrieval can
  return authorized unrelated content, so empty results were not falsely
  required as the definition of denial.
- Following valid MCP initialization, subsequent requests with missing,
  invalid, app-only Search, or wrong-audience delegated user proofs each
  received **401**; successful initialization did not remove the proof check.
- An existing key without the ACL MCP grant received **403**.
- An elevated-read header attempt received **403**.
- Concurrent valid/invalid requests through public APIM remained isolated:
  valid proofs succeeded and missing/invalid proofs failed.
- Private native gateway verification passed across all three profiles,
  including logging redaction and per-request proof enforcement. This is not
  a claim that the earlier delegated gateway's separate OBO user-login
  acceptance has been completed.
- After the ACL upgrade, both original service IQ consumers still passed
  retrieval/grounded answers, and the original shared model/Blob/Responses/
  blocking/background A2A suite passed.

All six runtime Deployments remain Ready. The explicit two-token user-proof
flow requires no new Entra confidential-client credential. Existing LiteLLM
consumer keys and PostgreSQL credentials are separate, unchanged dependencies.

### Source/infrastructure validation and limitation

**181 tests passed, 3 skipped, 75 subtests passed**; dependency integrity passed.
All five Terraform roots passed formatting/validation. APIM's refreshed plan
has **zero changes**.

The two index-scoped publisher role assignments were deployed through a saved,
additive Terraform target plan (2 additions, no changes/deletions); contract
outputs were then persisted. The final **full data-root refresh is not
certified drift-free**: existing `azapi_resource` Key Vault secret metadata
reads requested a legacy ARM audience and received an interactive operator
claims challenge. No login policy was bypassed, default account changed or
failed refresh relabeled as success. Reauthenticate the intended operator and
rerun the full data plan before an unrelated infrastructure change. Runtime
Search/user-token operations and all ACL tests above succeeded independently.

The verified case is **native user-ID ACLs with trusted synthetic push
ingestion**. Automatic ADLS/file ACL ingestion, Blob container RBAC inheritance,
group-expansion behavior, source permission-refresh latency, and two distinct
real human users' concurrent retrieval are not certified by these tests.
The existing dependency alerts/production warnings below still apply.

See the [ACL setup, token and consumer guide](foundry-iq-acl.md).

## 2026-12-01: integrated Foundry IQ

Foundry IQ is now part of the standard Terraform/platform/azd/registration demo,
not an opt-in component. Validated against the existing isolated `fagr1130`
deployment after resuming its stopped AKS and managed PostgreSQL services.
The operator's current Azure default subscription was left unchanged.

| Check | Actual result |
|---|---|
| Infrastructure | Required Search Basic service in West US 2; public networking and local/key authentication disabled |
| Private ingestion | Approved/Succeeded Search-to-Blob shared private link; dedicated `knowledge-data` container |
| Native indexing | Blob indexer success, 2 documents processed, 0 failures/warnings; 2 documents queryable |
| Source and KB | `demo-blob-source` (`searchIndex`) -> `demo-knowledge` KB; minimal/extractive retrieval |
| Native KB MCP | `knowledge_base_retrieve`, `queries` input, `2025-11-01-preview` |
| LiteLLM | Mandatory `foundry_iq` registration, stable ID `foundry-iq`, alias `iq`; native tool exposed as `iq-knowledge_base_retrieve` |
| azd | Required `predeploy` hook executed successfully and idempotently against private resources |
| Shared APIM consumer | Indexed evidence and source reference verified, then grounded `enterprise-chat` answer passed |
| Dedicated APIM consumer | Indexed evidence and source reference verified, then grounded `enterprise-chat` answer passed |
| Delegated gateway | Actual private-gateway IQ retrieval passed using service identity; actual user-authenticated APIM consumption remains login-blocked as documented below |
| Existing functionality | Both full service consumers passed model, Blob identity, hosted/prompt Responses and blocking/background A2A regression |
| Source checks | **150 passed, 3 skipped, 71 subtests passed**; dependency integrity passed |
| Terraform | All five roots validate/format; affected data/APIM plans converge with no changes |

Both public gateway consumers retrieved **ORION-742** and **17 minutes** from
the indexed [Orion runbook](../data/knowledge/orion-runbook.txt), required the
linked native source reference, and produced:

> The Orion deployment rollback window is 17 minutes. The recovery verification
> code is ORION-742. Source filename: orion-runbook.txt.

These were real API calls using app-only tokens for the gateway API and newly
issued restricted consumer keys, not administrative keys or direct Search
credentials. All profiles use the gateway workload identity for IQ; no user
document ACL passthrough is claimed.

Additional boundary checks passed:

- New IQ-authorized key: initialize 200.
- Previous Blob-only key: IQ access 403; existing permitted routes retained.
- Cross-profile/invalid key: 401.
- Authenticated public Search access with the correct Search-audience token:
  network-denial 403.
- Exact destination/query and redirect guards passed focused tests; native
  gateway checks verified no bearer forwarding to an alternate query target.
- The pinned native registry loaded a not-yet-created KB without HTTP requests;
  first-deployment instructions still prepare IQ after FastMCP readiness and
  before requiring final gateway readiness.

Live integration found and corrected three concrete issues rather than masking
them with retries: azd rejects hook files outside its project directory (the
hook now lives under `agents/hooks`); replacement keys need a unique alias
(default is now the output filename stem); and "evidence identifier" was
ambiguous with the native citation `ref_id` (the consumer now explicitly asks
for the document's recovery verification code). Strict fact/source checks
were retained.

The three local skips require the full pinned LiteLLM package; native gateway
schema/registry/auth checks were exercised in the actual deployed image.
Existing dependency warnings and production limitations below still apply.
Search, semantic retrieval, private networking and model calls are billable.

See [deployment and consumer commands](foundry-iq.md).

## Earlier clean-deployment baseline

Validation date: **2026-11-30**. New deployment prefix: **fagr1130**.
Started from a clean Git clone and new local Terraform states. No previous
demo's infrastructure, images, Entra app registrations, application credentials
or user token cache was reused. Installed tools and the authorized operator's
Azure sign-in were used to provision the new environment.

## Result: services passed; actual user sign-in is blocked

| Consumer | Model | MCP identity + real Blob | Hosted Responses / A2A blocking / background | Prompt Responses / A2A blocking / background |
|---|---|---|---|---|
| Shared service | Pass | Pass: shared gateway workload identity | Pass / Pass / Pass | Pass / Pass / Pass |
| Dedicated service | Pass | Pass: distinct dedicated gateway identity | Pass / Pass / Pass | Pass / Pass / Pass |
| Delegated user | Platform Ready; consumer unverified | Actual user OBO blocked on login | Not claimed | Not claimed |

Both service suites used an actual **app-only managed-identity caller token
for this gateway API**, not an operator user token or ARM token. Backend MCP
identity comparisons verified that the gateway did not propagate the caller
as its own service identity. Consumer source files were not refactored.

Hosted background and blocking snippets independently returned **391** for
17 times 23. Background submission returned a Task ID; a separate `GetTask`
observed SUBMITTED then COMPLETED with the exact artifact. HTTP 200 or an echoed
user message alone was not counted as success.

### Remaining human authentication step

Three new Entra applications/service principals were created and configured:
gateway API/confidential OBO client, MCP resource, and public test client.
An independent zero-existing-app source-factory probe also passed; only its
temporary probe app/SP IDs were then deleted.

The new gateway password was stored in the new private Key Vault, exported to
an owner-protected bootstrap file, and materialized into the user namespace
Secret. A real token request confirmed that this new password authenticates
the new confidential app. That app-only request is **not proof of user OBO**.

Tenant-wide consent returned Graph **403 Authorization_RequestDenied**.
App-owned per-user consent scopes and combined client/OBO consent were then
configured successfully. The new public client's device flow reached the
Microsoft password page. The user was unavailable; the flow expired without
a successful login. No old credentials, cache, password extraction or service
token fallback was used.

To finish from the fresh checkout:

```powershell
.\.venv\Scripts\python.exe -m lifecycle.entra_setup login `
  --identity .local\identity.json --token-cache .local\user-cache.bin
```

Complete the **new** device code/password/consent flow on Microsoft's page,
then run the [delegated consumer commands](consumers.md#operator-commands-after-a-fresh-deployment).
Tenant policy may still require an authorized administrator's approval.
The fresh delegated end-to-end result remains **unverified** until this passes;
earlier results using other registrations are not carried forward.

## Fresh infrastructure and deployment

- Five independent Terraform roots; all validate/format checks passed.
- All five refreshed plans converged to **zero drift**, including APIM after
  azd deployment and the post-publication runtime model grant.
- Exactly two customer VNets in this deployment: APIM outbound integration
  separate from backend AKS/services and private endpoints.
- New private Foundry project/model/ACR, Blob, Key Vault and managed PostgreSQL;
  five private endpoints Succeeded/Approved. No database pod.
- Managed PostgreSQL runs in Central US with public access disabled and
  Private Link in the backend VNet; all three databases passed TLS checks.
- Model capacity 10: 100 RPM / 10,000 TPM.
- Newly built gateway, FastMCP and hosted images were imported from a **new**
  temporary build registry into the new private runtime registry.
- All six runtime Deployments Ready; three Blob seed Jobs Complete.
- Native azd doctor/binding/deploy succeeded for hosted and prompt version 1.
  Provision preview reported the existing project and nothing to provision.
- Toolchain: operator Python 3.12/PowerShell 7, azd 1.39.1, agent extension
  1.2.0, project extension 1.1.1, LiteLLM 1.110.2, Python 3.13 images.

## Fresh-eyes fixes

- Added one [ordered clean-checkout walkthrough](deploy-from-scratch.md), exact
  contracts, local overlay/secret/image steps and explicit checkpoints.
- Split app registration from credential creation to remove the
  app-ID/platform/private-Key-Vault deployment cycle.
- Require the gateway's own token audience; ARM tokens are no longer the
  default example or silently accepted at the three deployed profiles.
- Fixed APIM XML normalization drift, native azd AcrPull role-ID alignment and
  PostgreSQL networking-mode validation.
- Removed the unused precreated `agent` identity and its unused invocation role.
  The actual Foundry-created hosted identity receives its model grant through
  the explicit Terraform `hosted_agent_principal_ids` input.
- Consolidated duplicate registration components into one canonical lifecycle
  location. Explained removal of the agent-free delegated config replacement.
- Documented exact hook activation points, hosted build working directory,
  actual published endpoints, identity grants and per-profile consumer commands.
- Protected operator credential files on Windows and tested failure paths.

## Runtime and boundary checks

- Hosted `/mcp-read gateway-check.txt` returned the real private Blob marker
  `MCP_WORKLOAD_IDENTITY_OK` using its actual runtime identity.
- Hosted fixed public HTTPS probe returned `INTERNET_EGRESS_BLOCKED`; this
  certifies that probe, not every possible egress path.
- Allowed model request returned 200; anonymous/invalid/cross-profile consumer
  keys and backend override attempts were rejected.
- Public management operation was rejected with 403.
- App-only token on the user profile was rejected with 401: no user fallback.
- ARM wrong-audience tokens were rejected with 401 on all three profiles.
- Correct-audience authenticated Foundry call from outside the VNet returned
  403: `Public access is disabled. Please configure private endpoint.`
- Pinned native schema checks passed inside the newly built gateway image;
  those checks are skipped locally when LiteLLM itself is not installed.

## Offline checks

The clean operator environment finished with **104 passed, 2 skipped and
71 subtests passed**. Dependency integrity passed. All documented PowerShell
blocks parsed, local file/heading links resolved, and Terraform formatting and
validation passed. The two skips are the native LiteLLM schema checks already
executed in the real gateway image. An upstream Authlib deprecation warning
remains; it is not hidden or represented as a test failure.

## Limits

This is not a production/security certification. Actual fresh user OBO,
streaming, cancellation, cross-user Task isolation, restart durability, hosted
UI continuation, automatic downstream user delegation, production MCP HTTPS
and automatic PostgreSQL Entra token renewal are not certified by these tests.
The hosted agent uses its runtime identity for its own model/MCP calls.
Demo gateway certificates are self-signed with an explicit APIM demo setting.

### Dependency alerts: production reuse is not approved

GitHub reported **136 open dependency alert instances** on 2026-11-30:
3 critical, 42 high, 58 medium and 33 low. The three critical instances are the
same FastMCP advisory, [GHSA-vv7q-7jx5-f767](https://github.com/advisories/GHSA-vv7q-7jx5-f767),
in [operator dependencies](../requirements-dev.txt),
[the MCP image](../images/requirements-fastmcp.txt), and
[the hosted image](../agents/hosted/src/requirements.txt).
GitHub identifies **FastMCP 3.2.0** as the first patched version.

The demo still pins 2.14.2. This review did not silently perform an untested
major-version migration or certify exploitability/mitigations. The successful
functional/private-boundary tests do **not** clear those alerts. A compatible
dependency upgrade, image rebuild and regression/live retest are required
before production reuse. See the repository's
[Dependabot alerts](https://github.com/yelghali/foundry-apim-litellm/security/dependabot)
for the current list and duplicate manifest instances.

Azure infrastructure remains billable. Temporary operator helpers are removed
after verification; the running demo and new app registrations are retained.
The original accelerator and previous demo deployments are unchanged.
