"""Atomic nonsecret receipts for explicit postdeployment Entra operations."""

import json
import os
import subprocess
from pathlib import Path


def write_private_file(path, value):
    """Protect a new file before writing credential contents."""
    target = Path(path)
    if Path(".local").resolve() not in target.resolve().parents:
        raise ValueError("Credential output must be inside ignored .local")
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            if os.name == "nt":
                command = (
                    "$ErrorActionPreference='Stop';$p=$env:PRIVATE_FILE_PATH;"
                    "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User;"
                    "$acl=[Security.AccessControl.FileSecurity]::new();"
                    "$acl.SetAccessRuleProtection($true,$false);"
                    "$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new("
                    "$sid,'FullControl','Allow'));[IO.File]::SetAccessControl($p,$acl)"
                )
                result = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                    env={**os.environ, "PRIVATE_FILE_PATH": str(target.resolve())},
                    capture_output=True, text=True, timeout=30,
                )
                if result.returncode:
                    raise RuntimeError("Cannot protect credential output ACL; no credential written")
            file.write(value)
    except Exception:
        target.unlink()
        raise


def save_receipt(path, value):
    def check(item):
        if isinstance(item, dict):
            for key, child in item.items():
                if key.lower() in {"authorization", "access_token", "refresh_token", "client_secret", "credentials"}:
                    raise ValueError("Credentials are forbidden in lifecycle receipts")
                check(child)
        elif isinstance(item, list):
            for child in item:
                check(child)
    check(value)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temporary.replace(target)
