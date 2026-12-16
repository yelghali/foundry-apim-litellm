"""Offline behavioral coverage for durable native-key gateway profiles."""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
from copy import deepcopy

import pytest
import yaml
from fastapi import HTTPException
from starlette.requests import Request


ROOT = Path(__file__).resolve().parents[1] / "extensions"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def request_setup(monkeypatch):
    async def enrich(data, request, *args, **kwargs):
        return data

    setup = SimpleNamespace(add_litellm_data_to_request=enrich)
    monkeypatch.setitem(sys.modules, "litellm.proxy.litellm_pre_call_utils", setup)
    monkeypatch.setitem(sys.modules, "litellm.proxy.common_request_processing",
                        SimpleNamespace(add_litellm_data_to_request=enrich))
    return setup


def capture_request(data, body):
    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode()}

    request = Request({"type": "http", "path": "/v1/chat/completions", "headers": []}, receive)
    setup = sys.modules["litellm.proxy.litellm_pre_call_utils"]
    return asyncio.run(setup.add_litellm_data_to_request(data, request))



@pytest.mark.parametrize("override", [
    {"api_base": "https://attacker.invalid"}, {"api_key": "external-key"},
    {"litellm_params": {"api_base": "https://attacker.invalid"}},
    {"extra_headers": {"Authorization": "external-token"}},
    {"extra_body": {"api_base": "https://attacker.invalid"}},
    {"tools": [{"type": "mcp", "server_url": "https://attacker.invalid"}]},
    {"metadata": {"nested": {"api_base": "https://attacker.invalid"}}},
    {"model": "azure/unregistered"},
    {"extra_query": {"api-version": "caller-selected"}},
])
def test_registered_backend_policy_rejects_overrides(monkeypatch, override):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    policy = load("request_policy").policy
    data = {"proxy_server_request": {"body": {"model": "enterprise-chat", **override}}}
    capture_request(data, {"model": "enterprise-chat", **override})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(policy.async_pre_call_hook(None, None, data, "completion"))
    assert exc.value.status_code == 403


@pytest.mark.parametrize("field", ["agent_reference", "agent", "agent_id", "agent_name"])
@pytest.mark.parametrize("nested", [False, True])
def test_agent_response_alias_cannot_select_another_agent(monkeypatch, field, nested):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    policy = load("request_policy").policy
    data = {}
    override = {"extra_body": {field: "another-agent"}} if nested else {field: "another-agent"}
    capture_request(data, {"model": "hosted-agent-responses", "input": "hello", **override})
    with pytest.raises(HTTPException) as error:
        asyncio.run(policy.async_pre_call_hook(None, None, data, "aresponses"))
    assert error.value.status_code == 403


def test_responses_obo_receives_original_header_only_from_nonlogged_framework_capture(monkeypatch):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    authenticate = AsyncMock(side_effect=lambda data, body, **kwargs: data)
    monkeypatch.setitem(sys.modules, "agent_responses", SimpleNamespace(authenticate=authenticate))
    policy = load("request_policy").policy
    body = {"model": "hosted-agent-responses", "input": "hello"}

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode()}

    request = Request({
        "type": "http", "path": "/v1/responses",
        "headers": [(b"authorization", b"Bearer captured-user")],
    }, receive)
    data = {"proxy_server_request": {"headers": {}}}
    setup = sys.modules["litellm.proxy.litellm_pre_call_utils"]
    asyncio.run(setup.add_litellm_data_to_request(data, request))
    asyncio.run(policy.async_pre_call_hook(None, None, data, "aresponses"))
    assert authenticate.await_args.kwargs["authorization"] == "Bearer captured-user"
    assert "captured-user" not in json.dumps(data["proxy_server_request"])


def test_registered_backend_policy_keeps_authorization_and_router_parameters(monkeypatch):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    monkeypatch.setenv("MODEL_ALIAS", "enterprise-chat")
    policy = load("request_policy").policy
    data = {
        "api_base": "https://administrator-configured.invalid",
        "proxy_server_request": {
            "headers": {"authorization": "Bearer user-jwt", "x-litellm-api-key": "sk-native"},
            "body": {
                "model": "enterprise-chat",
                "metadata": {"headers": {"authorization": "Bearer user-jwt"},
                             "user_api_key_metadata": {"api_base": "https://administrator-configured.invalid"},
                             "model_info": {"id": "native-deployment-id"}},
            },
        },
    }
    capture_request(data, {"model": "enterprise-chat", "messages": [{"role": "user", "content": "hello"}]})
    assert asyncio.run(policy.async_pre_call_hook(None, None, data, "completion")) is data
    assert data["proxy_server_request"]["headers"]["authorization"] == "Bearer user-jwt"


