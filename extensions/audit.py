"""Bounded, allowlisted inference audit. Never serialize native logging kwargs."""

import contextvars
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from functools import wraps
from importlib.metadata import version

from litellm.integrations.custom_logger import CustomLogger

CURRENT = contextvars.ContextVar("gateway_audit", default=None)
ROUTES = {"/chat/completions", "/v1/chat/completions", "/responses", "/v1/responses"}
IDS = ("apim-request-id", "x-request-id", "request-id", "x-ms-request-id")
SAFE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
REDACT = re.compile(
    r"(?i)(?:bearer\s+\S+|sk-[A-Za-z0-9_-]+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    r"|AKIA[A-Z0-9]{16}|https?://[^/\s:@]+:[^/\s@]+@"
    r"|(?:api[-_ ]?key|client[-_ ]?secret|password|authorization|token|sig)[\"']?\s*[=:]\s*[\"']?(?:bearer\s+)?[^\"'\s,;&}]+)"
)


def identifier(value):
    return value if isinstance(value, str) and SAFE.fullmatch(value) and not REDACT.search(value) else None


def correlation_id(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})", value):
        return None
    return value if uuid.UUID(value).int else None


def text(value):
    if not isinstance(value, str):
        return None
    clean = REDACT.sub("[REDACTED]", value)
    return {"text": clean[:2048], "truncated": len(clean) > 2048}


def mapping(value):
    if isinstance(value, dict):
        return value
    return value.model_dump() if hasattr(value, "model_dump") else {}


def filters(value, depth=0):
    """Keep category flags only, never provider messages or arbitrary strings."""
    if depth > 5:
        return None
    if isinstance(value, dict):
        allowed = {"hate", "sexual", "violence", "self_harm", "jailbreak", "profanity",
                   "protected_material_code", "protected_material_text", "custom_blocklists", "indirect_attack",
                   "details", "matched_blocklists",
                   "filtered", "detected", "severity", "blocked", "content_filter_results",
                   "prompt_filter_results", "prompt_index", "content_filter_result"}
        result = {k: filters(v, depth + 1) for k, v in value.items() if k in allowed}
        for key in ("id", "blocklist_id", "blocklist_item_id"):
            if key in value:
                result[key] = identifier(value[key])
        return result
    if isinstance(value, list):
        return [filters(v, depth + 1) for v in value[:16]]
    if isinstance(value, bool) or isinstance(value, int):
        return value
    return value if value in ("safe", "low", "medium", "high") else None


def observe(state, response):
    obj = mapping(response)
    for key in ("prompt_filter_results", "content_filter_results"):
        if key in obj:
            state["content_filter"][key] = filters(obj[key])
    usage = mapping(obj.get("usage"))
    if usage:
        state["usage"] = {k: v for k, v in usage.items() if k in {
            "prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"
        } and isinstance(v, int)}
    for choice in obj.get("choices", [])[:16]:
        if choice.get("finish_reason") == "content_filter":
            state["content_filter"]["finish_reason"] = "content_filter"
        if "content_filter_results" in choice:
            state["content_filter"].setdefault("completion", {}).update(filters(choice["content_filter_results"]))
        if state["capture_content"]:
            value = choice.get("message", choice.get("delta", {})).get("content")
            append_response(state, value)
    if state["capture_content"]:
        for item in obj.get("output", [])[:16]:
            if item.get("type") == "message":
                for part in item.get("content", [])[:16]:
                    if part.get("type") == "output_text":
                        append_response(state, part.get("text"))
        if obj.get("type") == "response.output_text.delta":
            append_response(state, obj.get("delta"))
    if isinstance(obj.get("response"), dict):
        nested = obj["response"]
        if state.get("stream"):
            nested = {k: v for k, v in nested.items() if k != "output"}
        observe(state, nested)
    error = obj.get("error")
    if isinstance(error, dict):
        inner = error.get("innererror", error.get("inner_error", {}))
        inner = inner if isinstance(inner, dict) else {}
        # Preserve provider codes captured before LiteLLM rewrites its client error.
        state.setdefault("error", {"code": identifier(error.get("code")),
                                   "innererror_code": identifier(inner.get("code"))})
        for key in ("content_filter_result", "content_filter_results"):
            if key in inner:
                state["content_filter"][key] = filters(inner[key])


