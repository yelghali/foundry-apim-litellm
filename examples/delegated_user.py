"""Delegated-user consumer. Copy this file alone; only requests is required."""

import json
import os
import re
import sys
import time
import uuid
from urllib.parse import urlsplit

import requests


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


def post(session, endpoint, path, headers, body, timeout=120):
    print(f"POST {endpoint}{path} [{body.get('method', body.get('model', 'notification'))}]", flush=True)
    response = session.post(endpoint + path, headers=headers, json=body,
                            timeout=(min(10, timeout), timeout), allow_redirects=False)
    print(f"HTTP {response.status_code} {path}", flush=True)
    if not 200 <= response.status_code < 300:
        print("Response summary: " + response_summary(response, headers), flush=True)
        raise RuntimeError(f"{path}: HTTP {response.status_code}")
    return response


def response_summary(response, headers):
    def safe(value):
        text = str(value) if isinstance(value, (str, int, float, bool, type(None))) else type(value).__name__
        for name in ("Authorization", "x-litellm-api-key"):
            secret = headers.get(name, "").removeprefix("Bearer ")
            if secret:
                text = text.replace(secret, "[REDACTED]")
        text = re.sub(r"(?i)\bBearer\s+[^\s\"<>]+", "Bearer [REDACTED]", text)
        text = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", "[REDACTED JWT]", text)
        text = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[REDACTED KEY]", text)
        return text[:500]

    try:
        result = response.json()
    except ValueError:
        return json.dumps({"http_status": response.status_code, "body": "non-JSON (omitted)"})
    if not isinstance(result, dict):
        return json.dumps({"http_status": response.status_code, "body": "non-object JSON (omitted)"})
    error = result.get("error")
    items = result.get("output")
    items = items if isinstance(items, list) else []
    assistant = [item for item in items if isinstance(item, dict)
                 and item.get("type") == "message" and item.get("role") == "assistant"]
    text = "".join(part["text"] for item in assistant for part in item.get("content", [])
                   if isinstance(part, dict) and part.get("type") == "output_text"
                   and isinstance(part.get("text"), str))
    return json.dumps({
        "http_status": response.status_code, "status": safe(result.get("status")),
        "error_code": safe(error.get("code") if isinstance(error, dict) else None),
        "error_present": error is not None, "assistant_output": safe(text),
        "output_types": [safe(item.get("type")) for item in items[:10] if isinstance(item, dict)],
    })


def rpc_result(response, request_id):
    if "text/event-stream" in response.headers.get("Content-Type", "").lower():
        values = []
        for block in response.text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
            if data and data != "[DONE]":
                values.append(json.loads(data))
        matches = [v for v in values if isinstance(v, dict) and v.get("id") == request_id]
        value = matches[-1] if matches else {}
    else:
        value = response.json()
    if not isinstance(value, dict) or value.get("id") != request_id:
        raise RuntimeError("JSON-RPC response ID mismatch")
    if "error" in value:
        raise RuntimeError("JSON-RPC error (server details suppressed)")
    if not isinstance(value.get("result"), dict):
        raise RuntimeError("JSON-RPC response omitted object result")
    return value["result"]


