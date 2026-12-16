# Phase 4: native agent registration

Run **after** azd has published `demo-hosted` and `demo-prompt`, and after the
selected platform profile is healthy. This is native Kustomize only. No script
generates manifests, provisions agents, issues keys or reads credentials here.

## Committed standalone examples

| Overlay | Namespace | Full config |
|---|---|---|
| `lifecycle/registration/shared-service` | `gateway-shared` | `components/service/litellm-config.yaml` |
| `lifecycle/registration/dedicated-service` | `gateway-dedicated` | `components/service/litellm-config.yaml` |
| `lifecycle/registration/delegated-user` | `gateway-user` | `components/delegated/litellm-config.yaml` |

These examples render from a clean checkout, but contain explicit placeholders.
They inherit the matching platform profile's native resources. The registration
component **replaces the full LiteLLM config file**, preserving its model, MCP,
callback and native key settings. Embedded YAML cannot be deep-merged with a
ConfigMap patch.

Before deploying an edited standalone example:

1. Fill in the matching `platform/overlays/<profile>/settings.env.example` and
   image names, or use the ignored live-overlay procedure below.
2. Set both literal `agents[].agent_card_params.url` fields in the full config
   to the actual published A2A endpoints. Do not put an `os.environ/` reference
   in this field: the pinned loader does not reliably expand it.
3. Edit the component's `settings.env.example` with the exact same A2A endpoints,
   published hosted/prompt Responses bases **without `/responses` or a query**,
   and `PROMPT_AGENT_RESPONSES_MODEL=openai/<model-deployment>`.
   Prefer the published agent-protocol base for **both** agents, ending
   `/agents/<name>/endpoint/protocols/openai`. Both require
   `api-version=2025-11-15-preview`, added by the packaged scoped hook. Do not
   substitute project `/openai/v1/responses`: it requires separate broader
   project inference permission and forbids `api-version`. Both bases in settings
   remain query-free.
4. For delegated registration only, edit the full config's
   `mcp_servers.blob.token_exchange_endpoint` tenant and `scopes` MCP App ID URI.
   Keep `foundry_user_obo: true`, `extra_headers: [Authorization]`, and the native
   MCP `oauth2_token_exchange`/`entra_obo` fields. Never add a workload fallback.

```powershell
kubectl kustomize lifecycle\registration\shared-service
# Only after filling every placeholder and bootstrapping profile Secrets:
kubectl --kubeconfig .local\kubeconfig apply -k lifecycle\registration\shared-service
kubectl --kubeconfig .local\kubeconfig -n gateway-shared rollout restart deployment/litellm
kubectl --kubeconfig .local\kubeconfig -n gateway-shared rollout status deployment/litellm --timeout=5m
```

Use the corresponding path and namespace for dedicated/user. Do not apply a
placeholder example over a live namespace. Stable ConfigMap names require the
explicit rollout restart.

## Keep environment values local

Prefer copying `components/service` or `components/delegated` into ignored
`.local/<profile>-registry`. Edit the copied files above, then add
`../<profile>-registry` to `.local/<profile>-live/kustomization.yaml`'s
`components` list. Keep the existing settings component and private image
replacements. The copied registration component supplies the endpoint envs and
full config declaratively:

```powershell
Copy-Item -Recurse lifecycle\registration\components\service .local\shared-registry
# Edit .local/shared-registry/{litellm-config.yaml,settings.env.example}.
# Add ../shared-registry to the existing shared-live components list.
kubectl --kubeconfig .local\kubeconfig apply -k .local\shared-live
kubectl --kubeconfig .local\kubeconfig -n gateway-shared rollout restart deployment/litellm
kubectl --kubeconfig .local\kubeconfig -n gateway-shared rollout status deployment/litellm --timeout=5m
```

Do not overwrite an existing live registry with a fresh placeholder copy.
For delegated users, remove the agent-free local `litellm-config` entry from
the live overlay's `configMapGenerator` when adding the registry component.
The canonical delegated registry replaces that complete config; retaining
both replacement sources can overwrite the newly registered agents.
Service profiles expose `/a2a/hosted`, `/a2a/prompt` and model aliases
`hosted-agent-responses`, `prompt-agent-responses`, alongside `enterprise-chat`.
Parent consumer-key issuance follows this step using `/v1/agents` and `/v1/models`
through a private TLS tunnel, not public APIM. Native key header values are
`x-litellm-api-key: Bearer <key>`. Admin keys never go to consumers.

## Delegated-user bootstrap contract

Create `.local/user-live/kustomization.yaml` from
`platform/live-overlay.example.yaml`: set namespace `gateway-user`, resource
`../../platform/overlays/delegated-user`, and the new private runtime registry.
Copy `platform/overlays/delegated-user/settings.env.example` to its local
`settings.env`. The infrastructure-selected model identity is independent from
the OBO confidential app. Fill in:

| Setting | Meaning |
|---|---|
| `AUTHENTICATION_SCENARIO` | `delegated-user` |
| `GATEWAY_NAMESPACE` | `gateway-user` |
| `LITELLM_CLIENT_ID` | Managed identity for model inference, not the OBO app |
| `FASTMCP_URL` | `http://fastmcp.gateway-user.svc.cluster.local:8000/mcp` |
| `OBO_TENANT_ID` | Tenant of the existing consented confidential app |
| `OBO_CLIENT_ID` | Existing confidential app's Application/client ID |
| `OBO_INPUT_AUDIENCE` | Actual incoming access token `aud`, matching APIM |
| `OBO_ALLOWED_CLIENT_IDS` | Comma-separated frontend app IDs from verified `azp`/`appid` |
| `OBO_ALLOWED_PRINCIPAL_IDS` | Comma-separated allowed **user object IDs**, not app principals |
| `OBO_REQUIRED_SCOPE` | `access_as_user`, matching the incoming token's `scp` |
| `MCP_AUTH_MODE` | `delegated` |
| `MCP_TOKEN_SCOPE` | `api://<MCP-app-id>/.default` |
| `MCP_TOKEN_AUDIENCE` | Actual exchanged MCP token `aud` |
| `MCP_ALLOWED_CLIENT_IDS` | The **OBO confidential app ID**, not the frontend app ID |
| `MCP_ALLOWED_PRINCIPAL_IDS` | The allowed user object IDs |
| `MCP_REQUIRED_SCOPE` | `tools.read` |

