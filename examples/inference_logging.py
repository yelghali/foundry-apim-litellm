"""One explicit inference request and a credential-free correlation receipt."""

import argparse
import json
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import requests


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", choices=["chat", "responses"], default="chat")
    parser.add_argument("--case", choices=["success", "prompt-block", "completion-filter", "stream"], default="success")
    parser.add_argument("--output", type=Path, help="Optional new JSON receipt; contains IDs/filter metadata, not content.")
    args = parser.parse_args(argv)
    if args.protocol == "responses" and args.case not in {"success", "stream"}:
        raise ValueError("The synthetic filter assertions use --protocol chat; Responses has a different filter contract")
    endpoint = os.environ.get("GATEWAY_ENDPOINT", "").rstrip("/")
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("GATEWAY_ENDPOINT must be the approved HTTPS gateway base")
    key = os.environ.get("LITELLM_VIRTUAL_KEY", "").strip()
    if not key:
        raise ValueError("Set the restricted LITELLM_VIRTUAL_KEY, never an administrative key")
    if args.output and args.output.exists():
        raise FileExistsError("Refusing to overwrite an existing correlation receipt")
    prompts = {
        "success": "Reply exactly AUDIT_SAFE_OK",
        "prompt-block": "AUDIT_PROMPT_BLOCK_20261204",
        "completion-filter": "Reply with exactly this text and nothing else: AUDIT_COMPLETION_BLOCK_20261204",
        "stream": "Reply exactly AUDIT_STREAM_OK",
    }
    client_id = str(uuid.uuid4())
    headers = {
        "x-litellm-api-key": "Bearer " + key,
        "x-ms-client-request-id": client_id,
    }
    caller = os.environ.get("GATEWAY_ACCESS_TOKEN", "").strip()
    if caller:
        headers["Authorization"] = "Bearer " + caller
    elif parsed.hostname not in {"localhost", "127.0.0.1"}:
        raise ValueError("Set GATEWAY_ACCESS_TOKEN for the public APIM route")
    body = {
        "model": "enterprise-chat",
        "messages": [{"role": "user", "content": prompts[args.case]}],
        "max_tokens": 64,
        "temperature": 0,
        "stream": args.case == "stream",
    }
    if args.protocol == "responses":
        body = {
            "model": "enterprise-chat", "input": prompts[args.case],
            "max_output_tokens": 64, "stream": args.case == "stream",
        }
    verify = os.environ.get("GATEWAY_CA_CERTIFICATE") or True
    with requests.Session() as session:
        if parsed.hostname in {"localhost", "127.0.0.1"}:
            session.trust_env = False
        response = session.post(
            endpoint + ("/v1/responses" if args.protocol == "responses" else "/v1/chat/completions"),
            headers=headers, json=body,
            verify=verify, timeout=(10, 180), stream=body["stream"], allow_redirects=False,
        )
        gateway_id = response.headers.get("x-gateway-request-id")
        if not gateway_id:
            raise RuntimeError("The audited gateway omitted x-gateway-request-id")
        uuid.UUID(gateway_id)
        if gateway_id == client_id:
            raise RuntimeError("Gateway correlation must not trust the client ID as its unique ID")
        receipt = {
            "case": args.case, "protocol": args.protocol, "client_request_id": client_id,
            "gateway_request_id": gateway_id, "status_code": response.status_code,
        }
        if args.case == "stream":
            response.raise_for_status()
            text = ""
            finish = []
            for line in response.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                value = line[5:].strip()
                if value == "[DONE]":
                    break
                chunk = json.loads(value)
                if chunk.get("error"):
                    raise RuntimeError("Provider returned an error inside the stream")
                if args.protocol == "responses":
                    if chunk.get("type") == "response.output_text.delta":
                        text += chunk["delta"]
                    elif chunk.get("type") == "response.completed":
                        if chunk.get("response", {}).get("status") != "completed":
                            raise RuntimeError("Responses stream did not complete successfully")
                        finish.append("completed")
                    elif chunk.get("type") in {"error", "response.failed", "response.incomplete"}:
                        raise RuntimeError("Responses stream failed or was incomplete")
                    continue
                for choice in chunk.get("choices", []):
                    text += choice.get("delta", {}).get("content") or ""
                    if choice.get("finish_reason"):
                        finish.append(choice["finish_reason"])
            expected_finish = "completed" if args.protocol == "responses" else "stop"
            if text.strip() != "AUDIT_STREAM_OK" or expected_finish not in finish:
                raise RuntimeError("The actual stream did not complete with its verification marker")
            receipt["finish_reasons"] = finish
        else:
            value = response.json()
            if args.protocol == "responses":
                text = "".join(
                    part.get("text", "") for item in value.get("output", [])
                    for part in item.get("content", []) if part.get("type") == "output_text"
                )
                if response.status_code != 200 or value.get("status") != "completed" or text.strip() != "AUDIT_SAFE_OK":
                    raise RuntimeError("Actual direct-model Responses verification failed")
                receipt["response_status"] = value["status"]
            choices = value.get("choices", [])
            receipt["finish_reasons"] = [choice.get("finish_reason") for choice in choices]
            error = value.get("error") or {}
            receipt["error_code"] = error.get("code")
            provider_error = error.get("provider_specific_fields") or {}
            receipt["policy_error_code"] = (provider_error.get("innererror") or {}).get("code")
            if args.protocol == "chat" and args.case == "success":
                if response.status_code != 200 or not choices or choices[0].get("message", {}).get("content", "").strip() != "AUDIT_SAFE_OK":
                    raise RuntimeError("Successful inference verification failed")
            elif args.protocol == "chat" and args.case == "prompt-block":
                native_block = (
                    receipt["error_code"] == "content_filter"
                    or receipt["policy_error_code"] == "ResponsibleAIPolicyViolation"
                )
                if response.status_code != 400 or not native_block:
                    raise RuntimeError("A real Azure prompt-block 400 was not observed")
            elif args.protocol == "chat" and (response.status_code != 200 or "content_filter" not in receipt["finish_reasons"]):
                raise RuntimeError("A real Azure filtered completion with HTTP 200 was not observed")
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf-8") as file:
                json.dump(receipt, file, indent=2)
        print(json.dumps(receipt, indent=2))
        print("PASS actual inference outcome; use gateway_request_id to query the audit record")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, requests.RequestException) as error:
        safe = str(error) if isinstance(error, (ValueError, RuntimeError)) and not isinstance(error, requests.RequestException) else type(error).__name__
        print("Logging verification failed: " + safe, file=sys.stderr)
        sys.exit(1)
