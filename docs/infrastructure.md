# Infrastructure

Five independent Terraform roots create new resources; no existing demo state,
registry, application registration or identity is required. Terraform manages
infrastructure, not application images, Kubernetes manifests or agent publication.

## Prerequisites

Use Terraform >=1.9, Azure CLI authentication and a subscription with the required
resource providers registered. The operator needs resource creation and role
assignment permissions. Foundry hosted-agent preview must be enabled in the chosen
region. Check regional model quota, AKS VM quota and PostgreSQL availability before
applying. Resource names must be globally available where required.
`kubectl` and `kubelogin` are needed for runtime/operator validation.
Before applying Terraform, create the new Entra applications using the native
lifecycle's applications-only mode (see the [main tutorial](../README.md)).
Record the gateway application's token audience for APIM. Application creation
needs neither a Foundry project nor Key Vault nor a client secret.

```powershell
az login --tenant '<tenant-guid>'
az account set --subscription '<subscription-guid>'
```

The roots deliberately disable automatic provider registration. If needed, a
subscription administrator can register these providers before applying:

```powershell
foreach ($provider in @(
  'Microsoft.Network', 'Microsoft.ContainerService', 'Microsoft.Compute',
  'Microsoft.ManagedIdentity', 'Microsoft.Storage', 'Microsoft.KeyVault',
  'Microsoft.DBforPostgreSQL', 'Microsoft.CognitiveServices',
  'Microsoft.ContainerRegistry', 'Microsoft.ApiManagement', 'Microsoft.App',
  'Microsoft.Web', 'Microsoft.Search', 'Microsoft.OperationalInsights',
  'Microsoft.Insights'
)) { az provider register --namespace $provider --wait }
```

APIM Standard v2's delegated outbound subnet also requires `Microsoft.Web`;
registering only `Microsoft.ApiManagement` is insufficient.

On the tested internal subscription, AKS's public-IP creation additionally failed
with `SubscriptionNotRegisteredForFeature` naming
`Microsoft.Network/AllowBringYourOwnPublicIpAddress`. If the actual operation
reports that prerequisite, an authorized subscription operator can register it:

```powershell
az feature register --namespace Microsoft.Network --name AllowBringYourOwnPublicIpAddress
az feature show --namespace Microsoft.Network --name AllowBringYourOwnPublicIpAddress --query properties.state -o tsv
# Wait for Registered, then propagate it:
az provider register --namespace Microsoft.Network --wait
```

Do not delete an existing cluster merely because the Terraform create poll timed
out. Inspect `az aks operation show-latest`, fix the reported prerequisite and
reconcile the existing resource. In this deployment a no-configuration-change
ARM reconciliation recovered it after the feature was registered. The recovered
resource was imported into its original Terraform state before completing the
remaining federation/RBAC resources.

Create a Git-ignored `.local` directory at the repository root and restrict its ACL
to the operator and SYSTEM. Local state and bootstrap exports contain credentials;
never print, commit or upload them. Each root has a separate local backend at
`.local/<root>.tfstate`. For a team, migrate each root to a protected remote backend
before concurrent use. Never reuse another deployment's state or import its resources.

All roots accept `subscription_id`, `tenant_id`, `name` (a fresh globally unique
prefix) and `location` (default `eastus2`). Keep these consistent across roots.
Write one `.local/<root>.tfvars.json` per root using explicit contract outputs.

```powershell
terraform -chdir=infra\network init -input=false
terraform -chdir=infra\network validate
terraform -chdir=infra\network apply '-var-file=..\..\.local\network.tfvars.json'
terraform -chdir=infra\network output -json contract
```

Repeat with each root below. No root reads sibling Terraform state.

| Order | Root | Additional inputs |
|---|---|---|
| 1 | `network` | None |
| 2 | `aks` | Network `subnet_ids.aks`, operator Entra object ID |
| 3 | `data` | Endpoint subnet; PostgreSQL, vault and Blob DNS zone IDs; AKS secret-reader principals; FastMCP Blob-reader and blob-seed principal IDs |
| 3 | `foundry` | Endpoint and agent subnets; three Foundry DNS zone IDs; registry DNS zone ID; operator and LiteLLM principals; optional dedicated LiteLLM and kubelet principals |
| 2+ | `apim` | APIM subnet, publisher email, reserved LiteLLM address; explicit profiles/audiences |

