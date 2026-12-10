# WorkIQ MCP through LiteLLM

This is a separate **Microsoft 365 Work IQ** scenario, not Foundry IQ/Search or
the private Blob FastMCP server. It uses Microsoft's hosted
`https://workiq.svc.cloud.microsoft/mcp` endpoint, not a local `npx` process.
Only the Copilot `ask` tool is exposed by this demo's registration.

## Prerequisites and costs

- Enable the tenant's Work IQ resource service principal. An authorized tenant
  administrator can run:

  ```powershell
  az ad sp create --id fdcc1f02-fc51-4226-8753-f668596af7f7
  ```

  If it already exists, inspect it rather than recreating it. `AADSTS650052`
  during sign-in can mean this resource service principal is missing.
- The hosted Work IQ API requires a **usage-based billing plan**, linked Azure
  subscription/resource group, and assignment of the test user to the plan.
  An existing Copilot license alone does not establish those prerequisites.
  This repository does not enable billing or grant tenant-wide consent.
- Use an authorized Microsoft 365 user and complete the required tenant consent,
  licensing and conditional-access requirements. Azure subscription Owner and
  `az login` do not automatically provide WorkIQ delegated access.
- The lab must be deployed. Agent registration is required for the normal
  full-scenario key, but not the explicit `--models-and-tools-only` IQ demo mode.

