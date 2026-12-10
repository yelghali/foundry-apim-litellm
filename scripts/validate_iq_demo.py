"""Real APIM -> AKS LiteLLM -> Foundry IQ/model and WorkIQ acceptance.

Operator-only: uses a pod solely to obtain a gateway-audience caller token.
Backend retrieval and inference calls still traverse the public APIM gateway.
"""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lifecycle.workiq import user_token
from lifecycle.entra_setup import cached_user_token


def captured(command):
    result = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    if result.returncode:
        raise RuntimeError(f"{Path(command[0]).name} failed; credential-bearing diagnostics suppressed.")
    return result.stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=["shared", "dedicated", "user"], default="shared")
    parser.add_argument("--key-file", required=True, type=Path)
    parser.add_argument("--contract", type=Path, default=ROOT / ".local" / "infrastructure.json")
    parser.add_argument("--identity", type=Path, default=ROOT / ".local" / "identity.json")
    parser.add_argument("--workiq-cache", type=Path, default=ROOT / ".local" / "workiq-user-cache.bin")
    parser.add_argument("--user-cache", type=Path, default=ROOT / ".local" / "user-cache.bin")
    parser.add_argument("--existing-consumers", action="store_true",
                        help="Also run the full original profile consumer; requires its agent-enabled key.")
    parser.add_argument("--include-acl", action="store_true",
                        help="Also test the separately prepared document-ACL KB; key needs its explicit MCP grant.")
    parser.add_argument("--hosted-mcp", action="store_true",
                        help="Verify actual hosted-agent access to the private Blob MCP service.")
    args = parser.parse_args()
    infra = json.loads(args.contract.read_text(encoding="utf-8-sig"))
    identity = json.loads(args.identity.read_text(encoding="utf-8-sig"))
    namespace = {"shared": "gateway-shared", "dedicated": "gateway-dedicated", "user": "gateway-user"}[args.profile]
    script = (
        "from azure.identity import WorkloadIdentityCredential;"
        f"print(WorkloadIdentityCredential().get_token('api://{identity['gateway']['app_id']}/.default').token)"
    )
    if args.profile == "user":
        caller = cached_user_token(identity, str(args.user_cache))
    else:
        caller = captured([
            "kubectl", "--kubeconfig", str(ROOT / ".local" / "kubeconfig"),
            "-n", namespace, "exec", "deployment/fastmcp", "--", "python", "-c", script,
        ])
    proof = user_token(identity["tenant_id"], str(args.workiq_cache))
    profile = json.loads(captured([
        "az.cmd" if os.name == "nt" else "az", "ad", "signed-in-user", "show",
        "--query", "{displayName:displayName}", "-o", "json",
    ]))
    environment = {
        **os.environ,
        "GATEWAY_ENDPOINT": infra["profile_endpoints"][args.profile],
        "GATEWAY_ACCESS_TOKEN": caller,
        "LITELLM_VIRTUAL_KEY": args.key_file.read_text().strip(),
        "WORKIQ_ACCESS_TOKEN": proof,
        "WORKIQ_QUESTION": "What is my display name in Microsoft 365? Answer with only my display name.",
        "WORKIQ_EXPECTED_TEXT": profile["displayName"],
    }
    source = {"shared": "shared_service.py", "dedicated": "dedicated_service.py",
              "user": "delegated_user.py"}[args.profile]
    spec = importlib.util.spec_from_file_location("identity_consumer", ROOT / "examples" / source)
    identity_consumer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(identity_consumer)
    if args.profile == "user":
        expected_client = identity["gateway"]["app_id"]
        expected_principal = identity["permitted_user_object_ids"][0]
    else:
        backend = infra["aks"]["identities"]["litellm-dedicated" if args.profile == "dedicated" else "litellm"]
        expected_client, expected_principal = backend["client_id"], backend["principal_id"]
    if args.existing_consumers:
        environment.update(
            MCP_EXPECTED_CLIENT_ID=expected_client, MCP_EXPECTED_PRINCIPAL_ID=expected_principal,
            GATEWAY_OBO_CLIENT_ID=identity["gateway"]["app_id"],
            MCP_EXPECTED_USER_ID=identity["permitted_user_object_ids"][0],
        )
        print(f"Running the real original profile consumer: {source}", flush=True)
        result = subprocess.run([sys.executable, str(ROOT / "examples" / source)],
                                env=environment, check=False)
        if result.returncode:
            raise RuntimeError(f"The original {source} consumer failed; no successful acceptance is claimed.")
    else:
        with requests.Session() as session:
            session.trust_env = False
            identity_consumer.mcp(session, environment["GATEWAY_ENDPOINT"], {
                "Authorization": "Bearer " + caller,
                "x-litellm-api-key": "Bearer " + environment["LITELLM_VIRTUAL_KEY"],
            }, expected_client, expected_principal)
    examples = ["foundry_iq.py", "workiq.py"]
    if args.include_acl:
        environment["SEARCH_USER_ACCESS_TOKEN"] = captured([
            "az.cmd" if os.name == "nt" else "az", "account", "get-access-token",
            "--resource", "https://search.azure.com", "--query", "accessToken", "-o", "tsv",
        ])
        examples.append("foundry_iq_acl.py")
    for example in examples:
        print(f"Running real {args.profile} APIM acceptance: {example}", flush=True)
        result = subprocess.run([sys.executable, str(ROOT / "examples" / example)],
                                env=environment, check=False)
        if result.returncode:
            raise RuntimeError(f"{example} did not pass; no successful acceptance is claimed.")
    if args.hosted_mcp:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(environment["GATEWAY_ENDPOINT"] + "/v1/responses", headers={
                "Authorization": "Bearer " + caller,
                "x-litellm-api-key": "Bearer " + environment["LITELLM_VIRTUAL_KEY"],
            }, json={"model": "hosted-agent-responses", "input": "/mcp-read gateway-check.txt",
                     "max_output_tokens": 300}, timeout=(10, 120), allow_redirects=False)
            response.raise_for_status()
            payload = response.json()
            text = "\n".join(
                part.get("text", "") for item in payload.get("output", [])
                if item.get("type") == "message" and item.get("role") == "assistant"
                for part in item.get("content", []) if part.get("type") == "output_text"
            )
            if (payload.get("status") != "completed"
                    or payload.get("agent_reference", {}).get("name") != "demo-hosted"
                    or "MCP_WORKLOAD_IDENTITY_OK" not in text):
                raise RuntimeError("The hosted agent did not return the actual private Blob marker.")
        print("PASS hosted runtime identity/private network: actual Blob MCP marker returned.")
    print("PASS actual Azure APIM/AKS: Blob caller identity/content, indexed IQ evidence, grounded model answer and real WorkIQ profile answer.")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError) as exc:
        print("FAIL: " + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__),
              file=sys.stderr)
        sys.exit(1)
