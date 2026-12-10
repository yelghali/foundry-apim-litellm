"""Real WorkIQ smoke test against the separate, database-backed local UI gateway."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lifecycle.workiq import user_token


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", default="http://127.0.0.1:4000")
    parser.add_argument("--key-file", type=Path, default=ROOT / ".local" / "workiq-ui" / "consumer.key")
    args = parser.parse_args()
    gateway = urlsplit(args.gateway)
    if (gateway.scheme not in {"http", "https"} or gateway.hostname not in {"localhost", "127.0.0.1"}
            or gateway.username or gateway.password or gateway.path not in {"", "/"}
            or gateway.query or gateway.fragment):
        raise ValueError("This local-only test requires an explicit loopback gateway URL.")
    identity = json.loads((ROOT / ".local" / "identity.json").read_text(encoding="utf-8-sig"))
    result = subprocess.run(
        ["az.cmd" if os.name == "nt" else "az", "ad", "signed-in-user", "show",
         "--query", "{displayName:displayName}", "-o", "json"],
        capture_output=True, text=True, timeout=60, check=False,
    )
    if result.returncode:
        raise RuntimeError("Cannot independently read the test user's Graph profile; no token output printed.")
    profile = json.loads(result.stdout)
    proof = user_token(identity["tenant_id"], str(ROOT / ".local" / "workiq-user-cache.bin"))
    spec = importlib.util.spec_from_file_location("workiq_consumer", ROOT / "examples" / "workiq.py")
    consumer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(consumer)
    with requests.Session() as session:
        session.trust_env = False
        consumer.ask(session, args.gateway.rstrip("/"), {
            "x-litellm-api-key": "Bearer " + args.key_file.read_text().strip(),
            "x-mcp-workiq-authorization": "Bearer " + proof,
        }, "What is my display name in Microsoft 365? Answer with only my display name.",
            profile["displayName"])
    print("PASS local database-backed gateway: real scoped-key WorkIQ answer matched independent Graph profile.")
    print("Loopback HTTP is local development only. The Azure acceptance script requires public HTTPS.")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, requests.RequestException) as exc:
        print("FAIL: " + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__),
              file=sys.stderr)
        sys.exit(1)
