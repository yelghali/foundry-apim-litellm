# Entra setup, then phase 4 registration

This directory does not create VNets, AKS, Foundry, PostgreSQL or images.
Entra application registration is an early prerequisite for platform settings.
Agent publication/registration and consumer keys are later operations.
The standard deployment also runs [Foundry IQ preparation](../workshop.md#query-foundry-iq)
through the visible azd `predeploy` hook. It owns sample ingestion and the Search
data-plane definitions, not Terraform infrastructure. Agent registration and
consumer-key issuance must preserve/grant the `foundry_iq` MCP registration
(stable server ID `foundry-iq`) as well
as the existing `blob` server.

## New Entra registrations before platform settings

Run from the root with the documented Python environment activated, after
Azure sign-in to the intended tenant. Set `$tenant`, `$subscription`, `$prefix`
as in the [clean-checkout guide](../docs/deploy-from-scratch.md).
The tenant must expose Microsoft's Azure AI resource service principal
(`https://ai.azure.com`) with its enabled delegated `user_impersonation`
permission. The helper reads that Microsoft resource; it does not create or
modify it. If it reports that prerequisite missing, an authorized tenant
administrator must initialize it before retrying. Do not substitute a customer
demo app's ID for the Microsoft resource.

For a fresh subscription, register `Microsoft.CognitiveServices` before retrying
this lookup (`az provider register --namespace Microsoft.CognitiveServices --wait`).
That registration initialized the genuine Azure AI resource service principal
in the 2026-12-09 fresh-tenant deployment. The helper still verifies its published
`https://ai.azure.com` identifier and enabled scope; provider registration does
not grant the lab's delegated consent.

```powershell
New-Item -ItemType Directory -Force .local | Out-Null
$userObjectId = az ad signed-in-user show --query id -o tsv
python -m lifecycle.entra_setup provision `
  --tenant-id $tenant --subscription-id $subscription --prefix $prefix `
  --applications-only --permitted-user-object-id $userObjectId `
  --output .local\identity.json
# Review the plan, then repeat with --apply.
```

`--applications-only` creates three **new** registrations/service principals
for this prefix: confidential gateway API (`access_as_user`), MCP resource
(`tools.read`), and a public test client. It declares the gateway's delegated
permissions to MCP and Microsoft Foundry, and the test client's permission to
the gateway. It neither creates a password nor requires private Key Vault
connectivity. No former deployment's app IDs, secrets or consent are needed.
Existing same-name registrations are reconciled; duplicate names fail explicitly.

The nonsecret receipt supplies these platform/APIM inputs:

```powershell
$identity = Get-Content .local\identity.json -Raw | ConvertFrom-Json
$gatewayAppId = $identity.gateway.app_id
$mcpAppId = $identity.mcp.app_id
# Both resource APIs request v2 tokens: the expected aud is the app ID GUID.
$gatewayAudience = $gatewayAppId
$mcpAudience = $mcpAppId
$mcpScope = "api://$mcpAppId/.default"
```

Use the gateway audience for delegated APIM validation and `OBO_INPUT_AUDIENCE`;
the MCP audience/scope go into the selected platform settings and hosted azd
environment. `OBO_ALLOWED_CLIENT_IDS` contains the public test client's app ID.
`OBO_ALLOWED_PRINCIPAL_IDS` contains the actual permitted user's object ID.
Managed identity client IDs and principal object IDs come from Terraform, not
from these app registrations.

### Choose the permitted consent path

App registration ownership does not imply tenant-wide consent permission.
For an authorized tenant administrator, preview then explicitly apply only
the three delegated grants:

```powershell
python -m lifecycle.entra_setup consent --identity .local\identity.json
python -m lifecycle.entra_setup consent --identity .local\identity.json --apply
```

Without that permission, use the app-owner **per-user consent** path instead:

```powershell
python -m lifecycle.entra_setup user-consent --identity .local\identity.json
python -m lifecycle.entra_setup user-consent --identity .local\identity.json --apply
```

That opts only these app-owned scopes into user consent and bundles the public
client/OBO permission chain. It does not change tenant policies or bypass
administrator approval. Later device login must actually obtain consent from
the intended user. If tenant policy blocks it, an authorized administrator
must approve; do not substitute a service/operator token for the user.

## Delegated credential after shared platform

First deploy shared-service LiteLLM/FastMCP as described in the
[platform guide](../docs/platform.md), using the new MCP registration above.
Then create the confidential OBO credential explicitly in the **new private
Key Vault**. Use an approved private runner; the laptop alternative below uses
the ready shared FastMCP pod solely as a Key Vault network hop with the
operator's own identity and Key Vault data-plane RBAC.

```powershell
$env:KUBECONFIG = (Resolve-Path .local\kubeconfig).Path
$contract = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$vaultUrl = $contract.data.key_vault_uri
python -m lifecycle.entra_setup credential --identity .local\identity.json `
  --key-vault-url $vaultUrl --key-vault-proxy-namespace gateway-shared `
  --output-secret-file .local\obo-client-secret
# Review, then repeat with --apply.
```

This creates (or reuses the tracked, unexpired) gateway password, stores it in
Key Vault, and optionally writes a new owner-only `.local` file for the explicit
Kubernetes secret bootstrap. Values never print. A failed vault write revokes
the newly created password. Reruns do not rotate a working credential unless
`--rotate-obo-secret` is explicitly supplied; local output files are not
silently overwritten. Remove the temporary source file after successful
delegated bootstrap; the protected Kubernetes Secret remains.

Now bootstrap/deploy the delegated profile with the **new** secret file and
receipt settings. Keep its MCP listener user-only; never add a service fallback.
Before consumer tests, authenticate the actual user:

```powershell
python -m lifecycle.entra_setup login --identity .local\identity.json `
  --token-cache .local\user-cache.bin
```

Follow the displayed device-login URL/code and consent prompts. The token cache
is encrypted by the OS; the command does not print bearer/refresh tokens.
Keep its receipt and cache together. The consumer guide explains the raw
token variables; a cached token can be obtained explicitly through
`cached_user_token` in this module without a new interactive prompt.

## 1. Publish endpoints

Hosted version/card/endpoint declaration lives in
[`agents/azure.yaml`](../agents/azure.yaml). Prefer native:

```powershell
azd -C agents ai agent endpoint show hosted
azd -C agents ai agent endpoint update hosted
```

The installed agent extension rejects `agentEndpoint` on prompt definitions.
After `azd deploy prompt`, explicitly publish its returned version:

```powershell
python -m lifecycle.publish_prompt_endpoint `
  --project-endpoint "https://<account>.services.ai.azure.com/api/projects/<project>" `
  --tenant-id "<tenant>" --version "<azd-returned-prompt-version>"

# Review the target; add --apply to perform publication.
```

This small SDK script enables A2A/Responses on an existing agent only.
Run from a private-network-connected operator; it does not bypass Foundry's
public-network-disabled policy.

## 2. Register in LiteLLM declaratively

The configuration source of truth is the committed Kubernetes registration
configuration for the selected platform overlay—not competing UI/API records.
Use these exact backend patterns:

| Consumer alias | Foundry backend |
|---|---|
| `/a2a/hosted` | `<project>/agents/demo-hosted/endpoint/protocols/a2a` |
| `/a2a/prompt` | `<project>/agents/demo-prompt/endpoint/protocols/a2a` |
| `hosted-agent-responses` | `<project>/agents/demo-hosted/endpoint/protocols/openai` |
| `prompt-agent-responses` | `<project>/agents/demo-prompt/endpoint/protocols/openai` |

A2A configuration uses `agent_card_path: agentCard/v1.0`, explicit A2A 1.0,
and native OIDC federation for service identities. Delegated-user configuration
uses the explicitly marked custom agent OBO extension. Responses auth requires
the fixed-target pre-call extension.

Inspect the final manifest and apply it with `kubectl`; roll out LiteLLM
explicitly when the mounted ConfigMap changes. ConfigMap updates alone do not
guarantee the running process reloads its registry.

## 3. Runtime identity and tool permission

The hosted agent instance identity must have model inference permission and
be an explicit allowed caller at private FastMCP. Do not assume it equals the
project identity or the LiteLLM pod identity. Read the actual published agent
metadata, grant the exact runtime identity, and inspect the resulting policy.

Keep the delegated-user MCP listener's authorization separate; adding an
app-only runtime identity there is not user OBO. Runtime permissions are
independent of the consuming application's invocation permissions.

Read only the required native azd metadata, not every environment value:

```powershell
$hostedClientId = azd -C agents env get-value AGENT_HOSTED_INSTANCE_IDENTITY_CLIENT_ID
$hostedPrincipalId = azd -C agents env get-value AGENT_HOSTED_INSTANCE_IDENTITY_PRINCIPAL_ID
```

In `.local/foundry.tfvars.json`, add the actual `$hostedPrincipalId` to
`"hosted_agent_principal_ids": ["<actual-hosted-principal-id>"]`. Preserve any
previous active version IDs. Then persist the narrow model grant with Terraform:

```powershell
terraform -chdir=infra\foundry plan -var-file=..\..\.local\foundry.tfvars.json
terraform -chdir=infra\foundry apply -var-file=..\..\.local\foundry.tfvars.json
```

The added role is Cognitive Services OpenAI User at this demo's model account,
not Subscription Contributor or project authoring access. The hosted identity
is created by Foundry; do not substitute a precreated AKS identity.

For private hosted-to-MCP access, follow
[the hosted MCP component](../docs/platform.md#optional-hosted-agent-access-to-fastmcp):
add the component and the reserved private MCP IP/Foundry subnet values to the
shared live overlay. Append `$hostedClientId` and `$hostedPrincipalId` to its
`MCP_ALLOWED_CLIENT_IDS` / `MCP_ALLOWED_PRINCIPAL_IDS` in
`.local/shared-live/settings.env`, keeping the existing LiteLLM IDs.
Reapply that overlay and restart **FastMCP** to load the new allowlist:

```powershell
kubectl --kubeconfig .local\kubeconfig apply -k .local\shared-live
kubectl --kubeconfig .local\kubeconfig -n gateway-shared rollout restart deployment/fastmcp
kubectl --kubeconfig .local\kubeconfig -n gateway-shared rollout status deployment/fastmcp --timeout=120s
```

The hosted azd `MCP_TOKEN_SCOPE` must match this MCP resource app, not the
gateway or ARM. Granting model access does not grant MCP access.

## 4. Issue a consumer key

Use the private admin tunnel, never the public APIM route:

```powershell
kubectl --kubeconfig .local\kubeconfig -n gateway-shared port-forward --address=127.0.0.1 service/litellm 5440:443
```

In another terminal, load the administrative key from its approved secret
source into `LITELLM_ADMIN_KEY` without printing it. Then:

```powershell
python -m lifecycle.issue_consumer_key --admin-url https://localhost:5440 `
  --certificate .local\tls\gateway-shared\tls.crt `
  --output .local\consumer-shared.key
```

The script obtains the actual registered agent/MCP IDs, restricts permissions,
refuses missing registrations, and never prints the generated key. It sets an
owner-only file ACL on Windows (revoking the new key if protection fails).
The mandatory MCP registrations are `blob` and `foundry_iq`. After upgrading a
running demo, issue a replacement consumer key only after both are registered;
do not assume an old Blob-only key gains IQ permission. Keep the old credential
until its replacement is tested, then revoke it through native LiteLLM key
administration. Never use an admin key to make an IQ consumer test pass.
Use the matching namespace, certificate and key for the dedicated/user profiles.
Use local output files `.local\consumer-dedicated.key` and
`.local\consumer-user.key`, respectively; the consumer commands expect these
names. The bootstrap's `--admin-key-file` output can be loaded explicitly
without printing it:

```powershell
$env:LITELLM_ADMIN_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\shared-admin-key).Path).Trim()
# Run the issuer above, then remove the variable.
Remove-Item Env:LITELLM_ADMIN_KEY
```

For dedicated/user tunnels choose another local port (for example 5441/5442)
and pass the matching `--admin-url`. A tunnel must remain running in its own
terminal while the issuer executes.
Do not send that admin key
to APIM or use it as an example consumer key.

The UI's **Needs Setup** badge reflects its per-agent JWT/key-association
metadata, not necessarily native virtual-key object permissions or a failed
Foundry request. Test the runtime path rather than changing credentials to
make the badge green.

The confidential OBO credential is materialized into a Kubernetes Secret, not
committed YAML. Backend workload identity does not make this confidential-client
flow secretless. Never replace a failed user login/exchange with another identity.
