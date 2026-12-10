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

Every standard profile also registers the required Foundry IQ KB. Its
`FOUNDRY_IQ_MCP_URL` is the exact Terraform-exported private Search KB endpoint,
including the API-version query. IQ uses that profile's gateway workload
identity and Search reader role; the delegated profile does not perform Search
user OBO. See [IQ setup and consumption](foundry-iq.md).
The separate [ACL route](foundry-iq-acl.md) adds native document permission
evaluation using a delegated Search user proof while retaining workload
identity for the gateway's own Search authorization.

The separate [WorkIQ route](workiq.md) registers the hosted Microsoft 365 MCP
endpoint with no stored user credential. Its keys require an explicit WorkIQ
grant and requests supply a separate delegated user bearer. Allow public HTTPS
egress from the gateway to `workiq.svc.cloud.microsoft`; unlike Search/Blob,
this endpoint is not a private service deployed by this lab.

Every namespace has ServiceAccounts `litellm`, `fastmcp`, `blob-seed`. Federate
each exact `system:serviceaccount:<namespace>:<name>` with its intended Azure identity;
do not reuse the reader identity for the seed writer. A dedicated profile needs
its own gateway identity, database, admin key, ILB IP and consumer keys.
The three profiles may coexist. No default namespace is assumed.
The optional [browser companion](../demo/README.md) runs separately in
`gateway-demo` using [static-only manifests](../platform/demo). It has no
workload identity, service-account token, user-token cache or AI proxy. Its
configuration is public client/tenant/gateway metadata only; the user loads a
restricted key into browser memory.
The demonstration infrastructure uses one migration administrator across those
separate databases; it does **not** isolate database privileges between profiles.
Production requires separate migration/runtime roles and per-profile grants.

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
* `FOUNDRY_IQ_MCP_URL`: native Foundry IQ KB MCP endpoint from Terraform.
  Keep the exact configured knowledge-base path and API-version query. Search
  tokens are acquired by the gateway workload identity, never supplied here.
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

Before deploying, create these Secrets using the explicit bootstrap command below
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

Prerequisites: the five infrastructure roots in [`infrastructure.md`](infrastructure.md)
have been applied to **new resources**, `infra\export-contract.ps1` has written
`.local\infrastructure.json` and `.local\kubeconfig`, and the selected namespaces'
three workload identities have federated credentials and scoped data permissions.
Install the root `requirements-dev.txt` into the checkout's `.venv` and activate it.
Put `az`, `terraform`, `kubectl` (with Kustomize), and `kubelogin` on `PATH`;
authenticate the operator to the intended subscription. Create the MCP application
before configuring its scope/audience and the gateway managed-identity allowlists
for service MCP. See [`lifecycle`](../lifecycle/README.md) for the application
and delegated credential steps. No hosted or prompt agent is required at this stage.

The target runtime ACR is private. Build in a **new temporary bootstrap registry**,
then import using Azure's trusted-service path; never enable public access on the
runtime ACR, PostgreSQL, or Foundry. Run from the repository root. Choose a globally
unique bootstrap registry name, a new resource group, and a fresh immutable build tag:

```powershell
$subscription = '<subscription-id>'
$buildResourceGroup = '<new-prefix>-build'
$buildRegistry = '<new-globally-unique-acr-name>'
$location = '<region>'
$tag = '<fresh-build-tag>'
$infra = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$runtimeLogin = $infra.foundry.registry_login_server
$runtimeRegistry = $runtimeLogin.Split('.')[0]
az account set --subscription $subscription
az group create --subscription $subscription -n $buildResourceGroup -l $location -o none
az acr create --subscription $subscription -g $buildResourceGroup -n $buildRegistry --sku Basic --admin-enabled false -o none
$context = '.local\platform-image-context'
New-Item -ItemType Directory -Force "$context\extensions","$context\images" | Out-Null
Copy-Item extensions\*.py "$context\extensions"
Copy-Item images\Dockerfile.*,images\requirements-*.txt "$context\images"
az acr build --subscription $subscription --registry $buildRegistry --image "gateway:$tag" --file images\Dockerfile.litellm $context
if ($LASTEXITCODE) { throw 'Gateway image build failed' }
az acr build --subscription $subscription --registry $buildRegistry --image "fastmcp:$tag" --file images\Dockerfile.fastmcp $context
if ($LASTEXITCODE) { throw 'FastMCP image build failed' }
# Import by digest, not a mutable source tag; no Docker login/admin password needed.
$gatewayDigest = az acr repository show --subscription $subscription -n $buildRegistry --image "gateway:$tag" --query digest -o tsv
$mcpDigest = az acr repository show --subscription $subscription -n $buildRegistry --image "fastmcp:$tag" --query digest -o tsv
$buildId = az acr show --subscription $subscription -n $buildRegistry --query id -o tsv
az acr import --subscription $subscription -n $runtimeRegistry --registry $buildId --source "gateway@$gatewayDigest" --image "gateway:$tag"
if ($LASTEXITCODE) { throw 'Gateway import failed' }
az acr import --subscription $subscription -n $runtimeRegistry --registry $buildId --source "fastmcp@$mcpDigest" --image "fastmcp:$tag"
if ($LASTEXITCODE) { throw 'FastMCP import failed' }
Remove-Item -Recurse -Force $context
```

