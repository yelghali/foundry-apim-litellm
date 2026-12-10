# Foundry + APIM + LiteLLM

A standalone, phased demo. This repository does **not** depend on the Shared
Foundry Accelerator, its Day 0/Day 1 scripts, or a Python manifest renderer.

**Interactive demo:** see the [browser/UI and API walkthrough](demo/README.md).
The companion app supports Microsoft sign-in, a restricted key file, real
Foundry IQ retrieval/grounding and WorkIQ queries through APIM/AKS. The native
local LiteLLM admin UI is a separate operator experience.

## Architecture

```text
Consumer
  | Entra caller token + restricted LiteLLM consumer key
  v
API VNet
  APIM Standard v2 (public HTTPS, dedicated outbound integration subnet)
  |
  | Peering + explicit private LiteLLM backend address
  v
Backend VNet
  AKS
    LiteLLM -------- private endpoint -> Azure PostgreSQL Flexible Server (TLS)
      |                  Managed Azure service; NOT a PostgreSQL pod
      |------ private FastMCP -------- private Blob
      |------ Foundry IQ KB (native MCP)
      |          `-- Azure AI Search index <-- Blob indexer <-- demo documents
      |------ WorkIQ hosted MCP (public HTTPS, delegated Microsoft 365 user)
      |
      `------ Foundry private endpoints
                 |-- private model
                 |-- prompt agent: A2A + Responses
                 `-- hosted agent: A2A jobs + Responses
                       Runtime egress through a delegated agent subnet
                       Private image registry, model and MCP access
```

Foundry, Azure AI Search and PostgreSQL are managed Azure services. Private endpoints and
supported network injection connect them to the backend VNet; they are not
AKS workloads. APIM does not directly invoke the model, agent or database.
It does not bypass LiteLLM to query the IQ knowledge base either.

## Five phases, five clear responsibilities

| Phase | Native tool/files first | What it owns |
|---|---|---|
| **1. Infrastructure** | [Separate Terraform roots](infra) | Network, AKS, managed PostgreSQL/data, Foundry IQ/Search and separate APIM |
| **2. Platform** | [Plain Kubernetes YAML/Kustomize](platform) | LiteLLM, private FastMCP, services, workload identity bindings and configuration |
| **3. Knowledge and agents** | [azd azure.yaml](agents/azure.yaml) | Required IQ preparation hook, then hosted/prompt agent versions in the existing Terraform-owned project |
| **4. Registration** | [Explicit lifecycle files/commands](lifecycle) | Publish any unsupported endpoint metadata, register agents and issue scoped consumer keys |
| **5. Consumption** | [Independent Python examples](examples) | Models, Blob MCP, Foundry IQ retrieval/grounded answer, agent Responses and blocking/background A2A |

No phase silently creates resources owned by another. There is no `render.py`,
no Kubernetes PostgreSQL deployment and no authentication sidecar.
Small custom operator scripts run **after infrastructure/platform** steps.
The declared azd `predeploy` hook prepares the required Foundry IQ data plane;
it creates no infrastructure and fails deployment if indexing/KB setup fails.

## Foundry IQ is included

The standard demo includes a private Azure AI Search service, Blob-indexed
sample documents, a Search-index knowledge source and a real Foundry IQ
knowledge base. LiteLLM exposes the KB's native MCP tool at `/iq/mcp`;
consumers do not receive Search credentials or call a substitute RAG server.

Follow [Foundry IQ: deploy, index, expose and consume](docs/foundry-iq.md).
The standalone example first retrieves actual indexed evidence through
APIM/LiteLLM, checks its source, then asks the normal LiteLLM model route for
a grounded answer. All profiles use the gateway workload identity for IQ;
this is not document-level user authorization or delegated Search OBO.

The separate [IQ document-ACL scenario](docs/foundry-iq-acl.md) adds a protected
KB/index and `/iq-acl/mcp`. It keeps service authorization on workload identity
while supplying a real delegated Search user token for native document
permission evaluation. The original `/iq/mcp` scenario is unchanged.
KB source/index scoping and document ACLs are different controls; the guide
explains and tests both.

## WorkIQ MCP scenario

The separate [Microsoft 365 WorkIQ scenario](docs/workiq.md) registers the
hosted WorkIQ MCP endpoint through LiteLLM at `/workiq/mcp`, exposing only
Copilot `ask`. Access requires an explicitly granted consumer key and a
separate delegated WorkIQ user token; it does not use the gateway workload
identity or Foundry IQ. The guide explains all three authentication credentials,
tenant consent, required usage-based billing, and measured validation limits.
Real public APIM/AKS API tests passed on shared, dedicated and delegated-user
profiles. Both the local-hosted and Azure-hosted browser companion passed
Microsoft sign-in and real model/IQ/WorkIQ requests. The WorkIQ profile answer
was independently verified; it is not a document-grounding certification.

## Before starting

**New deployment:** start with the [from-scratch walkthrough](docs/deploy-from-scratch.md).
It links the exact commands in dependency order, including new Entra app
registrations and consent. The sections below explain ownership; they are not
a shortcut for deploying unedited example manifests.

- Azure subscription, permissions to create resources/roles and available
  model/AKS/PostgreSQL/APIM capacity.
- Hosted agent preview enabled in a supported region for your subscription.
- Azure CLI, Terraform, kubectl/kubelogin and azd with Foundry extensions.
- An approved VNet-connected operator/runner for private data-plane deployment.
- Budget approval: APIM, AKS, managed PostgreSQL and private registries incur charges.

Use your own reviewed variables; do not copy live subscription identifiers
from a validation receipt. Terraform states and credentials belong in ignored
`.local/` or an approved remote backend, never Git.
Create the gateway/MCP Entra resource registrations before Terraform so APIM
receives its own gateway API audience. Credential creation in private Key Vault
is a separate later operation after the shared platform is Ready.

## 1. Terraform

Each root has its own state and inputs. Deploy network first; its output IDs
are explicit inputs to the remaining roots. AKS/data/Foundry/APIM can then
provision independently where their input dependencies are ready.

```powershell
terraform -chdir=infra\network init
terraform -chdir=infra\network plan -var-file=..\..\.local\network.tfvars.json
terraform -chdir=infra\network apply -var-file=..\..\.local\network.tfvars.json

