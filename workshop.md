---
published: false
type: workshop
title: Build an authenticated AI gateway with Foundry, APIM and LiteLLM
short_title: AI gateway lab
description: Explore models, custom MCP tools, Foundry IQ and Microsoft 365 WorkIQ through one authenticated Azure gateway.
level: intermediate
authors:
  - Lab maintainers
contacts:
  - https://github.com/yelghali/foundry-apim-litellm/issues
duration_minutes: 180
tags: azure, litellm, mcp, entra-id, apim
sections_title:
  - Start here
  - Architecture
  - Components
  - Prepare the lab
  - Understand authentication
  - Consume a model
  - Consume custom MCP tools
  - Query Foundry IQ
  - Query Microsoft 365 WorkIQ
  - Explore advanced scenarios
  - Validate and troubleshoot
  - Clean up
---

# Start here

Build and explore one gateway for model inference, tools and knowledge.
This lab follows the [MOAW workshop format](https://github.com/microsoft/moaw/blob/main/CONTRIBUTING.md):
one participant guide, with `---` separating pages. Detailed deployment and
operator references remain separate from the exercises.

By the end, you will be able to:

- Explain the roles of APIM, LiteLLM, AKS and the managed Azure backends.
- Consume a model and a custom FastMCP tool through the gateway.
- Retrieve indexed evidence with Foundry IQ.
- Query Microsoft 365 WorkIQ using your own delegated identity.
- Distinguish token forwarding, managed-identity authentication and OBO.

**Choose your entry point.** If an instructor has prepared the lab, start at
[Prepare the lab](#prepare-the-lab). To provision a new environment, follow the
[operator deployment guide](docs/deploy-from-scratch.md) first.

This is a billable, controlled lab, not a production reference implementation.
WorkIQ additionally needs tenant approval and a usage-based billing plan.
Do not upload confidential documents or use workplace write instructions.

---

# Architecture

```text
Browser or API consumer
  | gateway Entra access token + restricted LiteLLM key
  v
APIM Standard v2                         API VNet
  | private backend connection
  v
LiteLLM on AKS                          Backend VNet
  |-- managed PostgreSQL                keys and gateway state
  |-- Foundry model                     model inference
  |-- custom FastMCP on AKS --> Blob     authenticated tools
  |-- native Foundry IQ MCP --> Search   indexed knowledge
  |                              ^
  |                    Blob indexer + sample documents
  |-- hosted WorkIQ MCP                 Microsoft 365 user context
  `-- Foundry agents                    Responses and A2A
```

Foundry, Search and PostgreSQL are **managed services**, not AKS pods. APIM
authenticates the gateway caller; it does not bypass LiteLLM to call a model or
knowledge base. Private endpoints and network policy protect Azure backends.
WorkIQ is a separate Microsoft-hosted HTTPS service.

The browser demo serves static assets only. MSAL runs in the browser; the
frontend server neither stores user tokens nor proxies AI requests.

**Check your understanding:** which component authorizes the LiteLLM key?
Which service decides what Microsoft 365 information a user can access?

---

# Components

| Component | Responsibility | Repository |
|---|---|---|
| Terraform | Network, AKS, managed data services, Foundry and APIM | [infra](infra) |
| Kubernetes / Kustomize | Gateway and FastMCP deployments, identity bindings, private services | [platform](platform) |
| LiteLLM | Model routing, virtual keys, MCP registry and agent routes | [base registry](platform/base/litellm-config.yaml) |
| FastMCP | Our read-only Blob tools: `whoami`, `list_blobs`, `read_blob` | [server](extensions/fastmcp_server.py) |
| Foundry IQ | Native Search knowledge base, Blob indexing and retrieval | [preparation](lifecycle/foundry_iq.py) |
| WorkIQ | Hosted Microsoft 365 MCP `ask` tool | [consumer](examples/workiq.py) |
| Foundry agents | Hosted/prompt agents, Responses and A2A | [agents](agents/README.md) |
| Lifecycle commands | Explicit registration, consent, publication and key issuance | [operator reference](lifecycle/README.md) |
| Browser companion | Microsoft sign-in and model/IQ/WorkIQ actions | [frontend](demo/README.md) |
| Independent API examples | Actual protocol calls, bounded errors and expected-result checks | [examples](examples) |

There are three gateway profiles, not three different products:

- **Shared:** backend calls use the shared gateway managed identity.
- **Dedicated:** a separate gateway deployment/identity; not caller passthrough.
- **Delegated-user:** native OBO for Blob MCP and explicit agent delegation.
  Model calls and normal Foundry IQ still use workload identity.

Start with shared. Compare the other profiles only after the first path works.
Do not remove their configuration from a full deployment: each has independent
identities, keys and endpoints.

---

# Prepare the lab

## Prerequisites

- An approved Azure subscription, Entra tenant permissions, quota and budget.
- For operators: PowerShell 7, Python, Azure CLI, Terraform, kubectl/kubelogin,
  Docker and azd with Foundry extensions. See the [tool setup](docs/deploy-from-scratch.md#0-prepare-tools-and-authenticate).
- A VNet-connected operator or the documented [private operator connection](docs/private-operator.md).
- For WorkIQ: an authorized Microsoft 365 user, consent, applicable licensing,
  and a WorkIQ usage-based billing policy. A Copilot license or `az login` alone
  is not sufficient.

## Operator checkpoints

Do these once, in order; participants can use an already prepared environment.

| Checkpoint | Action | Ready when |
|---|---|---|
| Identity | Create the gateway, MCP and public-client Entra registrations using [lifecycle](lifecycle/README.md) | Gateway and MCP audiences are distinct; consent is explicit |
| Infrastructure | Apply the five [Terraform roots](docs/infrastructure.md) | Private network, AKS, database, Foundry/Search and APIM exist |
| Platform | Build/apply the [Kubernetes overlays](docs/platform.md) | FastMCP is ready; IQ preparation completes; gateway is ready |
| Agents (optional) | Follow [agent deployment](agents/README.md) and [registration](lifecycle/registration/README.md) for the advanced agent exercises | Published agent URLs are registered and gateways rolled out |
| Access | Issue consumer keys through the private admin tunnel | Each key has only the required model/routes/MCP/agent grants |
| Browser | Follow [frontend setup](demo/README.md) | Actual APIM `/demo/` loads and Microsoft sign-in succeeds |

Foundry IQ preparation is explicit and also runs in the agent predeploy hook:

```powershell
python -m lifecycle.foundry_iq --contract .local\infrastructure.json --apply
if ($LASTEXITCODE -ne 0) { throw "Foundry IQ preparation failed" }
```

It seeds fictional Blob documents, runs the native indexer, creates the
knowledge source/KB and verifies indexed evidence. Set `FOUNDRY_IQ_MCP_URL` in
each private live overlay from `data.foundry_iq_mcp_url` in the exported contract;
preserve the knowledge-base path and API-version query.

## Open the right UI

| UI | Use |
|---|---|
| `<APIM gateway URL>/demo/` | Participant browser actions against the real Azure gateway |
| `https://localhost:4443/ui/mcp-servers/` | Actual AKS LiteLLM administration through the private tunnel below |
| `http://localhost:8080/` | Optional frontend development; AI calls still go to Azure |

There is no second local Docker gateway to configure. Use the actual Azure
registry when checking whether Foundry IQ, WorkIQ or Blob is registered.

```powershell
kubectl --kubeconfig .local\kubeconfig -n gateway-shared `
  port-forward service/litellm 4443:443 --address 127.0.0.1
```

Keep that operator terminal running. Verify the lab certificate against
`.local\tls\gateway-shared\tls.crt` before accepting a browser exception.
With no separate UI credentials configured, login is `admin` and the password
is the private shared gateway master key. **Never load that admin key into the
participant app.** Do not expose administration through public APIM.

The browser needs a model/MCP-only consumer key. In a separate operator
terminal, with the tunnel running:

```powershell
$env:LITELLM_ADMIN_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\shared-admin-key).Path).Trim()
python -m lifecycle.issue_consumer_key --admin-url https://localhost:4443 `
  --certificate .local\tls\gateway-shared\tls.crt `
  --output .local\consumer-shared-iq-workiq.key `
  --models-and-tools-only --include-workiq
