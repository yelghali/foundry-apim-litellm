"""Explicit two-token Search ACL retrieval; no OBO or document post-filter."""

import json
from functools import lru_cache, wraps

from fastapi import HTTPException

from identity import EntraVerifier, values


SOURCE = "x-ms-query-source-authorization"
ELEVATED = "x-ms-enable-elevated-read"


@lru_cache
def user_verifier():
    return EntraVerifier(
        "https://search.azure.com",
        values("IQ_ACL_ALLOWED_CLIENT_IDS"),
        values("IQ_ACL_ALLOWED_PRINCIPAL_IDS"),
        delegated_scope="user_impersonation",
    )


async def validate(token):
    if not isinstance(token, str) or not token or token.lower().startswith("bearer "):
        raise HTTPException(401, "A raw delegated Search user token is required")
    try:
        await user_verifier().verify_async(token)
    except Exception:
        raise HTTPException(401, "Invalid delegated Search user token") from None


def install_admission():
    from litellm.proxy._experimental.mcp_server import operations
    from litellm.proxy._experimental.mcp_server.auth.user_api_key_auth_mcp import MCPRequestHandler

    # Native normally derives this exclusion from registry extra_headers. Also
    # exclude it before registry loading and on failed/unknown-server requests.
    synthetic = operations.build_synthetic_mcp_request.__globals__
    excluded = "_SYNTHETIC_REQUEST_EXCLUDED_HEADERS"
    if excluded not in synthetic:
        raise RuntimeError("Pinned native MCP logging redaction interface unavailable")
    synthetic[excluded] = synthetic[excluded] | frozenset({SOURCE, ELEVATED})

    original = MCPRequestHandler.process_mcp_request
    if getattr(original, "_iq_acl_admission", False):
        return

    @wraps(original)
    async def extract(scope):
        path = scope.get("path", "")
        headers = {}
        for key, value in scope.get("headers", []):
            name = key.decode("latin-1").lower()
            if name in {SOURCE, ELEVATED} and name in headers:
                raise HTTPException(400, "Duplicate Search authorization headers")
            headers[name] = value.decode("latin-1")
        if ELEVATED in headers:
            raise HTTPException(403, "Elevated Search reads are forbidden")
        selected = headers.get("x-mcp-servers", "")
        acl_route = any(part in {"iq-acl", "foundry_iq_acl", "foundry-iq-acl"}
                        for part in path.split("/"))
        acl_selection = any(name in selected for name in ("iq-acl", "foundry_iq_acl"))
        if acl_route or acl_selection:
            await validate(headers.get(SOURCE))
        return await original(scope)

    extract._iq_acl_admission = True
    MCPRequestHandler.process_mcp_request = staticmethod(extract)


def query_request(request):
    try:
        body = json.loads(request.content)
    except (ValueError, UnicodeDecodeError):
        return True
    def overrides(value):
        if isinstance(value, dict):
            return any(str(key).lower() in {SOURCE, ELEVATED, "headers", "extra_headers"}
                       or overrides(item) for key, item in value.items())
        return isinstance(value, list) and any(overrides(item) for item in value)

    if overrides(body):
        raise HTTPException(403, "Search authorization overrides are forbidden")
    return not isinstance(body, dict) or body.get("method") not in {
        "initialize", "notifications/initialized", "tools/list", "ping",
    }