Data and Foundry can run concurrently after AKS. APIM can run after network.
Canonical handoff keys include `data.key_vault_uri`, `foundry.account_id`,
`foundry.project_id`, `foundry.project_endpoint`, `foundry.model_endpoint`,
`foundry.model_deployment`, `foundry.registry_id`, `foundry.registry_login_server`,
`network.fastmcp_private_ip`, `network.foundry_subnet_cidr`,
`network.apim_subnet_cidr`, `aks.name` and
`aks.resource_group_name`. No ACR/resource-group alias keys are required.
Use `terraform output -json contract` for nonsecret handoffs. After all roots are
applied, `pwsh -File infra\export-contract.ps1` assembles their contracts into
`.local/infrastructure.json` with restricted directory permissions. Add
`-IncludeRuntimeSecrets` only for local runtime bootstrap; the resulting file
contains passwords under `runtime_secrets` and must remain private.
For a staged handoff while another root is still provisioning, `-AllowPartial`
exports available contracts and marks unavailable roots `pending-or-failed` in
`deployment_status`. Inspect apply outcomes; a contract is not a drift or runtime
acceptance check. Re-export without this switch after all applies succeed.
Capture data's sensitive
`runtime_secrets` output directly into a private bootstrap process/file, never a
terminal or log. It contains `database_urls` (`shared`, `dedicated`, `user`),
`postgres_password` and `litellm_master_key`. Obtain a fresh kubeconfig with
`az aks get-credentials --resource-group <name>-aks --name <name>-aks --file .local\kubeconfig`.
Use Entra/kubelogin authentication; local AKS accounts are disabled.

### Creating the variable files from fresh outputs

Run these blocks from the repository root in PowerShell 7. Replace the three
subscription/tenant/prefix placeholders; do not copy any previous deployment's
variable files. `Write-Vars` writes only to the private `.local` directory.

```powershell
New-Item -ItemType Directory -Force .local | Out-Null
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
icacls .local /inheritance:r /grant:r "${identity}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F'
$common = @{
  subscription_id = '<subscription-guid>'
  tenant_id = '<tenant-guid>'
  name = '<new-unique-prefix>'
  location = 'eastus2'
}
$operator = az ad signed-in-user show --query id -o tsv
function Write-Vars($root, $extra) {
  $vars = $common.Clone()
  foreach ($key in $extra.Keys) { $vars[$key] = $extra[$key] }
  $vars | ConvertTo-Json -Depth 20 | Set-Content ".local\$root.tfvars.json"
}
Write-Vars network @{}
# Initialize/apply network using the commands above before continuing.
$network = terraform -chdir=infra\network output -json contract | ConvertFrom-Json
Write-Vars aks @{
  aks_subnet_id = $network.subnet_ids.aks
  operator_object_id = $operator
}
Write-Vars apim @{
  apim_subnet_id = $network.subnet_ids.apim
  publisher_email = '<your-email>'
  litellm_private_ip = $network.litellm_private_ip
}
# Initialize/apply AKS and APIM. APIM has no APIs until profiles are supplied.
$aks = terraform -chdir=infra\aks output -json contract | ConvertFrom-Json
$dns = $network.private_dns_zone_ids
Write-Vars data @{
  operator_object_id = $operator
  postgres_location = 'centralus'
  postgres_subnet_id = $null
  endpoint_subnet_id = $network.subnet_ids.endpoints
  postgres_dns_zone_id = $dns.'privatelink.postgres.database.azure.com'
  vault_dns_zone_id = $dns.'privatelink.vaultcore.azure.net'
  blob_dns_zone_id = $dns.'privatelink.blob.core.windows.net'
  secret_reader_principal_ids = @(
    $aks.identities.litellm.principal_id
    $aks.identities.'litellm-dedicated'.principal_id
    $aks.secrets_provider_principal_id
  )
  blob_reader_principal_id = $aks.identities.fastmcp.principal_id
  blob_seed_principal_id = $aks.identities.'blob-seed'.principal_id
}
Write-Vars foundry @{
  endpoint_subnet_id = $network.subnet_ids.endpoints
  agent_subnet_id = $network.subnet_ids.agents
  private_dns_zone_ids = @(
    $dns.'privatelink.cognitiveservices.azure.com'
    $dns.'privatelink.services.ai.azure.com'
    $dns.'privatelink.openai.azure.com'
  )
  registry_dns_zone_id = $dns.'privatelink.azurecr.io'
  operator_object_id = $operator
  litellm_principal_id = $aks.identities.litellm.principal_id
  additional_model_principal_ids = @($aks.identities.'litellm-dedicated'.principal_id)
  aks_kubelet_principal_id = $aks.kubelet_principal_id
  log_analytics_workspace_id = $aks.log_analytics_workspace_id
  model_name = 'gpt-4.1-mini'
  model_version = '2025-04-14'
  model_capacity = 10
}
# Initialize/apply data and Foundry, then export the contract.
pwsh -File infra\export-contract.ps1
az aks get-credentials --resource-group $aks.resource_group_name --name $aks.name --file .local\kubeconfig
kubelogin convert-kubeconfig --login azurecli --kubeconfig .local\kubeconfig
kubectl --kubeconfig .local\kubeconfig get nodes
kubectl --kubeconfig .local\kubeconfig apply -f infra\aks\container-azm-ms-agentconfig.yaml
```

