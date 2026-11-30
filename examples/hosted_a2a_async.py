"""One hosted A2A background job: 17 * 23 must produce artifact 391."""

import json
import os
import sys
import time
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
    deadline = time.monotonic() + 180
    request_id = 0
    with requests.Session() as session:
        def call(method, params):
            nonlocal request_id
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Hosted A2A completion deadline exceeded")
            request_id += 1
            print(f"POST {url} [{method}]")
            response = session.post(url, headers=headers, json={
                "jsonrpc": "2.0", "id": request_id, "method": method, "params": params,
            }, timeout=(min(10, remaining / 2), min(60, remaining / 2)), allow_redirects=False)
            if not 200 <= response.status_code < 300:
                raise RuntimeError(f"Hosted A2A {method}: HTTP {response.status_code}")
            value = response.json()
            if not isinstance(value, dict) or value.get("id") != request_id:
                raise RuntimeError("Hosted A2A JSON-RPC response ID mismatch")
            if "error" in value or not isinstance(value.get("result"), dict):
                raise RuntimeError("Hosted A2A JSON-RPC failed or omitted object result")
            return value["result"]

        print("Hosted route: /a2a/hosted (platform default agent: demo-hosted)")
        result = call("SendMessage", {
            "message": {"messageId": str(uuid.uuid4()), "role": "ROLE_USER",
                        "parts": [{"text": "Calculate 17 * 23. Reply with only the integer result."}]},
            "configuration": {"returnImmediately": True},
        })
        task = result.get("task", result)
        task_id = task.get("id")
        if not isinstance(task_id, str) or not task_id:
            raise RuntimeError("Background SendMessage omitted Task ID")
        print(f"Submitted Task ID: {json.dumps(task_id)}")
        while True:
            result = call("GetTask", {"id": task_id})
            task = result.get("task", result)
            if task.get("id") != task_id:
                raise RuntimeError("GetTask returned different Task ID")
            state = task.get("status", {}).get("state")
            print(f"Task state: {json.dumps(state)}")
            if state in {"completed", "TASK_STATE_COMPLETED"}:
                break
            if state not in {"submitted", "working", "TASK_STATE_SUBMITTED", "TASK_STATE_WORKING"}:
                raise RuntimeError("Hosted Task failed or requires input")
            time.sleep(min(2, max(0, deadline - time.monotonic())))
        text = "".join(part["text"] for artifact in task.get("artifacts", [])
                       for part in artifact.get("parts", []) if isinstance(part.get("text"), str))
        if text.strip() != "391":
            raise RuntimeError("Completed hosted Task artifact must equal 391")
        print("PASS completed Task artifact: 391")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, RuntimeError, TimeoutError, requests.RequestException) as exc:
        print(f"FAIL: {exc if isinstance(exc, (ValueError, RuntimeError, TimeoutError)) and not isinstance(exc, requests.RequestException) else type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
