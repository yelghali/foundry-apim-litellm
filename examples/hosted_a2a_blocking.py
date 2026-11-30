"""One hosted A2A blocking request: 17 * 23 must produce result 391."""

import json
import os
import sys
import uuid
from urllib.parse import urlsplit

import requests


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Set {name}")
    return value


def main():
    endpoint = required("GATEWAY_ENDPOINT")
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("GATEWAY_ENDPOINT must be HTTPS without credentials/query/fragment")
    url = endpoint.rstrip("/") + "/a2a/hosted"
    headers = {
        "Authorization": "Bearer " + required("GATEWAY_ACCESS_TOKEN"),
        "x-litellm-api-key": "Bearer " + required("LITELLM_VIRTUAL_KEY"),
        "A2A-Version": "1.0",
    }
    print("Hosted route: /a2a/hosted (platform default agent: demo-hosted)")
    print(f"POST {url} [SendMessage, returnImmediately=false]")
    with requests.Session() as session:
        response = session.post(url, headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {
                "message": {"messageId": str(uuid.uuid4()), "role": "ROLE_USER",
                            "parts": [{"text": "Calculate 17 * 23. Reply with only the integer result."}]},
                "configuration": {"returnImmediately": False},
            },
        }, timeout=(10, 120), allow_redirects=False)
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"Hosted A2A SendMessage: HTTP {response.status_code}")
        value = response.json()
        if not isinstance(value, dict) or value.get("id") != 1:
            raise RuntimeError("Hosted A2A JSON-RPC response ID mismatch")
        if "error" in value or not isinstance(value.get("result"), dict):
            raise RuntimeError("Hosted A2A JSON-RPC failed or omitted object result")
        result = value["result"]
        task = result.get("task", result)
        if task.get("status", {}).get("state") in {"completed", "TASK_STATE_COMPLETED"}:
            print(f"Completed Task ID: {json.dumps(task.get('id'))}")
            text = "".join(part["text"] for artifact in task.get("artifacts", [])
                           for part in artifact.get("parts", []) if isinstance(part.get("text"), str))
        elif result.get("message", {}).get("role") in {"agent", "ROLE_AGENT"}:
            message = result["message"]
            print(f"Agent Message ID: {json.dumps(message.get('messageId'))}")
            text = "".join(part["text"] for part in message.get("parts", []) if isinstance(part.get("text"), str))
        else:
            raise RuntimeError("Blocking SendMessage did not return completed Task or agent message")
        if text.strip() != "391":
            raise RuntimeError("Hosted A2A actual result must equal 391")
        print("PASS blocking hosted result: 391")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, RuntimeError, TimeoutError, requests.RequestException) as exc:
        print(f"FAIL: {exc if isinstance(exc, (ValueError, RuntimeError, TimeoutError)) and not isinstance(exc, requests.RequestException) else type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
