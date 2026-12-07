# Enable correlation on LiteLLM: AKS or on-premises

**Yes, something must run on the LiteLLM side.** Azure supplies its own response
request IDs, but your gateway must retain them and associate them with the
authenticated consumer. This demo uses a custom Python extension to do that
consistently for successful, failed and streaming inference requests.

Hosting LiteLLM on AKS does not automatically enable this mapping. Moving it
on-premises does not change the algorithm. API-key versus managed-identity
authentication to Azure changes the credential, not the correlation design.

## What the extension adds

```text
Incoming request
  -> generate unique gateway UUID
  -> native LiteLLM authenticates the consumer key
  -> record authenticated key alias/user/team metadata
  -> send gateway UUID as x-ms-client-request-id to the model endpoint
  <- retain Azure response IDs, including apim-request-id
  <- observe actual result/filter/stream completion
  -> return x-gateway-request-id to the client
  -> emit one terminal JSON audit record to stdout
```

LiteLLM's record retains the mapping; we do not require Azure to persist our
gateway UUID. In our live tests, Azure's `apim-request-id` matched native
`AzureDiagnostics.CorrelationId`. The other returned IDs remain separate.
See [the customer article](litellm-foundry-correlation.md) for headers and KQL.

The custom extension has two integration points:

| Setting | Why it is needed |
|---|---|
| `audit:install` in `LITELLM_WORKER_STARTUP_HOOKS` | Installs the inference middleware/HTTP observation: gateway IDs, Azure response headers, terminal events and filter metadata |
| `audit.logger` in `litellm_settings.callbacks` | Captures native authenticated key/user metadata and inference results |

**Enable both.** A callback alone is not the complete integration, and a
startup hook alone does not provide authenticated consumer attribution.
This is tested against **LiteLLM 1.110.2**, not promised compatible with every
version. Existing native logging features can vary by version; we are not
claiming stock LiteLLM never logs any request IDs.

## Portable installation

1. Use the tested LiteLLM version in an isolated runtime or container.
2. Copy only [audit.py](../extensions/audit.py) into an administrator-owned
   directory on that runtime's Python import path.
3. Append the startup hook and callback without replacing existing guardrails,
   authentication settings, models or other callbacks.
4. Restart all gateway workers.
5. Collect stdout JSON using your approved collector.

For example, with the file at `/opt/litellm/extensions/audit.py`:

```bash
export PYTHONPATH="/opt/litellm/extensions${PYTHONPATH:+:$PYTHONPATH}"
# Example for a process with no existing worker hooks:
export LITELLM_WORKER_STARTUP_HOOKS="audit:install"
export AUDIT_LOG_CONTENT="false"
litellm --config /etc/litellm/config.yaml
```

If hooks already exist, append `,audit:install` to their existing list rather
than replacing it. In the existing configuration:

```yaml
litellm_settings:
  callbacks:
    - audit.logger
    # Keep existing callbacks here as well.
```

Do not copy unrelated demo workload-identity/MCP/agent hooks to an on-premises
gateway just to enable correlation. Keep the customer's Azure API-key or
managed-identity model configuration unchanged. Never write Azure keys into
this extension, correlation headers or log records.

### AKS

Package the extension in the gateway image, set the startup-hook environment on
the Deployment and preserve the callback in its mounted ConfigMap. Roll out
the new image/config explicitly.

In this demo those changes are **already implemented**:

- [Dockerfile](../images/Dockerfile.litellm) packages the extensions.
- [Deployment YAML](../platform/base/workloads.yaml) enables `audit:install`.
- [Base LiteLLM config](../platform/base/litellm-config.yaml) enables
  `audit.logger`; full agent registration configs preserve it.
- [AKS monitoring Terraform](../infra/aks/observability.tf) collects the audit
  stdout using managed identity into Log Analytics.
- [Foundry monitoring Terraform](../infra/foundry/observability.tf) exports the
  supported native diagnostic categories to the same workspace.

### On-premises

For native request/usage queries through LiteLLM's own API/UI, see the
[tested native log guide](native-litellm-log-queries.md). It requires native
database persistence and does not expose our custom audit fields automatically.

The same Python extension emits the same stdout schema. AKS/AMA is not required
for generating records. Supply an approved local/container collector and log
destination. To run the article's KQL unchanged, ingest/map the gateway events
to the expected table/schema; on-premises logs do not automatically appear in
`ContainerLogV2`.

Keep the Azure-side diagnostic setting enabled independently. Validate actual
network intermediaries preserve response headers. Our live tests exercised
private direct LiteLLM calls without customer-owned APIM; they did not deploy
into the customer's on-premises environment.

## Default record and privacy

Metadata includes gateway/client/LiteLLM/backend IDs, route, deployment,
authenticated key alias, HTTP status, terminal outcome, usage and observed
filter details. It does not serialize raw headers or callback arguments.

`AUDIT_LOG_CONTENT` is absent/false by default. Setting it to `true` is an
explicit sensitive-data choice: bounded text (2,048 characters per value),
truncation flags and redaction—not a complete conversation archive or a
guarantee that every personal identifier is removed.

Distinct opaque administrator-owned aliases identify developers. Do not
trust a caller's body `user` field or log the virtual key itself. A shared
Azure key identifies the gateway to Azure, not the individual developer.

## Verify it yourself

With the normal consumer environment variables set:

```powershell
python .\examples\inference_logging.py --case success `
  --output .local\new-correlation.json
```

Check:

1. The response contains a unique `x-gateway-request-id`.
2. An audit stdout event has that `gateway_request_id`.
3. Its `caller.key_alias` is the authenticated consumer alias.
4. Its `backend_request_ids` retain Azure's named response IDs, including
   `apim-request-id` when returned.
5. The Azure log join succeeds after diagnostic ingestion.

A 200 response alone is not proof of logging. Query the records using the
[customer article](litellm-foundry-correlation.md#4-reproduce-and-inspect-the-logs).
Use the [isolated harmless filter tests](logging.md#harmless-real-provider-validation)
to verify prompt blocks and filtered completions; do not alter production
filters or generate harmful prompts for a logging demonstration.

Gateway-side rejections may have no Azure ID because no Azure request occurred.
Retries may have multiple upstream IDs. Collection latency, quotas, retention
and outages still affect availability; this is not a lossless compliance archive.
