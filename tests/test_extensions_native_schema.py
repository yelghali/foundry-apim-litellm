"""Run against the actual pinned gateway distribution, never a hand-written schema."""

from importlib.metadata import PackageNotFoundError, version

import pytest


def pinned_runtime():
    try:
        installed = version("litellm")
    except PackageNotFoundError:
        pytest.skip("The native gateway schema check requires LiteLLM v1.108.27")
    if installed != "1.108.27":
        pytest.skip(f"Native schema check requires v1.108.27, not {installed}")


def test_native_key_generation_schema_supports_explicit_route_and_object_grants():
    pinned_runtime()
    from litellm.proxy._types import GenerateKeyRequest

    application = GenerateKeyRequest.model_validate({
        "key_alias": "application",
        "key_type": "default",
        "models": ["enterprise-chat"],
        "allowed_routes": ["/chat/completions", "mcp_routes", "agent_routes"],
        "object_permission": {
            "mcp_servers": ["registered-mcp-server-id"],
            "agents": ["registered-hosted-agent-id", "registered-prompt-agent-id"],
        },
    })
    assert application.object_permission.mcp_servers == ["registered-mcp-server-id"]
    assert len(application.object_permission.agents) == 2
    models_only = GenerateKeyRequest.model_validate({
        "key_alias": "models-only",
        "key_type": "default",
        "models": ["enterprise-chat"],
        "allowed_routes": ["/chat/completions"],
        "object_permission": {"mcp_servers": [], "agents": []},
    })
    assert models_only.object_permission.mcp_servers == []
    assert models_only.object_permission.agents == []


def test_native_mcp_model_accepts_flat_entra_obo_configuration():
    pinned_runtime()
    from litellm.types.mcp_server.mcp_server_manager import MCPServer

    server = MCPServer.model_validate({
        "server_id": "blob-id", "name": "blob", "server_name": "blob",
        "url": "http://fastmcp.gateway-user.svc.cluster.local:8000/mcp",
        "transport": "http", "auth_type": "oauth2_token_exchange",
        "token_exchange_profile": "entra_obo",
        "token_exchange_endpoint": "https://login.microsoftonline.com/tenant/oauth2/v2.0/token",
        "client_id": "gateway-client-id", "client_secret": "test-not-a-real-secret",
        "scopes": ["api://mcp-client-id/.default"],
        "allow_all_keys": False,
    })
    assert server.token_exchange_profile == "entra_obo"
    assert server.client_secret == "test-not-a-real-secret"
    assert not server.allow_all_keys


def test_native_iq_registry_key_and_stable_identifier_are_valid():
    pinned_runtime()
    from litellm.proxy._experimental.mcp_server.mcp_server_manager import (
        _pinned_config_server_id,
        _validate_config_server_names,
    )

    _validate_config_server_names({"foundry_iq": {"alias": "iq"}})
    assert _pinned_config_server_id("foundry-iq", "foundry_iq") == "foundry-iq"
    with pytest.raises(Exception, match="cannot contain"):
        _validate_config_server_names({"foundry-iq": {"alias": "iq"}})


def test_native_workiq_credential_is_selected_per_server_not_from_gateway_authorization():
    pinned_runtime()
    from pathlib import Path

    import yaml
    from starlette.datastructures import Headers

    from litellm.experimental_mcp_client.client import MCPClient
    from litellm.proxy._experimental.mcp_server.auth.user_api_key_auth_mcp import MCPRequestHandler
    from litellm.proxy._experimental.mcp_server.mcp_server_manager import _server_auth_header_for
    from litellm.types.mcp_server.mcp_server_manager import MCPServer

    root = Path(__file__).parents[1]
    headers = Headers({
        "Authorization": "Bearer gateway-caller",
        "x-litellm-api-key": "Bearer sk-consumer",
        "x-mcp-workiq-authorization": "Bearer workiq-user",
    })
    scoped = MCPRequestHandler.get_mcp_server_auth_headers_from_headers(headers)
    for path in (
        "platform/base/litellm-config.yaml",
        "platform/overlays/delegated-user/litellm-config.yaml",
        "lifecycle/registration/components/service/litellm-config.yaml",
        "lifecycle/registration/components/delegated/litellm-config.yaml",
    ):
        config = yaml.safe_load((root / path).read_text())["mcp_servers"]["workiq"]
        server = MCPServer.model_validate({"name": "workiq", **config})
        auth = _server_auth_header_for(server, scoped, None)
        client = MCPClient(server_url=server.url, transport_type=server.transport,
                           auth_type=server.auth_type, auth_value=auth)
        assert client._get_auth_headers() == {"Authorization": "Bearer workiq-user"}
        assert server.allowed_tools == ["ask"]
        assert not server.allow_all_keys
        assert server.authentication_token is None
    blob = MCPServer(server_id="blob", name="blob", alias="blob", transport="http")
    assert _server_auth_header_for(blob, scoped, None) is None


