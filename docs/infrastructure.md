# Infrastructure

Five independent Terraform roots own only new Azure resources. They do not own
Kubernetes manifests, agent publication or application images.
Foundry/project modules are copied locally from the tested demo; no cross-repository
Terraform source or remote-state dependency exists.

| Root | Inputs beyond subscription, tenant, name, location | Contract output |
|---|---|---|
| `infra/network` | none | two VNets, subnet IDs, private DNS IDs, reserved service IPs |
| `infra/aks` | `aks_subnet_id`, `operator_object_id`, optional `bootstrap_acr_id` | cluster, OIDC, runtime identity IDs |
| `infra/data` | `postgres_subnet_id`, `endpoint_subnet_id`, `postgres_dns_zone_id`, `vault_dns_zone_id`, `secret_reader_principal_ids`, `blob_dns_zone_id`, `blob_reader_principal_id`, `blob_seed_principal_id` | PostgreSQL endpoint, private Blob account/container and Key Vault secret names, never values |
| `infra/foundry` | `endpoint_subnet_id`, `agent_subnet_id`, three Foundry `private_dns_zone_ids`, `operator_object_id`, `litellm_principal_id`, `agent_principal_id`, `registry_dns_zone_id`, optional `aks_kubelet_principal_id` / `bootstrap_acr_id` | private account/project, model deployment and private Premium ACR |
| `infra/apim` | `apim_subnet_id`, `publisher_email`, `litellm_private_ip`, optional `profiles` | Standard v2 gateway, identity, private backends and authenticated profile routes |

Use the **same name/location/subscription/tenant** throughout. Default location:
`eastus2`. Each root exports `contract` and accepts explicit IDs, not sibling state.
The deployment uses subscription `292e62e6-54a8-4c6a-b996-0c83f8cc29d0`,
tenant `5dc82be3-90ab-4f72-a0f2-b2557ba694e3`, prefix `falg1130`.

## Apply

From the repository root, create a private `.local` directory and exclude it from
Git (the live checkout uses `.git/info/exclude`). State contains passwords: do not
commit, print, upload, or share it. The five local backends write only
`.local/<root>.tfstate`. For a team, migrate each root to its own protected remote
state key before concurrent operations.

```powershell
terraform -chdir=infra\network init
terraform -chdir=infra\network apply -var-file=..\..\.local\network.tfvars.json
terraform -chdir=infra\network output -json contract
```

Create each subsequent `.local/<root>.tfvars.json` from the preceding nonsecret
contract plus the common variables. Run the same `init`, `validate`, `apply` and
`output -json contract` commands with that root. Apply network first, then AKS,
data and Foundry (the latter two need runtime identity principal IDs from AKS).
APIM may run in parallel after network; its backend address is reserved up front,
not discovered from a dynamic public load balancer. `.local/infrastructure.json`
is the nonsecret deployment handoff.

Destroy in reverse order: APIM, Foundry, data, AKS, network. PostgreSQL deletion
destroys data; review backups first. Key Vault soft deletion reserves its name.
Do not point these roots at existing demo resource names or import old resources.

## Network and workloads

* Backend VNet `10.250.0.0/16`: AKS `10.250.0.0/22`, private endpoints
  `10.250.4.0/24`, reserved PostgreSQL `10.250.5.0/24`, delegated hosted-agent
  egress `10.250.8.0/24` (`Microsoft.App/environments`, NSG Internet deny).
* **Actual Azure restriction:** this subscription cannot create PostgreSQL in
  East US 2 or East US (capabilities report OfferRestricted and no supported versions).
  PostgreSQL therefore runs in Central US (`postgres_location`), using a
  cross-region private endpoint in the East US 2 backend VNet. Public access is
  disabled, no firewall allowances are created, and
  `privatelink.postgres.database.azure.com` is linked to both VNets.
  Foundry/AKS/APIM remain East US 2. There is no separate data VNet in the final
  architecture; the original delegated-subnet reservation remains unused.
  Leave `postgres_subnet_id=null` for this mode. Supplying a same-region delegated
  subnet instead selects native VNet integration and skips the PostgreSQL PE.
* Separate APIM VNet `10.251.0.0/16`, integration subnet `10.251.0.0/24`,
  delegated to `Microsoft.Web/serverFarms`. Peering in both directions.
