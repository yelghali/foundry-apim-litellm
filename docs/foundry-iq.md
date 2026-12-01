# Foundry IQ: Blob to knowledge base to LiteLLM

Foundry IQ is a **required part of this demo**, not an optional overlay. The
normal Terraform/platform/azd/registration sequence deploys it alongside the
model, Blob tools and agents.

## What the request actually calls

```text
Consumer: gateway Entra token + restricted LiteLLM key
  -> APIM /ai-<profile>/iq/mcp
  -> LiteLLM registration "foundry_iq" (server ID "foundry-iq", alias "iq")
  -> native Foundry IQ knowledge-base MCP endpoint
  -> Search-index knowledge source
  -> Azure AI Search index
       ^
       | native Blob indexer, using the Search managed identity
       |
     Dedicated sample-document Blob container
```

The KB is a real Azure AI Search/Foundry IQ resource, not a custom Python
similarity-search wrapper or the existing FastMCP Blob reader. `read_blob`
reads a named blob; IQ retrieves evidence relevant to a question from the
indexed corpus. Both appear in the same LiteLLM registry with separate
object permissions.

Terraform owns the Azure management-plane resources. The small lifecycle
script uses the Search data-plane APIs for index/KB definitions and ingestion;
it is not a Kubernetes manifest renderer and does not hide a second deployment
framework. Its declared azd hook and standalone command execute the same code.

The independent consumer first invokes the KB's native
`knowledge_base_retrieve` MCP tool through LiteLLM. It checks the indexed demo
fact and source evidence, then calls the normal `enterprise-chat` model
through LiteLLM using the retrieved evidence as context. These are explicit
consumer calls, not an invisible agent or a second model gateway.
LiteLLM exposes the tool as `iq-knowledge_base_retrieve`; the consumer discovers
the tool and validates its argument schema before passing
`{"queries":["Orion deployment rollback window and recovery verification code"]}`.

The committed [Orion runbook](../data/knowledge/orion-runbook.txt) and
[access guide](../data/knowledge/access-guide.txt) are fictional input documents.
The verification fact is **ORION-742**, with a rollback window of **17 minutes**.
The consumer must retrieve these facts and a source reference before calling
the model; the values are not accepted from the model's prior knowledge alone.

## Ownership and deployment order

| Layer | Owner / visible integration | Purpose |
|---|---|---|
| Search, storage, identities, role grants and network | [Terraform](infrastructure.md) | Private Search and Blob connectivity; no Search API keys in the gateway |
| Index/data source/indexer, knowledge source and KB | [IQ lifecycle](../lifecycle/foundry_iq.py) | Seed the sample, run native Blob indexing and wait for queryable evidence |
| Automatic preparation before agent deployment | [azd manifest](../agents/azure.yaml), [declared script](../agents/hooks/Initialize-FoundryIQ.ps1) | Required `predeploy` step; fails rather than treating an empty index as ready |
| MCP registration | [Base config](../platform/base/litellm-config.yaml), [service registry](../lifecycle/registration/components/service/litellm-config.yaml), [delegated registry](../lifecycle/registration/components/delegated/litellm-config.yaml) | All standard profiles include `foundry-iq`; registration must preserve it |
| Backend authentication | [Workload MCP hook](../extensions/mcp_workload.py) | Renewable Search-audience token attached only to the exact registered KB endpoint |
| Consumer access | [Key issuer](../lifecycle/issue_consumer_key.py) | Native LiteLLM object permission for both Blob and IQ; model aliases remain restricted |
| Consumption | [Standalone example](../examples/foundry_iq.py) | Actual retrieval/source check and grounded model answer |

1. Follow the [from-scratch guide](deploy-from-scratch.md): register Entra apps,
   apply the standard Terraform roots, export the contract, and deploy the
   platform using the actual output settings.
2. Set `FOUNDRY_IQ_MCP_URL` in each ignored live platform overlay to the exact
   KB MCP endpoint in the Terraform contract. Preserve its API-version query.
   The endpoint contains no token or secret.
3. During first platform deployment, wait for shared FastMCP (the private
   operator hop), run the same lifecycle command below, then restart/wait for
   LiteLLM. This avoids depending on a fully loaded KB registry before the KB
   exists. Use the normal [azd deployment](../agents/README.md) afterward.
   `predeploy` calls the explicit IQ preparation script before deploying agents.
   Terraform still owns the infrastructure; this hook owns Search data-plane
   definitions and sample ingestion only.
4. Apply the standard full registration component and roll out LiteLLM after
   ConfigMap changes. Do not copy an old replacement config that omits IQ.
5. Issue a new restricted consumer key after registration. Existing keys do
   **not** automatically gain access to a newly registered MCP server.
