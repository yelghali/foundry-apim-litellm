# Native Kubernetes platform

LiteLLM is pinned to **1.110.2**. There is no manifest renderer, auth sidecar,
PostgreSQL pod, public gateway, or agent provisioning at startup. Terraform owns
the AKS/Foundry networks, private managed PostgreSQL, identities, RBAC, ACR, DNS,
APIM and reserved internal IP addresses. This directory owns Kubernetes only.

## Profiles and edit points

| Overlay | Namespace | Outbound authentication |
|---|---|---|
| `platform/overlays/shared-service` | `gateway-shared` | Shared workload identity |
| `platform/overlays/dedicated-service` | `gateway-dedicated` | Separate application workload identity |
| `platform/overlays/delegated-user` | `gateway-user` | Model workload identity; delegated MCP/agents |

Every namespace has ServiceAccounts `litellm`, `fastmcp`, `blob-seed`. Federate
each exact `system:serviceaccount:<namespace>:<name>` with its own Azure identity;
do not reuse the reader identity for the seed writer. A dedicated profile needs
its own gateway identity, DB/database role, admin key, ILB IP and consumer keys.
The three profiles may coexist. No default namespace is assumed.

Committed overlays use **settings.env.example** with placeholders and therefore
render without any ignored files. Do not deploy those placeholders. Copy
`platform/live-overlay.example.yaml` to ignored
`.local/<profile>-live/kustomization.yaml` and the selected profile's
`settings.env.example` to `.local/<profile>-live/settings.env`. Edit that local
overlay's namespace, profile resource path, runtime image names and settings.
These are plain Kustomize inputs, not shell interpolation.
Replacements copy settings to ServiceAccount annotations, ILB annotations,
source ranges and NetworkPolicy. The local overlay reapplies the settings
component after merging its ConfigMaps, so inherited placeholder annotations
are replaced too. ConfigMaps contain no secrets. No `.gitignore` exception for
live `.env` files is needed.

Required settings from infrastructure and application registration:

* `TENANT_ID`, `LITELLM_CLIENT_ID`, `FASTMCP_CLIENT_ID`, `BLOB_SEED_CLIENT_ID`;
  gateway/reader/writer managed identity client IDs respectively. The Azure
  workload identity webhook supplies `AZURE_CLIENT_ID`, tenant and token file.
* `INTERNAL_LB_IP`: the **reserved stable private IP output**, unique per profile;
  never use the public APIM IP here. `APIM_SUBNET_CIDR`: actual APIM source subnet,
  replacing the deny-by-default documentation range `192.0.2.0/24`.
* `AZURE_API_BASE`, `AZURE_MODEL=azure/<deployment>`, `AZURE_API_VERSION`
  (initially `2025-04-01-preview`), `MODEL_ALIAS=enterprise-chat`.
* `MCP_TOKEN_SCOPE=api://<MCP-app-id>/.default`, `MCP_TOKEN_AUDIENCE` matching
  the issued access token's actual `aud` claim (GUID or App ID URI according to
  the app's access-token version), gateway `MCP_ALLOWED_CLIENT_IDS` and service
  principal object IDs in `MCP_ALLOWED_PRINCIPAL_IDS`. Both allowlists enforced.
* `BLOB_ACCOUNT_URL`, existing `BLOB_CONTAINER`; grant reader identity Blob Data
  Reader and seed identity Blob Data Contributor at that container only.
* Delegated: `OBO_TENANT_ID`, confidential app `OBO_CLIENT_ID`,
  `OBO_INPUT_AUDIENCE`, consumer app IDs in `OBO_ALLOWED_CLIENT_IDS`, user object
  IDs in `OBO_ALLOWED_PRINCIPAL_IDS`, and `OBO_REQUIRED_SCOPE=access_as_user`.
  FastMCP uses `MCP_AUTH_MODE=delegated`, the OBO app as allowed client, the users
  as allowed principals, and `MCP_REQUIRED_SCOPE=tools.read`. Configure consent
  for MCP and Foundry delegated permissions. Also edit the delegated overlay's
  **litellm-config.yaml** tenant-specific `token_exchange_endpoint` and `scopes`.

