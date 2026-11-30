"""Materialize Terraform database credentials into per-profile Kubernetes Secrets."""

import argparse
import base64
import datetime
import ipaddress
import json
from pathlib import Path
import secrets
import subprocess
from urllib.parse import parse_qs, urlsplit


def run(command, *, document=None, missing_ok=False):
    result = subprocess.run(
        command, input=json.dumps(document) if document is not None else None,
        text=True, capture_output=True, check=False,
    )
    if result.returncode:
        if missing_ok and "NotFound" in result.stderr:
            return None
        # Terraform and kubectl diagnostics can contain Secret values.
        raise RuntimeError(f"{Path(command[0]).name} failed; sensitive output suppressed")
    return result.stdout


def secret_document(name, namespace, values, *, secret_type="Opaque"):
    return {
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"name": name, "namespace": namespace},
        "type": secret_type,
        "data": {key: base64.b64encode(value.encode()).decode() for key, value in values.items()},
    }


def local_certificate(directory, private_ip):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    directory.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = directory / "tls.crt", directory / "tls.key"
    if cert_path.exists() != key_path.exists():
        raise RuntimeError("Incomplete local TLS pair; refusing silent key rotation")
    if not cert_path.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "litellm.demo.internal")])
        now = datetime.datetime.now(datetime.timezone.utc)
        certificate = (
            x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName("litellm.demo.internal"),
                x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                x509.IPAddress(ipaddress.ip_address(private_ip)),
            ]), critical=False)
            .sign(key, hashes.SHA256())
        )
        key_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))
        cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    return {"tls.crt": cert_path.read_text(), "tls.key": key_path.read_text()}


def bootstrap(args):
    contract = json.loads(args.contract.read_text(encoding="utf-8-sig"))
    if any(not str(contract["deployment_status"].get(name, "")).startswith("applied") for name in ("aks", "data")):
        raise RuntimeError("AKS and data contract must both be applied")
    namespace = {"shared": "gateway-shared", "dedicated": "gateway-dedicated", "user": "gateway-user"}[args.profile]
    kubectl = ["kubectl", "--context", args.context, "--kubeconfig", str(args.kubeconfig)]
    run(kubectl + ["apply", "-f", "-"], document={
        "apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace},
    })
    existing = run(
        kubectl + ["-n", namespace, "get", "secret", "litellm-auth", "-o", "json"],
        missing_ok=True,
    )
    values = {}
    if existing:
        values = {k: base64.b64decode(v).decode() for k, v in json.loads(existing)["data"].items()}
    if not all(values.get(key) for key in ("DATABASE_URL", "LITELLM_MASTER_KEY")):
        raw = run(["terraform", f"-chdir={args.terraform_dir}", "output", "-json", "runtime_secrets"])
        generated = json.loads(raw)
        generated_values = {
            "DATABASE_URL": generated["database_urls"][args.profile],
            "LITELLM_MASTER_KEY": (
                generated["litellm_master_key"] if args.profile == "shared"
                else "sk-" + secrets.token_urlsafe(32)
            ),
        }
        for key in ("DATABASE_URL", "LITELLM_MASTER_KEY"):
            if not values.get(key):
                values[key] = generated_values[key]
    if args.profile == "user" and not values.get("OBO_CLIENT_SECRET"):
        if args.obo_client_secret_file is None:
            raise RuntimeError("Delegated bootstrap requires --obo-client-secret-file")
        values["OBO_CLIENT_SECRET"] = args.obo_client_secret_file.read_text(encoding="utf-8").strip()
        if not values["OBO_CLIENT_SECRET"]:
            raise RuntimeError("Delegated OBO client secret file is empty")
    database = urlsplit(values["DATABASE_URL"])
    if database.scheme not in ("postgresql", "postgres") or database.hostname != contract["data"]["postgres_fqdn"]:
        raise RuntimeError("Database URL must use the managed PostgreSQL contract hostname")
    if parse_qs(database.query).get("sslmode") not in (["require"], ["verify-ca"], ["verify-full"]):
        raise RuntimeError("Database URL must require PostgreSQL TLS")
    expected_database = contract["data"].get("profile_databases", {}).get(args.profile)
    if expected_database and database.path.lstrip("/") != expected_database:
        raise RuntimeError("Database URL does not match the selected profile")
    if not values["LITELLM_MASTER_KEY"].startswith("sk-"):
        raise RuntimeError("Native LiteLLM master key must begin sk-")
    run(kubectl + ["apply", "-f", "-"], document=secret_document("litellm-auth", namespace, values))
    existing_tls = run(
        kubectl + ["-n", namespace, "get", "secret", "litellm-tls", "-o", "json"],
        missing_ok=True,
    )
    if not existing_tls:
        private_ip = contract["network"].get("litellm_private_ips", {}).get(
            args.profile, contract["network"]["litellm_private_ip"],
        )
        tls = local_certificate(args.tls_directory or Path(".local/tls") / namespace, private_ip)
        run(kubectl + ["apply", "-f", "-"], document=secret_document(
            "litellm-tls", namespace, tls, secret_type="kubernetes.io/tls",
        ))
    if args.admin_key_file:
        if Path(".local").resolve() not in args.admin_key_file.resolve().parents:
            raise RuntimeError("Operator admin key file must be inside ignored .local")
        args.admin_key_file.parent.mkdir(parents=True, exist_ok=True)
        args.admin_key_file.write_text(values["LITELLM_MASTER_KEY"], encoding="utf-8")
        args.admin_key_file.chmod(0o600)
    print(f"{args.profile} profile Secrets ready; existing credentials and TLS preserved. No secret values printed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, default=Path(".local/infrastructure.json"))
    parser.add_argument("--terraform-dir", type=Path, default=Path("infra/data"))
    parser.add_argument("--context", required=True, help="Explicit new AKS kubectl context")
    parser.add_argument("--profile", choices=["shared", "dedicated", "user"], default="shared")
    parser.add_argument("--kubeconfig", type=Path, default=Path(".local/kubeconfig"))
    parser.add_argument("--tls-directory", type=Path)
    parser.add_argument("--obo-client-secret-file", type=Path, help="Existing credential file for delegated user app")
    parser.add_argument("--admin-key-file", type=Path, help="Optional operator-only file inside ignored .local")
    args = parser.parse_args()
    try:
        bootstrap(args)
    except (RuntimeError, ValueError, KeyError, OSError):
        raise SystemExit("Secret bootstrap failed; sensitive diagnostics suppressed") from None


if __name__ == "__main__":
    main()
