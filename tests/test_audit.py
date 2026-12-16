import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from importlib.metadata import version

import httpx
import pytest


pytest.importorskip("litellm", reason="Native audit checks require the pinned gateway SDK")
if version("litellm") != "1.108.27":
    pytest.skip("Native audit checks require LiteLLM 1.108.27", allow_module_level=True)

spec = importlib.util.spec_from_file_location("gateway_audit_test", Path(__file__).parents[1] / "extensions" / "audit.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def run_request(monkeypatch, capsys, *, stream=False, optin=False, status=200, client_id=b"x" * 129):
    monkeypatch.setenv("AUDIT_LOG_CONTENT", str(optin).lower())
    secret = "sk-SENTINELCREDENTIAL"

    async def app(scope, receive, send):
        state = audit.CURRENT.get()
        await audit.logger.async_pre_call_hook(
            SimpleNamespace(key_alias="real-key", user_id="real-user", team_id="real-team"),
            None, {"model": "enterprise-chat", "user": "forged", "litellm_call_id": "9483ff09-ebbe-43a8-b9e1-46c7eb2ebde8",
                   "secret_fields": {"original": secret},
                   "messages": [{"role": "user", "content": "hello Bearer " + secret},
                                {"role": "user", "content": [{"type": "image_url", "image_url": secret}]}]}, "acompletion")
        payload = {"choices": [{"message": {"content": "answer api_key=" + secret},
                                 "finish_reason": "content_filter",
                                 "content_filter_results": {"hate": {"filtered": True, "severity": "low"},
                                                            "message": secret}}],
                   "usage": {"total_tokens": 3, "secret": secret}}
        if status != 200:
            payload = {"error": {"code": "content_filter", "message": secret,
                                 "innererror": {"code": "ResponsibleAIPolicyViolation",
                                                "content_filter_result": {"hate": {"filtered": True}}}}}
        if not stream:
            await audit.logger.async_post_call_success_hook({}, None, payload)
        await send({"type": "http.response.start", "status": status, "headers": []})
        body = json.dumps(payload).encode()
        await send({"type": "http.response.body", "body": b"data: " + body + b"\n\n" if stream else body})
        assert state["caller"]["user_id"] == "real-user"

    sent = []

    async def send(value):
        sent.append(value)

    asyncio.run(audit.AuditMiddleware(app)(
        {"type": "http", "path": "/v1/chat/completions",
         "headers": [(b"authorization", secret.encode()), (b"x-ms-query-source-authorization", secret.encode()),
                     (b"x-ms-client-request-id", client_id), (b"x-gateway-request-id", b"forged")]},
        None, send))
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    result = json.loads(lines[0])
    assert secret not in lines[0]
    assert "forged" not in lines[0]
    assert result["client_request_id"] is None
    assert result["correlation_id"] == result["litellm_call_id"]
    assert result["correlation_source"] == "litellm_call_id"
    assert (b"x-gateway-request-id", result["correlation_id"].encode()) in sent[0]["headers"]
    assert result["status_code"] == status
    assert result["capture_content"] == optin
    return result


def test_default_metadata_only(monkeypatch, capsys):
    result = run_request(monkeypatch, capsys)
    assert "content" not in result
    assert result["content_filter"]["finish_reason"] == "content_filter"
    assert result["usage"] == {"total_tokens": 3}


def test_optin_redaction_and_stream_single_final(monkeypatch, capsys):
    result = run_request(monkeypatch, capsys, stream=True, optin=True)
    assert "[REDACTED]" in result["content"]["response"]["text"]
    assert result["content_filter"]["finish_reason"] == "content_filter"
    assert audit.text("a" * 2049)["truncated"]


def test_filter_failure_allowlist(monkeypatch, capsys):
    result = run_request(monkeypatch, capsys, status=400)
    assert result["error"]["innererror_code"] == "ResponsibleAIPolicyViolation"
    assert result["outcome"] == "prompt_blocked"
    assert result["content_filter"]["content_filter_result"]["hate"]["filtered"]


def test_http_200_content_filter_is_not_ordinary_success(monkeypatch, capsys):
    result = run_request(monkeypatch, capsys)
    assert result["status_code"] == 200
    assert result["outcome"] == "completion_filtered"


def test_responses_text_only(capsys):
    state = {"capture_content": True, "content_filter": {}, "usage": {}}
    audit.observe(state, {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": "safe"}, {"type": "image", "data": "secret"}]},
        {"type": "function_call", "arguments": "secret"}]})
    audit.emit(state)
    assert json.loads(capsys.readouterr().out)["content"]["response"]["text"] == "safe"


