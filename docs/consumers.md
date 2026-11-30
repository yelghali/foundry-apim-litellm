# Consumer examples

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

## Offline regression tests

```powershell
python -m unittest discover -s .\tests -p test_examples.py
```

Tests mock HTTP; no credentials, deployment, or live backend is required.