* Both VNets link all three Foundry private DNS zones, the PostgreSQL zone and
  private Key Vault/Blob zones. Foundry, Blob and vault ingress use private endpoints;
  PostgreSQL is Azure-managed, **not** a pod; the live regional exception uses PE.
* Reserve LiteLLM internal load balancer IPs `10.250.0.10` (shared),
  `10.250.0.12` (dedicated), `10.250.0.13` (delegated user). Optional FastMCP
  internal load balancer uses `10.250.0.11`; platform must create it for hosted
  agent reachability. Set source ranges to the hosted-agent subnet when exposing
  FastMCP. Static addresses are contracts, not separately allocated Azure NICs.
* APIM is Standard v2 with public client ingress and private outbound integration.
  Backend is **HTTPS 443**, not cleartext. For the explicitly approved local demo
  certificate, set `allow_demo_self_signed_backend=true`; this disables only backend
  chain/name validation. Default false requires a trusted matching certificate.
  `profiles={}` publishes no APIs by default. Explicit profiles publish only
  chat/Responses/models, Blob MCP and hosted/prompt A2A routes; administration
  paths are denied. Every profile validates tenant/audiences and requires
  `x-litellm-api-key`. Delegated profiles additionally require `access_as_user`.
  Authorization passes through unchanged. Live paths are `ai-shared-service`,
  `ai-dedicated-service`, `ai-delegated-user`. The first two explicitly opt in
  to the management-audience **lab-only** flag; the delegated route uses the
  external gateway app GUID audience, never the management audience.
* AKS uses one `Standard_D4s_v7` node, Free control-plane tier, Azure CNI overlay,
  workload identity and Azure RBAC. Its control plane is publicly reachable with
  Entra authentication (local accounts disabled); services remain private.
* Federations support `litellm`, `fastmcp`, `blob-seed` service accounts in
  `gateway-shared`, `gateway-dedicated`, `gateway-user`. Blob-seed has its own identity.
  FastMCP has Blob Data Reader and the seed job Blob Data Contributor, both scoped
  only to the private `demo-data` container. Shared keys/public Blob access are off.
  `gateway-dedicated:litellm` uses a distinct `litellm-dedicated` identity;
  shared/user LiteLLM use `litellm`. FastMCP's Blob reader remains shared across
  overlays. This provides a demonstrably distinct dedicated caller identity, not
  a claim of per-client infrastructure or storage isolation.

## Data, credentials, bootstrap

Managed PostgreSQL Flexible Server 16 uses B1ms/32 GiB with seven-day backups.
It is a demo-sized burstable server, not HA. Password authentication is intentional;
there is no unsupported claim of automatic Entra database token renewal.
`sslmode=require` is part of the stored connection URL.
The three platform databases are `litellm_shared`, `litellm_dedicated`,
`litellm_user`. Their URLs are private vault secrets `database-url-shared`,
`database-url-dedicated`, `database-url-user`. A base `litellm` database remains
available for standalone tests.
The demo URLs share the generated server administrator login; separate databases
are not a claim of per-profile database principal isolation.

Private Key Vault holds `postgres-password`, `database-url`, `litellm-master-key`.
Terraform generates passwords and writes secrets through the Azure management
plane, so the operator does not need public vault access. Secret consumers need
private network connectivity plus Key Vault Secrets User RBAC. Supply the LiteLLM
identity and/or AKS CSI identity as `secret_reader_principal_ids`; do not log secret
values. Platform materializes `DATABASE_URL` and `LITELLM_MASTER_KEY` per namespace
using CSI or a private-network bootstrap. Kubernetes TLS Secrets remain platform-owned.
For explicitly approved local bootstrap only, sensitive Terraform output
`runtime_secrets` contains `postgres_password`, `database_urls` (keys `shared`,
`dedicated`, `user`) and `litellm_master_key`. Capture `terraform output -json
runtime_secrets` directly into the bootstrap process, never terminal/log output.

