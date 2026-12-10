import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from azure.core.exceptions import ClientAuthenticationError


@pytest.fixture
def module(monkeypatch):
    monkeypatch.setitem(sys.modules, "httpx2", httpx)
    monkeypatch.setitem(sys.modules, "identity", SimpleNamespace(required=lambda n: {
        "FASTMCP_URL": "http://fastmcp.gateway.svc.cluster.local:8000/mcp",
        "GATEWAY_NAMESPACE": "gateway", "MCP_TOKEN_SCOPE": "api://mcp/.default",
        "FOUNDRY_IQ_MCP_URL": "https://demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview",
    }[n]))
    spec = importlib.util.spec_from_file_location("mcp_workload_test", Path(__file__).parents[1] / "extensions" / "mcp_workload.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "version", lambda _: "1.108.27")
    monkeypatch.setattr(mod.atexit, "register", lambda _: None)
    return mod


def test_workload_auth_renews_per_request_and_rejects_other_destinations(module, monkeypatch):
    identity = Mock()
    identity.get_token.side_effect = [SimpleNamespace(token="first"), SimpleNamespace(token="renewed")]
    monkeypatch.setattr(module, "WorkloadIdentityCredential", lambda: identity)
    auth = module.WorkloadAuth("http://fastmcp.gateway.svc.cluster.local:8000/mcp", "api://mcp/.default")

    async def run():
        for expected in ("first", "renewed"):
            request = httpx.Request("POST", auth.target)
            async for signed in auth.async_auth_flow(request):
                assert signed.headers["Authorization"] == "Bearer " + expected
        with pytest.raises(ValueError, match="destination mismatch"):
            async for _ in auth.async_auth_flow(httpx.Request("POST", "https://other.example/mcp")):
                pass
        identity.get_token.side_effect = ClientAuthenticationError("rejected")
        with pytest.raises(ClientAuthenticationError):
            async for _ in auth.async_auth_flow(httpx.Request("POST", auth.target)):
                pass

    asyncio.run(run())
    assert identity.get_token.call_count == 3


@pytest.mark.parametrize("scenario", ["shared-service", "dedicated-service", "delegated-user"])
def test_install_scopes_auth_to_fixed_mcp_client_and_leaves_delegated_native(module, monkeypatch, scenario):
    calls = []

    class Client:
        def __init__(self, server_url="", auth_value=None, resolved_auth=None, auth_type=None, auth_header_name=None):
            calls.append((server_url, auth_value, resolved_auth))

    monkeypatch.setitem(sys.modules, "litellm.experimental_mcp_client.client", SimpleNamespace(MCPClient=Client))
    auth = object()
    auth_scopes = []

    def create_auth(target, scope):
        auth_scopes.append((target, scope))
        return auth

    monkeypatch.setattr(module, "WorkloadAuth", create_auth)
    monkeypatch.setenv("AUTHENTICATION_SCENARIO", scenario)
    module.install()
    module.install()
    Client("http://fastmcp.gateway.svc.cluster.local:8000/mcp", auth_value="caller-override")
    Client(server_url="https://other.example/mcp", auth_value="unchanged")
    assert calls == [
        ("http://fastmcp.gateway.svc.cluster.local:8000/mcp",
         "caller-override" if scenario == "delegated-user" else None,
         None if scenario == "delegated-user" else auth),
        ("https://other.example/mcp", "unchanged", None),
    ]
    iq = "https://demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview"
    assert auth_scopes[0] == (iq, "https://search.azure.com/.default")
    assert len(auth_scopes) == (1 if scenario == "delegated-user" else 2)
    Client(iq, auth_value="user-token-must-not-pass")
    assert calls[-1] == (iq, None, auth)
    monkeypatch.setattr(module, "version", lambda _: "unsupported")
    with pytest.raises(RuntimeError, match="validated LiteLLM"):
        module.install()


@pytest.mark.parametrize("destination", [
    "https://unrelated.example/knowledgebases/demo/mcp?api-version=2025-11-01-preview",
    "https://demo.search.windows.net/knowledgebases/other/mcp?api-version=2025-11-01-preview",
    "https://demo.search.windows.net/knowledgebases/demo/mcp?api-version=other",
    "https://demo.search.windows.net/knowledgebases/demo/mcp",
    "https://demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview&redirect=other",
])
def test_iq_bearer_is_bound_to_full_contract(module, monkeypatch, destination):
    identity = Mock()
    monkeypatch.setattr(module, "WorkloadIdentityCredential", lambda: identity)
    auth = module.WorkloadAuth(
        "https://demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview",
        "https://search.azure.com/.default")

    async def run():
        with pytest.raises(ValueError, match="destination mismatch"):
            async for _ in auth.async_auth_flow(httpx.Request("POST", destination)):
                pass
    asyncio.run(run())
    identity.get_token.assert_not_called()


def test_same_host_redirect_never_receives_bearer(module, monkeypatch):
    identity = Mock()
    identity.get_token.return_value.token = "service-token"
    monkeypatch.setattr(module, "WorkloadIdentityCredential", lambda: identity)
    auth = module.WorkloadAuth(
        "https://demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview",
        "https://search.azure.com/.default")
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(307, headers={"Location": "?api-version=other"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
            with pytest.raises(ValueError, match="redirects are forbidden"):
                await client.post(auth.target, auth=auth)
    asyncio.run(run())
    assert len(requests) == 1


@pytest.mark.parametrize("target", [
    "https://unrelated.example/knowledgebases/demo/mcp?api-version=2025-11-01-preview",
    "http://demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview",
    "https://demo.search.windows.net/indexes/demo/docs?api-version=2025-11-01-preview",
    "https://demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview&other=",
    "https://user:secret@demo.search.windows.net/knowledgebases/demo/mcp?api-version=2025-11-01-preview",
])
def test_install_rejects_non_contract_iq_url(module, monkeypatch, target):
    class Client:
        def __init__(self, server_url="", resolved_auth=None):
            pass

    monkeypatch.setitem(sys.modules, "litellm.experimental_mcp_client.client", SimpleNamespace(MCPClient=Client))
    monkeypatch.setattr(module, "required", lambda _: target)
    with pytest.raises(ValueError, match="exact Azure AI Search"):
        module.install()