def test_stream_split_credential_is_redacted(capsys):
    state = {"capture_content": True}
    for piece in ("hello Bearer ", "sk-SENTINEL", "CREDENTIAL"):
        audit.append_response(state, piece)
    audit.emit(state)
    output = capsys.readouterr().out
    assert "SENTINEL" not in output and "CREDENTIAL" not in output
    for source in ('"api_key": "SENTINEL"', '"authorization": "Bearer SENTINEL"',
                   "https://user:SENTINEL@example.com"):
        assert "SENTINEL" not in audit.text(source)["text"]


def test_concurrent_requests_have_isolated_server_ids_and_authenticated_callers(capsys):
    from litellm.proxy.common_request_processing import resolve_litellm_call_id

    async def execute():
        ready = asyncio.Event()
        count = 0

        async def app(scope, receive, send):
            nonlocal count
            alias = scope["authenticated_alias"]
            headers = dict(scope["headers"])
            assert b"x-litellm-call-id" not in headers
            native_id = resolve_litellm_call_id(headers.get(b"x-litellm-call-id"))
            await audit.logger.async_pre_call_hook(
                SimpleNamespace(key_alias=alias, user_id=alias, team_id="team"),
                None, {"model": "enterprise-chat", "user": "forgeddeveloper",
                       "litellm_call_id": native_id}, "acompletion")
            count += 1
            if count == 2:
                ready.set()
            await ready.wait()
            await send({"type": "http.response.start", "status": 200})
            await send({"type": "http.response.body", "body": b"{}"})

        async def send(value):
            pass

        await asyncio.gather(*(audit.AuditMiddleware(app)(
            {"type": "http", "path": "/v1/responses", "authenticated_alias": alias,
             "headers": [(b"x-ms-client-request-id", b"9483ff09-ebbe-43a8-b9e1-46c7eb2ebde8"),
                         (b"x-litellm-call-id", b"same-forged-call-id")]}, None, send)
            for alias in ("key-one", "key-two")))

    asyncio.run(execute())
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len({event["correlation_id"] for event in events}) == 2
    assert all(event["correlation_source"] == "litellm_call_id" for event in events)
    assert {event["caller"]["key_alias"] for event in events} == {"key-one", "key-two"}
    assert all(event["client_request_id"] == "9483ff09-ebbe-43a8-b9e1-46c7eb2ebde8" for event in events)
    assert "forgeddeveloper" not in json.dumps(events)


def test_untrusted_correlation_accepts_only_uuid_or_trace_id():
    valid = "9483ff09-ebbe-43a8-b9e1-46c7eb2ebde8"
    assert audit.correlation_id(valid) == valid
    assert audit.correlation_id(valid.replace("-", "")) == valid.replace("-", "")
    for bad in ("SENTINELCREDENTIAL", "sk-SENTINELCREDENTIAL", "person@example.com",
                "Bearer SENTINELCREDENTIAL", "x" * 129, "0" * 32, None):
        assert audit.correlation_id(bad) is None


def test_credential_in_client_correlation_header_is_not_logged(monkeypatch, capsys):
    result = run_request(monkeypatch, capsys, client_id=b"RAWCLIENTCREDENTIALSENTINEL")
    assert "RAWCLIENTCREDENTIALSENTINEL" not in json.dumps(result)
    assert result["client_request_id"] is None