def append_response(state, value):
    if not isinstance(value, str):
        return
    raw = state.get("_response_raw", "") + value
    state["_response_truncated"] = state.get("_response_truncated", False) or len(raw) > 2048
    state["_response_raw"] = raw[:2049]


def emit(state):
    try:
        raw = state.pop("_response_raw", None)
        truncated = state.pop("_response_truncated", False)
        if raw is not None:
            result = text(raw)
            result["truncated"] |= truncated
            state.setdefault("content", {})["response"] = result
        print(json.dumps(state, separators=(",", ":"), ensure_ascii=True), flush=True)
    except Exception:
        print('{"schema":"gateway.audit.error.v1","code":"audit_emit_failed"}', file=sys.stderr, flush=True)


def has_filtered(value):
    if isinstance(value, dict):
        return value.get("filtered") is True or any(has_filtered(v) for v in value.values())
    return isinstance(value, list) and any(has_filtered(v) for v in value)


def outcome(state):
    if not state["response_completed"]:
        return "incomplete"
    error = state.get("error", {})
    if state["status_code"] >= 400:
        if (error.get("code") == "content_filter" or
                error.get("innererror_code") == "ResponsibleAIPolicyViolation" or
                has_filtered(state["content_filter"].get("content_filter_result"))):
            return "prompt_blocked"
        return "error"
    if (state["content_filter"].get("finish_reason") == "content_filter" or
            has_filtered(state["content_filter"].get("completion"))):
        return "completion_filtered"
    return "error" if error else "success"


def ensure_correlation(state):
    if not state.get("correlation_id"):
        state["correlation_id"] = str(uuid.uuid4())
        state["correlation_source"] = "gateway_early_failure"
    return state["correlation_id"]


def configured_policy(state):
    """A deployment configuration annotation, not a provider-observed policy name."""
    state.pop("azure_content_filter_policy", None)
    try:
        policies = json.loads(os.environ.get("AUDIT_AZURE_POLICIES", "{}"))
    except (ValueError, TypeError):
        return
    deployments = policies.get(state.get("endpoint_host"), {}) if isinstance(policies, dict) else {}
    name = identifier(deployments.get(state.get("deployment"))) if isinstance(deployments, dict) else None
    if state.get("provider") == "azure" and name:
        state["azure_content_filter_policy"] = {
            "configured_policy_name": name, "source": "deployment_config"}


def persist(state):
    """Refresh only our allowlisted namespace in native SpendLogs metadata."""
    status = state.get("provider_status_code")
    if status is not None:
        state["provider_outcome"] = (
            "prompt_blocked" if status >= 400 and (
                state.get("error", {}).get("code") == "content_filter" or
                state.get("error", {}).get("innererror_code") == "ResponsibleAIPolicyViolation")
            else "error" if status >= 400
            else "completion_filtered" if (
                state["content_filter"].get("finish_reason") == "content_filter" or
                has_filtered(state["content_filter"].get("completion")))
            else "success")
    target = state.get("_native_metadata")
    if target is not None:
        target.clear()
        target.update({k: state[k] for k in (
            "correlation_id", "correlation_source", "litellm_call_id", "client_request_id",
            "caller", "model", "deployment", "endpoint_host", "provider", "backend_request_id",
            "backend_request_ids", "backend_request_ids_truncated", "content_filter",
            "azure_content_filter_policy", "error", "usage", "provider_status_code",
            "provider_outcome"
        ) if k in state})


class AuditMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].rstrip("/") not in ROUTES:
            return await self.app(scope, receive, send)
        started = time.monotonic()
        clients = [v.decode("latin-1") for k, v in scope.get("headers", [])
                   if k.lower() == b"x-ms-client-request-id"]
        # Let native LiteLLM allocate the ID; client-selected IDs can collapse logs.
        scope = {**scope, "headers": [(k, v) for k, v in scope.get("headers", [])
                                     if k.lower() != b"x-litellm-call-id"]}
        state = dict(schema="gateway.audit.v1", timestamp=datetime.now(timezone.utc).isoformat(),
                     correlation_id=None, correlation_source=None,
                     client_request_id=correlation_id(clients[0]) if len(clients) == 1 else None,
                     litellm_call_id=None, backend_request_id=None, backend_request_ids=[],
                     backend_request_ids_truncated=False,
                     route=scope["path"], model=None, deployment=None, provider=None,
                     status_code=500, outcome="error", caller={}, content_filter={}, usage={},
                     capture_content=os.environ.get("AUDIT_LOG_CONTENT", "").lower() == "true",
                     response_completed=False)
        token = CURRENT.set(state)
        pending = b""

        async def audited_send(message):
            nonlocal pending
            if message["type"] == "http.response.start":
                state["status_code"] = message["status"]
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() != b"x-gateway-request-id"]
                headers.append((b"x-gateway-request-id", ensure_correlation(state).encode()))
                message = {**message, "headers": headers}
            elif message["type"] == "http.response.body":
                # Observe serialized SSE too: this covers chat and Responses streams,
                # independently of native background callback scheduling.
                body = message.get("body", b"")
                pending = (pending + body)[:131072]
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    if line.startswith(b"data: "):
                        try:
                            observe(state, json.loads(line[6:]))
                        except (ValueError, TypeError):
                            pass
                if not message.get("more_body"):
                    state["response_completed"] = True
                    try:
                        obj = json.loads(pending)
                        # Nonstream successful responses are observed by native hook.
                        if isinstance(obj, dict) and "error" in obj:
                            observe(state, obj)
                    except (ValueError, TypeError):
                        pass
            await send(message)

        try:
            await self.app(scope, receive, audited_send)
        finally:
            state["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
            state["outcome"] = outcome(state)
            ensure_correlation(state)
            state.pop("_native_metadata", None)
            emit(state)
            CURRENT.reset(token)


class AuditLogger(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        state = CURRENT.get()
        if state is not None:
            state["caller"] = {k: identifier(getattr(user_api_key_dict, field, None))
                               for k, field in (("key_alias", "key_alias"), ("user_id", "user_id"),
                                                ("team_id", "team_id"))}
            state["model"] = identifier(data.get("model"))
            state["stream"] = bool(data.get("stream"))
            state["litellm_call_id"] = identifier(data.get("litellm_call_id"))
            if state["litellm_call_id"]:
                state["correlation_id"] = state["litellm_call_id"]
                state["correlation_source"] = "litellm_call_id"
            # Responses reserves `metadata` for the upstream API; native logging
            # uses `litellm_metadata` instead (also takes precedence for chat).
            metadata_key = "litellm_metadata" if (
                "responses" in call_type or state.get("route", "").endswith("/responses")
                or "litellm_metadata" in data) else "metadata"
            metadata = data.get(metadata_key)
            if not isinstance(metadata, dict):
                metadata = data[metadata_key] = {}
            # Never merge a caller's forged record into the server-owned namespace.
            native_metadata = metadata.get("spend_logs_metadata")
            if not isinstance(native_metadata, dict):
                native_metadata = {}
            native_metadata["gateway_audit"] = {}
            metadata["spend_logs_metadata"] = native_metadata
            metadata.pop("gateway_audit", None)
            state["_native_metadata"] = native_metadata["gateway_audit"]
            persist(state)
            if state["capture_content"]:
                prompts = []
                if isinstance(data.get("instructions"), str):
                    prompts.append(text(data["instructions"]))
                source = data.get("messages", data.get("input", []))
                if isinstance(source, str):
                    prompts.append(text(source))
                elif isinstance(source, list):
                    for item in source[:16]:
                        if isinstance(item, dict) and item.get("role") in {"system", "developer", "user", "assistant"}:
                            value = item.get("content")
                            if isinstance(value, str):
                                prompts.append(text(value))
                            elif isinstance(value, list):
                                for part in value[:16]:
                                    if isinstance(part, dict) and part.get("type") in {"text", "input_text"}:
                                        prompts.append(text(part.get("text")))
                state["content"] = {"prompts": [p for p in prompts[:16] if p],
                                    "prompts_truncated": len(prompts) > 16 or
                                    (isinstance(source, list) and len(source) > 16)}
        return data

    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        state = CURRENT.get()
        if state is not None and not data.get("stream"):
            observe(state, response)
            persist(state)
        return response


logger = AuditLogger()


def install():
    """Install after existing startup hooks without replacing their middleware."""
    import httpx
    from litellm.proxy.proxy_server import app

    if version("litellm") != "1.108.27":
        raise RuntimeError("Gateway audit requires LiteLLM 1.108.27")
    if getattr(app.state, "gateway_audit_installed", False):
        return
    if app.middleware_stack is None:
        app.add_middleware(AuditMiddleware)
    else:
        # Native worker hooks run inside lifespan, after Starlette built its stack.
        app.middleware_stack = AuditMiddleware(app.middleware_stack)
    original = httpx.AsyncClient.send

    @wraps(original)
    async def audited_transport(self, request, *args, **kwargs):
        state = CURRENT.get()
        provider_call = state is not None and request.url.path.rstrip("/").endswith(
            ("/chat/completions", "/responses"))
        if provider_call and state.get("litellm_call_id"):
            request.headers["x-ms-client-request-id"] = state["litellm_call_id"]
        response = await original(self, request, *args, **kwargs)
        if provider_call:
            ids = {k: identifier(response.headers.get(k)) for k in IDS}
            ids = {k: v for k, v in ids.items() if v}
            if len(state["backend_request_ids"]) < 16:
                state["backend_request_ids"].append(ids)
            else:
                state["backend_request_ids_truncated"] = True
            state["backend_request_id"] = next(iter(ids.values()), None)
            state["deployment"] = identifier(request.url.path.split("/deployments/")[-1].split("/")[0]) if "/deployments/" in request.url.path else None
            azure = "/deployments/" in request.url.path or request.url.host.endswith((".openai.azure.com", ".services.ai.azure.com"))
            state["provider"] = "azure" if azure else "openai-compatible"
            state["endpoint_host"] = identifier(request.url.host)
            state["provider_status_code"] = response.status_code
            if state["deployment"] is None:
                try:
                    state["deployment"] = identifier(json.loads(request.content).get("model"))
                except (ValueError, TypeError, httpx.RequestNotRead):
                    pass
            configured_policy(state)
            if kwargs.get("stream") and response.status_code < 400:
                original_bytes = response.aiter_bytes

                async def observed_bytes(chunk_size=None):
                    pending = b""
                    async for chunk in original_bytes(chunk_size):
                        pending = (pending + chunk)[:131072]
                        while b"\n" in pending:
                            line, pending = pending.split(b"\n", 1)
                            if line.startswith(b"data: "):
                                capture = state["capture_content"]
                                try:
                                    # Native chat transforms may omit Azure's initial
                                    # prompt-filter-only SSE frame. Preserve metadata
                                    # here; content is captured only on the client wire.
                                    state["capture_content"] = False
                                    observe(state, json.loads(line[6:]))
                                except (ValueError, TypeError):
                                    pass
                                finally:
                                    state["capture_content"] = capture
                                persist(state)
                        yield chunk

                response.aiter_bytes = observed_bytes
            if response.status_code >= 400:
                try:
                    await response.aread()
                    observe(state, response.json())
                except (ValueError, TypeError):
                    pass
            elif not kwargs.get("stream"):
                capture = state["capture_content"]
                try:
                    # Preserve Azure completion categories before SDK normalization.
                    # Content remains the native/client-wire capture's responsibility.
                    await response.aread()
                    state["capture_content"] = False
                    observe(state, response.json())
                except (ValueError, TypeError):
                    pass
                finally:
                    state["capture_content"] = capture
            persist(state)
        return response

    httpx.AsyncClient.send = audited_transport
    app.state.gateway_audit_installed = True