Also fill the ordinary tenant/model/Blob/seed/private-IP settings in the copied
template. Use the `components/delegated` registry copy for phase 4; edit its
tenant/scope placeholders and published endpoints, as above.

The credential file contains **only the existing app secret value**. It is not
a dotenv file, refresh token, MSAL cache, or newly generated credential. The
operator obtains it securely; this helper does not retrieve or modify any old
deployment, app, secret, token cache or consent.

```powershell
python scripts\bootstrap_platform_secrets.py --profile user --context falg1130-aks --kubeconfig .local\kubeconfig --obo-client-secret-file .local\existing-obo-secret --admin-key-file .local\user-admin-key
kubectl --kubeconfig .local\kubeconfig apply -k .local\user-live
kubectl --kubeconfig .local\kubeconfig -n gateway-user rollout restart deployment/litellm
.\platform\wait-ready.ps1 -Profile delegated-user -Kubeconfig .local\kubeconfig
```

Bootstrap creates the user namespace, uses Terraform's `database_urls.user`,
preserves an existing admin/OBO secret, and creates real per-profile TLS. There
is no secret in YAML or command arguments. Keep all credential files under the
ignored `.local`; delete a temporary OBO source file after successful bootstrap
if it is not otherwise needed.
## Mandatory Foundry IQ registry

Every base and registered profile includes the native LiteLLM `foundry-iq`
server (alias `iq`, route `/iq/mcp`). Set `FOUNDRY_IQ_MCP_URL` in the platform
settings to the exact provisioned Search knowledge-base MCP URL, including its
`api-version` query. The standard deployment provisions this knowledge base;
there is no feature toggle or separate optional MCP wrapper.

LiteLLM 1.108.27 rejects hyphens in configuration server keys. The native key is
therefore `foundry_iq`, with pinned native `server_id: foundry-iq` and display
metadata `server_name: foundry-iq`. The alias remains `iq`; no name-validation
override is installed.

| Activation | Purpose |
|---|---|
| `request_policy:install_mcp_env_resolution` | Resolve the configured IQ URL before native registry loading |
| `mcp_workload:install` | Renew Search service tokens for the exact IQ URL in every authentication profile |
| Native `foundry-iq` / `iq` registry | Publish the actual Search knowledge-base tool through `/iq/mcp` |
| `issue_consumer_key.py` | Require and grant both Blob and IQ native server IDs |
| `examples/foundry_iq.py` | Verify indexed grounding and source, then generate a grounded answer through `enterprise-chat` |

IQ uses the gateway's **service identity in all profiles** with
`https://search.azure.com/.default`. It does **not** pass through user document
ACLs. The delegated profile's Blob server still uses native user OBO; the IQ
credential never replaces that Blob auth. Only the exact configured HTTPS
`*.search.windows.net/knowledgebases/<name>/mcp?api-version=<version>` target
receives the Search bearer; redirect requests are rejected.

The knowledge base is minimal/extractive (no LLM planner). The independent
consumer first initializes MCP, lists the actual native tool/schema, retrieves
the fictional indexed Orion fact and its source reference, then sends that
verified context through the same gateway token/key to `enterprise-chat`.
The final question asks for both the rollback window and the document's recovery
verification code; that code must not be confused with the MCP citation `ref_id`.
The live native `knowledge_base_retrieve` tool accepts
`{"queries":["Orion deployment rollback window and recovery verification code"]}`
(one to four short query strings), not a `query` or REST `messages` object.
Native MCP grounding is JSON in `result.content[].text`, with source `ref_id`,
title and content chunks plus separate `kind: reference` objects containing
`sourceData` and its Blob URL. Reference ID `0` is valid. This is not the REST
retrieve response envelope.
Run it with `GATEWAY_ENDPOINT`, `GATEWAY_ACCESS_TOKEN`, and
`LITELLM_VIRTUAL_KEY` set:

```powershell
.\.venv\Scripts\python.exe examples\foundry_iq.py
```

Existing issued keys are not silently widened: run the existing issuer again
with a new output file after both fixed servers and both agents are registered.
The key alias defaults to that output filename's stem, so
`--output .local\consumer-shared-iq.key` uses `consumer-shared-iq` without
colliding with an older `demo-consumer` key. Override it with
`--key-alias <unique-name>` when necessary. Keep old keys until the replacement
passes live validation; issuing a replacement does not revoke them.
## Optional Microsoft 365 WorkIQ

All native registries also include the fixed `workiq` MCP server at
`/workiq/mcp`, with only `ask` exposed and `allow_all_keys: false`.
Existing consumer keys are unchanged. Issue a new key with `--include-workiq`
and supply a separate delegated WorkIQ user token using native per-server
credential forwarding. See [WorkIQ setup and authentication](../../workshop.md#query-microsoft-365-workiq)
for tenant billing prerequisites and measured live-test limitations.

For the narrower browser IQ demo, `--models-and-tools-only` issues only the
normal chat-model and selected MCP grants, with no agent permissions/models.
That explicit opt-in does not require registered agents; the default full-demo
issuer and this guide's agent-publication prerequisites remain unchanged.