`bootstrap_acr_id` is optional and defaults to null in both AKS and Foundry roots.
The existing `fsalit1120acr.azurecr.io` registry was used explicitly as a temporary
**build service** during validation, then images were imported into the new
registry. The new-runtime grants on the old registry were removed afterward;
no old-demo identity, image, networking or resource lifecycle is managed here.
Hosted-agent subnet Internet deny means public ACR access is not an egress guarantee.
The Foundry root
creates new Premium ACR `falg1130acr`, public access disabled, private registry
endpoint/DNS, trusted Azure-service bypass and AcrPull for the account/project
and optionally the new AKS kubelet. Import the bootstrap images into this new
registry through ARM before publication; hosted runtimes use private DNS/pull.
AKS has normal managed outbound connectivity.
Runtime images use only `falg1130acr.azurecr.io`; its kubelet AcrPull grant is
Terraform-owned and a real private-image pull from the new AKS succeeded.
Native azd's existing-registry template computes its project AcrPull assignment
as ARM `guid(registryId, projectPrincipalId, roleDefinitionId)`. Supply
`native_project_acr_assignment_name` to match that name; the live GUID is
`0883e6c8-310e-505f-970c-b0867a34bde5`. This resolves `RoleAssignmentExists`
without abandoning permission ownership or deleting unrelated grants.
Terraform remains the source of truth for this shared grant.

Foundry creates a private AIServices account, project, hosted-agent capability host,
network injection and a `gpt-4o-mini` GlobalStandard deployment with
`model_capacity=10` by default (explicit quota allocation, not request count).
The initial capacity-1 deployment reported ARM limits of 10 requests/minute and
1,000 tokens/minute, too small for repeated multi-protocol educational tests.
The capacity-10 allocation was applied using a saved plan verified to contain
exactly one in-place model update and no role/network/APIM changes. ARM reported
Succeeded with **100 RPM / 10,000 TPM** afterward. Read the deployment's actual
`properties.rateLimits` rather than assuming a universal conversion.
Run full consumer profiles sequentially; higher capacity doesn't fix auth errors,
replace proper 429 handling, or guarantee every request completes.
This throughput allocation is not evidence that throttling caused a particular
gateway 500; correlate APIM backend transport traces with actual application
arrival/logs before attributing an error to model quota.
If quota
rejects it, first retry with `deploy_model=false` to establish the private account;
then explicitly document any existing-private-model fallback and grant only the
new runtime principals. No fallback is silently selected.
After deploying a hosted agent, supply its measured instance principal in
`hosted_agent_principal_ids`; the model-account OpenAI User grant must target the
runtime instance identity, not just the project identity. The live instance is
`0d7d408d-7a77-4fe6-ab2f-1a7776d955ab`. `additional_model_principal_ids`
supports the dedicated LiteLLM runtime.

The laptop cannot directly call private endpoints. Use an authenticated operator
inside AKS/VNet (or a tightly scoped temporary port-forward proxy) for data-plane
tests and agent publication. Terraform validation and ARM success alone do not
prove private DNS, TLS, database connectivity, or complete application routing.

Delegated-user validation may explicitly reference the existing, pre-consented
preview-lab applications (no mutation of old registrations/keys):
gateway `96fe51d5-8fa8-41f8-a212-0415fddf89c1`, MCP
`b55df40b-aea5-48ef-9770-1075e95b47b7`, public client
`2d78240d-1142-4e2a-bd66-da5120e280fb`. These are external validation
dependencies, not Terraform-owned identities. The new project grants the operator
Foundry User and Foundry Agent Consumer access for publication and delegated calls.
New installations should provision their own app registrations and consent
through the repository's Entra lifecycle tooling.

### Hosted inference authorization evidence

The runtime OpenAI User assignment was created at `2026-11-30T12:02:27Z` for
agent ServiceIdentity `0d7d408d-7a77-4fe6-ab2f-1a7776d955ab`; the role's
`OpenAI/responses/*` action covers account-level v1 Responses. Assignment
existence alone is **not** evidence that hosted inference works.

An actual AKS workload-identity probe received HTTP 200 from `/openai/v1/responses`
on the new account's `openai`, `services.ai` and `cognitiveservices` private hosts,
using both supported cognitive-services and AI audiences. Direct native hosted
A2A initially returned an inner 401 `Principal does not have access to
API/Operation` more than ten minutes after the runtime grant, but a bounded retry
passed at `2026-11-30T12:15:41Z`: task
`6cff6303-0a43-4deb-ac7a-5b5f1aa61186` completed with exact artifact
`INFRA_HOSTED_OK`. Native hosted Responses subsequently returned HTTP 200,
`status=completed`, exact assistant marker `INFRA_HOSTED_RESPONSES_OK`, and
`agent_reference.name=demo-hosted`, version 1. Its protocol endpoint requires
`api-version=2025-11-15-preview`.

