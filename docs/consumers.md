# Consumer examples

For Microsoft 365 Copilot through the separate `/workiq/mcp` route, see
[WorkIQ authentication, deployment and acceptance checks](workiq.md).
It requires an explicitly granted key, a separate delegated WorkIQ user token
and tenant usage-based billing; it does not reuse Foundry IQ authentication.

For the [clean browser demo](../demo/README.md), sign in with Microsoft, load a
restricted model/MCP key file and run the three cards. This uses the real Azure
gateway even when the frontend is hosted on localhost. The native admin UI
login alone does not provide Microsoft 365 authentication.

The operator can reproduce real API acceptance with
`python scripts\validate_iq_demo.py --profile shared --key-file <private-key-file>`.
Use `dedicated` or `user` for the other profiles. Add `--existing-consumers`
with an agent-enabled key to run the original complete profile consumer;
`--include-acl` and `--hosted-mcp` test those separately prepared scenarios.
No token or key values are printed by this runner.

Run commands from this repository's root. Each file in `examples` is deliberately
self-contained: copy one script and `requirements.txt` to your own project.
There is no shared scenario library, Azure SDK, token cache, or Kubernetes dependency.

```powershell
python -m pip install -r .\examples\requirements.txt
```

Obtain your consumer access token and restricted LiteLLM virtual key through your
organization's approved process. Scripts **do not acquire tokens**, read credentials
from disk, or need an administrative LiteLLM key. Do not put secrets in command
history, source code, screenshots, or shared terminals.

Set these three variables securely before each run:

| Variable | Meaning |
|---|---|
| `GATEWAY_ENDPOINT` | Full scenario-specific HTTPS gateway API base, including its API path; no trailing operation path, credentials, query, or fragment |
| `GATEWAY_ACCESS_TOKEN` | Raw Entra access token for this gateway's audience; application token for service examples, delegated user token for user example |
| `LITELLM_VIRTUAL_KEY` | Raw consumer virtual key, not an administrative key and not prefixed by `Bearer` |

The scripts add `Authorization: Bearer …` and `x-litellm-api-key: Bearer …`.
They print only URLs, protocol operations, and success summaries, not headers,
tokens, backend claims, or complete server payloads. Redirects are rejected.
Use only a gateway endpoint approved by your administrator.

## Foundry IQ: indexed evidence and a grounded answer

The [Foundry IQ example](../examples/foundry_iq.py) is part of the standard
demo. With the three common gateway variables already set, run:

```powershell
python .\examples\foundry_iq.py
```

It invokes the registered KB through `/iq/mcp`, verifies actual indexed
evidence/source information, and uses `enterprise-chat` for a grounded answer.
It needs a newly issued consumer key with the `foundry-iq` MCP object permission;
an existing Blob-only key is not enough. See the [IQ deployment guide](foundry-iq.md).
IQ retrieval uses the profile's workload identity, including on the delegated
user profile; this does not add user-level document ACL enforcement.

The [separate document-ACL scenario](foundry-iq-acl.md) adds `/iq-acl/mcp` and
requires an actual delegated Search user token for native document filtering.
Do not pass a user object ID, reuse a gateway-audience token as the Search user
proof, or treat a successful service-only IQ test as proof of document ACLs.

## Inference audit/correlation check

With the same approved gateway endpoint/token/restricted-key variables:

```powershell
python .\examples\inference_logging.py --case success --output .local\audit-success.json
```

The receipt contains client/gateway IDs and outcome metadata, not credentials
or prompt/response content. See the [logging guide](logging.md) before testing
blocked/filtered cases: those require the isolated harmless provider policy,
not the ordinary model deployment. The existing MCP/A2A consumers are not a
claim of full inference-content auditing for those different protocols.

## Hosted A2A only: background or blocking

Set the three common variables above for one deployed profile. These focused
scripts need no MCP identity variables and contain their own complete calls:

```powershell
python .\examples\hosted_a2a_async.py
python .\examples\hosted_a2a_blocking.py
```