6. Run the consumer below with the same gateway endpoint/token/key variables
   as the other examples.

For private data-plane setup, use a VNet-connected operator or the lifecycle
script's explicit Kubernetes network hop. Do not enable public Search/Blob
access just to populate the corpus.

The standalone first-deployment operation is visible and can also be rerun:

```powershell
python -m lifecycle.foundry_iq --contract .local\infrastructure.json --apply
if ($LASTEXITCODE -ne 0) { throw "Foundry IQ preparation failed" }
```

The exact nonsecret Terraform output fields are:

```powershell
$infra = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$infra.data.search_endpoint
$infra.data.knowledge_container
$infra.data.knowledge_index
$infra.data.knowledge_source
$infra.data.knowledge_base
$infra.data.foundry_iq_mcp_url
```

Copy the last value into `FOUNDRY_IQ_MCP_URL` in each local overlay's
`settings.env`. The validated native data-plane/MCP API version is
`2025-11-01-preview`. Do not drop its query or change the knowledge-base path.
The lifecycle writes a nonsecret verification receipt under
`.local/foundry-iq-verification.json`, including indexer status, processed/indexed
document counts, the knowledge source and the actual cited retrieval response.

## Consume it

Use the [consumer token/key commands](consumers.md#operator-commands-after-a-fresh-deployment)
for the selected profile, then:

```powershell
python .\examples\foundry_iq.py
```

For an existing shared-service demo, keep the old key until the new one is
tested. With the documented private admin tunnel on local port 5440 running:

```powershell
$env:LITELLM_ADMIN_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\shared-admin-key).Path).Trim()
python -m lifecycle.issue_consumer_key --admin-url https://localhost:5440 `
  --certificate .local\tls\gateway-shared\tls.crt `
  --output .local\consumer-shared-iq.key
if ($LASTEXITCODE -ne 0) { throw "IQ consumer key issuance failed" }
Remove-Item Env:LITELLM_ADMIN_KEY
$env:LITELLM_VIRTUAL_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\consumer-shared-iq.key).Path).Trim()
# Keep the selected profile's GATEWAY_ENDPOINT and GATEWAY_ACCESS_TOKEN.
python .\examples\foundry_iq.py
```

The issuer derives a unique alias from the new output filename; it does not
try to reuse the existing `demo-consumer` alias. Use a new filename (or an
explicit `--key-alias`) for another issuance. It refuses to overwrite an
existing credential file. Use the matching admin port/certificate/key and
consumer endpoint for the dedicated or user profile.

The file is intentionally self-contained and readable, including MCP
initialization, tool discovery/call and the model request. It does not import
deployment helpers or fetch administrative credentials. A missing KB tool,
empty results, wrong fact, missing source evidence, or failed model request
is a failure—not a success-shaped fallback.

## Authentication and limits

- Caller -> APIM: token for **this demo's gateway API**, not ARM, Search, or
  Azure OpenAI; plus a restricted native LiteLLM key.
- LiteLLM -> IQ: its pod workload identity requests
  `https://search.azure.com/.default`. The caller cannot supply a different
  Search URL or backend token.
- Search -> Blob: the Search service's managed identity has read access to
  the dedicated indexed container. Indexing uses no storage account key.
  An approved Search-to-Blob shared private link carries the indexer traffic.
- The operator creates Search definitions/ingests sample data with explicit
  deployment permissions; consumers receive query access only.
- All three profiles use **service-identity IQ retrieval**. The user profile's
  existing Blob/agent OBO behavior is unchanged, but IQ does not claim user
  token passthrough, per-user document ACL filtering or delegated Search OBO.

The corpus is fictional demo content, suitable for a shared service identity.
Do not upload confidential documents and assume this example enforces their
individual user permissions. A separate permission-filtering design and tests
are required before indexing user-sensitive content.

See the separate [native document-ACL scenario](foundry-iq-acl.md) for a
protected index/KB, delegated Search user proof, and explicit allow/deny and
excluded-index checks. Do not mix its protected documents into this
service-only KB.

The demo uses minimal/extractive KB retrieval: no separate query-planning
model deployment is required. Grounded answer generation is the explicit
LiteLLM model call in the consumer. Search/semantic retrieval and model usage
can incur Azure charges. Pinned API/version details and actual live acceptance
results are recorded in [validation](validation.md).

## Product references

- [Foundry IQ pipeline tutorial](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-create-pipeline)
- [Knowledge-base retrieval and native MCP endpoint](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-retrieve)
- [azd command/event hooks](https://learn.microsoft.com/azure/developer/azure-developer-cli/azd-extensibility)
