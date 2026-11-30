import base64
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest


@pytest.fixture
def bootstrap():
    path = Path(__file__).resolve().parents[1] / "scripts" / "bootstrap_platform_secrets.py"
    spec = importlib.util.spec_from_file_location("bootstrap_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("profile", ["shared", "dedicated", "user"])
def test_secret_bootstrap_uses_stdin_and_preserves_existing_credentials(bootstrap, monkeypatch, capsys, existing, profile):
    database_url = "postgresql://admin:test-only@demo.private.postgres.database.azure.com/litellm_shared?sslmode=require"
    values = {"DATABASE_URL": database_url, "LITELLM_MASTER_KEY": "sk-test-only"}
    if profile == "user":
        values["OBO_CLIENT_SECRET"] = "test-only-existing-obo"
    contract = {
        "deployment_status": {"aks": "applied; separate Blob seed identity followup running", "data": "applied"},
        "data": {"postgres_fqdn": "demo.private.postgres.database.azure.com"},
        "network": {"litellm_private_ip": "10.250.0.10"},
    }
    args = SimpleNamespace(
        contract=SimpleNamespace(read_text=lambda **kwargs: json.dumps(contract)),
        context="new-cluster", profile=profile, kubeconfig=Path(".local/kubeconfig"),
        obo_client_secret_file=SimpleNamespace(read_text=lambda **kwargs: "test-only-existing-obo"),
        admin_key_file=None,
        terraform_dir=Path("infra/data"), tls_directory=Path(".local/test-tls"),
    )
    commands, documents = [], []

    def run(command, *, document=None, missing_ok=False):
        commands.append(command)
        if document is not None:
            documents.append(document)
        if command[0] == "terraform":
            return json.dumps({"database_urls": {profile: database_url}, "litellm_master_key": "sk-test-only"})
        if "get" in command:
            if command[-3] == "litellm-auth":
                return json.dumps(bootstrap.secret_document("litellm-auth", "gateway-shared", values)) if existing else None
            return json.dumps({"data": {"tls.crt": "existing", "tls.key": "existing"}}) if existing else None
        return ""

    monkeypatch.setattr(bootstrap, "run", run)
    certificate = Mock(return_value={"tls.crt": "test-certificate", "tls.key": "test-private-key"})
    monkeypatch.setattr(bootstrap, "local_certificate", certificate)
    bootstrap.bootstrap(args)
    auth = next(d for d in documents if d["kind"] == "Secret" and d["metadata"]["name"] == "litellm-auth")
    decoded = {k: base64.b64decode(v).decode() for k, v in auth["data"].items()}
    assert decoded["DATABASE_URL"] == database_url
    if existing or profile == "shared":
        assert decoded == values
    else:
        assert decoded["LITELLM_MASTER_KEY"].startswith("sk-")
        assert decoded["LITELLM_MASTER_KEY"] != "sk-test-only"
    assert auth["metadata"]["namespace"] == {
        "shared": "gateway-shared", "dedicated": "gateway-dedicated", "user": "gateway-user",
    }[profile]
    assert bool([c for c in commands if c[0] == "terraform"]) is not existing
    assert certificate.called is not existing
    assert "test-only" not in repr(commands) + capsys.readouterr().out
    assert all(c[1:3] == ["--context", "new-cluster"] for c in commands if c[0] == "kubectl")


def test_failed_external_command_never_repeats_secret_diagnostics(bootstrap, monkeypatch):
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=1, stderr="sensitive-database-password", stdout="sensitive-token",
    ))
    with pytest.raises(RuntimeError) as error:
        bootstrap.run(["terraform", "output"])
    assert "sensitive-database-password" not in str(error.value)
    assert "sensitive-token" not in str(error.value)


@pytest.mark.parametrize("query", ["", "?sslmode=disable", "?sslmode=prefer", "?sslmode=require&sslmode=disable"])
def test_secret_bootstrap_rejects_database_without_required_tls(bootstrap, monkeypatch, query):
    contract = {
        "deployment_status": {"aks": "applied", "data": "applied"},
        "data": {"postgres_fqdn": "new.postgres.database.azure.com"},
    }
    values = {
        "DATABASE_URL": f"postgresql://admin:test-only@new.postgres.database.azure.com/litellm_shared{query}",
        "LITELLM_MASTER_KEY": "sk-test-only",
    }
    args = SimpleNamespace(
        contract=SimpleNamespace(read_text=lambda **kwargs: json.dumps(contract)),
        context="new-cluster", profile="shared", kubeconfig=Path(".local/kubeconfig"),
    )
    documents = []

    def run(command, *, document=None, missing_ok=False):
        if document is not None:
            documents.append(document)
        if "get" in command:
            return json.dumps(bootstrap.secret_document("litellm-auth", "gateway-shared", values))
        return ""

    monkeypatch.setattr(bootstrap, "run", run)
    with pytest.raises(RuntimeError, match="require PostgreSQL TLS"):
        bootstrap.bootstrap(args)
    assert not any(document["kind"] == "Secret" for document in documents)


def test_local_demo_certificate_is_real_and_not_rotated_on_repeat(bootstrap):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    directory = Path(".local") / f"test-bootstrap-cert-{uuid4().hex}"
    try:
        first = bootstrap.local_certificate(directory, "10.250.0.10")
        second = bootstrap.local_certificate(directory, "10.250.0.10")
        assert first == second
        cert = x509.load_pem_x509_certificate(first["tls.crt"].encode())
        key = serialization.load_pem_private_key(first["tls.key"].encode(), password=None)
        assert cert.public_key().public_numbers() == key.public_key().public_numbers()
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert {str(ip) for ip in names.get_values_for_type(x509.IPAddress)} == {"127.0.0.1", "10.250.0.10"}
        assert "localhost" in names.get_values_for_type(x509.DNSName)
    finally:
        for path in directory.glob("*"):
            path.unlink()
        if directory.exists():
            directory.rmdir()