# Continue with the exact input/output steps in docs/infrastructure.md.
# Review every plan. No wrapper auto-approves destructive state migration.
```

See each root's example variables and [infrastructure guide](docs/infrastructure.md)
for exact contracts. The APIM root uses the backend VNet's **reserved private
LiteLLM address**, not a fabricated public URL.

## 2. Kubernetes platform

Create the [Entra registrations](lifecycle/README.md#new-entra-registrations-before-platform-settings)
before filling MCP authentication settings. Then edit the clearly marked
settings/overlay values with Terraform outputs, build
the gateway/FastMCP images, create the documented secrets through Key Vault/
the explicit operator step, then inspect and apply native YAML:

```powershell
# After copying/editing your ignored live overlay and bootstrapping its Secrets:
kubectl kustomize .local\shared-live
kubectl --kubeconfig .local\kubeconfig apply -k .local\shared-live
```

Read [platform deployment](docs/platform.md). Managed PostgreSQL requires
TLS and a database credential. We do not claim automatic Entra database-token
renewal through LiteLLM/Prisma unless that path is independently validated.

## 3. azd agents

See [agent deployment](agents/README.md).

```powershell
azd -C agents env new demo
# Set the Terraform-owned project, model and image inputs shown in agents/README.md.
azd -C agents ai agent doctor --local-only
azd -C agents deploy hosted --preview
azd -C agents deploy hosted
azd -C agents deploy prompt
```

The native existing-project binding can require `azd provision` after preview;
the explicit Foundry provider references the Terraform-created endpoint and
contains no infrastructure/model declarations. Do not use `azd up` to create
duplicate infrastructure. A private
project requires private operator connectivity; the [temporary tunnel option](docs/private-operator.md)
is explicit, scoped and removed after deployment.

## 4. Register and authorize

Agent deployment and LiteLLM registration are separate. Registration is
declarative Kubernetes configuration: review the registered Foundry URLs,
apply the registration overlay/configuration, then roll out LiteLLM.
Do not maintain competing database/API and YAML registries.

The installed azd version rejects prompt `agentEndpoint` fields. The small
[prompt publication script](lifecycle/publish_prompt_endpoint.py) only
publishes an **existing deployed version**; it does not provision infrastructure.
Hosted publication uses native azd endpoint/card configuration.

After both agents are registered, [issue a consumer key](lifecycle/issue_consumer_key.py)
through the private admin tunnel. It grants the approved model aliases, both
registered agents and the fixed MCP server—not unrestricted management access.
Never use the administrative key in application examples.

## 5. Consume: readable snippets, not a framework

The [examples](examples) deliberately duplicate their request/response code.
There is no shared `ScenarioChecks` abstraction hiding the calls.

- Shared service identity: LiteLLM invokes backends as its shared pod identity.
- Dedicated service identity: a separate deployment/identity, **not consumer-app passthrough**.
- Delegated user identity: native MCP OBO and explicit custom agent OBO;
  the model route still uses the pod identity.

[Consumer guide and environment variables](docs/consumers.md).

For hosted A2A jobs:

```text
SendMessage + A2A-Version: 1.0 + returnImmediately: true
  -> actual Task ID/state
  -> separate GetTask calls with the same version
  -> completed artifacts (not echoed user history)