The whitelist build context intentionally excludes `.local` Terraform state,
credentials and TLS keys; never upload the entire live checkout as ACR context.
On Windows, Azure CLI can fail while displaying Unicode package-install logs
even though the remote build continues. Check `az acr task list-runs` and the
actual image digest before retrying. `--no-logs` avoids streaming those logs,
but a successfully queued run alone is not proof the image finished building.
Import requires the operator's ACR import permissions, source pull permission, and
trusted services enabled on the private runtime registry. Inspect each native
command's exit code; an unsuccessful build/import is not a deployable image.
Only delete the temporary build resource group after **all** images (including
any separately built hosted agent) have been imported successfully.

Construct one plain local overlay per profile:

```powershell
New-Item -ItemType Directory -Force .local\shared-live,.local\dedicated-live,.local\user-live | Out-Null
Copy-Item platform\live-overlay.example.yaml .local\shared-live\kustomization.yaml
Copy-Item platform\live-overlay.example.yaml .local\dedicated-live\kustomization.yaml
Copy-Item platform\live-overlay.example.yaml .local\user-live\kustomization.yaml
Copy-Item platform\overlays\shared-service\settings.env.example .local\shared-live\settings.env
Copy-Item platform\overlays\dedicated-service\settings.env.example .local\dedicated-live\settings.env
Copy-Item platform\overlays\delegated-user\settings.env.example .local\user-live\settings.env
Copy-Item platform\overlays\delegated-user\litellm-config.yaml .local\user-live\litellm-config.yaml
```

In the three local `kustomization.yaml` files, respectively:

| Local directory | `namespace` | `resources[0]` |
|---|---|---|
| `.local\shared-live` | `gateway-shared` | `../../platform/overlays/shared-service` |
| `.local\dedicated-live` | `gateway-dedicated` | `../../platform/overlays/dedicated-service` |
| `.local\user-live` | `gateway-user` | `../../platform/overlays/delegated-user` |

Keep the settings component and both merge generators. Change both image
`newName` fields to `$runtimeLogin/gateway` and `$runtimeLogin/fastmcp` (literal
resolved values, not PowerShell expressions) and both `newTag` fields to `$tag`.
Fill **every** `REPLACE_` value in the local settings files from the fresh
infrastructure/application outputs listed above. Replace the documentation CIDR
as well. The `MCP_ALLOWED_*` values differ by profile: shared/dedicated use their
own gateway identity; user uses the confidential OBO app and approved users.

Exact nonsecret output mapping (load `$identity` from `.local\identity.json`):

| Settings | Fresh source |
|---|---|
| `TENANT_ID`, `OBO_TENANT_ID` | Tenant used for the new Terraform/app registrations |
| Shared/user `LITELLM_CLIENT_ID` | `$infra.aks.identities.litellm.client_id` |
| Dedicated `LITELLM_CLIENT_ID` | `$infra.aks.identities.'litellm-dedicated'.client_id` |
| `FASTMCP_CLIENT_ID` | `$infra.aks.identities.fastmcp.client_id` |
| `BLOB_SEED_CLIENT_ID` | `$infra.aks.identities.'blob-seed'.client_id` |
| Service `MCP_ALLOWED_CLIENT_IDS` / `MCP_ALLOWED_PRINCIPAL_IDS` | Matching gateway identity's `client_id` / `principal_id` |
| `INTERNAL_LB_IP` | `$infra.network.litellm_private_ips.shared`, `.dedicated`, or `.user` |
| `AZURE_API_BASE` / `AZURE_MODEL` | `$infra.foundry.model_endpoint` / `azure/` + `$infra.foundry.model_deployment` |
| `BLOB_ACCOUNT_URL` / `BLOB_CONTAINER` | `$infra.data.blob_account_url` / `$infra.data.blob_container` |
| `MCP_TOKEN_SCOPE` / `MCP_TOKEN_AUDIENCE` | `api://` + `$identity.mcp.app_id` + `/.default` / `$identity.mcp.app_id` (new v2 resource) |
| `OBO_CLIENT_ID`, `OBO_INPUT_AUDIENCE`, delegated `MCP_ALLOWED_CLIENT_IDS` | `$identity.gateway.app_id` |
| `OBO_ALLOWED_CLIENT_IDS` | New public test-client application ID from the identity receipt |
| `OBO_ALLOWED_PRINCIPAL_IDS`, delegated `MCP_ALLOWED_PRINCIPAL_IDS` | Explicitly approved user's Entra object ID |