For new deployments, verify model availability and quota in the selected region.
On 2026-12-09 Azure rejected new `gpt-4o-mini` / `2024-07-18` deployments with
`ServiceModelDeprecating`. The example above selects the catalog-listed
`gpt-4.1-mini` version explicitly. The root's older defaults remain unchanged
to avoid unintentionally replacing an existing lab's model. `model_name` and
`model_version` must be chosen together; changing the deployment name requires
reviewing the Terraform plan and updating consumers from the exported contract.

The AKS root now owns the audit Log Analytics workspace and managed-identity
Azure Monitor collection resources. Pass its exact
`contract.log_analytics_workspace_id` to the Foundry root as shown above;
do not confuse the workspace ARM ID with its customer/query GUID.
Foundry diagnostics use the same explicit destination. See
[logging deployment, privacy and verified queries](../scenarios/log-correlation/README.md).
The collector ConfigMap belongs in `kube-system`, outside namespace-transformed
profile overlays. The DCR's strict audit-only ingestion transform is the sink
boundary during initial AKS bootstrap; this ConfigMap adds collection-side
defense after the cluster is reachable.

Using those **new** applications-only registrations, configure APIM
with the gateway's actual token audience, not ARM or an old application GUID.
For v2 tokens, `aud` is the gateway application GUID even when a managed identity
requests scope `api://<gateway-app-guid>/.default`. Both service and delegated
profiles use this same gateway audience; only delegated profiles require `scp`.
Delegated consent and explicit credential storage are separate lifecycle steps.

To publish the profiles (or update a deliberately unpublished initial APIM):

```powershell
$apim = Get-Content .local\apim.tfvars.json -Raw | ConvertFrom-Json -AsHashtable
$apim.profiles = @{}
$apim.allow_lab_management_audience = $false
$gatewayAudience = '<new-gateway-app-guid-for-v2-tokens>'
foreach ($profile in 'shared', 'dedicated', 'user') {
  $apim.profiles[$profile] = @{
    path = @{shared='ai-shared-service';dedicated='ai-dedicated-service';user='ai-delegated-user'}[$profile]
    backend_ip = $network.litellm_private_ips.$profile
    audiences = @($gatewayAudience)
    delegated_user = ($profile -eq 'user')
  }
}
$apim | ConvertTo-Json -Depth 20 | Set-Content .local\apim.tfvars.json
terraform -chdir=infra\apim apply '-var-file=..\..\.local\apim.tfvars.json'
pwsh -File infra\export-contract.ps1
```

## Network and authorization

Exactly two customer VNets are created: backend `10.250.0.0/16` and APIM
`10.251.0.0/16`, peered bidirectionally. Backend subnets are AKS
`10.250.0.0/22`, private endpoints `10.250.4.0/24`, reserved delegated PostgreSQL
`10.250.5.0/24`, and hosted agents `10.250.8.0/24`. The hosted-agent subnet is
delegated to `Microsoft.App/environments` and denies Internet egress. APIM's
`10.251.0.0/24` subnet is delegated to `Microsoft.Web/serverFarms`.

Private DNS zones for Foundry (services.ai, OpenAI and cognitive services),
PostgreSQL, vault, Blob and ACR are linked to both VNets. Foundry, Premium ACR,
vault and Blob use native private endpoints and disable public access. ACR admin
authentication, storage shared keys and public Blob containers are disabled.
AKS has normal outbound connectivity and a public, Entra-authenticated control
plane; application load balancers remain internal.

PostgreSQL defaults to Central US with a private endpoint in the East US 2 backend
VNet (`postgres_subnet_id=null`). This is a supported cross-region Private Link
configuration and does not create a third VNet. Check current subscription
capabilities rather than assuming East US 2 is available. For same-region delegated
networking, explicitly supply a suitable subnet **and matching delegated PostgreSQL
private DNS zone**; the network root's `privatelink.postgres.database.azure.com`
zone is intended for Private Link, not delegated integration.

Reserved LiteLLM internal addresses are `10.250.0.10` (shared), `.12` (dedicated),
and `.13` (user). FastMCP uses `.11`; platform manifests must actually create
these services. Reservations are contract values, not allocated NICs.
The optional static browser demo uses the separate `demo_private_ip` contract
value `.14`. APIM publishes `/demo/` only when its `demo_private_ip` input is
explicitly supplied. It serves static assets, not an alternate AI proxy.
For local browser development, `browser_origins` accepts only explicit origins;
when enabled, APIM's own default origin is included as well. This prevents
same-origin POSTs being terminated by an unmatched CORS policy. Custom domains
must be added explicitly; no wildcard browser origin is accepted.