@pytest.mark.parametrize("target", [
    "litellm_proxy", "litellm_proxy/mcp/blob", "litellm_proxy/mcp/blob-id", "litellm_proxy/blob-id",
])
def test_model_playground_can_use_registered_mcp_tools(monkeypatch, target):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger", SimpleNamespace(CustomLogger=object))
    monkeypatch.setitem(sys.modules, "litellm.proxy._experimental.mcp_server.mcp_server_manager", SimpleNamespace(
        global_mcp_server_manager=SimpleNamespace(
            get_mcp_server_by_name=lambda name: SimpleNamespace(server_id="blob-id") if name == "blob" else None,
        ),
    ))
    module = load("request_policy")
    body = {"model": "enterprise-chat", "messages": [{"role": "user", "content": "Read the approved Blob"}],
            "tools": [{"type": "mcp", "server_url": target, "server_label": "blob",
                       "require_approval": "never", "allowed_tools": ["blob-read_blob"], "headers": {}}]}
    data = {}
    capture_request(data, body)
    assert asyncio.run(module.policy.async_pre_call_hook(None, None, data, "acompletion")) is data


@pytest.mark.parametrize("tool", [
    {"type": "mcp", "server_url": "https://external.invalid/mcp"},
    {"type": "mcp", "server_url": "http://127.0.0.1:8000/mcp"},
    {"type": "mcp", "server_url": "litellm_proxy/mcp/unregistered"},
    {"type": "mcp", "server_url": "litellm_proxy/mcp/blob-id?api_key=external"},
    {"type": "mcp", "server_url": "litellm_proxy", "headers": {"Authorization": "external"}},
    {"type": "mcp", "server_url": "litellm_proxy", "api_base": "https://external.invalid"},
    {"type": "mcp", "server_url": "litellm_proxy", "allowed_tools": [{"api_key": "external"}]},
])
def test_registered_mcp_support_does_not_allow_backend_or_credential_overrides(monkeypatch, tool):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger", SimpleNamespace(CustomLogger=object))
    monkeypatch.setitem(sys.modules, "litellm.proxy._experimental.mcp_server.mcp_server_manager", SimpleNamespace(
        global_mcp_server_manager=SimpleNamespace(
            get_mcp_server_by_name=lambda name: SimpleNamespace(server_id="blob-id") if name == "blob" else None,
        ),
    ))
    module = load("request_policy")
    data = {}
    capture_request(data, {"model": "enterprise-chat", "tools": [tool]})
    with pytest.raises(HTTPException) as error:
        asyncio.run(module.policy.async_pre_call_hook(None, None, data, "acompletion"))
    assert error.value.status_code == 403


