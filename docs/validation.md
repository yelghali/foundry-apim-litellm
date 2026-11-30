# Real Azure validation

Validated against a separate Azure deployment, not mocks or the original
accelerator environment. Infrastructure uses five independent Terraform
states, APIM Standard v2 in its own VNet, private AKS gateway/MCP endpoints
in the backend VNet, private Foundry and private managed PostgreSQL.

## Passed consumer flows

All three independent examples completed their full real-HTTP sequence:

| Consumer | Model | MCP identity + Blob | Hosted Responses / A2A blocking / background | Prompt Responses / A2A blocking / background |
|---|---|---|---|---|
| Shared service | Pass | Pass: shared workload identity | Pass / Pass / Pass | Pass / Pass / Pass |
| Dedicated service | Pass | Pass: distinct dedicated workload identity | Pass / Pass / Pass | Pass / Pass / Pass |
| Delegated user | Pass | Pass: actual user, OBO client and delegated scope | Pass / Pass / Pass | Pass / Pass / Pass |

These are exact assistant-marker and completed-artifact checks, not just HTTP
200 checks. Background paths submitted actual jobs and retrieved their
artifacts with separate `GetTask` calls. The focused hosted background and
blocking examples both returned `391` for 17 times 23.

An initial delegated A2A request returned JSON-RPC `-32603` / HTTP 500.
An isolated native A2A probe and then the complete delegated example passed
without a code/deployment change. The cause of that individual preview failure
is unproven; these results do not certify transient-error-free operation.
No automatic inference/submission retries were added to hide failures.

The final acceptance run repeated all three full consumers and both focused
A2A examples against hosted agent version 2; every check passed in that run.

## Boundary checks

- Hosted `/mcp-read gateway-check.txt` returned the actual private Blob marker
  `MCP_WORKLOAD_IDENTITY_OK` using the hosted runtime identity. An initial
  wrong-resource MCP token was rejected; correcting the azd MCP scope and
  redeploying fixed it without widening the trusted audience or using a secret.
- Valid model call: HTTP 200 control.
- Anonymous, invalid consumer key, key from another profile, and request-body
  backend-credential/URL override: HTTP 401 rejection.
- Foundry project access from outside the VNet, using an actual
  `https://ai.azure.com/.default` access token: HTTP 403 with
  `Public access is disabled. Please configure private endpoint.`
- Hosted fixed `https://example.com/` egress probe returned
  `INTERNET_EGRESS_BLOCKED`. This proves that specific probe only, not a
  comprehensive egress/security certification.

## Deployment findings and fixes

- Native azd deployed hosted and prompt agent versions into the
  Terraform-owned existing project. Toolchain: azd 1.39.1, agent extension
  1.2.0, project extension 1.1.1.
- `infra.provider: microsoft.foundry`, matching project ARM ID/endpoint and
  `docker.imagePassthrough: true` avoid an unintended infrastructure provider
  or local rebuild of the prebuilt private hosted image.
- LiteLLM is pinned to 1.110.2. The scoped A2A wrapper preserves native
  `GetTask` and version 1.0. Both published agent Responses protocol endpoints
  use the preview API version; they are not interchangeable with project-wide
  inference routes.
- APIM tracing identified closed backend transport connections, with no
  matching request in the pod. Native gateway keepalive settings and
  `--keepalive_timeout 300` fixed this; a TLS connection surviving an idle
  interval longer than the old timeout was verified. No POST retry workaround
  or database-pool speculation was used.
- The test model deployment was raised to capacity 10: 100 RPM / 10,000 TPM.
  Acceptance uses readable exact-output markers; model refusals remain errors.
- PostgreSQL provisioning was restricted in East US 2 for the test
  subscription. The managed server runs in Central US, with public access
  disabled and Private Link in the same backend VNet. All three profile
  databases passed TLS connectivity checks; no database runs in AKS.
- Runtime images are stored in the new private ACR. An existing registry was
  used only as a temporary remote image-build service before import.
- Delegated validation explicitly reused existing consented lab app
  registrations. Reproducing it in another tenant requires the documented
  registration, API permissions, consent, allowlists and user token.

## Offline/infrastructure checks

- Standalone virtual environment: **96 passed, 2 skipped, 71 subtests passed**;
  dependency integrity check passed.
- The two local skips require the pinned LiteLLM package; corresponding native
  schema/config checks were also executed inside the actual gateway image.
- All five Terraform roots passed validation; recursive format check passed.
- Network, AKS, data and Foundry had zero-change plans before the final narrow
  model-capacity update (0 added, 1 changed, 0 destroyed).
- APIM retains cosmetic Azure-normalized policy XML plan differences. This
  residual drift is not hidden with `ignore_changes`.

## Not certified

Streaming, cancellation, multi-user Task isolation, restart durability, hosted
UI `previous_response_id` continuation, automatic delegation from the hosted
agent into its own model/MCP calls, production MCP transport encryption, and
automatic PostgreSQL Entra token renewal are not certified by these tests.
The hosted agent uses its runtime identity for its own downstream calls.

APIM, AKS, PostgreSQL, private endpoints and model calls are billable.