Get the actual source subnet instead of guessing its CIDR:

```powershell
az network vnet subnet show --ids $infra.network.subnet_ids.apim --query "addressPrefixes[0] || addressPrefix" -o tsv
# Put this value in APIM_SUBNET_CIDR in all three settings files.
```

The supplied Terraform intentionally shares the reader and seed identities across
namespaces, while keeping writer separate from reader and dedicated gateway
separate from shared/user gateway. `FASTMCP_URL`, `GATEWAY_NAMESPACE`, profile
name, model alias/version, scope names, and identity/auth modes are already
explicit in each profile's sample; retain those unless deliberately redesigning
that profile.

Only in `.local\user-live\kustomization.yaml`, append this third entry to the
existing `configMapGenerator` list:

```yaml
  - name: litellm-config
    behavior: replace
    files:
      - config.yaml=litellm-config.yaml
```

Edit `.local\user-live\litellm-config.yaml`: replace `REPLACE_TENANT_ID` in the
token endpoint and `REPLACE_MCP_APP_ID` in the scope with the newly registered
MCP application's values. Do not edit the committed base or enable registration
components yet. Validate the final merged inputs, including annotations and
the embedded LiteLLM config, before applying:

```powershell
kubectl --kubeconfig .local\kubeconfig config current-context
$aksContext = '<exact-new-context-from-command-above>'
kubectl kustomize .local\shared-live
kubectl kustomize .local\dedicated-live
kubectl kustomize .local\user-live
# None of these rendered outputs may contain REPLACE_ or 192.0.2.0/24.
python scripts\bootstrap_platform_secrets.py --profile shared --context $aksContext --admin-key-file .local\shared-admin-key
kubectl --kubeconfig .local\kubeconfig --context $aksContext apply -k .local\shared-live
kubectl --kubeconfig .local\kubeconfig --context $aksContext -n gateway-shared rollout status deployment/fastmcp --timeout=180s
# Required first-deployment IQ preparation uses this ready private network hop.
python -m lifecycle.foundry_iq --contract .local\infrastructure.json --apply
if ($LASTEXITCODE -ne 0) { throw "Required Foundry IQ preparation failed" }
kubectl --kubeconfig .local\kubeconfig --context $aksContext -n gateway-shared rollout restart deployment/litellm
.\platform\wait-ready.ps1 -Profile shared-service
python scripts\bootstrap_platform_secrets.py --profile dedicated --context $aksContext --admin-key-file .local\dedicated-admin-key
kubectl --kubeconfig .local\kubeconfig --context $aksContext apply -k .local\dedicated-live
.\platform\wait-ready.ps1 -Profile dedicated-service
# Create the delegated app credential using lifecycle first; this file is new and private.
python scripts\bootstrap_platform_secrets.py --profile user --context $aksContext --obo-client-secret-file .local\obo-client-secret --admin-key-file .local\user-admin-key
kubectl --kubeconfig .local\kubeconfig --context $aksContext apply -k .local\user-live
.\platform\wait-ready.ps1 -Profile delegated-user
```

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

Open an explicit private operator tunnel (keep this command in a separate terminal):

```powershell
kubectl --kubeconfig .local\kubeconfig --context $aksContext -n gateway-shared port-forward service/litellm 4443:443 --address 127.0.0.1
```

