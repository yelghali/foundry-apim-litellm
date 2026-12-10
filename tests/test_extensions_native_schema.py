"""Run against the actual pinned gateway distribution, never a hand-written schema."""

from importlib.metadata import PackageNotFoundError, version

import pytest


def pinned_runtime():
    try:
        installed = version("litellm")
    except PackageNotFoundError:
        pytest.skip("The native gateway schema check requires LiteLLM v1.110.2")
    if installed != "1.110.2":
        pytest.skip(f"Native schema check requires v1.110.2, not {installed}")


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
    from litellm.proxy.mcp_server.mcp_server_manager import (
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

    from litellm.mcp_client.client import MCPClient
    from litellm.proxy.mcp_server.auth.user_api_key_auth_mcp import MCPRequestHandler
    from litellm.proxy.mcp_server.mcp_server_manager import _server_auth_header_for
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