@pytest.mark.parametrize("status", [401, 422])
def test_early_failure_has_only_lazy_fallback(status, capsys):
    sent = []

    async def app(scope, receive, send):
        assert audit.CURRENT.get()["correlation_id"] is None
        await send({"type": "http.response.start", "status": status})
        await send({"type": "http.response.body", "body": b'{"error":{"code":"invalid_request"}}'})

    async def send(message):
        sent.append(message)

    asyncio.run(audit.AuditMiddleware(app)(
        {"type": "http", "path": "/v1/responses", "headers": []}, None, send))
    event = json.loads(capsys.readouterr().out)
    assert event["correlation_source"] == "gateway_early_failure"
    assert audit.correlation_id(event["correlation_id"])
    assert event["caller"] == {}
    assert event["litellm_call_id"] is None
    assert dict(sent[0]["headers"])[b"x-gateway-request-id"].decode() == event["correlation_id"]


def test_policy_binding_requires_exact_host_and_deployment(monkeypatch):
    monkeypatch.setenv("AUDIT_AZURE_POLICIES", '{"a.openai.azure.com":{"deployment":"actual-policy"}}')
    state = {"provider": "azure", "endpoint_host": "b.openai.azure.com", "deployment": "deployment"}
    audit.configured_policy(state)
    assert "azure_content_filter_policy" not in state
    state["endpoint_host"] = "a.openai.azure.com"
    audit.configured_policy(state)
    assert state["azure_content_filter_policy"]["configured_policy_name"] == "actual-policy"
    state["endpoint_host"] = "b.openai.azure.com"
    audit.configured_policy(state)
    assert "azure_content_filter_policy" not in state
    assert audit.filters({"indirect_attack": {"detected": True, "filtered": True},
                          "jailbreak": {"detected": True, "filtered": True},
                          "raw_headers": "secret"}) == {
                              "indirect_attack": {"detected": True, "filtered": True},
                              "jailbreak": {"detected": True, "filtered": True}}


def test_native_sdk_success_callback():
    """Execute pinned LiteLLM's real async completion callback, not a local fake."""
    import litellm

    events = []

    class Probe(audit.CustomLogger):
        async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
            events.append(response_obj)

    async def execute():
        old = litellm.callbacks
        litellm.callbacks = [Probe()]
        try:
            result = await litellm.acompletion(
                model="openai/probe", api_key="synthetic", mock_response="hello")
            for _ in range(20):
                if events:
                    break
                await asyncio.sleep(.05)
            assert result.choices[0].message.content == "hello"
            assert len(events) == 1
        finally:
            litellm.callbacks = old

    asyncio.run(execute())