Use `https://localhost:4443`, trusting
`.local\tls\gateway-shared\tls.crt` explicitly. Repeat using the appropriate
namespace, a different local port, and its own certificate for other profiles.
Use native key administration only through this private operator tunnel:
admin header `x-litellm-api-key`, agent catalog `/v1/agents`, native key generation
`/key/generate`. Create least-privilege model, MCP and agent object permissions;
agent registration alone never grants access. Do not expose administration through
public APIM. Database credentials, stable admin key, and consumer issuance are
separate post-infrastructure bootstrap concerns.
If restricting native keys with `allowed_routes`, enumerate the actual consumer
paths: `/v1/chat/completions` and `/chat/completions` are distinct route grants
in this pin. Granting only the unversioned path returns 403 for `/v1/...`.
The native `mcp_routes`/`agent_routes` groups are separate from model-route grants.

## Phase 4: declarative agent registration

Committed standalone overlays, complete replacement configs, exact field edits,
and delegated bootstrap instructions are in
[`lifecycle/registration`](../lifecycle/registration/README.md). These examples
render from a clean checkout and are applied/restarted only after agent deployment.

Initial `platform/base/litellm-config.yaml` is a complete, agent-free LiteLLM
config (`model_list` plus `mcp_servers`). It boots before any agent exists.
After both agents have been published, follow the canonical
[`lifecycle/registration` local-component procedure](../lifecycle/registration/README.md#keep-environment-values-local).
Copy all **three** files from its `components/service` or `components/delegated`
directory, including `settings.env.example`, into the ignored local registry
component. That component supplies the complete replacement LiteLLM config and
matching published endpoint environment values. There is only one registry
source in this repository; no duplicate platform registration component exists.
Keep the initial agent-free base unchanged. Do not register placeholders or
provision agents from a gateway startup hook.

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

## MCP authentication flows

The gateway caller token and the LiteLLM virtual key are separate from backend
MCP authentication. APIM validates the former; LiteLLM checks the latter's route
and MCP object grants. Neither automatically grants access to the backend's
data. The table below describes the **deployed configuration**, not every
authentication feature available in LiteLLM.

| Backend / profile | Identity and token received by MCP | Who obtains the backend token? | Native versus custom integration | Data permission boundary |
|---|---|---|---|---|
| FastMCP Blob: shared / dedicated | Gateway managed identity; app-only token for our MCP app | Azure Identity exchanges the pod's federated service-account assertion for an MCP-audience token | **Custom workload-token hook** attaches and renews the bearer; standard Azure Identity performs OAuth. FastMCP uses our `TokenVerifier` policy. | FastMCP admits the configured gateway client/principal. Blob reads use FastMCP's separate reader identity. |
| FastMCP Blob: delegated-user | User identity; **new** delegated token for our MCP app with `tools.read` | LiteLLM submits the incoming gateway user assertion and its configured confidential-client credential to Entra OBO | **Native LiteLLM** `oauth2_token_exchange` + `entra_obo`; no custom MCP OBO implementation. FastMCP still uses our verifier policy. | User/client/scope admission at FastMCP. Blob reads still use the server's reader identity, not user Storage permissions. |
| [Foundry IQ](foundry-iq.md): all profiles | Gateway managed identity; app-only Search token | Azure Identity via AKS Workload Identity; scope `https://search.azure.com/.default` | **Same custom workload-token hook** as service FastMCP, bound to the exact private KB URL; native LiteLLM MCP proxy and native Search KB | Search operation RBAC and the KB's configured corpus; not per-user document ACL enforcement. |
| [Foundry IQ ACL](foundry-iq-acl.md) | Gateway Search token **plus** delegated Search user proof in `x-ms-query-source-authorization` | Gateway gets its workload token; client separately gets the user proof | Custom workload attachment and proof admission; **native Search** document permission filtering. No gateway OBO exchange. | Search service-operation authorization and native document ACLs are distinct checks. |
| [WorkIQ](workiq.md): all profiles | Client-supplied delegated WorkIQ user token | Client MSAL authorization-code + PKCE; client handles renewal | **Native LiteLLM per-server bearer forwarding**, selected by `x-mcp-workiq-authorization` and alias `workiq`. Custom client login/header code, not a custom gateway forwarding hook. | WorkIQ user permissions, tenant policy and billing eligibility; gateway does not globally cross-bind the gateway and WorkIQ token principals. |

### FastMCP: service identity versus OBO

![FastMCP authentication: custom workload-token attachment versus native Entra OBO, with a separate Blob reader identity](images/fastmcp-auth.svg)

[Open diagram](images/fastmcp-auth.svg) |
[Editable Excalidraw source](images/fastmcp-auth.excalidraw)

**OBO stops at FastMCP in this sample.** Both server modes open Blob Storage
with the server's own `credential()` in
[the lifespan handler](../extensions/fastmcp_server.py). Seeing the user's
identity in `whoami` does not mean Blob reads run as that user.

### Why is custom authentication code needed in some paths?

There are two different pieces of custom code:

1. **Gateway-side workload-token attachment.** The pinned LiteLLM v1.110.2
   bearer-forwarding path attaches an already supplied token; it does not
   acquire this lab's AKS federated managed-identity token for our MCP audience.
   The [workload hook](../extensions/mcp_workload.py) connects Azure Identity's
   `WorkloadIdentityCredential` to the native MCP client's instance-scoped
   `resolved_auth`. It provides expiry-aware acquisition/renewal, an exact
   destination check and a redirect guard, without a shared static bearer or
   client secret. **Foundry IQ needs this hook too**, for Search-audience tokens.
   This is a gap in the integration used by this pinned lab, not a claim that
   LiteLLM lacks OAuth or client-credentials support in general.
2. **FastMCP resource-server validation.** Our API needs an explicit policy:
   which Entra tenant, audience, clients/principals and delegated scope are
   accepted. [The FastMCP verifier](../extensions/fastmcp_server.py) uses
   FastMCP's standard `TokenVerifier` interface and
   [our shared signed-JWT verifier](../extensions/identity.py). This policy is
   custom because **we own this API**; it is not an OBO exchange implementation.
   Microsoft operates the equivalent receiving-service authentication for
   WorkIQ and Search.

WorkIQ does not need the workload hook because the client has already acquired
the correctly targeted user token. LiteLLM's native server-specific credential
mapping is enough to forward it. Delegated FastMCP does not need a custom MCP
exchange because LiteLLM already implements the configured Entra OBO flow;
the workload hook deliberately leaves that Blob route alone.

Network placement is separate: running FastMCP privately on AKS is not itself
the reason for custom OAuth code. Tokens must have the receiving API's audience
regardless of whether the endpoint is private or public. Forwarding a
gateway-audience JWT directly to FastMCP is not a substitute for OBO.

## Native versus custom code

Native: Kubernetes/Kustomize, managed DB migrations and virtual-key persistence,
route/object permissions, Azure model workload identity, service A2A OIDC, and
delegated MCP Entra OBO/token-exchange. No auth sidecars.

Custom (packaged in `images/Dockerfile.litellm`, visible startup-hook env in YAML):

| Extension | Exact activation | Native function/event patched or used | Purpose |
|---|---|---|---|
| `request_policy.py` | `litellm_settings.callbacks: [request_policy.policy]` in the LiteLLM config | `RegisteredBackendPolicy.async_pre_call_hook`; importing its singleton wraps `litellm.proxy.litellm_pre_call_utils.add_litellm_data_to_request` and its already-imported `common_request_processing` alias | Capture the original body/bearer in nonlogged `secret_fields`; reject caller destination/credential overrides after native key auth; invoke Responses authentication for fixed agent aliases. |
| `request_policy.py` | `LITELLM_WORKER_STARTUP_HOOKS` includes `request_policy:install_mcp_env_resolution` | `global_mcp_server_manager.load_servers_from_config` | Expand only administrator-configured MCP URL/client/secret environment references missing from the pinned loader; leave native delegated MCP exchange intact. |
| `mcp_workload.py` | `LITELLM_WORKER_STARTUP_HOOKS` includes `mcp_workload:install` in all profiles; the hook skips Blob workload auth in delegated-user mode | `litellm.mcp_client.client.MCPClient.__init__`, supplying instance-scoped `resolved_auth` | **Custom** workload-token attachment to exact configured Search KB URLs in all profiles, plus the exact namespace-local FastMCP URL in service profiles. Native Blob MCP OBO is preserved. |
| `foundry_a2a.py` | `LITELLM_WORKER_STARTUP_HOOKS` includes `foundry_a2a:install`; target envs `FOUNDRY_HOSTED_A2A_URL` / `FOUNDRY_PROMPT_A2A_URL` | `litellm.proxy.agent_endpoints.a2a_endpoints._forward_jsonrpc`; delegated mode also wraps `_resolve_backend_auth` for `litellm_params.foundry_user_obo: true` | Correct `tasks/get` to Foundry `GetTask` only for configured targets; custom delegated A2A OBO without workload fallback. Service A2A authentication remains native OIDC. |
| `agent_responses.py` | `LITELLM_WORKER_STARTUP_HOOKS` includes `agent_responses:install`; `request_policy.policy` calls `authenticate` for the two fixed aliases | `litellm.llms.openai.responses.transformation.OpenAIResponsesAPIConfig.get_complete_url`; native pre-call callback data | Pin published endpoint API version and backend token/destination; custom delegated Responses OBO when selected. |
| `identity.py` | Imported by workload/Responses/OBO hooks and FastMCP; `IDENTITY_MODE`, `TENANT_ID`, `MCP_*`, `OBO_*` settings | No LiteLLM patch; Azure Identity and signed Entra JWT verification | Enforce tenant, issuer, audience, allowed client/principal and delegated scopes; select workload credentials explicitly. |
| `obo.py` | Called by delegated A2A/Responses hooks; `AUTHENTICATION_SCENARIO=delegated-user`, `OBO_*`, `OBO_CLIENT_SECRET` | No native MCP replacement; custom `OnBehalfOf.get_token` | Validate the original assertion and cache exchanges per assertion/scope; never fall back to workload identity. |
| `launch.py` | Dockerfile `ENTRYPOINT ["python", "/app/extensions/launch.py"]`; native workload `args` specify config/TLS/keepalive | `os.execvp("litellm", ...)` | Validate durable credentials, load a delegated secret file if needed, then start native LiteLLM/migrations. |
| `fastmcp_server.py` | FastMCP image `CMD ["python", "fastmcp_server.py"]`; `MCP_AUTH_MODE`, `MCP_*`, Blob settings | No LiteLLM patch; FastMCP `TokenVerifier` and server lifespan | Expose authenticated read-only Blob tools using the independent reader workload identity. |
| `blob_seed.py` | Kubernetes Job `blob-seed`, `command: [python, /app/extensions/blob_seed.py]`, ServiceAccount `blob-seed` | No LiteLLM patch | Seed one verification blob using a separate writer workload identity. |

The startup-hook environment is in `platform/base/workloads.yaml`; the hook's
delegated-user branch preserves Search workload auth but skips service-identity
attachment for Blob MCP, leaving its native OBO configuration intact. LiteLLM config
callbacks are in the base/delegated config and preserved by the canonical
registration components. Agent-target hooks are inert until actual endpoints
are configured; none provisions agents.

`images/Dockerfile.fastmcp` packages `fastmcp_server.py` (read-only container-scoped
Blob tools) and `blob_seed.py` (one seed blob using a separate writer identity).
All runtime code is self-contained in this checkout's `extensions` directory.

Focused offline checks: `python -m pytest tests/test_extensions*.py -q`.
Pinned native schema checks skip when the local environment does not contain
LiteLLM 1.110.2. Verify the actual deployed image, not a local mock:

```powershell
@'
from importlib.metadata import version
from litellm.proxy._types import GenerateKeyRequest
from litellm.types.mcp_server.mcp_server_manager import MCPServer
assert version("litellm") == "1.110.2"
key = GenerateKeyRequest.model_validate({
    "models": ["enterprise-chat"], "allowed_routes": ["/chat/completions", "/v1/chat/completions", "mcp_routes", "agent_routes"],
    "object_permission": {"mcp_servers": ["blob-id"], "agents": ["hosted-id", "prompt-id"]},
})
assert key.object_permission.mcp_servers == ["blob-id"]
assert key.object_permission.agents == ["hosted-id", "prompt-id"]
server = MCPServer.model_validate({
    "server_id": "blob-id", "name": "blob", "server_name": "blob",
    "url": "http://fastmcp.gateway-user.svc.cluster.local:8000/mcp", "transport": "http",
    "auth_type": "oauth2_token_exchange", "token_exchange_profile": "entra_obo",
    "token_exchange_endpoint": "https://login.microsoftonline.com/tenant/oauth2/v2.0/token",
    "client_id": "schema-only", "client_secret": "schema-only", "scopes": ["api://mcp/.default"],
    "allow_all_keys": False,
})
assert server.token_exchange_profile == "entra_obo" and not server.allow_all_keys
print("PASS deployed LiteLLM 1.110.2 key permissions and native MCP OBO schema")
'@ | kubectl --kubeconfig .local\kubeconfig -n gateway-shared exec -i deployment/litellm -- /app/.venv/bin/python -
```

Rendering checks are `kubectl kustomize platform\overlays\<profile>`, not Python.