APIM Standard v2 exposes public HTTPS ingress with private outbound integration.
`profiles={}` creates no APIs and no caller audience is silently selected.
The exact root inputs are `profiles.<profile>.audiences` and
`profiles.<profile>.delegated_user`. Set the gateway API audience explicitly for
**all** profiles. App-only managed-identity tokens normally have no `scp`;
delegated profiles additionally require `access_as_user`. ARM tokens are wrong
audience tokens and should be rejected on service routes too.
`allow_lab_management_audience` defaults to false. Its true setting is retained
only as an explicit legacy-lab escape hatch, not a recommended deployment path;
delegated routes never permit management audiences.
Administration paths are denied and published routes require `x-litellm-api-key`.
Backend HTTPS certificate validation stays enabled unless
`allow_demo_self_signed_backend=true` is explicitly selected for a local lab.

AKS creates fresh user-assigned runtime identities and service-account federation
for `gateway-shared`, `gateway-dedicated`, and `gateway-user`.
Dedicated LiteLLM has its own identity. FastMCP's Blob Data Reader and the seed
job's Blob Data Contributor grants are scoped to the new `demo-data` container.

## Data, inference and publication

PostgreSQL 16 is B1ms/32 GiB with seven-day backups, not HA. The three
`litellm_<profile>` databases share a generated administrator login; this is not
per-profile database-principal isolation. URLs require TLS (`sslmode=require`).
Vault secrets are bootstrapped through ARM, so Terraform does not require public
vault access. Runtime secret consumers still require private connectivity and RBAC.
`data.key_vault_uri` is the canonical vault URI contract field. Supply
`operator_object_id` to data for the vault-scoped Key Vault Secrets Officer role
used by explicit lifecycle credential creation. That role does not provide
network access to the private vault.

Foundry creates a private AIServices account, project, hosted-agent capability host
and native network injection. The model defaults to `gpt-4o-mini`, version
`2024-07-18`, GlobalStandard capacity 10. Verify the live deployment's SKU capacity
and `properties.rateLimits`; capacity is quota allocation, not request count.
If quota is unavailable, report the failure explicitly; do not silently reuse an
old model. `deploy_model=false` creates the account without inference.

Build and publish **fresh source images** into the new private ACR. The optional
`bootstrap_acr_id` inputs default to null and are not required dependencies.
Never use an old demo image/registry as an implicit bootstrap source.
The project's AcrPull assignment defaults to ARM's deterministic
`guid(registryId, projectPrincipalId, roleDefinitionId)` algorithm, matching the
native azd existing-registry template. `native_project_acr_assignment_name`
remains an optional explicit override. Both tools must refer to the same grant.

After hosted publication, provide measured runtime instance principals through
`hosted_agent_principal_ids` and reapply Foundry. Native azd creates that hosted
runtime identity; Terraform does not precreate a separate unused agent UAMI.
Project identity grants alone do
not authorize a hosted instance to call the model. The project receives Foundry
User at account scope; shared/dedicated gateways receive the narrow project
Responses role. Allow propagation time without treating assignment existence as
proof of successful inference.

For deployments with the former unused `agent` UAMI, remove the obsolete
`agent_principal_id` tfvar and review/apply Foundry first: only
`azurerm_role_assignment.agents["agent"]` should be deleted. Then review/apply
AKS: only `azurerm_user_assigned_identity.runtime["agent"]` and its contract
entry should disappear. Preserve all measured `hosted_agent_principal_ids`;
the unused UAMI is not the native hosted runtime identity.

## Acceptance and cleanup

Run `terraform fmt -check -recursive infra`, validate all five initialized roots,
then run refreshed plans with the same tfvars. Record actual drift, not just
provisioning success. The APIM template matches Azure's tab-indented rawxml and
condition-attribute quote normalization, preventing perpetual formatting drift
without ignoring real policy changes.

From inside AKS/VNet, verify private DNS, TLS database connections, private image
pulls, Blob access and model inference. The laptop cannot directly call private
endpoints. Separately test anonymous/authenticated APIM routes and real hosted
blocking/async calls; ARM success alone proves none of these runtime paths.
Project `/openai/v1/responses` must not receive an `api-version` query; native
hosted protocol routes require their documented preview API version.

Destroy only this deployment, in reverse order: APIM, Foundry, data, AKS, network.
PostgreSQL deletion destroys data; review backups first. Vault soft deletion can
reserve its name. Never delete or modify previous demo resources to make a fresh
deployment succeed.
