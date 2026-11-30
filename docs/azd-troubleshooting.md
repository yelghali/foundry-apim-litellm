# azd: tested boundaries, not hidden deployment hooks

The agent project uses **native azd**. The existing-project flow was exercised
with azd `1.39.1`, `azure.ai.agents` `1.2.0` and `azure.ai.projects` `1.1.1`.
Keep those minimums in `agents/azure.yaml` and inspect upgrades separately.

## Required existing-resource inputs

The Foundry provider needs both the data-plane endpoint and matching ARM ID:

```powershell
azd -C agents env set FOUNDRY_PROJECT_ENDPOINT "<terraform-project-endpoint>"
azd -C agents env set AZURE_AI_PROJECT_ID "<matching-project-ARM-id>"
azd -C agents env set AZURE_RESOURCE_GROUP "<existing-resource-group>"
azd -C agents env set AZURE_CONTAINER_REGISTRY_ENDPOINT "<private-acr>.azurecr.io"
azd -C agents env set AZURE_CONTAINER_REGISTRY_RESOURCE_ID "<private-acr-ARM-id>"
```

Missing registry inputs caused preview to propose another resource group/ACR.
**Do not approve that plan.** After binding the existing registry, preview
should not create another registry/project/model/network.

The explicit `infra.provider: microsoft.foundry` selects the Foundry provider.
Without it, the CLI looked for a nonexistent `infra/main.bicep`.

## Prebuilt image really means passthrough

```yaml
image: ${HOSTED_AGENT_IMAGE}
docker:
  imagePassthrough: true
```

This skips pulling, building, tagging and publishing the image. `--from-package`
alone still tried to tag a nonexistent local Docker image in the tested version.
Do not configure both a source `project` and a prebuilt `image` on the same
hosted service.

The container is independently built/imported into the private registry first.
The Foundry platform still needs its own private image-pull route and role.
After actual hosted deployment, native `azd deploy hosted --preview` reported
**No deployment configuration changes**. The prebuilt image was not rebuilt
or repushed by azd.

## Private network and credentials

Run on an approved VNet-connected runner, or use the explicitly documented
[temporary exact-host operator tunnel](private-operator.md). A 403 from the
public path is expected when Foundry public access is disabled.

Ensure the same intended `azd` executable is on PATH as the one being invoked:
the extension's AzureDeveloperCliCredential starts an `azd` subprocess.
A different system installation/login caused token acquisition to fail even
when the explicitly selected binary was authenticated. Never print token output.

## First-version identity conflict

An initial hosted create returned 409:

> The agent or project workspace identity changed during version creation.

Retry after checking the actual agent/project status and allowing identity
initialization to finish. A subsequent native `azd deploy hosted` succeeded.
Do not interpret the first failure or an active agent version as proof that
model/MCP runtime permissions are already correct.

## Runtime model permission is separate

The first hosted invocation reached the model but reported the actual hosted
instance principal lacked OpenAI Responses write permission. Grant model
inference to that **verified runtime identity**, not a guessed project identity
or the caller's LiteLLM identity. Registry image-pull permission is a different
role and actor.

The new environment also required the documented project identity baseline and
a **narrow project-scoped Responses execution permission for service callers**.
The Terraform Foundry root records the required assignments rather than
granting broad authoring rights as an undocumented fix. Native operator and
explicit gateway-managed-identity blocking/background probes were compared.
Do not infer authorization for a service caller from an operator-owner test,
or infer background success from a blocking call alone. Allow bounded RBAC
propagation and verify actual artifacts; a role-assignment resource existing
does not itself prove the runtime call is authorized.

## Prompt publication gap

The agent extension rejected `protocols` and `agentEndpoint` on a prompt
service. Keep the prompt definition model-only in azure.yaml; explicitly run
the [postdeployment publication command](../lifecycle/publish_prompt_endpoint.py)
for the version returned by `azd deploy prompt`.

This command publishes an existing version only. It is not a replacement
for azd agent deployment or Terraform infrastructure.
