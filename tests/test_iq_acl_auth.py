import asyncio
import importlib.util
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import HTTPException
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa


ROOT = Path(__file__).parents[1]
URL = "https://demo.search.windows.net/knowledgebases/acl/mcp?api-version=2026-10-01"


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "extensions"))
    monkeypatch.setitem(sys.modules, "httpx2", httpx)
    loaded = []
    for name in ("iq_acl_auth", "mcp_workload"):
        spec = importlib.util.spec_from_file_location(name, ROOT / "extensions" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, mod)
        spec.loader.exec_module(mod)
        loaded.append(mod)
    acl, workload = loaded
    identity = Mock()
    identity.get_token.return_value.token = "managed-service"
    monkeypatch.setattr(workload, "WorkloadIdentityCredential", lambda: identity)
    monkeypatch.setattr(workload.atexit, "register", lambda _: None)
    return acl, workload, identity


def test_native_auth_objects_isolate_concurrent_users_and_strip_other_targets(modules, monkeypatch):
    acl, workload, identity = modules
    verified = []

    class Verifier:
        async def verify_async(self, token):
            await asyncio.sleep(0)
            verified.append(token)

    monkeypatch.setattr(acl, "user_verifier", lambda: Verifier())

    async def run():
        async def send(user):
            auth = workload.WorkloadAuth(URL, "search", user_token=user, acl=True)
            request = httpx.Request("POST", URL, json={"method": "tools/call"})
            async for signed in auth.async_auth_flow(request):
                await asyncio.sleep(0)
                assert signed.headers[acl.SOURCE] == user
                assert signed.headers["Authorization"] == "Bearer managed-service"
        await asyncio.gather(send("alice"), send("bob"))
        auth = workload.WorkloadAuth(URL, "search")
        request = httpx.Request("POST", URL, headers={acl.SOURCE: "must-not-leak", acl.ELEVATED: "true"})
        async for signed in auth.async_auth_flow(request):
            assert acl.SOURCE not in signed.headers
            assert acl.ELEVATED not in signed.headers

    asyncio.run(run())
    assert sorted(verified) == ["alice", "bob"]
    assert identity.get_token.call_count == 3


@pytest.mark.parametrize("proof", [None, "", "Bearer raw", "invalid", "expired", "application", "api-audience"])
def test_invalid_proof_never_acquires_workload_token_or_sends_query(modules, monkeypatch, proof):
    acl, workload, identity = modules

    class Verifier:
        async def verify_async(self, token):
            raise ValueError("invalid signature/claims")

    monkeypatch.setattr(acl, "user_verifier", lambda: Verifier())

    async def run():
        auth = workload.WorkloadAuth(URL, "search", user_token=proof, acl=True)
        with pytest.raises(HTTPException) as error:
            async for _ in auth.async_auth_flow(httpx.Request("POST", URL, json={"method": "tools/call"})):
                pytest.fail("Query must never be emitted")
        assert error.value.status_code == 401
    asyncio.run(run())
    identity.get_token.assert_not_called()


def test_original_scope_admission_not_synthetic_callback_and_no_cached_proof(modules, monkeypatch):
    acl, _, _ = modules
    admitted = []

    async def original(scope, path):
        admitted.append(path)
        return "native-key-and-object-auth"

    server = SimpleNamespace(extract_mcp_auth_context=original)
    synthetic = SimpleNamespace(__globals__={"_SYNTHETIC_REQUEST_EXCLUDED_HEADERS": frozenset()})
    operations = SimpleNamespace(build_synthetic_mcp_request=synthetic)
    monkeypatch.setitem(sys.modules, "litellm.proxy.mcp_server",
                        SimpleNamespace(server=server, operations=operations))

    class Verifier:
        async def verify_async(self, token):
            assert token == "valid"
    monkeypatch.setattr(acl, "user_verifier", lambda: Verifier())
    acl.install_admission()
    assert acl.SOURCE in synthetic.__globals__["_SYNTHETIC_REQUEST_EXCLUDED_HEADERS"]

    async def run():
        scope = {"headers": [(acl.SOURCE.encode(), b"valid")]}
        assert await server.extract_mcp_auth_context(scope, "/iq-acl/mcp") == "native-key-and-object-auth"
        with pytest.raises(HTTPException) as error:
            await server.extract_mcp_auth_context({"headers": []}, "/iq-acl/mcp")
        assert error.value.status_code == 401
        with pytest.raises(HTTPException) as error:
            await server.extract_mcp_auth_context({"headers": [(acl.ELEVATED.encode(), b"true")]}, "/iq/mcp")
        assert error.value.status_code == 403
    asyncio.run(run())
    assert admitted == ["/iq-acl/mcp"]


@pytest.mark.parametrize("key", ["headers", "extra_headers", "X-MS-Enable-Elevated-Read",
                                "x-ms-query-source-authorization"])
def test_body_cannot_override_search_authorization(modules, key):
    acl, _, _ = modules
    with pytest.raises(HTTPException) as error:
        acl.query_request(httpx.Request("POST", URL, json={
            "method": "tools/call", "params": {"arguments": {key: "override"}},
        }))
    assert error.value.status_code == 403


@pytest.mark.parametrize("changes", [
    {}, {"aud": "api://gateway"}, {"tid": "other-tenant"},
    {"scp": "", "idtyp": "app"}, {"exp": 1},
    {"azp": "untrusted-client"}, {"oid": "other-user"},
])
def test_real_signature_and_search_delegation_claims_fail_closed(modules, monkeypatch, changes):
    acl, _, _ = modules
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    verifier = acl.EntraVerifier(
        "https://search.azure.com", {"cli"}, {"operator"},
        delegated_scope="user_impersonation", tenant="lab",
    )
    verifier.jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _: SimpleNamespace(key=private.public_key()))
    monkeypatch.setattr(acl, "user_verifier", lambda: verifier)
    now = int(time.time())
    claims = {
        "aud": "https://search.azure.com", "tid": "lab",
        "iss": "https://sts.windows.net/lab/", "iat": now, "nbf": now,
        "exp": now + 300, "oid": "operator", "azp": "cli",
        "scp": "user_impersonation", "idtyp": "user", **changes,
    }
    token = jwt.encode(claims, private, algorithm="RS256")
    if changes:
        with pytest.raises(HTTPException) as error:
            asyncio.run(acl.validate(token))
        assert error.value.status_code == 401
    else:
        asyncio.run(acl.validate(token))
        wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with pytest.raises(HTTPException):
            asyncio.run(acl.validate(jwt.encode(claims, wrong_key, algorithm="RS256")))
