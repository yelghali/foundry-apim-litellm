# Clean Foundry IQ + WorkIQ demo

## Which UI is which?

| UI | Purpose |
|---|---|
| `http://127.0.0.1:4000/ui/` | Local native LiteLLM administration, backed by an isolated Docker PostgreSQL database |
| `https://localhost:4443/ui/` | Actual Azure shared LiteLLM administration through the private operator tunnel described below |
| `http://localhost:8080/` | Local browser companion; its AI requests go to the **real Azure APIM/AKS gateway** shown on the page |
| `<APIM gateway URL>/demo/` | The same browser companion, hosted on private AKS and published as static assets through APIM |

The local admin UI is not a replacement for the Azure deployment. Its sample
configuration exposes WorkIQ only. Private Foundry/Search access is tested
through the actual Azure gateway, never by opening those private endpoints.
The Docker database is a local development dependency, not an AKS database pod
or a fallback for managed Azure PostgreSQL.

### Open the actual Azure LiteLLM admin UI

The local dashboard on **4000 contains WorkIQ only**. To inspect the deployed
Foundry IQ, Blob and WorkIQ registrations, use the actual shared AKS gateway.
Do not add an unreachable private Search registration to the local UI just to
make its list resemble Azure.

Keep this command running in an operator terminal from the repo root:

```powershell
kubectl --kubeconfig .local\kubeconfig -n gateway-shared port-forward service/litellm 4443:443 --address 127.0.0.1
```

Open `https://localhost:4443/ui/mcp-servers/`. The lab uses a self-signed
certificate; verify it against `.local\tls\gateway-shared\tls.crt` and accept
the browser's certificate exception for this local lab endpoint.
Use Azure gateway admin credentials, not the unrelated local Docker password.
With no separate UI credentials configured, the username is `admin` and the
password is the shared gateway master key, saved privately in
`.local\shared-admin-key` by bootstrap. Never commit or share that file.
Stop the port-forward when finished. APIM's public administration block remains
unchanged; no public admin endpoint or HTTP bridge is created.

If resuming a stopped lab, start both AKS and its managed PostgreSQL server
before waiting for LiteLLM readiness. A stopped cluster can leave APIM returning
500 for the frontend; a stopped database prevents LiteLLM migration/startup
even after the static frontend recovers. Verify deployment readiness and reopen
the private port-forward rather than treating an HTTP 200 from static UI files
as proof that the gateway/database are healthy.

## Run the browser demo

1. Open the companion URL. **Sign in with Microsoft** using the approved test user.
   The existing Microsoft browser session can be reused; initial consent or
   conditional access can still require interaction.
2. Select **Load restricted key file** and choose
   `.local\consumer-shared-iq-workiq.key`. Do **not** load an admin key.
   The local UI's separate `.local\workiq-ui\consumer.key` belongs to a different
   database and is not an Azure consumer key.
3. Select **Run all checks**, or run each card separately:
   - Model: exact `DEMO_MODEL_OK` response.
   - Foundry IQ: actual indexed `ORION-742`, **17 minutes**, and
     `orion-runbook.txt` evidence, followed by a grounded Foundry model answer.
   - WorkIQ: a real Microsoft 365 Copilot answer for the signed-in user.
4. Expand **Inspect actual retrieved evidence** to distinguish retrieval from
   model generation.

The key is held only in JavaScript memory. Reloading, navigating away or
disconnecting requires loading it again. **Disconnect app** clears the app's
MSAL cache, key and displayed answers without logging out the Microsoft browser
session. The default WorkIQ profile question is read-only; do not use write
instructions for this demo.

The WorkIQ spending policy is separate: the tested policy allows only the test
user's group and WorkIQ API, with **1,000 credits per month** and no automatic
new-service inclusion. It does not cap Foundry, AKS, APIM, Search or database costs.
See [WorkIQ billing/authentication](../docs/workiq.md).

## Authentication and request path

```text
Browser MSAL authorization-code + PKCE, same active account
  |-- gateway-audience user access token -> Authorization
  `-- WorkIQ user access token ----------> x-mcp-workiq-authorization
Restricted LiteLLM key ------------------> x-litellm-api-key

Browser -> APIM -> private AKS LiteLLM
                    |-- model: pod workload identity -> private Foundry model
                    |-- /iq/mcp: pod workload identity -> private native IQ KB
                    `-- /workiq/mcp: delegated user token -> hosted WorkIQ MCP
```

The WorkIQ bearer is attached only to WorkIQ requests, never to the model or
Foundry IQ. Both user tokens are obtained for the same active MSAL account.
The gateway API itself does not globally cross-bind the two token principals.
Use trusted clients and separate restricted keys for each user/application.

