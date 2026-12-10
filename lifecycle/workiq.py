"""Explicit WorkIQ public-client login and encrypted per-user token reuse.

This does not use Azure CLI tokens, grant admin consent or deploy infrastructure.
"""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

import msal
import requests

from lifecycle.entra_setup import encrypted_token_cache

CLIENT_ID = "ba081686-5d24-4bc6-a0d6-d034ecffed87"
SCOPE = "fdcc1f02-fc51-4226-8753-f668596af7f7/WorkIQAgent.Ask"


class WorkIQError(RuntimeError):
    pass


def user_token(tenant_id, cache_path, *, login=False):
    tenant_id = str(uuid.UUID(tenant_id))
    path = Path(cache_path)
    if not login and not path.is_file():
        raise WorkIQError("WorkIQ token cache is missing; run lifecycle.workiq login first.")
    path.parent.mkdir(parents=True, exist_ok=True)
    app = msal.PublicClientApplication(
        CLIENT_ID, authority="https://login.microsoftonline.com/" + tenant_id,
        token_cache=encrypted_token_cache(str(path)),
    )
    if login:
        result = app.acquire_token_interactive(scopes=[SCOPE], port=12798, timeout=120)
    else:
        accounts = app.get_accounts()
        if len(accounts) != 1:
            raise WorkIQError("WorkIQ requires exactly one cached account; use a separate cache per user.")
        result = app.acquire_token_silent([SCOPE], account=accounts[0])
    token = result.get("access_token") if isinstance(result, dict) else None
    if not isinstance(token, str) or not token:
        codes = result.get("error_codes", []) if isinstance(result, dict) else []
        safe_codes = [str(code) for code in codes if isinstance(code, int)]
        if isinstance(result, dict) and isinstance(result.get("error_description"), str):
            safe_codes.extend(re.findall(r"\bAADSTS(\d{5,7})\b", result["error_description"]))
        safe_codes = list(dict.fromkeys(safe_codes))
        suffix = " (AADSTS " + ", ".join(safe_codes) + ")" if safe_codes else ""
        raise WorkIQError("WorkIQ user authentication failed" + suffix
                          + "; check tenant consent, sign-in policy and licensing, then run login.")
    return token


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["login", "consume"])
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--token-cache", required=True, help="OS-encrypted cache; use an ignored private directory.")
    args = parser.parse_args()
    token = user_token(args.tenant_id, args.token_cache, login=args.command == "login")
    if args.command == "login":
        print("WorkIQ user token acquired into OS-encrypted cache; no token printed. Gateway not tested yet.")
        return
    example = Path(__file__).resolve().parents[1] / "examples" / "workiq.py"
    result = subprocess.run(
        [sys.executable, str(example)], env={**os.environ, "WORKIQ_ACCESS_TOKEN": token},
        check=False,
    )
    if result.returncode:
        raise WorkIQError("WorkIQ gateway consumer failed; see its sanitized error above.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, requests.RequestException) as exc:
        # MSAL service messages can contain account information or request URLs.
        message = str(exc) if isinstance(exc, WorkIQError) else type(exc).__name__
        print("FAIL: " + message, file=sys.stderr)
        sys.exit(1)