The gateway API uses native virtual keys in **x-litellm-api-key**. Bearer
Authorization is the original delegated user assertion where required.
`GATEWAY_ACCESS_TOKEN` at APIM is not the LiteLLM admin key. Never send
`LITELLM_MASTER_KEY` to a consumer or check it into source.

## Secret and TLS prerequisites

Before deploying, parent lifecycle/bootstrap tooling must create these Secrets
in the selected namespace (or supply equivalent Secret synchronization from
Key Vault through Secrets Store CSI). No secret values belong in this repo:

| Secret | Keys |
|---|---|
| `litellm-auth` | `DATABASE_URL`, `LITELLM_MASTER_KEY`; also `OBO_CLIENT_SECRET` for delegated |
| `litellm-tls` (`kubernetes.io/tls`) | `tls.crt`, `tls.key` |

`DATABASE_URL` must target **Azure Database for PostgreSQL Flexible Server's
private hostname**, the per-profile database and migration-capable role, with
`sslmode=require` (prefer `verify-full` with a mounted CA bundle). URL-encode
password special characters before constructing the connection URL. Key Vault
infra secret names are `database-url` and `litellm-master-key`; Kubernetes Secret
keys above are uppercase. Reconcile this mapping explicitly. The launcher
refuses missing DB URL or master key and delegates migrations to native LiteLLM.
There is deliberately no in-cluster DB fallback.

For each profile, run
`python scripts\bootstrap_platform_secrets.py --profile shared --context <new-AKS-context>`,
using `shared`, `dedicated`, or `user` as appropriate.
This tiny post-infrastructure operation reads `.local/infrastructure.json`,
captures Terraform's **sensitive** `runtime_secrets` output in memory, and sends
Secret JSON directly to `kubectl` stdin. It neither renders workloads nor logs
credentials. The data root creates the `litellm_shared`, `litellm_dedicated` and
`litellm_user` databases; bootstrap selects the matching `database_urls` entry.
The shared admin key comes from Terraform; dedicated/user keys are separately
generated on first bootstrap. Existing admin credentials and TLS Secrets are
preserved on rerun. Delegated users also require
`--obo-client-secret-file <existing-credential-file>` when no OBO secret exists;
the helper never retrieves or changes an existing Entra credential itself.
Optionally use `--admin-key-file .local/<profile>-admin-key` for operator-only
key issuance. The generated real self-signed certificate/key lives under
ignored `.local/tls/<namespace>`
and is valid for 30 days. This helper requires `cryptography` (already used by
Azure authentication dependencies); never commit its private outputs.
Its SANs include the private ILB IP and localhost/127.0.0.1 for a native kubectl
port-forward. Operator HTTPS clients can trust this certificate explicitly for
the gateway connection; do not replace the global Azure CA trust bundle.

Use an actual certificate/key Secret, not a fictional mount. For local demo only,
a locally generated self-signed certificate is acceptable; create a Secret with
`kubectl -n <namespace> create secret tls litellm-tls --cert=<cert> --key=<key>`.
With that certificate, APIM backend chain/name verification may be disabled only
through the infrastructure's **explicit demo flag**. Production must use a
trusted matching certificate and enable both checks. Do not disable TLS
verification in Python, Azure clients, or upstream Foundry/model connections.

## Build, apply, wait (operator)

Run ACR builds from the repository root with an explicit Azure subscription:

```powershell
$context = '.local\platform-image-context'
New-Item -ItemType Directory -Force "$context\extensions","$context\images" | Out-Null
Copy-Item extensions\*.py "$context\extensions"
Copy-Item images\Dockerfile.*,images\requirements-*.txt "$context\images"
az acr build --subscription <subscription-id> --registry <acr-name> --image gateway:newdemo-20261130c --file images\Dockerfile.litellm $context
az acr build --subscription <subscription-id> --registry <acr-name> --image fastmcp:newdemo-20261130a --file images\Dockerfile.fastmcp $context
Remove-Item -Recurse -Force $context
kubectl kustomize .local\shared-live
python scripts\bootstrap_platform_secrets.py --profile shared --context <new-AKS-context>
kubectl --kubeconfig .local\kubeconfig apply -k .local\shared-live
.\platform\wait-ready.ps1 -Profile shared-service
```

