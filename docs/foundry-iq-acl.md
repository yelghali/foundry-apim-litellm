# Foundry IQ: index scope and document ACL scenario

This is a **separate scenario**. The existing `/iq/mcp` route keeps its shared
service-identity behavior. Do not index permission-sensitive content there and
assume a LiteLLM key supplies document-level authorization.

## Different authorization boundaries

| Layer | What it restricts | What it does not do |
|---|---|---|
| LiteLLM consumer key | Which registered KB/MCP server the consumer can call | Does not decide which documents a user may see |
| Search operation RBAC | Whether the service identity may query Search/KBs at its assigned scope | Does not turn an app-only identity into the document-permission user |
| KB knowledge-source configuration | Which configured Search indexes participate in that KB's retrieval | Is not, by itself, a document ACL or a replacement for Azure RBAC |
| Native Search permission filtering | Which indexed documents the authenticated user may retrieve | Does not replace the caller's Search data-plane role |

A KB references administrator-controlled knowledge sources. Each `searchIndex`
source identifies an index. Referencing two sources includes those two indexes;
an index not referenced by the KB is outside its retrieval scope. A caller
can't expand that scope by writing a different index name in the question.

Azure role assignments still matter: the demo's gateway identities have
Search reader access at the service scope. Fixed endpoint/registry routing
constrains this gateway's surface, but the KB's source list does not magically
remove that identity's Azure permissions elsewhere. Azure AI Search also
supports index-scoped reader/contributor assignments; service authorization
and document authorization remain distinct.

Every sensitive source needs the appropriate permission configuration. Do not
attach an unprotected copy of the same documents to this KB, or leave that copy
queryable through the service-only KB, and assume another source's ACLs will
protect it. KB/source configuration and trusted publishing are administrative
responsibilities. Elevated-read privileges belong only to trusted operators,
never to this consumer route.

## Provision and populate the separate scenario

The existing Search service and private networking are reused. The scenario's
names are separate from the Blob-indexed service demo:

| Resource | Name |
|---|---|
| Protected index | `demo-knowledge-acl` |
| Protected knowledge source | `demo-acl-source` |
| Protected KB | `demo-knowledge-acl` |
| Excluded-index positive control | `demo-knowledge-acl-excluded` |

From the repository root, after the standard demo is Ready:

```powershell
terraform -chdir=infra\data plan -var-file=..\..\.local\data.tfvars.json
if ($LASTEXITCODE -ne 0) { throw "Data plan failed; resolve authentication/errors before apply" }
terraform -chdir=infra\data apply -var-file=..\..\.local\data.tfvars.json
if ($LASTEXITCODE -ne 0) { throw "Data apply failed" }
terraform -chdir=infra\apim plan -var-file=..\..\.local\apim.tfvars.json
if ($LASTEXITCODE -ne 0) { throw "APIM plan failed" }
terraform -chdir=infra\apim apply -var-file=..\..\.local\apim.tfvars.json
if ($LASTEXITCODE -ne 0) { throw "APIM apply failed" }
.\infra\export-contract.ps1

$infra = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$infra.data.foundry_iq_acl_mcp_url
python -m lifecycle.foundry_iq_acl --help
python -m lifecycle.foundry_iq_acl --apply
if ($LASTEXITCODE -ne 0) { throw "Native IQ ACL setup or verification failed" }
```

Terraform grants the trusted publisher document-write access scoped to the
two demo indexes; runtime gateway identities remain readers. The
[explicit lifecycle script](../lifecycle/foundry_iq_acl.py) creates the native
index/source/KB definitions and loads the
[synthetic documents](../data/knowledge-acl/documents.json) using trusted push
ingestion. It uses the actual delegated Search user from the explicitly scoped
operator login as this synthetic policy's subject; no email address or invented
user token substitutes for the Entra identity.

The script also tests grant changes using that same user, then restores the
original demo grants. It is an explicit **write/verification** operation, not
a dry-run command. Run it only against these owned demo resources. The receipt
`.local/foundry-iq-acl-verification.json` contains the results and intended user
object ID, but no access tokens. Keep it private.