def test_correlation_scenario_disables_inherited_native_prompt_storage(monkeypatch):
    pinned_runtime()
    from pathlib import Path

    import yaml
    from litellm.proxy import proxy_server
    from litellm.proxy.spend_tracking.spend_tracking_utils import (
        should_store_prompts_and_responses_in_spend_logs,
    )

    root = Path(__file__).parents[1] / "scenarios" / "log-correlation"
    config = yaml.safe_load((root / "litellm-config.yaml").read_text())
    deployment = next(doc for doc in yaml.safe_load_all((root / "deployment.yaml").read_text())
                      if doc["kind"] == "Deployment")
    monkeypatch.setattr(proxy_server, "general_settings", config["general_settings"])
    monkeypatch.setenv("STORE_PROMPTS_IN_SPEND_LOGS", "true")
    assert should_store_prompts_and_responses_in_spend_logs()
    for entry in deployment["spec"]["template"]["spec"]["containers"][0]["env"]:
        monkeypatch.setenv(entry["name"], entry["value"])
    assert not should_store_prompts_and_responses_in_spend_logs()


def test_native_extension_hooks_install_on_the_pinned_runtime(monkeypatch):
    pinned_runtime()
    import importlib.util
    import inspect
    from pathlib import Path
    from types import SimpleNamespace

    root = Path(__file__).parents[1] / "extensions"
    monkeypatch.syspath_prepend(str(root))

    def load(name):
        spec = importlib.util.spec_from_file_location(f"native_compat_{name}", root / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    from litellm.experimental_mcp_client.client import MCPClient
    from litellm.proxy._experimental.mcp_server.auth.user_api_key_auth_mcp import MCPRequestHandler
    from litellm.proxy.agent_endpoints import a2a_endpoints
    from litellm.llms.openai.responses.transformation import OpenAIResponsesAPIConfig

    monkeypatch.setattr(MCPClient, "__init__", MCPClient.__init__)
    monkeypatch.setattr(MCPRequestHandler, "process_mcp_request",
                        staticmethod(MCPRequestHandler.process_mcp_request))
    monkeypatch.setattr(a2a_endpoints, "_forward_jsonrpc", a2a_endpoints._forward_jsonrpc)
    monkeypatch.setattr(a2a_endpoints, "_resolve_backend_auth", a2a_endpoints._resolve_backend_auth)
    monkeypatch.setattr(a2a_endpoints, "invoke_agent_a2a", a2a_endpoints.invoke_agent_a2a)
    monkeypatch.setattr(OpenAIResponsesAPIConfig, "get_complete_url",
                        OpenAIResponsesAPIConfig.get_complete_url)
    monkeypatch.setenv("AUTHENTICATION_SCENARIO", "delegated-user")
    monkeypatch.setenv("FOUNDRY_IQ_MCP_URL",
                       "https://demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview")
    for name in ("OBO_TENANT_ID", "OBO_CLIENT_ID", "OBO_CLIENT_SECRET",
                 "OBO_TOKEN_AUDIENCE", "OBO_ALLOWED_CLIENT_IDS", "OBO_ALLOWED_PRINCIPAL_IDS",
                 "TENANT_ID"):
        monkeypatch.setenv(name, "test-only")
    monkeypatch.delenv("FOUNDRY_IQ_ACL_MCP_URL", raising=False)
    workload = load("mcp_workload")
    monkeypatch.setattr(workload, "WorkloadIdentityCredential", lambda: SimpleNamespace(close=lambda: None))
    workload.install()
    target = __import__("os").environ["FOUNDRY_IQ_MCP_URL"]
    client = MCPClient(server_url=target, transport_type="http")
    assert isinstance(client._resolved_auth, workload.WorkloadAuth)
    load("iq_acl_auth").install_admission()
    assert getattr(MCPRequestHandler.process_mcp_request, "_iq_acl_admission", False)
    load("agent_responses").install()
    load("foundry_a2a").install()
    assert list(inspect.signature(a2a_endpoints._resolve_backend_auth).parameters) == [
        "litellm_params", "custom_llm_provider",
    ]
