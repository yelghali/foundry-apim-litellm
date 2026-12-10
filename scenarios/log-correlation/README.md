---
published: false
type: workshop
title: Trace developer requests and content-filter decisions with LiteLLM
short_title: Gateway log correlation
description: Attribute Foundry model calls to virtual keys and query blocked requests through LiteLLM.
level: intermediate
authors:
  - Lab maintainers
contacts:
  - https://github.com/yelghali/foundry-apim-litellm/issues
duration_minutes: 25
tags: azure, litellm, foundry, observability
sections_title:
  - Design
  - Enable
  - Query
  - Test
  - Limits
---

# Design

![Correlation flow diagram](assets/correlation-flow.svg)

Goal: answer **who was blocked, why, and how many** using LiteLLM native logs.

| Question | Field used |
|---|---|
| Who called? | `caller.key_alias` |
| Which logical model call? | `litellm_call_id` |
| Which provider attempt? | `backend_request_id` (`apim-request-id`) |
| Was input blocked? | `provider_outcome=prompt_blocked` |
| Was output filtered? | `provider_outcome=completion_filtered` |
| Why? | `content_filter` + `matched_blocklists` + policy error codes |
| Which configured policy? | `azure_content_filter_policy.configured_policy_name` |

Custom correlation is implemented by [audit.py](https://github.com/yelghali/foundry-apim-litellm/blob/main/extensions/audit.py):
- `audit:install`: adds middleware + provider transport observation.
- `async_pre_call_hook`: binds caller identity and native call ID.
- transport capture: records Azure request IDs and filter metadata (chat + Responses, stream + non-stream).
- `persist()`: writes allowlisted metadata under `metadata.spend_logs_metadata.gateway_audit`.

No client custom correlation header is required.

---

# Enable

Use the isolated scenario in [scenarios/log-correlation/](https://github.com/yelghali/foundry-apim-litellm/tree/main/scenarios/log-correlation):
- [litellm-config.yaml](https://github.com/yelghali/foundry-apim-litellm/blob/main/scenarios/log-correlation/litellm-config.yaml)
- [deployment.yaml](https://github.com/yelghali/foundry-apim-litellm/blob/main/scenarios/log-correlation/deployment.yaml)
- [kustomization.yaml](https://github.com/yelghali/foundry-apim-litellm/blob/main/scenarios/log-correlation/kustomization.yaml)

Required:
1. Separate PostgreSQL DB for this 1.108.27 scenario (do not reuse/rollback another gateway DB).
2. Secret `correlation-10827-auth` with `DATABASE_URL` + `LITELLM_MASTER_KEY`.
3. `disable_spend_logs: false`, `turn_off_message_logging: true`, callback `audit.logger`, startup hook `audit:install`.
4. `AUDIT_AZURE_POLICIES` map set to your real endpoint/deployment policy binding.

Apply with an ignored live overlay:

```powershell
Copy-Item -Recurse .\scenarios\log-correlation .\.local\correlation-live
kubectl kustomize .local\correlation-live
kubectl --kubeconfig .local\kubeconfig apply -k .local\correlation-live
kubectl --kubeconfig .local\kubeconfig -n gateway-shared rollout status deployment/correlation-10827 --timeout=300s
```

---

# Query

Issue per-developer restricted keys via native `/key/generate` (short TTL), then call model endpoint normally.

Request shape:

```json
{
  "model": "enterprise-chat",
  "messages": [{"role":"user","content":"Reply exactly CORRELATION_OK"}],
  "max_tokens": 32
}
```

Query logs via native API (or helper):

```powershell
python .\examples\query_inference_logs.py `
  --start 2026-12-10T00:00:00Z --end 2026-12-10T23:59:59Z `
  --key-header x-litellm-api-key --summary
```

Real-tested sanitized artifacts:
- [request-chat-success.json](samples/request-chat-success.json)
- [response-chat-success.json](samples/response-chat-success.json)
- [native-log-summary.json](samples/native-log-summary.json)
- [native-log-row-prompt-blocked.json](samples/native-log-row-prompt-blocked.json)
- [native-log-row-completion-filtered.json](samples/native-log-row-completion-filtered.json)
- [roundtrip-success-live.json](samples/roundtrip-success-live.json)

---

# Test

Focused checks:

```powershell
python -m pytest tests\test_audit.py tests\test_query_inference_logs.py -q
```

Latest verified live result:
- 9 native rows
- outcomes: `success=6`, `prompt_blocked=2`, `completion_filtered=1`
- two key aliases (`5` + `4` rows)
- `unknown=0`
- one extra fresh roundtrip validated request -> response -> `/spend/logs/v2` record, then temporary key revocation.

---

# Limits

- Foundry native diagnostics alone do not identify LiteLLM key owners.
- Native LiteLLM `status=success` can still include filtered HTTP 200 responses; use `provider_outcome` for classification.
- Very early auth failures may not produce a SpendLogs row.
- Keep prompt/response message logging off unless explicitly required and approved.
- If native history is unavailable, use [docs/logging-queries.kql](https://github.com/yelghali/foundry-apim-litellm/blob/main/docs/logging-queries.kql) as fallback.