Azure hosts **static files only**: no server-side user token cache, client
secret, AI proxy or authentication bypass. `/demo/api/...` returns 404.
AI calls still traverse the existing APIM token/key checks. The frontend pod
has no mounted service-account token, no workload identity and denied egress.

## Reproduce the setup after the base platform is ready

Follow [infrastructure](../docs/infrastructure.md) and
[platform deployment](../docs/platform.md) first. Use the actual private
`.local\infrastructure.json` and `.local\identity.json`, not IDs copied from a
validation receipt.

Configure only the existing public test-client registration. This adds SPA
redirects and declares WorkIQ's delegated Ask permission; it creates no client
secret and grants no organization-wide consent:

```powershell
$infra = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
python -m lifecycle.demo `
  --redirect-uri http://localhost:8080/ `
  --redirect-uri "$($infra.apim.gateway_url)/demo/"
# Review the plan, then repeat with --apply.
```

For the API key, use the existing private TLS admin tunnel and certificate:

```powershell
python -m lifecycle.issue_consumer_key --admin-url https://localhost:4443 `
  --certificate .local\tls\gateway-shared\tls.crt `
  --output .local\consumer-shared-iq-workiq.key `
  --models-and-tools-only --include-workiq
```

This explicit mode grants only the `enterprise-chat` model, chat/MCP routes,
and selected Blob/IQ/WorkIQ MCP objects. It grants no agent permissions and
requires no deployed agent. Omitting the flag retains the original full-demo
issuer, which requires both agents before issuing its broader consumer key.

Build and run the local static app:

```powershell
Push-Location demo
npm ci
npm test
npm run build
Pop-Location
$env:DEMO_CONFIG_PATH = (Resolve-Path .local\demo-local.json).Path
python demo\serve.py
```

The static host binds only to loopback and disables access logging so OAuth
callbacks are not logged. MSAL uses PKCE with fragment-mode responses; tokens
are managed in the browser's session storage, not sent to the static host.
The runtime configuration contains only six public metadata fields and rejects
extra credential fields.

For Azure publication:

- The network contract reserves `demo_private_ip` for the private static service.
- Set APIM `demo_private_ip` explicitly to publish `/demo`; null publishes no UI.
- Set `browser_origins = ["http://localhost:8080"]` only if using the local
  frontend. When CORS is enabled, APIM's own origin is automatically included.
  Custom domains must be included explicitly. No wildcard origins are accepted.
- Build [Dockerfile](Dockerfile) from the `demo` directory in the temporary build
  registry; import its successful **digest** into the private runtime registry.
- Use [native demo manifests](../platform/demo) with an ignored local overlay.
  Generate `demo-ui-settings` from the exported `demo-azure.json` as `config.json`,
  and `demo-network` with `DEMO_PRIVATE_IP` / `APIM_SUBNET_CIDR`. Include
  `../../platform/demo/settings` as a component after those generators.
- Replace `demo-image` with the actual private image/tag, render with
  `kubectl kustomize`, apply and require a successful rollout.

The native static service is internal and permits only APIM-subnet ingress.
The UI contains no server-side route for forwarding arbitrary HTTP requests.

## Real API acceptance

These are actual network tests, not UI fixture responses:

```powershell
python scripts\validate_local_ui.py

python scripts\validate_iq_demo.py --profile shared `
  --key-file .local\consumer-shared-iq-workiq.key
python scripts\validate_iq_demo.py --profile dedicated `
  --key-file .local\consumer-dedicated-iq-workiq.key
python scripts\validate_iq_demo.py --profile user `
  --key-file .local\consumer-user-iq-workiq.key
```

For the full original demo, issue a separate key **without**
`--models-and-tools-only`, after both agents are deployed/registered. Add
`--include-iq-acl` and `--include-workiq` when issuing that key. Then run:

```powershell
python scripts\validate_iq_demo.py --profile dedicated `
  --key-file .local\consumer-dedicated-full.key `
  --existing-consumers --include-acl --hosted-mcp
```

The same flags work on `shared` and `user`. They exercise the original model,
Blob identity, both Responses endpoints, blocking/background A2A/GetTask,
the separate native document-ACL scenario, and the actual hosted runtime's
private Blob MCP diagnostic, in addition to the two IQ services.

The Azure script obtains service caller tokens from the proper pod, or the real
encrypted delegated-user cache for the user profile. The requests themselves go
through **public APIM**. It reuses the independent consumers to verify Blob
identity/content, actual IQ grounding/source/model output and WorkIQ's expected
profile answer. The WorkIQ expected value is independently read from Graph,
not placed in the question or printed.

