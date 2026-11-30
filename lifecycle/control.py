"""Atomic nonsecret receipts for explicit postdeployment Entra operations."""

import json
from pathlib import Path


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