Authoritative references:
[enable Work IQ](https://learn.microsoft.com/en-us/microsoft-365/copilot/extensibility/work-iq/enable-work-iq),
[Work IQ MCP](https://learn.microsoft.com/en-us/microsoft-365/copilot/extensibility/work-iq/mcp/overview),
[official public-client configuration](https://github.com/microsoft/work-iq/blob/main/plugins/workiq/.mcp.json).
The hosted service can change independently of this repository.

## Authentication: three independent credentials

![WorkIQ authentication: client OAuth and native LiteLLM per-server bearer forwarding](images/workiq-auth.svg)

[Open the diagram](images/workiq-auth.svg) |
[Editable Excalidraw source](images/workiq-auth.excalidraw)

For the FastMCP service/OBO diagram and a side-by-side explanation of native
versus custom authentication, see [MCP authentication flows](platform.md#mcp-authentication-flows).

```text
Client
  Authorization: Bearer <gateway-audience caller token>
  x-litellm-api-key: Bearer <restricted consumer key with WorkIQ grant>
  x-mcp-workiq-authorization: Bearer <delegated WorkIQ user access token>
       |
       v
APIM /ai-<profile>/workiq/mcp
  validates gateway caller token; requires LiteLLM consumer key
       |
       v
LiteLLM /workiq/mcp
  validates virtual key and its WorkIQ MCP object permission
  resolves native per-server x-mcp-workiq-authorization credential
       |
       v
https://workiq.svc.cloud.microsoft/mcp
  Authorization: Bearer <delegated WorkIQ user access token>
  WorkIQ enforces its user permissions, tenant policy and billing
```

The four base/registered LiteLLM configurations contain the same fixed `workiq`
registration, `auth_type: bearer_token`, `allowed_tools: [ask]` and
`allow_all_keys: false`. `bearer_token` describes HTTP attachment, **not**
application-only authentication. The supplied token is delegated.
Native LiteLLM server-specific credential handling performs the forwarding;
there is no WorkIQ authentication monkey patch, global user token, shared
client secret, workload-identity substitution or custom RAG service.
The existing workload-auth extension only matches its registered Blob/Search
targets, not WorkIQ.

### How forwarding works: native LiteLLM, not a custom gateway handler

The client sends a **server-specific credential header**. The `workiq` segment
matches the registry's `alias: workiq`; it is not the gateway's own
`Authorization` header. The relevant registration in the
[base configuration](../platform/base/litellm-config.yaml) is:

```yaml
mcp_servers:
  workiq:
    server_id: workiq
    mcp_info: {server_name: workiq}
    alias: workiq
    url: https://workiq.svc.cloud.microsoft/mcp
    transport: http
    auth_type: bearer_token
    allowed_tools: [ask]
    allow_all_keys: false
```

In the pinned LiteLLM **v1.110.2** distribution:

1. `MCPRequestHandler.get_mcp_server_auth_headers_from_headers` parses
   `x-mcp-workiq-authorization: Bearer <token>` into the per-server mapping
   `{"workiq": {"Authorization": "Bearer <token>"}}`.
2. `_server_auth_header_for` selects that credential using the registered
   server's alias. The gateway caller token is not used as the WorkIQ token.
3. `MCPClient._get_auth_headers` copies the resolved `Authorization` value
   into the outgoing MCP HTTP request to the fixed hosted WorkIQ endpoint.
   The same delegated token is used; there is no OBO/token-exchange request.

**Our custom code is on the client side:** the
[browser app](../demo/app.js) uses MSAL to acquire tokens, and
[`headersFor`](../demo/protocol.js) adds the WorkIQ-specific header only for
`/workiq/mcp`. For scripts, [the login helper](../lifecycle/workiq.py) acquires
the token and [the consumer](../examples/workiq.py) sends it. LiteLLM performs
the forwarding natively. `auth_type: bearer_token` does not make LiteLLM sign
the user in or refresh their token; the client remains responsible for that.

The [native-distribution test](../tests/test_extensions_native_schema.py)
`test_native_workiq_credential_is_selected_per_server_not_from_gateway_authorization`
exercises these actual LiteLLM functions against all four registry configurations.
It checks the outgoing WorkIQ bearer, absence of a configured static server token and
non-selection of the WorkIQ credential for the Blob server. This is separate
from the real API/browser acceptance described below.

### Obtaining and renewing the user token

The client logs in using the published Microsoft public client
`ba081686-5d24-4bc6-a0d6-d034ecffed87` and the advertised scope
`fdcc1f02-fc51-4226-8753-f668596af7f7/WorkIQAgent.Ask`.
The helper uses MSAL's interactive authorization-code/PKCE flow on loopback
port 12798 and an OS-encrypted per-user cache. Before consumption, MSAL silently
renews the access token if possible; otherwise the command fails and requires
login. Tokens are passed to the consumer process in memory, never printed.
An Azure CLI token request for this scope can fail with `AADSTS65002` because
Azure CLI is not the preauthorized WorkIQ client; do not reuse ARM or Graph tokens.

The [browser companion](../demo/README.md) instead uses the existing lab public
test-client app, explicitly configured with WorkIQ Ask permission and SPA
redirects. Microsoft's MSAL Browser SDK performs authorization-code/PKCE login
and maintains its own browser-session token cache. It obtains gateway and
WorkIQ tokens for the same active account and sends them only to the appropriate
gateway routes. The static server has no user token cache or client secret.

This is **client-supplied delegated authorization**, not gateway OBO. Even on
the delegated-user profile, the WorkIQ token is separate from the gateway user
assertion. The API does not globally cross-bind the principals in those two
tokens. Use a trusted client and separate consumer key/cache per user; a shared key is not
proof that both tokens represent the same person. Cross-user production
isolation and token-principal binding are not certified by this scenario.
Restricting the exposed tools to `ask` is not a general natural-language
read-only policy; use reviewed, read-only test questions.

## Configure narrowly scoped billing

An authorized administrator can configure billing in Microsoft 365 admin center:

1. Open **Copilot > Cost management > Get started > Customize setup**.
   Do not activate the default all-users/all-services policy for this lab.
2. Select **Specific groups** and a security group containing only the test user.
   Use a dedicated group; do not repurpose a production group.
3. Select only **Work IQ API for custom apps and agents**. Turn off automatic
   inclusion of newly released agents/services.
4. Choose **Use a pay-as-you-go subscription** and select the intended Azure
   subscription. Capacity packs are a separate billing choice; enabling this
   test does not require buying prepaid credits.
5. Set the policy's **monthly spending limit**. In the tested portal, entering
   **$10 USD** corresponded to **1,000 credits**, and the persisted policy listed
   **1,000 credits**. Verify that conversion against the current displayed rate.
   Limits are saved in credits, not as a guaranteed currency amount.
6. With the policy scoped to one test user, the policy-wide 1,000-credit limit
   bounds that user's allocation. The tested portal required at least 2,000
   credits for an *additional* per-user ceiling, so that extra ceiling was left
   off rather than increasing the authorized policy limit.
7. Review and activate once, wait for setup to finish, then reload
   **Configuration**. Verify **Enabled**, the exact credit limit, the group,
   WorkIQ-only service selection and the selected Azure subscription. Check
   overlapping policies: the portal states that the highest applicable limit
   takes precedence.

The verified setup created a `Microsoft.PowerPlatform/accounts` billing
resource in the selected subscription's `copilot-credits-rg`. This billing
resource is separate from Terraform's inference infrastructure and does not
cap AKS, APIM, Search, database or model charges.

## Deploy and authorize

Apply the updated platform/registration overlay and restart LiteLLM using the
[normal registration procedure](../lifecycle/registration/README.md).
Review and apply the APIM plan so its published route allowlist includes
`/workiq/mcp`; the gateway-token audience checks are unchanged:

```powershell
terraform -chdir=infra\apim plan '-var-file=..\..\.local\apim.tfvars.json'
terraform -chdir=infra\apim apply '-var-file=..\..\.local\apim.tfvars.json'
```

Existing issued keys do **not** gain WorkIQ automatically. Through the existing
private HTTPS admin tunnel, issue a new key with the explicit extra grant:

```powershell
python -m lifecycle.issue_consumer_key `
  --certificate .local\tls\gateway-shared\tls.crt `
  --output .local\consumer-workiq.key --include-workiq --models-and-tools-only
```

This explicit IQ-demo mode grants the normal model's chat routes and Blob/IQ/
WorkIQ MCP objects, but no agent models, routes or permissions. Without
`--models-and-tools-only`, the original issuer still requires and grants both
registered agents. `--include-iq-acl` remains a separate opt-in.
The issuer fails if the requested MCP registration is missing.
No WorkIQ user credential belongs in a ConfigMap, Kubernetes Secret, Terraform
variable, image or LiteLLM registry.

## Sign in and run a meaningful test

Use the repository's [Python dependencies](../requirements.txt). Log in as the
intended licensed/authorized user; complete any required administrator approval
in the browser. Do not copy authorization callbacks or token-bearing URLs.

```powershell
$tenant = az account show --query tenantId -o tsv
python -m lifecycle.workiq login --tenant-id $tenant `
  --token-cache .local\workiq-user-cache.bin
```

Set the normal `GATEWAY_ENDPOINT`, gateway-audience `GATEWAY_ACCESS_TOKEN` and
`LITELLM_VIRTUAL_KEY` from the [consumer guide](consumers.md), using the newly
issued WorkIQ-enabled key.

For grounded-answer acceptance, first prepare a synthetic document the test
user is authorized to read in Microsoft 365, containing a unique verification
value. Wait until Copilot can find it. Set the expected value independently,
not inside the question:

```powershell
$env:WORKIQ_QUESTION = 'Ask Microsoft 365 Copilot for the verification value in my WorkIQ gateway smoke test document.'
$env:WORKIQ_EXPECTED_TEXT = '<actual-value-in-your-test-document>'
python -m lifecycle.workiq consume --tenant-id $tenant `
  --token-cache .local\workiq-user-cache.bin
```

The standalone [consumer](../examples/workiq.py) can alternatively run with a
separately obtained `WORKIQ_ACCESS_TOKEN` and only `requests` installed. It
negotiates MCP, discovers the actual `ask` schema, invokes the registered tool,
rejects HTTP/JSON-RPC/tool errors and checks the expected answer. It rejects a
question containing the expected answer to avoid certifying an echo.
It prints neither the question nor returned workplace content. A nonempty
answer, successful login or `tools/list` alone is not grounded-answer acceptance.

After a valid request, also test missing/invalid WorkIQ credentials and a key
without the WorkIQ grant. All must fail without falling back to a shared user
or the gateway workload identity. Do not equate every generic HTTP 500 or empty
tool listing with a verified upstream authentication rejection.

## Measured status

On 2026-12-09, the real public-client login succeeded after initializing the
missing WorkIQ resource service principal. A local **native LiteLLM 1.110.2**
gateway forwarded the delegated credential and returned the actual
`workiq-ask` tool/schema. A real `tools/call` reached WorkIQ but returned
`isError: true` with:

> The caller tenant does not have a billing policy configured for WorkIQ.

That initial attempt was a **blocked business call**, not a successful answer. Active Copilot
service plans were independently observed, but did not satisfy that API's
billing prerequisite. No billing plan was created automatically.

Later on the same day, after explicit operator approval, a WorkIQ-only policy
was activated with a **1,000-credit monthly limit**, a single-user security
group, the lab Azure subscription and automatic new-service inclusion disabled.
The saved policy was reloaded and its Enabled status, scope, billing subscription
and exact credit limit were verified.

A real request through **native LiteLLM 1.110.2 over certificate-verified
loopback HTTPS** then returned the expected Microsoft 365 user-profile answer.
The expected value came independently from Microsoft Graph, was not included
in the question, and neither the answer nor tokens were printed.
The actual standalone consumer's MCP negotiation, tool discovery, invocation,
error handling and expected-answer check were used; no WorkIQ response was
mocked. This resolves the original missing-billing-policy business-call blocker.

Those initial local probes used an isolated operator key. Subsequent acceptance
used real database-backed restricted consumer keys through public APIM and AKS:
**shared, dedicated and delegated-user profiles all passed** real model/Blob,
Foundry IQ evidence/grounded-answer and WorkIQ profile tests.
The complete original consumers also passed both agents' Responses and blocking/
background A2A checks on all three profiles.

The local-hosted and actual Azure-hosted browser companion both passed Microsoft
sign-in and all three real model/IQ/WorkIQ actions. Existing Microsoft browser
sign-in was reused via normal OAuth; no cookies were exported. The app's
disconnect/reconnect path cleared its own credentials/results and reused the
Microsoft session.

The independent local Docker LiteLLM UI gateway also passed a scoped-key WorkIQ
call with its persistent PostgreSQL database. These are known-profile WorkIQ
tests, not certification of every Microsoft 365 data source or multi-user
production isolation. WorkIQ document grounding requires its own known-document
acceptance check.

After MCP initialization, missing and invalid WorkIQ user tokens returned tool
errors rather than the authenticated billing-policy response. These were not
HTTP 401/403 responses at the gateway boundary. The local no-database probe
returned HTTP 400 `No connected db.` for an invalid gateway key, so it does not
certify virtual-key/object-grant enforcement. Later actual Azure checks did:
invalid keys and cross-profile key reuse returned 401, and keys without the
requested IQ/WorkIQ MCP object permission returned 403. Native client-side
backend overrides were rejected with the specific 401 guard message. Missing or
invalid WorkIQ proofs still surfaced as explicit MCP tool errors, not falsely
reported as client HTTP 401/403.