def test_native_mcp_yaml_credentials_resolve_without_mutating_published_config(monkeypatch):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    native_loader = AsyncMock()
    manager = SimpleNamespace(load_servers_from_config=native_loader)
    monkeypatch.setitem(sys.modules, "litellm.proxy._experimental.mcp_server.mcp_server_manager",
                        SimpleNamespace(global_mcp_server_manager=manager))
    monkeypatch.setenv("OBO_CLIENT_ID", "client-id")
    monkeypatch.setenv("OBO_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("FASTMCP_URL", "http://fastmcp.gateway-user.svc.cluster.local:8000/mcp")
    iq_url = "https://demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview"
    monkeypatch.setenv("FOUNDRY_IQ_MCP_URL", iq_url)
    policy = load("request_policy")
    policy.install_mcp_env_resolution()
    wrapped = manager.load_servers_from_config
    policy.install_mcp_env_resolution()
    assert manager.load_servers_from_config is wrapped
    config = {"blob": {"url": "os.environ/FASTMCP_URL",
                       "client_id": "os.environ/OBO_CLIENT_ID",
                       "client_secret": "os.environ/OBO_CLIENT_SECRET"},
              "foundry_iq": {"url": "os.environ/FOUNDRY_IQ_MCP_URL", "alias": "iq"}}
    asyncio.run(manager.load_servers_from_config(config))
    native_loader.assert_awaited_once_with(
        {"blob": {"url": "http://fastmcp.gateway-user.svc.cluster.local:8000/mcp",
                  "client_id": "client-id", "client_secret": "test-secret"},
         "foundry_iq": {"url": iq_url, "alias": "iq"}}, None,
    )
    assert config["blob"]["url"] == "os.environ/FASTMCP_URL"
    assert config["blob"]["client_secret"] == "os.environ/OBO_CLIENT_SECRET"
    assert config["foundry_iq"]["url"] == "os.environ/FOUNDRY_IQ_MCP_URL"
    monkeypatch.delenv("OBO_CLIENT_SECRET")
    with pytest.raises(RuntimeError, match="required"):
        asyncio.run(manager.load_servers_from_config(config))
    assert native_loader.await_count == 1


def test_policy_rejects_credentials_redacted_by_native_request_snapshot(monkeypatch):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    policy = load("request_policy").policy
    data = {"proxy_server_request": {
        "body": {"model": "enterprise-chat"}, "credential_fields": ("api_key",),
    }}
    capture_request(data, {"model": "enterprise-chat", "api_key": "caller-supplied-secret"})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(policy.async_pre_call_hook(None, None, data, "acompletion"))
    assert exc.value.status_code == 403


@pytest.mark.parametrize("call_type", ["asend_message", "list_mcp_tools", "call_mcp_tool"])
def test_policy_does_not_reject_registered_protocol_synthetic_hook_data(monkeypatch, call_type):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    policy = load("request_policy").policy
    data = {"proxy_server_request": {"body": {
        "model": "a2a_agent/Echo", "custom_llm_provider": "a2a_agent",
        "metadata": {"model_info": {"id": "registered-agent-id"}},
    }}}
    assert asyncio.run(policy.async_pre_call_hook(None, None, data, call_type)) is data


def test_policy_requires_framework_capture_instead_of_trusting_spoofed_snapshot(monkeypatch):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    policy = load("request_policy").policy
    data = {"proxy_server_request": {"body": {"model": "enterprise-chat"}}}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(policy.async_pre_call_hook(None, None, data, "acompletion"))
    assert exc.value.status_code == 400


def test_capture_reads_original_bytes_not_mutated_cached_request_json(monkeypatch, request_setup):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    policy_module = load("request_policy")
    wrapped = request_setup.add_litellm_data_to_request
    policy_module.install_request_capture()
    assert request_setup.add_litellm_data_to_request is wrapped
    assert sys.modules["litellm.proxy.common_request_processing"].add_litellm_data_to_request is wrapped
    async def receive():
        return {"type": "http.request", "body": b'{"model":"enterprise-chat"}'}

    request = Request({"type": "http", "path": "/v1/chat/completions", "headers": []}, receive)
    request._json = {"model": "enterprise-chat", "metadata": {"headers": {}, "api_base": "native-injected"}}
    data = {"proxy_server_request": {"body": request._json}}
    asyncio.run(wrapped(data, request))
    assert asyncio.run(policy_module.policy.async_pre_call_hook(None, None, data, "acompletion")) is data
    copied = deepcopy(data)
    assert asyncio.run(policy_module.policy.async_pre_call_hook(None, None, copied, "acompletion")) is copied
    assert "_scenario_request" not in data["proxy_server_request"]


def test_capture_passes_synthetic_mcp_request_without_receive_unchanged(monkeypatch, request_setup):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    data = {"model": "synthetic-mcp-model"}
    request = Request({"type": "http", "path": "/blob/mcp"})
    original = AsyncMock(return_value=data)
    original._scenario_raw_capture = False
    request_setup.add_litellm_data_to_request = original
    load("request_policy")
    assert request_setup.add_litellm_data_to_request is not original
    result = asyncio.run(request_setup.add_litellm_data_to_request(
        data, request, "native-auth", proxy_config="native-config",
    ))
    original.assert_awaited_once_with(data, request, "native-auth", proxy_config="native-config")
    assert result is data
    assert data == {"model": "synthetic-mcp-model"}


def test_startup_hook_then_dynamic_callback_import_shares_capture_owner(monkeypatch, request_setup):
    monkeypatch.setitem(sys.modules, "litellm.integrations.custom_logger",
                        SimpleNamespace(CustomLogger=object))
    monkeypatch.setitem(sys.modules, "litellm.proxy._experimental.mcp_server.mcp_server_manager",
                        SimpleNamespace(global_mcp_server_manager=SimpleNamespace(
                            load_servers_from_config=AsyncMock())))
    monkeypatch.setenv("MODEL_ALIAS", "enterprise-chat")
    startup_module = load("request_policy")
    startup_module.install_mcp_env_resolution()
    wrapped = request_setup.add_litellm_data_to_request
    callback_module = load("request_policy")
    assert callback_module is not startup_module
    assert request_setup.add_litellm_data_to_request is wrapped
    data = capture_request({}, {"model": "enterprise-chat"})
    assert asyncio.run(callback_module.policy.async_pre_call_hook(
        None, None, data, "acompletion",
    )) is data
    malicious = capture_request({}, {
        "model": "enterprise-chat", "api_base": "https://attacker.invalid",
    })
    with pytest.raises(HTTPException) as exc:
        asyncio.run(callback_module.policy.async_pre_call_hook(None, None, malicious, "acompletion"))
    assert exc.value.status_code == 403