def test_native_azure_transport_success_and_failure(monkeypatch):
    """Pinned Azure SDK path exercises installed transport with real response headers."""
    import litellm
    from litellm.proxy.spend_tracking.spend_tracking_utils import get_logging_payload
    from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler
    from openai import AsyncAzureOpenAI
    from starlette.applications import Starlette

    app = Starlette()
    app.middleware_stack = app.build_middleware_stack()
    import litellm.proxy.proxy_server as native_proxy
    monkeypatch.setattr(native_proxy, "app", app)
    original_send = httpx.AsyncClient.send
    audit.install()
    monkeypatch.setenv("AUDIT_AZURE_POLICIES", '{"synthetic.openai.azure.com":{'
                      '"probe":"operator-policy","gpt-4o-mini":"operator-policy"}}')

    async def execute(status, stream=False, responses=False):
        state = {"litellm_call_id": "trusted-id", "backend_request_ids": [],
                 "backend_request_ids_truncated": False,
                 "content_filter": {}, "usage": {}, "capture_content": False}
        seen = []
        persisted = []

        class Capture(audit.CustomLogger):
            async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
                payload = get_logging_payload(kwargs, response_obj, start_time, end_time)
                persisted.append(json.loads(payload["metadata"])["spend_logs_metadata"]["gateway_audit"])

            async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
                payload = get_logging_payload(kwargs, {}, start_time, end_time)
                persisted.append(json.loads(payload["metadata"])["spend_logs_metadata"]["gateway_audit"])

        def backend(request):
            seen.append(request.headers["x-ms-client-request-id"])
            body = {"id": "NOT-A-BACKEND-REQUEST-ID", "object": "chat.completion", "created": 1,
                    "model": "probe", "choices": [{"index": 0, "message": {"role": "assistant", "content": "hello"},
                                                  "finish_reason": "content_filter",
                                                  "content_filter_results": {
                                                      "custom_blocklists": [{"filtered": True, "id": "completion-list"}]}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
            if responses:
                assert json.loads(request.content)["metadata"] == {"tag": "provider-metadata"}
                body = {"id": "resp_probe", "object": "response", "created_at": 1,
                        "model": "probe", "status": "completed", "output": [],
                        "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                        "content_filter_results": {"jailbreak": {"filtered": False, "detected": False}}}
            if status == 400:
                body = {"error": {"code": "content_filter", "message": "sk-SENTINEL",
                                  "innererror": {"code": "ResponsibleAIPolicyViolation",
                                                "content_filter_result": {"hate": {"filtered": True}}}}}
            if stream:
                if responses:
                    return httpx.Response(200, content=b"event: response.completed\ndata: " + json.dumps(
                        {"type": "response.completed", "response": body, "sequence_number": 0}
                    ).encode() + b"\n\n", headers={
                        "apim-request-id": "provider-id", "content-type": "text/event-stream"})
                body["object"] = "chat.completion.chunk"
                body["choices"][0]["delta"] = body["choices"][0].pop("message")
                prompt = {"choices": [], "prompt_filter_results": [{"prompt_index": 0,
                          "content_filter_results": {"custom_blocklists": [{"filtered": True, "id": "safe-list"}]}}]}
                return httpx.Response(200, content=b"data: " + json.dumps(prompt).encode() + b"\n\n" +
                                      b"data: " + json.dumps(body).encode() + b"\n\ndata: [DONE]\n\n",
                                      headers={"apim-request-id": "provider-id", "content-type": "text/event-stream"})
            return httpx.Response(status, json=body, headers={"apim-request-id": "provider-id",
                                                             "authorization": "sk-NEVER"})

        token = audit.CURRENT.set(state)
        old_callbacks = litellm.callbacks
        old_failure_callbacks = litellm._async_failure_callback
        old_success_callbacks = litellm._async_success_callback
        probe = Capture()
        litellm.callbacks = [probe]
        litellm._async_failure_callback = [probe]
        litellm._async_success_callback = [probe]
        try:
            data = {"model": "enterprise-chat", "litellm_call_id": "trusted-id",
                    "metadata": {"gateway_audit": {"caller": "forged"},
                                 "spend_logs_metadata": {"gateway_audit": {"caller": "forged"}}}}
            if responses:
                data["litellm_metadata"] = data["metadata"]
                data["metadata"] = {"tag": "provider-metadata"}
            await audit.logger.async_pre_call_hook(
                SimpleNamespace(key_alias="real-key", user_id="real-user", team_id="team"),
                None, data, "aresponses" if responses else "acompletion")
            async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as transport:
                client = AsyncAzureOpenAI(azure_endpoint="https://synthetic.openai.azure.com",
                                          api_version="2024-10-21", api_key="synthetic",
                                          http_client=transport, max_retries=0)
                try:
                    if responses:
                        result = await litellm.aresponses(
                            model="azure/gpt-4o-mini", input="hello", stream=stream,
                            client=AsyncHTTPHandler(client=transport),
                            api_base="https://synthetic.openai.azure.com", api_key="synthetic",
                            api_version="2025-03-01-preview", metadata=data["metadata"],
                            litellm_metadata=data["litellm_metadata"],
                            litellm_call_id=data["litellm_call_id"])
                    else:
                        result = await litellm.acompletion(model="azure/probe", client=client, stream=stream,
                                                 messages=[{"role": "user", "content": "hello"}],
                                                 metadata=data["metadata"], litellm_call_id=data["litellm_call_id"],
                                                 num_retries=0)
                    if stream:
                        async for _ in result:
                            pass
                    assert status == 200
                except litellm.BadRequestError:
                    assert status == 400
            for _ in range(60):
                if persisted:
                    break
                await asyncio.sleep(.05)
            assert len(persisted) == 1
            native = persisted[0]
            assert native["caller"]["key_alias"] == "real-key"
            assert native["azure_content_filter_policy"] == {
                "configured_policy_name": "operator-policy", "source": "deployment_config"}
            assert native["provider_outcome"] == (
                "prompt_blocked" if status == 400 else "success" if responses else "completion_filtered")
            assert native["provider_status_code"] == status
            assert native["litellm_call_id"] == "trusted-id"
            assert "forged" not in json.dumps(native)
            assert seen == ["trusted-id"]
            assert state["backend_request_id"] == "provider-id"
            assert state["backend_request_ids"] == [{"apim-request-id": "provider-id"}]
            assert state["deployment"] == ("gpt-4o-mini" if responses else "probe")
            if status == 400:
                assert state["error"]["code"] == "content_filter"
                assert state["content_filter"]["content_filter_result"]["hate"]["filtered"]
                audit.observe(state, {"error": {"code": "400", "message": "normalized"}})
                assert state["error"]["code"] == "content_filter"
                assert state["error"]["innererror_code"] == "ResponsibleAIPolicyViolation"
            elif not responses:
                assert state["content_filter"]["completion"]["custom_blocklists"][0]["id"] == "completion-list"
                assert state["content_filter"]["finish_reason"] == "content_filter"
            if stream and not responses:
                assert state["content_filter"]["prompt_filter_results"][0]["content_filter_results"]["custom_blocklists"][0]["id"] == "safe-list"
            assert "SENTINEL" not in json.dumps(state)
            assert "NOT-A-BACKEND" not in json.dumps(state)
        finally:
            litellm.callbacks = old_callbacks
            litellm._async_failure_callback = old_failure_callbacks
            litellm._async_success_callback = old_success_callbacks
            audit.CURRENT.reset(token)

    try:
        asyncio.run(execute(200))
        asyncio.run(execute(400))
        asyncio.run(execute(200, stream=True))
        asyncio.run(execute(200, responses=True))
        asyncio.run(execute(400, responses=True))
        asyncio.run(execute(200, stream=True, responses=True))
    finally:
        httpx.AsyncClient.send = original_send


def test_attempt_ids_are_named_bounded_and_do_not_create_upstream_ids(monkeypatch):
    from starlette.applications import Starlette
    import litellm.proxy.proxy_server as native_proxy

    app = Starlette()
    monkeypatch.setattr(native_proxy, "app", app)
    original_send = httpx.AsyncClient.send
    audit.install()

    async def execute():
        state = {"backend_request_ids": [], "backend_request_ids_truncated": False,
                 "content_filter": {}, "usage": {}, "capture_content": False}
        count = 0

        def backend(request):
            nonlocal count
            assert "x-ms-client-request-id" not in request.headers
            count += 1
            return httpx.Response(200, json={}, headers={
                "apim-request-id": f"apim-{count}", "x-ms-request-id": f"azure-{count}",
                "authorization": "NEVER-LOG"})

        token = audit.CURRENT.set(state)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(backend)) as client:
                for _ in range(18):
                    await client.post("https://synthetic.openai.azure.com/openai/responses",
                                      json={"model": "deployment"})
            assert len(state["backend_request_ids"]) == 16
            assert state["backend_request_ids"][0] == {
                "apim-request-id": "apim-1", "x-ms-request-id": "azure-1"}
            assert state["backend_request_ids_truncated"] is True
            assert state["backend_request_id"] == "apim-18"
            assert "correlation_id" not in state
            assert "NEVER-LOG" not in json.dumps(state)
        finally:
            audit.CURRENT.reset(token)

    try:
        asyncio.run(execute())
    finally:
        httpx.AsyncClient.send = original_send
