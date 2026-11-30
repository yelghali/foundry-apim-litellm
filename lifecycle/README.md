# Phase 4: registration and permissions, after deployment

This directory does not create VNets, AKS, Foundry, PostgreSQL or images.
All inputs describe resources already deployed in phases 1–3.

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

## 4. Issue a consumer key

Use the private admin tunnel, never the public APIM route:

```powershell
kubectl -n gateway-shared port-forward --address=127.0.0.1 service/litellm 5440:443
```

In another terminal, load the administrative key from its approved secret
source into `LITELLM_ADMIN_KEY` without printing it. Then:

```powershell
python -m lifecycle.issue_consumer_key --admin-url https://localhost:5440 `
  --certificate .local\tls\gateway-shared\tls.crt `
  --output .local\consumer\key.txt
```

The script obtains the actual registered agent/MCP IDs, restricts permissions,
refuses missing registrations, and never prints the generated key. It sets an
owner-only file ACL on Windows (revoking the new key if protection fails).
Use the matching namespace, certificate and key for the dedicated/user profiles.
Do not send that admin key
to APIM or use it as an example consumer key.

The UI's **Needs Setup** badge reflects its per-agent JWT/key-association
metadata, not necessarily native virtual-key object permissions or a failed
Foundry request. Test the runtime path rather than changing credentials to
make the badge green.

## 5. Optional delegated-user identity setup

`python -m lifecycle.entra_setup --help` exposes explicit Graph provisioning,
consent and interactive login steps. These happen after the platform exists.
They require app-registration ownership/Graph permissions and may require a
tenant administrator. Subscription Owner is not tenant consent.

The confidential OBO app requires a credential. For the validated bootstrap,
the operator supplies an owner-protected credential file to the explicit
post-infrastructure secret step; the credential is materialized into the
selected Kubernetes Secret, not committed YAML. Obtain it through your
approved Key Vault/private operator path. Native workload identity for
Azure backend calls does not make this confidential-client flow secretless.
Cached users are encrypted
with the OS persistence provider and must never be replaced silently by an
operator or service identity when login/exchange fails.
