"""Standalone explicit two-token native Search ACL proof (requests only).

Use the standard GATEWAY_ENDPOINT, GATEWAY_ACCESS_TOKEN, LITELLM_VIRTUAL_KEY
plus SEARCH_USER_ACCESS_TOKEN (or FOUNDRY_IQ_USER_TOKEN), a raw delegated Search
token. The gateway API token is NOT a Search user token. No model authorizes
retrieval: denied-specific queries must contain no denied/excluded grounding.
"""

import json
import os
import sys
from urllib.parse import urlsplit

import requests


ALLOWED = "ACL-ALLOW-742"
DENIED = "ACL-DENY-913"
OUTSIDE = "ACL-OUTSIDE-628"
MAX_BYTES = 2 * 1024 * 1024


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Set {name}")
    return value


def rpc_result(headers, text, request_id):
    if "text/event-stream" in headers.get("Content-Type", headers.get("content-type", "")):
        messages = []
        for block in text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
            if data and data != "[DONE]":
                messages.append(json.loads(data))
        matches = [value for value in messages if value.get("id") == request_id]
        if len(matches) != 1:
            raise RuntimeError("Missing or repeated MCP response ID")
        value = matches[0]
    else:
        value = json.loads(text)
    if (value.get("jsonrpc") != "2.0" or value.get("id") != request_id
            or "error" in value or not isinstance(value.get("result"), dict)):
        raise RuntimeError("MCP request failed")
    return value["result"]


def grounding(result):
    if result.get("isError"):
        raise RuntimeError("Native ACL retrieval failed")
    chunks, references = [], []
    for part in result.get("content", []):
        if part.get("type") != "text":
            continue
        value = json.loads(part["text"])
        if isinstance(value, list):
            chunks.extend(value)
        elif isinstance(value, dict) and value.get("kind") == "reference":
            references.append(value)
        else:
            raise RuntimeError("Unexpected native grounding payload")
    return chunks, references


def verify_allowed(result):
    chunks, references = grounding(result)
    text = json.dumps(result)
    if DENIED in text or OUTSIDE in text:
        raise RuntimeError("Forbidden or excluded-index content leaked")
    allowed = [chunk for chunk in chunks if ALLOWED in str(chunk.get("content", ""))]
    if not any(chunk.get("ref_id") is not None
               and any(ref.get("ref_id") == chunk["ref_id"] and ref.get("sourceData")
                       for ref in references) for chunk in allowed):
        raise RuntimeError("Allowed indexed fact with citation was not returned")


def verify_empty(result):
    chunks, references = grounding(result)
    if any(marker in json.dumps(result) for marker in (DENIED, OUTSIDE)):
        raise RuntimeError("Denied-specific retrieval leaked forbidden content")
    # Native semantic retrieval can return unrelated *authorized* documents.
    # Never mistake those for an empty result or authorization by the model.
    if chunks or references:
        verify_allowed(result)


def main():
    endpoint = required("GATEWAY_ENDPOINT").rstrip("/")
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise ValueError("GATEWAY_ENDPOINT must be HTTPS without credentials/query/fragment")
    token = os.environ.get("SEARCH_USER_ACCESS_TOKEN", "").strip() or required("FOUNDRY_IQ_USER_TOKEN")
    if token.lower().startswith("bearer "):
        raise ValueError("Search user proof must be a raw token without Bearer")
    headers = {
        "Authorization": "Bearer " + required("GATEWAY_ACCESS_TOKEN"),
        "x-litellm-api-key": "Bearer " + required("LITELLM_VIRTUAL_KEY"),
        "x-ms-query-source-authorization": token,
        "Accept": "application/json, text/event-stream",
    }
    with requests.Session() as session:
        session.trust_env = False
        counter = 0

        def call(method, params=None):
            nonlocal counter
            counter += 1
            body = {"jsonrpc": "2.0", "id": counter, "method": method, "params": params or {}}
            with session.post(endpoint + "/iq-acl/mcp", headers=headers, json=body,
                              timeout=(10, 90), allow_redirects=False, stream=True) as response:
                if not 200 <= response.status_code < 300:
                    raise RuntimeError(f"ACL MCP returned HTTP {response.status_code}")
                data = bytearray()
                for chunk in response.iter_content(16384):
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        raise RuntimeError("MCP response exceeded size limit")
                if response.headers.get("Mcp-Session-Id"):
                    headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
                return rpc_result(response.headers, data.decode("utf-8"), counter)

        result = call("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "foundry-iq-acl-explicit-consumer", "version": "1.0"},
        })
        headers["MCP-Protocol-Version"] = result["protocolVersion"]
        with session.post(endpoint + "/iq-acl/mcp", headers=headers, json={
                "jsonrpc": "2.0", "method": "notifications/initialized"},
                timeout=(10, 90), allow_redirects=False) as response:
            if not 200 <= response.status_code < 300:
                raise RuntimeError("MCP initialization notification failed")
        tools = call("tools/list")
        if tools.get("nextCursor"):
            raise RuntimeError("Unexpected ACL tool pagination")
        matches = [tool for tool in tools.get("tools", [])
                   if tool.get("name", "").endswith("knowledge_base_retrieve")]
        if len(matches) != 1:
            raise RuntimeError("Expected exactly one native retrieval tool")
        tool = matches[0]
        schema = tool.get("inputSchema", {})
        if schema.get("properties", {}).get("queries", {}).get("type") != "array":
            raise RuntimeError("Native retrieval schema changed")

        def retrieve(query):
            return call("tools/call", {"name": tool["name"], "arguments": {"queries": [query]}})

        verify_allowed(retrieve("ACL permission experiment access verification codes"))
        verify_empty(retrieve(DENIED))
        verify_empty(retrieve(OUTSIDE))
    print("PASS native ACL: allowed fact+citation; denied-specific queries contain no forbidden content")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, RuntimeError, requests.RequestException):
        print("FAIL native ACL consumer (request/token/content not logged)", file=sys.stderr)
        sys.exit(1)