The whitelist build context intentionally excludes `.local` Terraform state,
credentials and TLS keys; never upload the entire live checkout as ACR context.
Images may be built in a bootstrap registry and imported into the new private
registry through `az acr import`, without enabling public access on the latter.

The readiness helper uses only kubectl. No commands here provision agent
versions. LiteLLM migrates the supplied managed database during startup. APIM
routes public consumer traffic to `https://<INTERNAL_LB_IP>:443`; LiteLLM's
container terminates TLS on 4000. FastMCP is initially a namespace-local
`ClusterIP` service `http://fastmcp.<namespace>.svc.cluster.local:8000/mcp`.
NetworkPolicy permits only same-namespace LiteLLM pods to reach it. AKS must
enable network-policy enforcement; Azure health probes must remain allowed at
the infrastructure/NSG level.

LiteLLM's native server keepalive is explicitly **300 seconds** in both the
container CLI arguments and `KEEPALIVE_TIMEOUT`. Uvicorn otherwise defaults to
five seconds; APIM can reuse an idle backend TLS connection after that window,
causing a transport-generated 500 before a request reaches the application.
Do not conceal this with retries on agent POSTs.

Use native key administration only through the parent's private operator tunnel:
admin header `x-litellm-api-key`, agent catalog `/v1/agents`, native key generation
`/key/generate`. Create least-privilege model, MCP and agent object permissions;
agent registration alone never grants access. Do not expose administration through
public APIM. Database credentials, stable admin key, and consumer issuance are
separate post-infrastructure bootstrap concerns.

## Phase 4: declarative agent registration

Committed standalone overlays, complete replacement configs, exact field edits,
and delegated bootstrap instructions are in
[`lifecycle/registration`](../lifecycle/registration/README.md). These examples
render from a clean checkout and are applied/restarted only after agent deployment.

Initial `platform/base/litellm-config.yaml` is a complete, agent-free LiteLLM
config (`model_list` plus `mcp_servers`). It boots before any agent exists.
After azd publishes **demo-hosted** and **demo-prompt**, use the native
`platform/components/registered-agents` component for service profiles, or
`platform/components/registered-agents-delegated` for delegated users. Each
replaces the full `litellm-config` ConfigMap file, rather than trying to merge
embedded YAML. Edit its two literal `agent_card_params.url` placeholders to the
published endpoints; the pinned agent loader does not reliably expand URL
environment references. Add that component path to the selected overlay's
`components` list. For environment-local URLs, copy the component's two files
into `.local/<profile>-registry`, edit that copy, and reference it as
`../<profile>-registry` from the local live overlay. Keep the unregistered base
unchanged. The component adds
native `agents` entries named **hosted** and **prompt** and corresponding
`model_list` entries named **hosted-agent-responses** and
**prompt-agent-responses**. These produce `/a2a/hosted` and `/a2a/prompt`.
There is no undocumented YAML include or dynamic agent discovery dependency.

Add these environment settings to the ignored live overlay's `settings.env`:

* `FOUNDRY_HOSTED_A2A_URL`, `FOUNDRY_PROMPT_A2A_URL`: published agent endpoints
  ending `/protocols/a2a`.
* `FOUNDRY_HOSTED_RESPONSES_BASE`, `FOUNDRY_PROMPT_RESPONSES_BASE`: published
  OpenAI-compatible base URLs **without `/responses`**. Preserve the exact
  published endpoint; do not infer one agent kind's endpoint from another.
* `PROMPT_AGENT_RESPONSES_MODEL=openai/<model-deployment>` matching the prompt
  agent's actual deployment.

The A2A environment endpoints must exactly match the literal registered URLs so
the scoped compatibility hook recognizes the correct targets. The delegated
registration component also needs its MCP tenant and scope placeholders edited.