if ($LASTEXITCODE -ne 0) { throw "Consumer key issuance failed" }
Remove-Item Env:LITELLM_ADMIN_KEY
```

The issuer refuses to overwrite an existing key file. Reuse an approved
existing key or choose a new output filename; do not delete credentials blindly.
Existing keys do not automatically gain access to newly registered MCP servers.
Full agent exercises need a separately issued agent-enabled key, without
`--models-and-tools-only`.

## Prepare API credentials

The standalone consumers require only [their requirements](examples/requirements.txt).
An instructor supplies a gateway-audience token and a restricted consumer key
through an approved private process. On PowerShell 7:

```powershell
python -m pip install -r examples\requirements.txt
$env:GATEWAY_ENDPOINT = "<approved APIM URL including the profile API path>"
$env:GATEWAY_ACCESS_TOKEN = Read-Host "Gateway access token" -MaskInput
$env:LITELLM_VIRTUAL_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\consumer-shared-iq-workiq.key).Path).Trim()
```

Use raw values, without `Bearer`. The examples add the HTTP schemes. Do not
substitute an ARM, Graph, Search or model token for the gateway token, or use a
key from another profile. Tokens expire; obtain a new one when required.

---

# Understand authentication

Every request has separate identity boundaries:

1. **APIM:** Entra caller token for the gateway API.
2. **LiteLLM:** virtual key authorizing models, routes and MCP objects.
3. **Backend:** a token for the receiving model/MCP API, obtained as below.

| Path | Backend identity | Token acquisition / forwarding | Native or custom? |
|---|---|---|---|
| Model, all profiles | Gateway managed identity | Azure provider acquires/renews the model token | Native LiteLLM Azure provider |
| FastMCP, shared/dedicated | Gateway managed identity | AKS federated service-account assertion obtains an app-only MCP token | Custom workload-token attachment; standard Azure Identity SDK |
| FastMCP, delegated-user | User; gateway is the authorized client | Incoming gateway assertion is exchanged for a **new MCP-audience token** with `tools.read` | Native LiteLLM `oauth2_token_exchange` + `entra_obo` |
| Foundry IQ, all profiles | Gateway managed identity | Search token, scope `https://search.azure.com/.default` | Same custom workload-token hook; native MCP proxy and native KB |
| IQ ACL | Gateway operation identity plus user document identity | Workload Search bearer plus delegated Search proof in `x-ms-query-source-authorization` | Custom attachment/admission; native Search ACL filtering; no gateway OBO |
| WorkIQ, all profiles | Microsoft 365 user | Client acquires WorkIQ token; `x-mcp-workiq-authorization` selects its per-server bearer | Native LiteLLM forwarding; custom client sign-in/header code; no gateway OBO |
| FastMCP to Blob | FastMCP reader managed identity | Server acquires Storage token | Azure SDK; **not user OBO to Storage** |
| Agent routes | Service identity or explicitly delegated user, by profile | Native service A2A OIDC; custom Responses/delegated-agent compatibility hooks | See [activation reference](docs/platform.md#native-versus-custom-code) |

### Why the custom FastMCP auth code?

**Gateway token attachment:** the pinned LiteLLM v1.108.27 bearer-forwarding path
attaches an already supplied token; it does not acquire this lab's secretless
AKS federated MCP token for us. [The hook](extensions/mcp_workload.py) connects
`WorkloadIdentityCredential` to the native MCP client's instance-scoped
`resolved_auth`, renews credentials, binds them to an exact destination and
blocks redirects. Foundry IQ needs this hook too, for its Search token.
Azure Identity performs standard OAuth client credentials with a federated JWT
assertion; we have not implemented our own OAuth protocol.

**Receiving API policy:** because we own FastMCP, we implement its
[`TokenVerifier`](extensions/fastmcp_server.py) policy: signed Entra JWT,
tenant, audience, allowed client/principal and delegated scope. Microsoft
operates that receiving-service policy for WorkIQ and Search.

**Why not the other paths?** WorkIQ already has a client-acquired user token,
so native per-server forwarding suffices. Delegated FastMCP uses native Entra
OBO; our hook deliberately leaves that Blob route alone. This is not a claim
that LiteLLM lacks OAuth or client-credentials support generally. Private AKS
networking is not itself the reason for custom OAuth code.

![FastMCP: service identity versus native OBO](assets/fastmcp-auth.svg)

[Editable FastMCP diagram](assets/fastmcp-auth.excalidraw)

**OBO stops at FastMCP.** Both modes read Blob using FastMCP's own managed
identity. A user's `whoami` result is not proof of per-user Blob permissions.

---

# Consume a model

In the participant app, sign in with Microsoft, load the restricted key file,
then select **Check model**. Expect `DEMO_MODEL_OK`.

For an explicit API request with the three environment variables set:

```powershell
$headers = @{
  Authorization = "Bearer $env:GATEWAY_ACCESS_TOKEN"
  "x-litellm-api-key" = "Bearer $env:LITELLM_VIRTUAL_KEY"
}
$body = @{
  model = "enterprise-chat"
  messages = @(@{role = "user"; content = "Reply with exactly MODEL_OK"})
} | ConvertTo-Json -Depth 5
$result = Invoke-RestMethod -Method Post `
  -Uri "$env:GATEWAY_ENDPOINT/v1/chat/completions" `
  -Headers $headers -ContentType application/json -Body $body
if ($result.choices[0].message.content.Trim() -ne "MODEL_OK") {
  throw "The model did not return the expected marker"
}
```

**Expected:** an actual assistant result containing the requested marker, not
just HTTP 200. This is a separate model request; MCP tools are not invoked
implicitly. Never give the caller permission to override `api_base` or backend
credentials.

---

# Consume custom MCP tools

Our FastMCP server exposes `whoami`, `list_blobs` and `read_blob` through
`/blob/mcp`. A real MCP client initializes the session, sends
`notifications/initialized`, lists tools and then calls them.

Keep this exercise focused on MCP: invoke only the existing
[shared consumer's MCP check](examples/shared_service.py), not its full
model/agent sequence. The restricted model/MCP key from setup is sufficient.
With the common environment variables set:

```powershell
$infra = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$env:MCP_EXPECTED_CLIENT_ID = $infra.aks.identities.litellm.client_id
$env:MCP_EXPECTED_PRINCIPAL_ID = $infra.aks.identities.litellm.principal_id
@'
import os
import requests
from examples.shared_service import mcp

with requests.Session() as session:
    session.trust_env = False
    mcp(session, os.environ["GATEWAY_ENDPOINT"], {
        "Authorization": "Bearer " + os.environ["GATEWAY_ACCESS_TOKEN"],
        "x-litellm-api-key": "Bearer " + os.environ["LITELLM_VIRTUAL_KEY"],
    }, os.environ["MCP_EXPECTED_CLIENT_ID"],
       os.environ["MCP_EXPECTED_PRINCIPAL_ID"])
'@ | python -
if ($LASTEXITCODE -ne 0) { throw "Custom MCP validation failed" }
```

**Expected:** verified gateway backend identity, `authentication_mode=service`,
and `MCP_WORKLOAD_IDENTITY_OK` in `gateway-check.txt`.

To compare profiles, use a distinct endpoint/token/key for each:

| Profile | Example | Additional expected identity |
|---|---|---|
| Dedicated | [dedicated_service.py](examples/dedicated_service.py) | `MCP_EXPECTED_CLIENT_ID` / `MCP_EXPECTED_PRINCIPAL_ID` from `aks.identities.litellm-dedicated` |
| User OBO | [delegated_user.py](examples/delegated_user.py) | `MCP_EXPECTED_USER_ID` and `GATEWAY_OBO_CLIENT_ID`; actual gateway-audience **user** token |

In the delegated case, expect the user's `oid`, the gateway OBO client's `azp`,
`authentication_mode=user-obo`, and `tools.read`. The examples fail identity
mismatches before reading Blob; an HTTP status alone does not prove OBO.
Running either complete script also checks registered agents; use a
full-scenario key and the advanced agent setup for those complete comparisons.

---

# Query Foundry IQ

Foundry IQ is a native Search knowledge base exposed at `/iq/mcp`, not a custom
Python similarity-search service or the Blob reader.

In the browser select **Retrieve + answer**, then expand the retrieved evidence.
Or run the independent example with the common gateway credentials:

```powershell
python examples\foundry_iq.py
```

**Expected:** actual indexed `ORION-742`, rollback window **17 minutes**, and
an `orion-runbook.txt` source reference, followed by a separate grounded
`enterprise-chat` request. The fictional documents live in [data/knowledge](data/knowledge).
The answer must not come solely from model prior knowledge.

![Foundry IQ authentication](assets/foundry-iq-auth.svg)

[Editable Foundry IQ diagram](assets/foundry-iq-auth.excalidraw)

All profiles query normal IQ as the gateway managed identity, with
`Search Index Data Reader` granted at Search-service scope in this lab.
The fixed KB route limits what is exposed through LiteLLM; it does not narrow
the identity's Azure RBAC grant. The browser user is **not** the Search caller.
Do not put permission-sensitive documents into this shared corpus.

---

# Query Microsoft 365 WorkIQ

WorkIQ is Microsoft's hosted MCP service at
`https://workiq.svc.cloud.microsoft/mcp`; this registration exposes only `ask`.
It is not Foundry IQ, and the AKS managed identity cannot replace the user.

## Enable narrowly, before calling

The tenant must have the WorkIQ resource service principal. An authorized
administrator can create it if missing:

```powershell
az ad sp create --id fdcc1f02-fc51-4226-8753-f668596af7f7
```

Inspect an existing principal rather than recreating it. Complete approved
delegated permission/consent and conditional-access requirements.
In Microsoft 365 admin center, configure **Copilot > Cost management**:

1. Scope the plan to a dedicated test-user group and **Work IQ API only**.
2. Link the approved pay-as-you-go Azure subscription/resource group.
3. Set the approved monthly credit limit; disable automatic inclusion of new services.
4. Activate, reload and verify the saved policy, user eligibility and limit.
5. Check overlapping policies: do not assume the smallest limit always applies.

A previous lab used **1,000 credits/month**; verify current rates and policy
semantics rather than treating this as a guaranteed dollar limit. This policy
does not cap AKS, APIM, database, Search or Foundry charges.
See Microsoft's [enablement guidance](https://learn.microsoft.com/en-us/microsoft-365/copilot/extensibility/work-iq/enable-work-iq).

## Run the scenario

In the participant app, select **Ask WorkIQ**. MSAL obtains a separate WorkIQ
token for the active account, reusing Microsoft SSO where policy permits.
Consent or MFA can still require interaction.

For CLI use, the operator/helper uses the published Microsoft public client
and an OS-encrypted per-user cache:

```powershell
$tenant = az account show --query tenantId -o tsv
python -m lifecycle.workiq login --tenant-id $tenant `
  --token-cache .local\workiq-user-cache.bin
$env:WORKIQ_QUESTION = "What verification value is in my WorkIQ gateway smoke test document?"
$env:WORKIQ_EXPECTED_TEXT = Read-Host "Independently known document value" -MaskInput
python -m lifecycle.workiq consume --tenant-id $tenant `
  --token-cache .local\workiq-user-cache.bin
```

Prepare a synthetic Microsoft 365 document the user may read and wait for it
to become discoverable. Keep the expected value out of the question.
The helper silently renews where possible; otherwise log in again. Azure CLI,
ARM and Graph tokens are not interchangeable with a WorkIQ token.
The browser instead uses the approved lab public-client registration.

## Understand the three credentials

```text
Client -> APIM / LiteLLM
  Authorization: Bearer <gateway token>
  x-litellm-api-key: Bearer <restricted consumer key>
  x-mcp-workiq-authorization: Bearer <delegated WorkIQ token>

LiteLLM -> WorkIQ
  Authorization: Bearer <same delegated WorkIQ token>
```

LiteLLM's native `x-mcp-<alias>-authorization` mapping selects `alias: workiq`;
`auth_type: bearer_token` attaches the supplied credential. It does **not**
exchange or refresh it. Our [client](demo/protocol.js) sets that header;
native LiteLLM performs forwarding. WorkIQ enforces its user permissions,
tenant policy and billing.

![WorkIQ delegated authentication](assets/workiq-auth.svg)

[Editable WorkIQ diagram](assets/workiq-auth.excalidraw) |
[Native header forwarding](https://docs.litellm.ai/docs/mcp_config_reference) |
[Native Entra OBO: a different feature](https://docs.litellm.ai/docs/mcp_obo_auth#microsoft-entra-id-azure-ad)

**Expected:** a real tool answer matching independent evidence.
`tools/list`, a successful sign-in or a plausible nonempty answer alone is
not grounded-answer acceptance. The demo profile question checks identity,
not every document/mail/Teams data source.

The app selects the same account for both user tokens, but the gateway does
not enforce that their principals match. Use separate per-user keys/caches;
production multi-user isolation needs additional enforcement. Exposing only
`ask` is not a natural-language read-only policy: keep questions read-only.

---

# Explore advanced scenarios

Complete the main scenarios first. These remain supported; they are not extra
prerequisites for understanding the gateway.

| Scenario | Exercise / expected evidence |
|---|---|
| Document-aware IQ | Follow [native Search ACL setup](docs/foundry-iq-acl.md). `/iq-acl/mcp` adds a delegated Search proof to the gateway Search bearer. Require allowed marker/source, denied-marker absence, excluded-index control and same-user grant-swap proof. Not gateway OBO. |
| Responses agents | The full profile examples check `hosted-agent-responses` / `prompt-agent-responses`, exact result markers and the real returned agent reference. |
| Blocking A2A | Run [hosted_a2a_blocking.py](examples/hosted_a2a_blocking.py) with an agent-enabled key; require an actual completed artifact. |
| Background A2A | Run [hosted_a2a_async.py](examples/hosted_a2a_async.py); require a Task ID, separate `GetTask` calls and completed result `391`. Every call uses `A2A-Version: 1.0`. |
| Logging/correlation | Follow the single [LiteLLM 1.108.27 correlation README](https://github.com/yelghali/foundry-apim-litellm/blob/main/scenarios/log-correlation/README.md), also available as a [30-minute MOAW lab](https://aka.ms/ws?src=gh:yelghali/foundry-apim-litellm/main/scenarios/log-correlation/README.md). Individual virtual keys identify developers; native call IDs link Azure filter decisions. Query blocked, filtered and successful records/counts directly through the LiteLLM API. No client headers or prompt logging required. |

Normal audit events are metadata-only. Content capture and synthetic filtering
fixtures are explicit opt-ins; do not enable them on ordinary workplace traffic
or mistake a filtered HTTP 200 for an unfiltered successful completion.

---

# Validate and troubleshoot

## Offline checks

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest tests -q
Push-Location demo
npm ci
npm test
npm run build
Pop-Location
```

These are local regression/build checks, not proof of cloud acceptance.
The native schema tests require the pinned LiteLLM distribution and can skip
when it is not installed; inspect the test summary.

## Live checks

With the deployment, approved WorkIQ billing, user login/cache and restricted
key prepared, the operator can run:

```powershell
python scripts\validate_iq_demo.py --profile shared `
  --key-file .local\consumer-shared-iq-workiq.key
```

This runner gets a gateway test-caller token outside the consumer scripts.
Actual model/Blob/IQ/WorkIQ requests go through public APIM. It independently
reads the expected WorkIQ profile answer from Graph without printing it.
Use `dedicated` or `user` with that profile's own key and prerequisites.
For registered agents/ACL/hosted MCP, use a full-scenario key and add
`--existing-consumers --include-acl --hosted-mcp`.

| Symptom | Check |
|---|---|
| APIM `/demo/` returns 500 or times out | Is AKS running, and is `gateway-demo/demo-ui` ready? |
| Frontend works but LiteLLM crashes | Is managed PostgreSQL running? Check migrations and gateway readiness, not just static UI HTTP 200. |
| Cannot open `localhost:4443` | Reopen the private port-forward after pod/cluster restart. Verify the lab TLS certificate. |
| Expected MCP server missing | Use the actual Azure dashboard, apply the complete intended registry and roll out LiteLLM. |
| Gateway 401 | Wrong/expired gateway token, wrong audience, invalid key or cross-profile key reuse. |
| MCP 403 | The key may lack that MCP object's explicit grant. New servers do not upgrade old keys. |
| WorkIQ tool error | Check delegated token, tenant consent/policy, billing and user eligibility. A tool error is not necessarily gateway HTTP 401/403. |
| IQ returns no expected evidence | Check the native indexer/KB preparation and source reference before asking the model. |

**Known limits:** this lab is not a certification of multi-user isolation,
every WorkIQ data source, per-user Blob permissions, streaming/cancellation,
agent crash durability or conversation continuation. Pinned dependencies have
reported security alerts; review [Dependabot](https://github.com/yelghali/foundry-apim-litellm/security/dependabot)
before reuse. Private FastMCP currently uses authenticated VNet HTTP; trusted
TLS and production hardening remain separate work.

---

# Clean up

1. Stop local frontend and private operator tunnels. Disconnect the browser app;
   this clears its key/results/session cache, not the global Microsoft session.
2. Revoke test consumer keys through the private native admin API. Keep admin
   keys, token caches, TLS material and state out of Git.
3. Remove temporary operator pods/ConfigMaps and isolated logging fixtures
   using their documented lifecycle commands.
4. Review Terraform destroy plans in reverse dependency order for **this lab's
   states only**. See [infrastructure cleanup](docs/infrastructure.md#acceptance-and-cleanup).
   Do not recursively delete resource groups, state or shared resources.
5. Separately review the WorkIQ billing policy/resource and Entra registrations:
   they are not automatically removed by Terraform infrastructure teardown.

Stopping AKS does not stop managed PostgreSQL or other services. Stopping both
still does not remove APIM, Search, storage or other charges. Verify remaining
resources and costs rather than treating a stopped app as complete cleanup.