[Background example](../examples/hosted_a2a_async.py) sends
`returnImmediately: true`, prints the returned Task ID, calls `GetTask`, and
requires the completed artifact to equal `391` (17 times 23).
[Blocking example](../examples/hosted_a2a_blocking.py) sends
`returnImmediately: false` and checks the actual completed result.
Both use `/a2a/hosted`, `A2A-Version: 1.0`, a unique message ID and bounded
timeouts. They do not automatically retry failed submissions.

## Shared-service identity

Use the shared-service gateway endpoint, a caller application token, and the virtual
key assigned to this consumer. Ask the platform owner for the expected **backend**
service identity, not the caller application's identity:

```powershell
$env:MCP_EXPECTED_CLIENT_ID = "<shared backend identity application/client ID>"
$env:MCP_EXPECTED_PRINCIPAL_ID = "<shared backend identity service principal object ID>"
python .\examples\shared_service.py
```

## Dedicated-service identity

Replace the common endpoint, token, and virtual key with the dedicated-service
consumer values. Backend IDs must identify that dedicated backend identity:

```powershell
$env:MCP_EXPECTED_CLIENT_ID = "<dedicated backend identity application/client ID>"
$env:MCP_EXPECTED_PRINCIPAL_ID = "<dedicated backend identity service principal object ID>"
python .\examples\dedicated_service.py
```

Both service scripts require `whoami` to report matching `oid`, `azp` (or `appid`),
and `authentication_mode=service`. A successful HTTP status alone is not proof of
the selected identity.

## Delegated user / on-behalf-of

Replace the common endpoint, token, and virtual key with the delegated-user
consumer values. Supply a **user** token issued for the gateway's delegated scope,
not an app-only token or a token issued directly for the MCP backend.

```powershell
$env:MCP_EXPECTED_USER_ID = "<signed-in user's Entra object ID>"
$env:GATEWAY_OBO_CLIENT_ID = "<gateway OBO application/client ID>"
python .\examples\delegated_user.py
```

The backend must report the user's `oid`, the gateway OBO application's `azp`
(or `appid`), `authentication_mode=user-obo`, and delegated scope `tools.read`.
The script fails before reading the Blob if any comparison fails.

## What each script verifies

1. `/v1/chat/completions`, model `enterprise-chat`: an actual assistant message
   containing exactly the readable requested marker `MODEL_OK`.
2. `/blob/mcp`: `initialize`, negotiated protocol/session headers,
   `notifications/initialized`, `tools/list`, `whoami`, backend identity comparison,
   then `read_blob` of `gateway-check.txt`. The result must contain
   `MCP_WORKLOAD_IDENTITY_OK`. JSON and SSE JSON-RPC responses are supported.
3. `/v1/responses`: both `hosted-agent-responses` and `prompt-agent-responses`
   must complete with exact assistant markers `HOSTED_RESPONSES_OK` /
   `PROMPT_RESPONSES_OK` and server `agent_reference.name`
   equal to `demo-hosted` and `demo-prompt`, respectively. The administrator must
   publish these agents and aliases first.
4. `/a2a/hosted` and `/a2a/prompt`: blocking `SendMessage` with
   `returnImmediately=false`, checking a completed Task artifact or native agent
   message; then background `SendMessage` with `returnImmediately=true`,
   followed by `GetTask` polling to an actual completed artifact. Both direct
   GetTask results and `{ "task": … }` wrappers are supported. Every A2A call
   includes `A2A-Version: 1.0`.

The A2A proof text is `HOSTED_A2A_OK` / `PROMPT_A2A_OK`; message IDs remain
unique UUIDs. Refusals and wrong answers fail immediately, with no automatic retry.

Requests have bounded connect/read timeouts. Each A2A operation has a 180-second
polling deadline, with individual request timeouts capped by the remaining budget.
Failed, canceled, input-required, mismatched-ID, empty-artifact, or wrong-marker
results are failures, not successful job submissions. A nonzero process exit means
verification failed; the summary identifies the operation without printing secrets.
These scripts make real billable model/agent calls when run against a live gateway.

## Operator commands after a fresh deployment

These commands explicitly acquire/read credentials **outside** the consumer
scripts. Run from the repository root with its Python environment activated.
First complete registration/key issuance for every profile; use distinct
output files as below. Never substitute an administrative key.