The root also explicitly grants the project managed identity **Foundry User at
account scope**, the documented project-backed inference prerequisite; it was
missing from the initial OpenAI-only project grant. See Microsoft's
[hosted-agent permissions reference](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-permissions#foundry-account-setup)
and [token-service contract](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-token-service).
The project prerequisite was assigned at `12:13:47Z`; these observations don't
isolate its effect from delayed propagation of the runtime's earlier grant.
No broader hosted-runtime role, endpoint change, or firewall exception was used.

**Caller/async qualification:** the success above is not general end-to-end
acceptance. A subsequent identical-body comparison using explicit
`WorkloadIdentityCredential` showed gateway MI → hosted A2A inner 401,
operator → completed exact `PAIRED_NATIVE_OK`, gateway MI repeat → inner 401.
The gateway token claims were verified as OID
`17776650-5049-4189-a64e-a1e3d863c14d`, app ID
`f9d66bdb-40f8-47a5-8cec-399e5ffd6b21`, audience `https://ai.azure.com`.
True async native calls (`returnImmediately=true`, followed by `GetTask`) failed
for both operator task `bd932c8d-d467-46fe-a790-5fb349e471e8` and gateway task
`1659779b-1b05-44d9-93b7-91e7626f45f1`: submitted → failed with no artifacts.
The blocking operator pass must not be used as evidence that async works.

An independent project Responses comparison returned gateway 403 versus operator
200. The root therefore adds a narrow custom `project-responses` role containing
only `Microsoft.CognitiveServices/accounts/AIServices/responses/*`, assigned to
shared/dedicated gateway MIs at project scope (not broad Foundry User). The shared
assignment was created at `12:23:37Z`. This addresses a measured missing API
permission; it isn't yet proven to resolve hosted background credential context.
Further investigation needs safe hosted-token claims and model-call errors from
inside blocking versus background handlers; never log tokens or identity headers.

Project `/openai/v1/responses` must **not** receive an `api-version` query
(it returns 400); the native hosted protocol endpoint **requires** that query.

The earlier caller/async failures subsequently converged in fresh native tests:
explicit gateway workload-identity blocking completed at `12:25:32Z`, task
`e951e0c8-e6b1-432e-96fc-cbfca9acfabe`, exact `HOSTED_NARROW_ROLE_OK`.
Actual async submission **and GetTask polling** then completed for both operator
task `d9be07ed-b900-4a90-9bf1-dd5882a41271` at `12:26:11Z` and explicit
gateway-MI task `04f9d3ed-b7f8-49ee-a25a-f8b43365fc8f` at `12:26:21Z`.
Both transitioned submitted → completed and returned exact artifact
`TRUE_ASYNC_RECHECK_OK`. These are native protocol results; repeat APIM integration
tests separately. The measured project Responses 403 is a distinct check and
must not be labeled resolved merely because native hosted async succeeded.

On the initial concurrent Foundry apply, Azure rejected PE creation because a
project update temporarily put the parent account into `Accepted`. The root now
orders the project after the account/model/private endpoint module; the subsequent
apply succeeded. AKS DNS tests confirmed services/OpenAI/ACR resolve to private
`10.250.4.x` addresses. All five roots pass `terraform validate`.
Network, AKS, data and Foundry also produce zero-change convergence plans. APIM's
provider reads Azure-normalized raw XML (tabs/attribute quote normalization), so
its plan can show formatting-only policy updates; policy changes are deliberately
not ignored. Live checks verified anonymous requests are 401, management tokens
cannot enter the delegated API, and authenticated administration paths are 403.
An ephemeral AKS SQL probe connected to all three managed databases using the
generated URLs; `pg_stat_ssl` returned `true` for shared/dedicated/user. Probe
credentials were passed in memory through stdin to a temporary Kubernetes Secret;
the entire validation namespace was deleted afterward. No password was printed.
