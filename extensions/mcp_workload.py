"""Pinned in-process MCP workload auth; custom integration, not native LiteLLM auth."""

import asyncio
import atexit
import inspect
import logging
import os
import re
from copy import copy
from functools import wraps
from importlib.metadata import version
from threading import Lock
from urllib.parse import urlsplit

import httpx2
from azure.identity import WorkloadIdentityCredential
from azure.core.exceptions import AzureError

from identity import required

logger = logging.getLogger(__name__)


def install_redirect_guard():
    original = httpx2.AsyncClient._build_redirect_request
    if getattr(original, "_mcp_redirect_guard", False):
        return

    @wraps(original)
    def redirect(client, request, response):
        if request.extensions.get("mcp_workload_bound"):
            raise ValueError("MCP workload credential redirects are forbidden")
        return original(client, request, response)

    redirect._mcp_redirect_guard = True
    httpx2.AsyncClient._build_redirect_request = redirect


class WorkloadAuth(httpx2.Auth):
    header_name = "Authorization"

    def __init__(self, target, scope, user_token=None, acl=False):
        install_redirect_guard()
        self.target = target
        self.scope = scope
        self.user_token = user_token
        self.acl = acl
        self.identity = WorkloadIdentityCredential()
        self.lock = Lock()
        atexit.register(self.identity.close)

    def token(self):
        # Reuse the credential's token cache and expiry-aware renewal across requests.
        with self.lock:
            return self.identity.get_token(self.scope).token

    async def async_auth_flow(self, request):
        if str(request.url) != self.target:
            raise ValueError("MCP workload credential destination mismatch")
        request.headers.pop("x-ms-enable-elevated-read", None)
        request.headers.pop("x-ms-query-source-authorization", None)
        if self.acl:
            from iq_acl_auth import SOURCE, query_request, validate

            is_query = query_request(request)
            if self.user_token or is_query:
                await validate(self.user_token)
                request.headers[SOURCE] = self.user_token
        try:
            token = await asyncio.to_thread(self.token)
        except AzureError:
            logger.error("MCP workload token acquisition failed; no credential fallback")
            raise
        request.headers["Authorization"] = "Bearer " + token
        request.extensions["mcp_workload_bound"] = True
        yield request


def install():
    if version("litellm") != "1.108.27":
        raise RuntimeError("MCP workload integration requires validated LiteLLM 1.108.27")
    from litellm.experimental_mcp_client.client import MCPClient

    original = MCPClient.__init__
    if getattr(original, "_scenario_workload_auth", False):
        return
    iq_target = required("FOUNDRY_IQ_MCP_URL")
    parsed = urlsplit(iq_target)
    if (parsed.scheme != "https" or not parsed.hostname
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.search\.windows\.net", parsed.hostname)
            or parsed.username or parsed.password or parsed.port not in {None, 443}
            or parsed.fragment
            or not re.fullmatch(r"/knowledgebases/[A-Za-z0-9_-]+/mcp", parsed.path)
            or not re.fullmatch(r"api-version=\d{4}-\d{2}-\d{2}(?:-preview)?", parsed.query)):
        raise ValueError("Foundry IQ requires the exact Azure AI Search knowledge-base MCP URL")
    auth_targets = {iq_target: WorkloadAuth(iq_target, "https://search.azure.com/.default")}
    acl_target = os.environ.get("FOUNDRY_IQ_ACL_MCP_URL", "").strip()
    acl_auth = None
    if acl_target:
        acl_parsed = urlsplit(acl_target)
        if (acl_parsed.scheme != "https" or acl_parsed.hostname != parsed.hostname
                or acl_parsed.username or acl_parsed.password
                or acl_parsed.port not in {None, 443} or acl_parsed.fragment
                or not re.fullmatch(r"/knowledgebases/[A-Za-z0-9_-]+/mcp", acl_parsed.path)
                or acl_parsed.path == parsed.path
                or not re.fullmatch(r"api-version=\d{4}-\d{2}-\d{2}(?:-preview)?", acl_parsed.query)):
            raise ValueError("ACL retrieval requires a separate exact Search knowledge-base URL")
        from iq_acl_auth import install_admission, user_verifier

        user_verifier()
        install_admission()
        acl_auth = WorkloadAuth(acl_target, "https://search.azure.com/.default", acl=True)
    # IQ is service retrieval in every profile; Blob retains native user OBO.
    if os.environ.get("AUTHENTICATION_SCENARIO") != "delegated-user":
        target = required("FASTMCP_URL")
        expected = f"http://fastmcp.{required('GATEWAY_NAMESPACE')}.svc.cluster.local:8000/mcp"
        if target != expected:
            raise ValueError("MCP workload auth requires the deployment-owned FastMCP endpoint")
        auth_targets[target] = WorkloadAuth(target, required("MCP_TOKEN_SCOPE"))
    signature = inspect.signature(original)
    if "resolved_auth" not in signature.parameters:
        raise RuntimeError("Pinned MCP HTTP authentication interface is unavailable")

    @wraps(original)
    def initialize(self, *args, **kwargs):
        # Scope auth to this client instance, not a process-wide HTTP transport:
        # unrelated registry servers must never receive the workload bearer.
        bound = signature.bind(self, *args, **kwargs)
        target = bound.arguments.get("server_url")
        headers = dict(bound.arguments.get("extra_headers") or {})
        source = next((v for k, v in headers.items()
                       if k.lower() == "x-ms-query-source-authorization"), None)
        headers = {k: v for k, v in headers.items()
                   if k.lower() not in {"x-ms-query-source-authorization", "x-ms-enable-elevated-read"}}
        if "extra_headers" in signature.parameters:
            bound.arguments["extra_headers"] = headers or None
        if target in auth_targets or acl_target and target == acl_target:
            if target == acl_target:
                # Only the MI credential cache/lock is shared. User proof belongs
                # to this client and is never written to registry/shared headers.
                auth = copy(acl_auth)
                auth.user_token = source
            else:
                auth = auth_targets[target]
            bound.arguments["resolved_auth"] = auth
            bound.arguments["auth_value"] = None
            bound.arguments["auth_type"] = None
            bound.arguments["auth_header_name"] = "Authorization"
        original(*bound.args, **bound.kwargs)

    initialize._scenario_workload_auth = True
    MCPClient.__init__ = initialize