An API test may use the encrypted CLI MSAL cache while the browser uses its own
MSAL session. Neither mechanism exports browser cookies. Interactive login is
required initially and again whenever Entra policy demands it.

## Local native LiteLLM admin UI

### Fresh local setup

Run from the repository root with Docker Desktop running. Use these names only
for this isolated local demo. Do not initialize over an existing volume without
its matching private credentials.

```powershell
New-Item -ItemType Directory -Force .local\workiq-ui | Out-Null
Copy-Item demo\local-litellm.yaml .local\workiq-ui\config.yaml
@'
import json, secrets
from pathlib import Path
from lifecycle.control import write_private_file
root = Path(".local/workiq-ui")
names = ["secrets.json", "admin-password.txt", "postgres.env", "container.env"]
if any((root / name).exists() for name in names):
    raise RuntimeError("Already initialized or incomplete setup; inspect it rather than replacing credentials.")
password = secrets.token_hex(24)
master = "sk-" + secrets.token_urlsafe(32)
ui_password = secrets.token_urlsafe(24)
write_private_file(root / "secrets.json", json.dumps({
    "database_url": f"postgresql://postgres:{password}@127.0.0.1:15432/litellm_ui",
    "master_key": master, "ui_password": ui_password}))
write_private_file(root / "admin-password.txt", ui_password)
write_private_file(root / "postgres.env",
    f"POSTGRES_DB=litellm_ui\nPOSTGRES_USER=postgres\nPOSTGRES_PASSWORD={password}\n")
write_private_file(root / "container.env",
    f"DATABASE_URL=postgresql://postgres:{password}@wiqlab-workiq-ui-db:5432/litellm_ui\n"
    f"LITELLM_MASTER_KEY={master}\nUI_USERNAME=admin\nUI_PASSWORD={ui_password}\n"
    "LITELLM_LOG=WARNING\nLITELLM_LOCAL_MODEL_COST_MAP=True\n")
print("Private local credentials initialized; values not printed.")
'@ | python -
if ($LASTEXITCODE) { throw 'Private local setup failed' }

docker network create --label purpose=workiq-local-ui wiqlab-workiq-ui
docker run -d --name wiqlab-workiq-ui-db --label purpose=workiq-local-ui `
  --network wiqlab-workiq-ui --publish 127.0.0.1:15432:5432 `
  --env-file .local\workiq-ui\postgres.env `
  --mount type=volume,source=wiqlab-workiq-ui-pgdata,target=/var/lib/postgresql/data postgres:16
docker exec wiqlab-workiq-ui-db pg_isready -U postgres -d litellm_ui
# Wait for "accepting connections" before continuing.
$config = (Resolve-Path .local\workiq-ui\config.yaml).Path
docker run -d --name wiqlab-litellm-ui --label purpose=workiq-local-ui `
  --network wiqlab-workiq-ui --publish 127.0.0.1:4000:4000 `
  --env-file .local\workiq-ui\container.env `
  --mount "type=bind,source=$config,target=/app/config.yaml,readonly" `
  ghcr.io/berriai/litellm:v1.110.2 --config /app/config.yaml --host 0.0.0.0 --port 4000
```

Use the native UI/key API to create a WorkIQ-only restricted local key and save
it privately as `.local\workiq-ui\consumer.key` before running the local API test.
The same real WorkIQ tenant enablement, billing and user sign-in prerequisites
still apply.

### Existing configured workstation

For the configured workstation:

```powershell
docker start wiqlab-workiq-ui-db wiqlab-litellm-ui
```

Open `http://127.0.0.1:4000/ui/`, username `admin`. The generated password is
in the private `.local\workiq-ui\admin-password.txt`, not this document.
The tested UI uses the shipped Linux `ghcr.io/berriai/litellm:v1.110.2` image
and `postgres:16`, bound only to loopback. Windows host-only Prisma setup is
not the tested UI deployment.

The source configuration is [local-litellm.yaml](local-litellm.yaml). Generated
database, master-key and UI-password values live only in owner-protected local
files and container environment. Native UI login does not authenticate to M365;
use the companion app for the clean end-user OAuth workflow.

To stop local development services without deleting their database:

```powershell
docker stop wiqlab-litellm-ui wiqlab-workiq-ui-db
```

Stop the terminal running `demo\serve.py` separately. Azure services are
independent and remain billable. See the [validation receipt](../docs/validation.md)
for measured coverage and explicit limits.
