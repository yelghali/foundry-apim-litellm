# Deploy from a clean checkout

This is the reading order for a **new deployment**, not a recipe that relies on
the previous test environment. Keep the existing environment unchanged. Choose
a new prefix, Terraform states, agent environment and app-registration names.
Azure infrastructure and model calls are billable.

## What goes where

| Step | Guide | Result / checkpoint |
|---|---|---|
| 0. Tools and sign-in | Commands below | Explicit subscription/tenant; Python dependencies installed |
| 1. Register Entra apps | [Registration](../lifecycle/README.md#new-entra-registrations-before-platform-settings) | New gateway/MCP/public-client IDs and explicit consent; no dependency on infrastructure or a running pod |
| 2. Infrastructure | [Terraform](infrastructure.md) | Five states; two VNets; AKS, PostgreSQL, private Foundry/ACR/Blob/Key Vault, required IQ/Search and APIM |
| 3. Shared/dedicated platform and IQ | [Kubernetes](platform.md) | Apply YAML, wait for the private FastMCP operator hop, seed/index IQ, then require Ready gateways |
| 4. Delegated credential/platform | [Credential and user login](../lifecycle/README.md#delegated-credential-after-shared-platform) | Credential stored in private Key Vault, user profile bootstrapped, actual user authorization |
| 5. IQ and agents | [azd](../agents/README.md) | Required `predeploy` seeds Blob, runs the indexer and prepares IQ source/KB; hosted/prompt versions and runtime permissions |
| 6. Gateway registration | [Lifecycle](../lifecycle/registration/README.md) | Explicit agent URLs registered; rolled-out gateways; restricted consumer keys |
| 7. End-to-end tests | [Workshop validation](../workshop.md#validate-and-troubleshoot) | Model, Blob/identity, indexed IQ evidence/grounded answer, both Responses endpoints, blocking and async A2A |

Entra app registration precedes infrastructure: APIM requires its own gateway
API audience, and MCP requires its resource app ID. Service callers request
`api://<gateway-app-id>/.default`; user callers request the gateway's delegated
scope. Do not send an ARM/model/MCP token as a gateway caller token.
The confidential OBO credential is a later explicit operation:
first the shared platform provides private Key Vault connectivity; then bootstrap
the delegated profile. Do not solve this dependency by copying old credentials.

## 0. Prepare tools and authenticate

Install Git, Azure CLI, Terraform, kubectl, kubelogin, Python, Docker (for the
documented image flow), and Azure Developer CLI with the Foundry extensions.
Use PowerShell 7 for the command examples. Run from the repository root unless
a guide explicitly changes directory.
The operator validation used Windows, PowerShell 7 and Python 3.12; container
images use Python 3.13.

```powershell
git clone https://github.com/yelghali/foundry-apim-litellm.git
Set-Location foundry-apim-litellm
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\Activate.ps1

$tenant = "<tenant-id>"
$subscription = "<subscription-id>"
$prefix = "<new-short-lowercase-prefix>"
az login --tenant $tenant
az account set --subscription $subscription
azd auth login --tenant-id $tenant
azd extension install azure.ai.agents
azd extension install azure.ai.projects
az version
terraform version
kubectl version --client
azd version
azd extension list
```

Use the supported tool versions stated in the agent guide. Verify your
subscription's hosted-agent preview region, model quota, AKS VM quota and
PostgreSQL regional eligibility before applying. Azure subscription permissions,
Entra app ownership and tenant consent permissions are **different** checks.
Do not assume Subscription Owner grants tenant-wide consent.

No example contains usable credentials. Keep state, local settings, TLS keys,
consumer/admin keys and encrypted token caches under ignored `.local` or
an approved private state/secret store. Never run commands that print all
environment values, Kubernetes Secrets or sensitive Terraform outputs.

## Finish each checkpoint

Follow the linked guide completely before advancing. Preview manifests and
Terraform/azd plans, then apply deliberately. Registration comes after agent
publication; a valid consumer key comes after registration. Loading a UI or
receiving a Task ID alone does not pass the end-to-end checks.
On the first deployment, IQ preparation needs only the shared FastMCP pod for
private operator connectivity, not a fully initialized LiteLLM registry.
The platform guide prepares IQ before its final gateway-readiness check.
The azd hook repeats the same idempotent preparation later; it does not depend
on a previously deployed agent.

For private data-plane operations use an approved VNet-connected runner, or
the explicitly temporary [operator connection](private-operator.md). This is
deployment connectivity, not a runtime auth adapter. Do not enable public
Foundry, PostgreSQL or runtime registry access to work around it.

## Reuse in another subscription or tenant

Replace infrastructure inputs and model/region choices, create new app
registrations and consent, build your images, and use the actual published
agent URLs. Do not copy the validation deployment's identifiers or secret
values. Each consumer example can be copied independently with its requirements;
it requires no deployment scripts, Azure SDK, token cache or Kubernetes client.

Use the [workshop validation exercise](../workshop.md#validate-and-troubleshoot)
to verify your deployment and review known limits.

## Additional scenario: document-permission-aware IQ

After the standard IQ scenario passes, follow the
[separate document-ACL scenario](foundry-iq-acl.md). It uses a different protected
index and KB, and a real delegated Search user token in addition to the normal
gateway caller credentials. It demonstrates configured index scope and native
per-document allow/deny without changing `/iq/mcp` into a user-delegated route.
No new confidential-client secret is needed for this explicit user-proof flow.

## Logging and request correlation

Follow [logging and customer correlation](../scenarios/log-correlation/README.md) for the standard
metadata-only audit stream and Azure collection. Prompt/response text is not
silently enabled: use the isolated synthetic validation fixture to verify
content capture and real provider filtering. Keep the approved metadata-only
setting on normal demo traffic unless the operator explicitly changes it.
