"""Phase 4 only: issue a restricted consumer key after agent registration.

Run through a private loopback admin tunnel; no infrastructure deployment.
The key is written to a new owner-only local file and never printed.
"""

import argparse
import os
import ssl
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import requests


class LoopbackTLS(requests.adapters.HTTPAdapter):
    def __init__(self, certificate):
        context = ssl.create_default_context(cafile=certificate)
        context.check_hostname = False
        self.context = context
        super().__init__()

    def init_poolmanager(self, *args, **kwargs):
        # Port-forward changes the host to localhost, not the gateway certificate.
        # Keep CA-chain validation; relax DNS matching only on this fixed tunnel.
        kwargs.update(ssl_context=self.context, assert_hostname=False)
        return super().init_poolmanager(*args, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--admin-url", default="https://localhost:4400")
    parser.add_argument("--certificate", required=True, help="Local TLS CA certificate for the gateway tunnel.")
    parser.add_argument("--output", required=True)
    parser.add_argument("--key-alias", help="Unique LiteLLM key alias; defaults to the output filename stem.")
    parser.add_argument("--include-iq-acl", action="store_true",
                        help="Also grant the separate delegated-document ACL MCP scenario.")
    parser.add_argument("--include-workiq", action="store_true",
                        help="Also grant the delegated Microsoft 365 WorkIQ MCP scenario.")
    parser.add_argument("--models-and-tools-only", action="store_true",
                        help="Issue a model/MCP demo key without agent models or agent permissions.")
    args = parser.parse_args()
    parsed = urlsplit(args.admin_url)
    if parsed.scheme != "https" or parsed.hostname not in {"localhost", "127.0.0.1"} or parsed.path not in {"", "/"}:
        raise ValueError("Use the explicit private HTTPS loopback admin tunnel")
    target = Path(args.output)
    key_alias = (args.key_alias if args.key_alias is not None else target.stem).strip()
    if not key_alias:
        raise ValueError("Key alias must not be empty")
    if target.exists():
        raise FileExistsError("Refusing to overwrite an existing issued key file")
    target.parent.mkdir(parents=True, exist_ok=True)
    headers = {"x-litellm-api-key": "Bearer " + os.environ["LITELLM_ADMIN_KEY"]}
    with requests.Session() as session:
        session.trust_env = False
        session.mount(args.admin_url, LoopbackTLS(args.certificate))
        session.headers.update(headers)
        permitted = []
        if not args.models_and_tools_only:
            agents_response = session.get(args.admin_url + "/v1/agents", verify=args.certificate, timeout=60)
            agents_response.raise_for_status()
            agents = agents_response.json()
            if isinstance(agents, dict):
                agents = agents.get("agents", agents.get("data", []))
            permitted = [a["agent_id"] for a in agents if a.get("agent_name") in {"hosted", "prompt"}]
            if len(permitted) != 2:
                raise RuntimeError("Both hosted and prompt agents must be registered before issuing a key")
        mcp_response = session.get(args.admin_url + "/v1/mcp/server", verify=args.certificate, timeout=60)
        mcp_response.raise_for_status()
        servers = mcp_response.json()
        if isinstance(servers, dict):
            servers = servers.get("mcp_servers", servers.get("data", []))
        mcp_ids = []
        names = ("blob", "foundry_iq")
        if args.include_iq_acl:
            names += ("foundry_iq_acl",)
        if args.include_workiq:
            names += ("workiq",)
        for name in names:
            matches = [s["server_id"] for s in servers if s.get("server_name", s.get("name")) == name]
            if len(matches) != 1:
                raise RuntimeError(f"The fixed {name} MCP server must be registered before issuing a key")
            mcp_ids.extend(matches)
        body = {
            "key_alias": key_alias,
            "models": ["enterprise-chat"] if args.models_and_tools_only else [
                "enterprise-chat", "hosted-agent-responses", "prompt-agent-responses"],
            "object_permission": {"agents": permitted, "mcp_servers": mcp_ids},
        }
        if args.models_and_tools_only:
            body["allowed_routes"] = ["/v1/chat/completions", "/chat/completions", "mcp_routes"]
        response = session.post(args.admin_url + "/key/generate", json=body,
                                verify=args.certificate, timeout=60)
        response.raise_for_status()
        key = response.json().get("key")
        if not isinstance(key, str) or not key.startswith("sk-"):
            raise RuntimeError("LiteLLM did not return a consumer key")
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(key)
        if os.name == "nt":
            # FileSecurity replaces the DACL rather than preserving unrelated grants.
            command = (
                "$p=$env:CONSUMER_KEY_PATH;"
                "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User;"
                "$acl=[Security.AccessControl.FileSecurity]::new();"
                "$acl.SetAccessRuleProtection($true,$false);"
                "$rule=[Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','Allow');"
                "$acl.AddAccessRule($rule);[IO.File]::SetAccessControl($p,$acl)"
            )
            result = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", "$ErrorActionPreference='Stop';" + command],
                env={**os.environ, "CONSUMER_KEY_PATH": str(target.resolve())},
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode:
                revoked = session.post(args.admin_url + "/key/delete", json={"keys": [key]},
                                       verify=args.certificate, timeout=60)
                revoked.raise_for_status()
                target.unlink()
                raise RuntimeError("Cannot protect consumer key file ACL; issued key was revoked and output removed")
    print("Restricted consumer key issued to the selected local file; key value not printed.")


if __name__ == "__main__":
    main()
