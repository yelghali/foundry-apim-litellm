# Fresh-checkout Azure validation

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