The validated native ACL scenario uses **REST/MCP API `2026-10-01`**.
The original `/iq/mcp` scenario remains on its separately pinned API version.
Copy `data.foundry_iq_acl_mcp_url` into `FOUNDRY_IQ_ACL_MCP_URL` in each selected
live overlay's `settings.env`, preserving its exact KB path and query.
Build/apply the updated gateway image and canonical registration configuration
using the [platform](platform.md) and
[registration](../lifecycle/registration/README.md) guides, then restart/wait
for LiteLLM after the ConfigMap change. Do not copy protected documents into the
baseline service KB as a workaround for a failed ACL query.

During live validation, the new index-scoped publisher grants and outputs were
applied, but a subsequent full data-root Terraform refresh hit an existing
operator claims challenge on Key Vault secret metadata. APIM converged and
runtime ACL tests passed; the data root is **not** claimed fully refreshed/
drift-free. Complete the intended operator's reauthentication before another
full data apply. Do not treat `-refresh=false` as proof that no remote drift
exists or bypass the interactive authentication requirement.

## Secretless runtime flow

The ACL route uses **two Entra identities**, not a caller-supplied user ID:

```text
Consumer
  Authorization: Bearer <gateway-API token>
  x-litellm-api-key: Bearer <restricted consumer key>
  x-ms-query-source-authorization: <delegated Search user token>
       |
       v
  APIM -> LiteLLM /iq-acl/mcp
       |
       | Authorization: Bearer <gateway workload-identity Search token>
       | x-ms-query-source-authorization: <validated delegated user token>
       v
  Native Foundry IQ ACL knowledge base
       -> only its configured indexes
       -> native document permission evaluation for that user's identity
```

