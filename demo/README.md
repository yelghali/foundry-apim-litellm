# Browser frontend: operator reference

For participant instructions, authentication and expected results, use the
[workshop](../workshop.md). This page covers building and publishing the static
frontend only.

The app uses MSAL Browser PKCE and a restricted LiteLLM key held in memory.
Tokens remain in the browser session. Its server has no AI proxy, client secret
or server-side user token cache. Local hosting still calls the real Azure
gateway; it does not start a second LiteLLM deployment or local database.

## Configure sign-in

After the identity, platform and APIM deployment, review this plan:

```powershell
$infra = Get-Content .local\infrastructure.json -Raw | ConvertFrom-Json
python -m lifecycle.demo `
  --redirect-uri http://localhost:8080/ `
  --redirect-uri "$($infra.apim.gateway_url)/demo/"
```

Repeat with `--apply` after review. The command modifies the existing approved
public-client app's SPA redirects and declares WorkIQ Ask permission; it does
not create a client secret or grant organization-wide consent. Exported frontend
configuration contains six public metadata fields only.

## Build and run locally

```powershell
Push-Location demo
npm ci
npm test
npm run build
Pop-Location
$env:DEMO_CONFIG_PATH = (Resolve-Path .local\demo-local.json).Path
python demo\serve.py
```

Open `http://localhost:8080/`. The loopback server disables access logging to
avoid recording OAuth callbacks. MSAL uses fragment-mode PKCE responses.
Stop that terminal when finished.

## Publish on Azure

1. Build [Dockerfile](Dockerfile) from the `demo` directory in the temporary
   build registry. Import the successful image **digest** into the private
   runtime registry.
2. Use [the native manifests](../platform/demo) with an ignored local overlay.
   Generate `demo-ui-settings` from the exported `demo-azure.json` as
   `config.json`, and `demo-network` with `DEMO_PRIVATE_IP` / `APIM_SUBNET_CIDR`.
   Include `../../platform/demo/settings` as a component after those generators.
3. Replace `demo-image` with the actual image, render with `kubectl kustomize`,
   apply and require `gateway-demo/demo-ui` rollout success.
4. In APIM Terraform set `demo_private_ip` to the reserved network-contract
   address to publish `/demo`; null leaves it unpublished.
5. Add `http://localhost:8080` to `browser_origins` only for local frontend use.
   APIM's own origin is included when CORS is enabled; custom domains must be
   explicit. Do not use wildcard origins.

The static service accepts only APIM-subnet ingress, has no mounted workload
identity and cannot forward `/demo/api/` requests. Use
`scripts\validate_iq_demo.py` for real API acceptance, as described in the
[validation exercise](../workshop.md#validate-and-troubleshoot).

## Resume a stopped lab

Start AKS **and managed PostgreSQL**, then wait for gateway readiness and reopen
the [private admin tunnel](../workshop.md#open-the-right-ui).
A working static page is not proof that LiteLLM/database migrations succeeded.
No obsolete WorkIQ-only Docker admin setup is required.