```

Blocking calls use `returnImmediately: false`. A background submission can
still take seconds; cancellation, cross-user Task isolation, crash durability
and streaming are not certified by a successful single-user test.
The Responses examples are single-turn. Hosted UI conversation continuation
using `previous_response_id` is not certified by these tests.

## Native features versus necessary custom code

| Path | Implementation |
|---|---|
| Model workload identity | Native LiteLLM Azure provider |
| Service A2A workload federation | Native LiteLLM OIDC |
| Delegated MCP OBO | Native LiteLLM Entra token exchange |
| Workload MCP | Custom in-process renewable-token HTTP auth |
| Foundry IQ KB | Native knowledge-base MCP and Blob indexing; scoped workload-token attachment uses the same in-process MCP auth extension |
| WorkIQ MCP | Native per-server delegated bearer forwarding; client-side public-client OAuth and encrypted token cache |
| Agent Responses | Custom pre-call callback, fixed endpoint and preview URL compatibility |
| Agent user OBO | Custom in-process assertion validation/token exchange |
| GetTask forwarding | Pinned compatibility wrapper correcting legacy normalization |

See [extensions](extensions) and the [platform guide](docs/platform.md) for
where each function is loaded. Kubernetes YAML makes activation explicit;
it does not make custom Python a native product feature.

## Logging and customer request correlation

New to logging? Start with [one request, three log records](docs/logging-walkthrough.md):
instance names, the difference between native and custom logs, and tested
queries with actual responses.

Start with the [customer article: LiteLLM to Foundry correlation](docs/litellm-foundry-correlation.md)
for the flow diagram, header roles, API key versus identity explanation and
copyable KQL.
See [how to enable it on AKS or on-premises](docs/enable-litellm-correlation.md)
for the two exact integration settings already enabled in this demo.

The [logging guide](docs/logging.md) covers inference correlation between
LiteLLM and Azure Foundry: authenticated consumer attribution, gateway and
upstream request IDs, failures, prompt blocks, and filtered HTTP 200 responses.
Normal events are metadata-only; prompt/response capture is an explicit,
sensitive-data opt-in. The design does not require customer-owned APIM and
does not pretend a shared Foundry credential identifies each developer.

The [logging consumer](examples/inference_logging.py) produces credential-free request-ID
receipts for real success/filter/stream tests. Isolated harmless Azure
blocklist fixtures exercise filtering without altering the ordinary model
deployment. See the guide for Azure collection, queries and validated limits.

## Safety and limitations

This is a controlled demo, not production-ready software. GitHub reports open
dependency alerts, including critical FastMCP instances. Read the
[current validation and dependency warnings](docs/validation.md#dependency-alerts-production-reuse-is-not-approved)
before reusing it outside the test environment.

Private backend endpoints are mandatory in the target design. Private MCP
currently uses authenticated HTTP within the VNet; trusted HTTPS remains
production hardening. The hosted agent's own model/MCP calls use its runtime
identity, not automatic delegated-user propagation. Secrets include PostgreSQL
password, LiteLLM admin/consumer keys and the confidential OBO app credential.

The existing accelerator demo environment is a separate deployment/state.
No automatic import, state splitting or resource deletion is performed.

The test subscription rejected PostgreSQL provisioning in East US 2. The
validated managed PostgreSQL server therefore runs in Central US with
**public access disabled and Private Link in the backend VNet**. There are
still exactly two customer VNets; no third database VNet is required.
See the infrastructure guide for regional prerequisites and this trade-off.

## Offline validation

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest tests -q
```

These are protocol/configuration/extension unit tests, not cloud acceptance.
The [independent consumer scripts](examples) must be run separately against
the actual deployed endpoints with approved consumer credentials.

See the [real Azure validation receipt](docs/validation.md) for what was
actually deployed, passed, and remains outside the acceptance scope.
