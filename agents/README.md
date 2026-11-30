# Phase 3: deploy agents with azd

Terraform owns the Foundry account/project/model/registry/networking.
This project **references that existing project** and deploys agent versions.
Do not run `azd up` or `azd down` as an infrastructure shortcut.

Run from this directory after phase 1/2:

```powershell
azd env new demo
azd env set AZURE_SUBSCRIPTION_ID "<subscription-id>"
azd env set AZURE_LOCATION eastus2
azd env set FOUNDRY_PROJECT_ENDPOINT "<terraform-foundry-project-endpoint>"
azd env set AZURE_AI_PROJECT_ID "<terraform-foundry-project-ARM-id>"
azd env set AZURE_RESOURCE_GROUP "<terraform-foundry-resource-group>"
azd env set AZURE_CONTAINER_REGISTRY_ENDPOINT "<terraform-private-acr>.azurecr.io"
azd env set AZURE_CONTAINER_REGISTRY_RESOURCE_ID "<terraform-private-acr-ARM-id>"
azd env set HOSTED_AGENT_IMAGE "<private-acr>/demo-hosted:<tag>"
azd env set MODEL_ENDPOINT "https://<account>.openai.azure.com/"
azd env set MODEL_DEPLOYMENT gpt-4o-mini
azd env set PRIVATE_MCP_URL "http://<private-internal-mcp-ip>:8000/mcp"
azd env set MCP_TOKEN_SCOPE "<mcp-resource>/.default"
$env:AZD_ALPHA_ENABLE_AGENTS_A2A = "true"
azd ai agent doctor --local-only
azd provision --preview
# The existing-project Foundry provider performs the native azd binding handshake.
# Review that it references the existing Terraform project; no project/model declarations.
azd provision
azd deploy hosted --preview
azd deploy hosted
azd deploy prompt
```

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

If endpoint/card publication is not performed by the installed extension,
use the explicit native command `azd ai agent endpoint update hosted`.
If prompt endpoint publication is not supported there, the separately
documented lifecycle publication command configures it after deployment.
No custom provisioning hook is embedded in this project.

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
