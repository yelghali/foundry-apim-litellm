# Phase 3: prepare Foundry IQ and deploy agents with azd

Terraform owns the Foundry account/project/model/registry/networking.
This project **references that existing project** and deploys agent versions.
Do not run `azd up` or `azd down` as an infrastructure shortcut.

## Required Foundry IQ preparation

The project-level `predeploy` hook in [azure.yaml](azure.yaml) runs
[`Initialize-FoundryIQ.ps1`](hooks/Initialize-FoundryIQ.ps1) before
`azd deploy`. It uses this repository's `.venv` and exported Terraform
contract to seed the IQ sample documents, prepare the Search indexing pipeline,
and ensure the real knowledge source/KB is usable. It does not create Azure
infrastructure or silently fall back to direct Blob reads.

The shared platform must already be Ready for the private operator network
hop. Install the documented dependencies and keep the required private
connectivity/RBAC available. A failed IQ preparation stops deployment.
You can run the exact same declared hook independently from the repo root:

```powershell
azd -C agents hooks run predeploy
```

This is the standard demo lifecycle, not an optional command or feature flag.
The [IQ guide](../workshop.md#query-foundry-iq) explains the index, KB, identity boundaries,
registration and separate consumer.

## Build a new hosted image

Run from the repository root after the platform guide has created your new
temporary build registry. Do not copy a previous demo's image. Use the same
new builder and private runtime registry as the platform image flow:

```powershell
$infra = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$identity = Get-Content .local\identity.json -Raw | ConvertFrom-Json
$buildRegistry = "<new-build-registry-name-from-platform-step>"
$buildRegistryId = az acr show --name $buildRegistry --query id -o tsv
$runtimeRegistry = ($infra.foundry.registry_login_server -split '\.')[0]
$tag = "demo-v1"

Push-Location agents\hosted
try {
  az acr build --registry $buildRegistry --image "demo-hosted:$tag" --file Dockerfile .
  if ($LASTEXITCODE -ne 0) { throw "Hosted image build failed" }
} finally { Pop-Location }
az acr import --name $runtimeRegistry --registry $buildRegistryId `
  --source "demo-hosted:$tag" --image "demo-hosted:$tag"
if ($LASTEXITCODE -ne 0) { throw "Hosted image import failed" }
```

Changing directory is intentional: native ACR CLI resolves `--file` from
the current directory, not just from the supplied source context. This context
contains only hosted source, requirements and its Dockerfile.

## Bind azd to the Terraform project

Continue from the repository root, then explicitly enter this directory.
Keep the Python environment activated for the later SDK publication step.
Use the actual contract outputs, not identifiers copied from a test receipt:

```powershell
Set-Location agents
azd env new demo
azd env set AZURE_SUBSCRIPTION_ID $subscription
azd env set AZURE_LOCATION eastus2
azd env set FOUNDRY_PROJECT_ENDPOINT $infra.foundry.project_endpoint
azd env set AZURE_AI_PROJECT_ID $infra.foundry.project_id
azd env set AZURE_RESOURCE_GROUP ($infra.foundry.account_id -split '/')[4]
azd env set AZURE_CONTAINER_REGISTRY_ENDPOINT $infra.foundry.registry_login_server
azd env set AZURE_CONTAINER_REGISTRY_RESOURCE_ID $infra.foundry.registry_id
azd env set HOSTED_AGENT_IMAGE "$($infra.foundry.registry_login_server)/demo-hosted:$tag"
azd env set MODEL_ENDPOINT $infra.foundry.model_endpoint
azd env set MODEL_DEPLOYMENT $infra.foundry.model_deployment
azd env set PRIVATE_MCP_URL "http://$($infra.network.fastmcp_private_ip):8000/mcp"
azd env set MCP_TOKEN_SCOPE "api://$($identity.mcp.app_id)/.default"
$env:AZD_ALPHA_ENABLE_AGENTS_A2A = "true"
azd ai agent doctor --local-only
azd provision --preview
# The existing-project Foundry provider performs the native azd binding handshake.
# Review that it references the existing Terraform project; no project/model declarations.
azd provision
azd deploy hosted --preview
azd deploy hosted
azd deploy prompt
Set-Location ..
```

Use the region chosen for the Terraform Foundry project if it differs from
East US 2. Run the azd calls through your private operator connection as
documented in [private operator access](../docs/private-operator.md); their
private HTTPS/TLS connection must work before agent deployment.

`azure.yaml` visibly declares both implemented hosted container protocols.
The image must be built and imported into the Terraform-owned private ACR
before deployment, and Foundry's image-pull identity needs read permissions.
Build context: `agents/hosted`, Dockerfile `agents/hosted/Dockerfile`.
Use an in-network operator/runner when the project disables public access.

The manifest uses native `docker.imagePassthrough: true`. That is essential
for this prebuilt private-image flow: it skips local build, pull, tag and push.
`--from-package` alone still attempted to tag a nonexistent local image in
the tested CLI. The validated toolchain is azd `1.39.1`, agent extension `1.2.0`
and project extension `1.1.1`; earlier versions are not claimed equivalent.
Do not set both `project` and `image` on the hosted service.

Use the compatible azd on `PATH` as well as invoking it directly: the extension's
`AzureDeveloperCLICredential` launches a child `azd auth token`. In the fresh
deployment, an older global binary caused a misleading authentication failure
until the portable 1.39.1 directory was prepended to the command's `PATH`.
If subscription/user metadata is stale, authenticate normally in the actual
tenant rather than substituting another resource audience.
The installed agent extension supports deployment preview for **hosted** agents
only; the prompt manifest was validated by local doctor and deployed with the
documented non-preview command.

If endpoint/card publication is not performed by the installed extension,
use the explicit native command `azd ai agent endpoint update hosted`.
If prompt endpoint publication is not supported there, the separately
documented lifecycle publication command configures it after deployment.
The declared IQ `predeploy` data-plane preparation is separate from native
Foundry agent publication; it does not provision infrastructure.

The explicit `infra.provider: microsoft.foundry` selects azd's Foundry provider,
not an implicit Bicep template. The project service has an existing `endpoint`
and no model/network resource declarations. Terraform remains the infrastructure
owner. `AZURE_AI_PROJECT_ID` must identify that same endpoint; a guessed or
mismatched ID fails validation. Some azd versions still check for a running
Docker/Podman daemon even with a prebuilt image; record/test the installed
tool versions rather than bypassing that prerequisite.

Agent invocation permissions and agent runtime permissions are different.
After publication, inspect the hosted instance identity and grant it model
inference plus the narrow MCP caller allowlist, then register the endpoint
with LiteLLM in phase 4.
The [runtime authorization commands](../lifecycle/README.md#3-runtime-identity-and-tool-permission)
show the exact azd metadata fields, Terraform input and local MCP edit points.

`MCP_TOKEN_SCOPE` must target the **same resource app** trusted by the private
FastMCP deployment, for example `api://<MCP-app-id>/.default`. The audience in
the resulting v2 token can be the app ID GUID rather than that App ID URI;
configure FastMCP's exact expected audience accordingly. An ARM token is not
interchangeable with a token for the MCP resource. The live hosted MCP probe
initially failed with `InvalidAudienceError` until this azd environment value
was corrected and the hosted agent redeployed. No client secret or broader
MCP audience allowlist was needed.

The hosted code exposes `/mcp-read gateway-check.txt` as an explicit tool
diagnostic and `/network-check` as a fixed HTTPS probe. The prompt agent is
model-only. Neither claims automatic user delegation into downstream tools.
