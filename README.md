# Foundry + APIM + LiteLLM lab

One authenticated gateway for model inference, custom MCP tools, Foundry IQ,
Microsoft 365 WorkIQ and Foundry agents.

## Start the lab

**[Open the interactive MOAW lab](https://aka.ms/ws?src=gh:yelghali/foundry-apim-litellm/main/workshop.md)** |
[Read the Markdown guide](workshop.md).

MOAW loads the published `main` branch, not local files. Push the workshop and
its `assets` together before testing the hosted link.

It follows the [MOAW format](https://github.com/microsoft/moaw/blob/main/CONTRIBUTING.md):
one Markdown participant guide with architecture, components, setup, exercises,
authentication diagrams, validation and cleanup.

| Exercise | What you learn |
|---|---|
| [Architecture and components](workshop.md#architecture) | APIM, LiteLLM on AKS and the managed Azure backends |
| [Authentication](workshop.md#understand-authentication) | Gateway token/key, workload identity, native OBO and bearer forwarding |
| [Model inference](workshop.md#consume-a-model) | Call `enterprise-chat` through the gateway |
| [Custom MCP](workshop.md#consume-custom-mcp-tools) | Verify FastMCP identity and read a private Blob |
| [Foundry IQ](workshop.md#query-foundry-iq) | Retrieve indexed evidence, then generate a grounded answer |
| [WorkIQ](workshop.md#query-microsoft-365-workiq) | Use delegated Microsoft 365 authentication and controlled billing |
| [Advanced scenarios](workshop.md#explore-advanced-scenarios) | Native document ACLs, agent Responses/A2A and request correlation |

## Operator references

Participants use the workshop. Operators provision the lab with these focused
references; there is no second participant walkthrough to keep in sync.

| Reference | Purpose |
|---|---|
| [Deployment order](docs/deploy-from-scratch.md) | Clean checkout, tools, identity and readiness checkpoints |
| [Infrastructure](docs/infrastructure.md) | Five Terraform roots and explicit state/resource ownership |
| [Platform](docs/platform.md) | Build/apply Kubernetes overlays; native/custom activation points |
| [Lifecycle](lifecycle/README.md) and [registration](lifecycle/registration/README.md) | Entra, secrets, published endpoints and scoped keys |
| [Agents](agents/README.md) | azd deployment into the existing Foundry project |
| [Browser frontend](demo/README.md) | Static app build and Azure publication |
| [Native IQ ACL setup](docs/foundry-iq-acl.md) | Separate protected index/KB and permission tests |
| [Logging correlation lab and verified results](scenarios/log-correlation/README.md#results-summary) | Direct model diagnostics vs native agent traces vs LiteLLM caller/filter correlation; exact protocols, config and custom hook |

## Repository map

`infra` provisions Azure; `platform` deploys AKS workloads; `agents` defines
Foundry agents; `lifecycle` performs explicit operator actions; `extensions`
contains necessary gateway/server integrations; `examples` contains independent
API consumers; `demo` is the static browser app; `assets` holds diagrams and
editable sources; `tests` covers protocol and configuration behavior.

This is a billable controlled lab, **not production-ready software**. Keep
credentials and Terraform state under ignored `.local` or an approved private
store. Review the [known limits](workshop.md#validate-and-troubleshoot), dependency
alerts, and [cleanup steps](workshop.md#clean-up) before reuse.