The service-profile smoke tests below obtain a real **app-only** token for
this gateway API from the new shared FastMCP pod's workload identity. That
identity is used as a convenient test caller only; it is not the LiteLLM
identity whose backend claims the examples verify. An actual application
obtains its own approved app-only/managed-identity caller token outside the
cluster. Neither service example propagates the caller identity to backends.
ARM, model and MCP tokens have the wrong audience and are rejected by APIM.

Shared service:

```powershell
$c = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$identity = Get-Content .local\identity.json -Raw | ConvertFrom-Json
$callerScope = "api://$($identity.gateway.app_id)/.default"
$env:GATEWAY_ENDPOINT = $c.profile_endpoints.shared
$env:GATEWAY_ACCESS_TOKEN = kubectl --kubeconfig .local\kubeconfig -n gateway-shared `
  exec deployment/fastmcp -- python -c "from azure.identity import WorkloadIdentityCredential;print(WorkloadIdentityCredential().get_token('$callerScope').token)"
if ($LASTEXITCODE -ne 0) { throw "Caller token acquisition failed" }
$env:LITELLM_VIRTUAL_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\consumer-shared.key).Path).Trim()
$env:MCP_EXPECTED_CLIENT_ID = $c.aks.identities.litellm.client_id
$env:MCP_EXPECTED_PRINCIPAL_ID = $c.aks.identities.litellm.principal_id
python .\examples\shared_service.py
```

Dedicated service:

```powershell
$c = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$identity = Get-Content .local\identity.json -Raw | ConvertFrom-Json
$callerScope = "api://$($identity.gateway.app_id)/.default"
$env:GATEWAY_ENDPOINT = $c.profile_endpoints.dedicated
$env:GATEWAY_ACCESS_TOKEN = kubectl --kubeconfig .local\kubeconfig -n gateway-shared `
  exec deployment/fastmcp -- python -c "from azure.identity import WorkloadIdentityCredential;print(WorkloadIdentityCredential().get_token('$callerScope').token)"
if ($LASTEXITCODE -ne 0) { throw "Caller token acquisition failed" }
$env:LITELLM_VIRTUAL_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\consumer-dedicated.key).Path).Trim()
$env:MCP_EXPECTED_CLIENT_ID = $c.aks.identities.'litellm-dedicated'.client_id
$env:MCP_EXPECTED_PRINCIPAL_ID = $c.aks.identities.'litellm-dedicated'.principal_id
python .\examples\dedicated_service.py
```

Delegated user, **after** successful consent/device login using this deployment's
new identity receipt and OS-encrypted cache:

```powershell
$c = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
$identity = Get-Content .local\identity.json -Raw | ConvertFrom-Json
$env:GATEWAY_ENDPOINT = $c.profile_endpoints.user
$env:GATEWAY_ACCESS_TOKEN = python -c "import json;from pathlib import Path;from lifecycle.entra_setup import cached_user_token;r=json.loads(Path('.local/identity.json').read_text(encoding='utf-8-sig'));print(cached_user_token(r,'.local/user-cache.bin'))"
if ($LASTEXITCODE -ne 0) { throw "Actual user token unavailable; no fallback" }
$env:LITELLM_VIRTUAL_KEY = [IO.File]::ReadAllText(
  (Resolve-Path .local\consumer-user.key).Path).Trim()
$env:MCP_EXPECTED_USER_ID = $identity.permitted_user_object_ids[0]
$env:GATEWAY_OBO_CLIENT_ID = $identity.gateway.app_id
python .\examples\delegated_user.py
```

To focus on the hosted agent, keep one profile's endpoint/token/consumer key
variables and run the two hosted-only scripts shown earlier. They need no MCP
identity variables. Clear credential environment variables when finished:

```powershell
Remove-Item Env:GATEWAY_ACCESS_TOKEN,Env:LITELLM_VIRTUAL_KEY -ErrorAction SilentlyContinue
```

## Offline regression tests

```powershell
python -m unittest discover -s .\tests -p test_examples.py
```

Tests mock HTTP; no credentials, deployment, or live backend is required.