The two Search tokens have audience `https://search.azure.com` (with the
provider's optional trailing slash). The first authorizes the service to query;
the second identifies the human whose document permissions are evaluated.
The query-source header contains the **raw token**, without a `Bearer` prefix.

The user proof must be a real delegated token. An app-only managed-identity
token cannot stand in for a human. Missing, invalid, expired or wrong-audience
proof is an error; the gateway must not retry the protected query using only
its service identity, another KB, or elevated-read privileges.

This explicit two-token flow needs **no new confidential-client secret or OBO
password**. A real frontend obtains the delegated Search token with its
approved interactive user flow and consent, then supplies it with the gateway
credentials. This is not an implemented automatic exchange of the gateway
token for a Search user token. If you require that single-token frontend
experience, it needs a separately configured OBO flow and consent; a workload
client assertion can avoid a client secret where supported.

The LiteLLM virtual key remains a credential. "Secretless retrieval" here means
no static Azure client secret, Search API key or storage key for these retrieval
hops—not the absence of short-lived bearer tokens or the demo's consumer key.
The existing managed PostgreSQL password used by LiteLLM is also a separate,
unchanged dependency; this scenario does not make the entire deployment free
of secrets.

Use the shared or dedicated gateway endpoint to exercise this ACL flow without
the other scenarios' confidential OBO app. An application caller at APIM and
the human in the Search query-source proof are intentionally separate
identities. The existing delegated gateway profile still has its own user
login/consent requirements for its unrelated Blob/agent OBO features; this
scenario does not silently substitute another identity for those tests.

## Issue a restricted key and run the consumer

The ACL route needs an explicit MCP object grant. A normal service-only IQ key
is intentionally insufficient. With the shared private admin tunnel from the
[lifecycle guide](../lifecycle/README.md#4-issue-a-consumer-key) running on
local port 5440:

```powershell
$env:LITELLM_ADMIN_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\shared-admin-key).Path).Trim()
python -m lifecycle.issue_consumer_key --admin-url https://localhost:5440 `
  --certificate .local\tls\gateway-shared\tls.crt `
  --include-iq-acl --output .local\consumer-shared-iq-acl.key
if ($LASTEXITCODE -ne 0) { throw "ACL key issuance failed" }
Remove-Item Env:LITELLM_ADMIN_KEY
```

In the consumer terminal, acquire the two audiences separately. This example
uses the ready shared FastMCP identity only as an app-only gateway **test
caller**, and the explicit subscription's signed-in human for document access:

```powershell
$infra = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$identity = Get-Content .local\identity.json -Raw | ConvertFrom-Json
$gatewayScope = "api://$($identity.gateway.app_id)/.default"
$env:GATEWAY_ENDPOINT = $infra.profile_endpoints.shared
$env:GATEWAY_ACCESS_TOKEN = kubectl --kubeconfig .local\kubeconfig `
  -n gateway-shared exec deployment/fastmcp -- python -c "from azure.identity import WorkloadIdentityCredential;print(WorkloadIdentityCredential().get_token('$gatewayScope').token)"
if ($LASTEXITCODE -ne 0) { throw "Application caller token unavailable" }
$env:SEARCH_USER_ACCESS_TOKEN = az account get-access-token `
  --subscription $infra.data.subscription_id `
  --scope https://search.azure.com/.default --query accessToken -o tsv
if ($LASTEXITCODE -ne 0) { throw "Delegated Search user token unavailable" }
$env:LITELLM_VIRTUAL_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\consumer-shared-iq-acl.key).Path).Trim()
python .\examples\foundry_iq_acl.py
```

The Search credential must come from an actual **user** login, not
`az login --service-principal`. An application frontend should use its approved
delegated Search permission/consent and interactive flow instead of sharing
the operator's Azure CLI cache. No tokens should be pasted into source, printed,
or put in command-line arguments.

The [independent consumer](../examples/foundry_iq_acl.py) sends explicit MCP
requests and checks:

- Allowed marker `ACL-ALLOW-742` plus a source reference is present.
- Denied marker `ACL-DENY-913` is absent, including a denied-topic query.
- Excluded-index marker `ACL-OUTSIDE-628` is absent, including an outside-topic query.

A semantic query for a denied topic can return **other authorized content**.
The test does not falsely require every such response to be empty. It checks
that forbidden evidence is never returned; the setup's same-user grant-swap
test independently proves the native permission decision is causal.

For the dedicated profile, use its endpoint, admin certificate/port/key and a
new dedicated consumer-key file. Never mix keys between profiles. The consumer
itself needs only `requests`; it does not fetch tokens, read deployment state
or require an admin credential.

Clear credentials when done:

```powershell
Remove-Item Env:GATEWAY_ACCESS_TOKEN,Env:SEARCH_USER_ACCESS_TOKEN,Env:LITELLM_VIRTUAL_KEY -ErrorAction SilentlyContinue
```

## Native ACL data, not application filtering

The protected index enables `permissionFilterOption` and annotates its
top-level, filterable permission fields. The trusted publisher writes Microsoft
Entra **object IDs**, not email addresses or user-selected filter expressions.
Search evaluates the signed query-source user token against those stored grants.

The scenario must verify all of these using the same actual user identity:

1. An explicitly granted document is returned with its source.
2. A denied document in the **same index** is absent.
3. An otherwise readable document in an **excluded index** is absent from the KB.
4. Direct authorized access confirms the excluded control document actually
   exists, so an empty result is not mistaken for proof of KB scoping.
5. Missing/app-only/wrong-audience user proof is rejected.

Authorization proof comes from raw retrieval results, not an LLM refusing to
answer and not Python removing forbidden documents after Search returned them.

### Source permissions and ingestion limits

- **Standard Blob Storage:** native permission ingestion supports container
  RBAC scopes. It does not provide ADLS-style per-file POSIX ACLs.
- **ADLS Gen2:** supported file/directory ACLs and container RBAC scopes can be
  ingested through the corresponding native indexer/knowledge-source workflow.
- **Trusted push ingestion:** an authorized publisher can index document
  `userIds`, `groupIds`, and supported `rbacScope` metadata. This demo's
  synthetic ACL scenario uses this explicit policy-controlled path; it does
  not pretend ordinary Blob text or user-supplied metadata is authoritative ACL.

Native grants across user IDs, group IDs and container RBAC scope are combined
with **OR**. A nonmatching user ACL does not deny access if another permission
field grants it. Keep the synthetic user-ID proof free of accidental alternate
container/group grants. Index permission fields should not be retrievable in
ordinary consumer results.

ACL changes in a source require the corresponding index update/reingestion.
Storage RBAC changes have their own propagation/caches. Do not "fix" a failed
permission check by dropping the user token or enabling elevated read.

## Product references

- [Native document authorization](https://learn.microsoft.com/azure/search/search-document-level-access-overview)
- [Push permission metadata](https://learn.microsoft.com/azure/search/search-index-access-control-lists-and-rbac-push-api)
- [Query-time ACL/RBAC evaluation](https://learn.microsoft.com/azure/search/search-query-access-control-rbac-enforcement)
- [Knowledge-base query-time authorization](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-retrieve#query-time-authorization)
- [Index-scoped roles](https://learn.microsoft.com/azure/search/search-security-rbac#grant-access-to-a-single-index)