def mcp(session, endpoint, headers, expected_client, expected_user):
    headers = {**headers, "Accept": "application/json, text/event-stream"}
    counter = 0

    def call(method, params=None):
        nonlocal counter
        counter += 1
        response = post(session, endpoint, "/blob/mcp", headers, {
            "jsonrpc": "2.0", "id": counter, "method": method, "params": params or {},
        })
        if response.headers.get("Mcp-Session-Id"):
            headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
        return rpc_result(response, counter)

    initialized = call("initialize", {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "delegated-user-example", "version": "1.0"},
    })
    if not initialized.get("protocolVersion"):
        raise RuntimeError("MCP initialize omitted negotiated protocolVersion")
    headers["MCP-Protocol-Version"] = initialized["protocolVersion"]
    post(session, endpoint, "/blob/mcp", headers, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    names = [tool["name"] for tool in call("tools/list").get("tools", [])]
    tools = {}
    for suffix in ("whoami", "read_blob"):
        matches = [name for name in names if name.endswith(suffix)]
        if len(matches) != 1:
            raise RuntimeError(f"MCP requires exactly one {suffix} tool")
        tools[suffix] = matches[0]
    result = call("tools/call", {"name": tools["whoami"], "arguments": {}})
    if result.get("isError"):
        raise RuntimeError("MCP whoami failed")
    claims = result.get("structuredContent")
    if not isinstance(claims, dict):
        claims = json.loads("".join(p["text"] for p in result.get("content", []) if p.get("type") == "text"))
    if (claims.get("oid") != expected_user
            or (claims.get("azp") or claims.get("appid")) != expected_client
            or claims.get("authentication_mode") != "user-obo"):
        raise RuntimeError("MCP backend identity mismatch: expected user oid and gateway OBO azp/appid")
    if "tools.read" not in claims.get("scp", "").split():
        raise RuntimeError("MCP backend token omitted delegated tools.read scope")
    result = call("tools/call", {"name": tools["read_blob"], "arguments": {"name": "gateway-check.txt"}})
    text = "".join(p["text"] for p in result.get("content", []) if p.get("type") == "text")
    if result.get("isError") or "MCP_WORKLOAD_IDENTITY_OK" not in text:
        raise RuntimeError("MCP read_blob did not return seeded Blob marker")
    print("PASS MCP: backend delegated user/OBO identity and scope matched; actual Blob marker returned")


def responses(session, endpoint, headers, alias, agent, marker):
    print(f"Expected Responses assistant marker: {json.dumps(marker)}", flush=True)
    response = post(session, endpoint, "/v1/responses", headers, {
        "model": alias, "input": "Reply exactly " + marker,
    })
    result = response.json()
    text = "".join(p["text"] for item in result.get("output", [])
                   if item.get("type") == "message" and item.get("role") == "assistant"
                   for p in item.get("content", []) if p.get("type") == "output_text")
    if result.get("status") != "completed" or result.get("error") is not None or text.strip() != marker:
        print("Response summary: " + response_summary(response, headers), flush=True)
        raise RuntimeError(f"{alias}: no completed exact assistant marker")
    if result.get("agent_reference", {}).get("name") != agent:
        print("Response summary: " + response_summary(response, headers), flush=True)
        raise RuntimeError(f"{alias}: unexpected/missing server agent reference (expected {agent})")
    print(f"PASS Responses: {alias}, server agent {agent}, exact assistant marker")


def a2a(session, endpoint, headers, alias, marker, background):
    headers = {**headers, "A2A-Version": "1.0"}
    path = "/a2a/" + alias
    deadline = time.monotonic() + 180
    counter = 0

    def call(method, params):
        nonlocal counter
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("A2A completion deadline exceeded")
        counter += 1
        return rpc_result(post(session, endpoint, path, headers, {
            "jsonrpc": "2.0", "id": counter, "method": method, "params": params,
        }, timeout=min(60, remaining / 2)), counter)

    result = call("SendMessage", {
        "message": {"messageId": str(uuid.uuid4()), "role": "ROLE_USER",
                    "parts": [{"text": "Reply exactly " + marker}]},
        "configuration": {"returnImmediately": background},
    })
    task = result.get("task", result)
    if background:
        if not task.get("id"):
            raise RuntimeError("Background SendMessage omitted Task ID")
        task_id = task["id"]
        while True:
            result = call("GetTask", {"id": task_id})
            task = result.get("task", result)
            if task.get("id") != task_id:
                raise RuntimeError("GetTask returned different Task ID")
            state = task.get("status", {}).get("state")
            if state in {"completed", "TASK_STATE_COMPLETED"}:
                break
            if state not in {"submitted", "working", "TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"}:
                raise RuntimeError("A2A Task failed or requires input")
            time.sleep(min(2, max(0, deadline - time.monotonic())))
    if task.get("status", {}).get("state") in {"completed", "TASK_STATE_COMPLETED"}:
        text = "".join(p["text"] for artifact in task.get("artifacts", [])
                       for p in artifact.get("parts", []) if isinstance(p.get("text"), str))
    elif not background and result.get("message", {}).get("role") in {"agent", "ROLE_AGENT"}:
        text = "".join(p["text"] for p in result["message"].get("parts", []) if isinstance(p.get("text"), str))
    else:
        raise RuntimeError("A2A did not return a completed Task artifact or agent message")
    if text.strip() != marker:
        raise RuntimeError("A2A actual result did not match exact marker")
    print(f"PASS A2A {alias}: {'background GetTask artifact' if background else 'blocking result'}, exact marker")


def main():
    endpoint = gateway_url(required("GATEWAY_ENDPOINT"))
    token = required("GATEWAY_ACCESS_TOKEN")  # Delegated user access token for the gateway, not an app-only token.
    key = required("LITELLM_VIRTUAL_KEY")
    expected_client = required("GATEWAY_OBO_CLIENT_ID")
    expected_user = required("MCP_EXPECTED_USER_ID")
    headers = {"Authorization": "Bearer " + token, "x-litellm-api-key": "Bearer " + key}
    with requests.Session() as session:
        marker = "MODEL_OK"
        result = post(session, endpoint, "/v1/chat/completions", headers, {
            "model": "enterprise-chat", "messages": [{"role": "user", "content": "Reply exactly " + marker}],
            "temperature": 0, "max_tokens": 80,
        }).json()
        message = result["choices"][0]["message"]
        if message.get("role") != "assistant" or message.get("content", "").strip() != marker:
            raise RuntimeError("Model did not return exact assistant marker")
        print("PASS model: exact assistant marker")
        mcp(session, endpoint, headers, expected_client, expected_user)
        for alias, agent in (("hosted", "demo-hosted"), ("prompt", "demo-prompt")):
            responses(session, endpoint, headers, alias + "-agent-responses", agent, alias.upper() + "_RESPONSES_OK")
            a2a(session, endpoint, headers, alias, alias.upper() + "_A2A_OK", False)
            a2a(session, endpoint, headers, alias, alias.upper() + "_A2A_OK", True)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, RuntimeError, TimeoutError, requests.RequestException) as exc:
        # Never echo HTTP bodies, headers, or exception URLs that could contain credentials.
        print(f"FAIL: {exc if isinstance(exc, (ValueError, RuntimeError, TimeoutError)) and not isinstance(exc, requests.RequestException) else type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
