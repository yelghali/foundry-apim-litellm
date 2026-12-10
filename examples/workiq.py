"""Ask Microsoft 365 Copilot through APIM/LiteLLM using a separate user token.

Standalone: only requests is required. Supply a read-only question about a known
test document and its expected answer. Neither the question nor answer is logged.
"""

import json
import os
import sys
import time
from urllib.parse import urlsplit

import requests

MAX_BYTES = 2 * 1024 * 1024
MAX_TOOL_PAGES = 4


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Set {name} before running this example")
    return value


def gateway_url(value):
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("GATEWAY_ENDPOINT must be HTTPS without credentials, query, or fragment")
    return value.rstrip("/")


def post(session, endpoint, headers, body):
    started = time.monotonic()
    with session.post(
        endpoint + "/workiq/mcp", headers=headers, json=body,
        timeout=(10, 120), allow_redirects=False, stream=True,
    ) as response:
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"WorkIQ gateway: HTTP {response.status_code}")
        chunks, size = [], 0
        for chunk in response.iter_content(16384):
            size += len(chunk)
            if size > MAX_BYTES or time.monotonic() - started > 150:
                raise RuntimeError("WorkIQ response exceeded the size/time limit")
            chunks.append(chunk)
        return dict(response.headers), b"".join(chunks).decode("utf-8")


def rpc_result(headers, text, request_id):
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise RuntimeError("WorkIQ response exceeded the size limit")
    content_type = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
    if "text/event-stream" in content_type.lower():
        values = []
        for block in text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
            if data and data != "[DONE]":
                values.append(json.loads(data))
        matches = [v for v in values if isinstance(v, dict) and v.get("id") == request_id]
        if len(matches) != 1:
            raise RuntimeError("WorkIQ response ID missing, repeated, or mismatched")
        value = matches[0]
    else:
        value = json.loads(text)
    if (not isinstance(value, dict) or value.get("jsonrpc") != "2.0"
            or value.get("id") != request_id or "error" in value
            or not isinstance(value.get("result"), dict)):
        raise RuntimeError("WorkIQ MCP JSON-RPC request failed")
    return value["result"]


def ask(session, endpoint, headers, question, expected):
    headers = {**headers, "Accept": "application/json, text/event-stream"}
    counter = 0

    def call(method, params=None):
        nonlocal counter
        counter += 1
        response_headers, text = post(session, endpoint, headers, {
            "jsonrpc": "2.0", "id": counter, "method": method, "params": params or {},
        })
        session_id = next((v for k, v in response_headers.items() if k.lower() == "mcp-session-id"), None)
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        return rpc_result(response_headers, text, counter)

    initialized = call("initialize", {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "workiq-gateway-example", "version": "1.0"},
    })
    protocol = initialized.get("protocolVersion")
    if protocol not in {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}:
        raise RuntimeError("WorkIQ returned an unsupported MCP protocol version")
    headers["MCP-Protocol-Version"] = protocol
    post(session, endpoint, headers, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    tools, cursor, seen = [], None, set()
    for _ in range(MAX_TOOL_PAGES):
        page = call("tools/list", {"cursor": cursor} if cursor else {})
        if not isinstance(page.get("tools"), list):
            raise RuntimeError("WorkIQ tools/list omitted tools")
        tools.extend(page["tools"])
        cursor = page.get("nextCursor")
        if not cursor:
            break
        if not isinstance(cursor, str) or cursor in seen:
            raise RuntimeError("WorkIQ repeated or invalid pagination cursor")
        seen.add(cursor)
    else:
        raise RuntimeError("WorkIQ tools/list exceeded the pagination limit")
    matches = [
        tool for tool in tools if isinstance(tool, dict)
        and tool.get("name") in {"ask", "workiq-ask", "workiq_ask"}
    ]
    if len(matches) != 1:
        raise RuntimeError("Expected exactly one registered WorkIQ ask tool")
    tool = matches[0]
    schema = tool.get("inputSchema", {})
    if (schema.get("type") != "object"
            or schema.get("properties", {}).get("question", {}).get("type") != "string"
            or set(schema.get("required", [])) - {"question"}):
        raise RuntimeError("WorkIQ ask schema changed; review the advertised contract")
    result = call("tools/call", {"name": tool["name"], "arguments": {"question": question}})
    if result.get("isError"):
        raise RuntimeError("WorkIQ ask returned a tool error")
    # Check answer content, not echoed input or tool metadata.
    structured = result.get("structuredContent")
    answer = structured.get("answer") if isinstance(structured, dict) else None
    if not isinstance(answer, str):
        answer = "\n".join(
            item["text"] for item in result.get("content", [])
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        )
    if not answer.strip() or expected not in answer:
        raise RuntimeError("WorkIQ did not return the expected known-document answer")
    print("PASS WorkIQ: expected answer received through the registered LiteLLM MCP route; content not printed.")


def main():
    endpoint = gateway_url(required("GATEWAY_ENDPOINT"))
    headers = {
        "Authorization": "Bearer " + required("GATEWAY_ACCESS_TOKEN"),
        "x-litellm-api-key": "Bearer " + required("LITELLM_VIRTUAL_KEY"),
        "x-mcp-workiq-authorization": "Bearer " + required("WORKIQ_ACCESS_TOKEN"),
    }
    question, expected = required("WORKIQ_QUESTION"), required("WORKIQ_EXPECTED_TEXT")
    if expected.casefold() in question.casefold():
        raise ValueError("Keep the expected answer out of WORKIQ_QUESTION; an echo must not pass")
    with requests.Session() as session:
        session.trust_env = False
        ask(session, endpoint, headers, question, expected)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, RuntimeError, requests.RequestException) as exc:
        safe = str(exc) if isinstance(exc, (ValueError, RuntimeError)) and not isinstance(
            exc, requests.RequestException) else type(exc).__name__
        print("FAIL: " + safe, file=sys.stderr)
        sys.exit(1)