Service A2A entries use native `litellm_params`:
`tenant_id: os.environ/AZURE_TENANT_ID`,
`client_id: os.environ/AZURE_CLIENT_ID`,
`azure_ad_token: oidc/azure/api://AzureADTokenExchange`,
`azure_scope: https://ai.azure.com/.default`, and
`agent_card_path: agentCard/v1.0`. Set static header `a2a-version: "1.0"`,
the correct card URL and v1.0 capabilities/skills. Delegated entries instead
set `extra_headers: [Authorization]` and
`litellm_params: {foundry_user_obo: true, agent_card_path: agentCard/v1.0}`:
they must not contain a workload token fallback.

Responses model entries use `openai/<published-model-or-agent-name>` with their
fixed published `api_base` and `drop_params: true` in `litellm_params`; the custom
callback supplies the token and enforces the registered destination. Parent
lifecycle owns the exact published agent reference/body shape, including the
prompt agent's reference accepted by its published Responses protocol.
Prefer the published `/agents/<name>/endpoint/protocols/openai` bases for both
agents; they do not require broad project-level Responses inference permission.
Published agent Responses upstream `api-version` is pinned to **2025-11-15-preview**.
Project `/openai/v1/responses` must not receive `api-version`; the scoped hook
removes it for the configured prompt-project target only.

Re-apply the selected overlay and explicitly restart `deployment/litellm` after
editing ConfigMap data; stable ConfigMap names do not trigger pod restarts.
`kubectl -n <namespace> rollout restart deployment/litellm` reruns hooks and
registry loading. If deleting/recreating the seed Job, do so deliberately:
its pod template is immutable and it overwrites only `gateway-check.txt`.

## Optional hosted-agent access to FastMCP

If a hosted agent must connect directly from the Foundry subnet, add
`../../platform/components/hosted-mcp` to the local live overlay's `components`. Add
`FASTMCP_INTERNAL_LB_IP` (separate reserved private IP) and
`FOUNDRY_SUBNET_CIDR` to settings.env. The component adds only an **internal**
ILB and an explicit subnet ingress rule, preserving the original in-cluster
gateway path. Peering/DNS/NSGs must permit that path. Add the actual Foundry
agent managed identity client/principal IDs to the service MCP allowlists.
Never use `0.0.0.0/0`, public MCP exposure, or an authentication bypass.
The component's private HTTP8000 transport matches the tested FastMCP server;
if a caller requires HTTPS, provide a separately designed trusted TLS endpoint
before enabling that caller, rather than silently relaxing client TLS.

## Native versus custom code

Native: Kubernetes/Kustomize, managed DB migrations and virtual-key persistence,
route/object permissions, Azure model workload identity, service A2A OIDC, and
delegated MCP Entra OBO/token-exchange. No auth sidecars.

Custom (packaged in `images/Dockerfile.litellm`, visible startup-hook env in YAML):

* `request_policy.py`: capture original body and bearer in nonlogged secret
  fields before LiteLLM sanitizes them; deny caller backend/credential overrides.
  Expand only administrator MCP URL/OAuth environment references missing from
  the pinned loader, without changing its native delegated exchange.
* `mcp_workload.py`: **custom** scoped HTTP authentication for service MCP only,
  using WorkloadIdentityCredential; not claimed as native MCP workload auth.
* `foundry_a2a.py`: scoped `tasks/get` to `GetTask` compatibility for configured
  Foundry endpoints; explicit custom user OBO without workload fallback.
* `agent_responses.py`: fixed registered Responses URL/version and token
  attachment; explicit custom delegated OBO for agent Responses.
* `identity.py`/`obo.py`: tenant/signature/audience/client/principal/scope
  verification and bounded per-assertion OBO caching.
* `launch.py`: validate external durable secrets, then exec native LiteLLM.

`images/Dockerfile.fastmcp` packages `fastmcp_server.py` (read-only container-scoped
Blob tools) and `blob_seed.py` (one seed blob using a separate writer identity).
All code is self-contained; no imports from the former demo repository.

Focused offline checks: `python -m pytest tests/test_extensions*.py -q`.
Pinned native schema checks skip when the local environment does not contain
LiteLLM 1.110.2; run them in the gateway image before production promotion.
Rendering checks are `kubectl kustomize platform\overlays\<profile>`, not Python.
