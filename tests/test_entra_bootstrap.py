import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lifecycle import control, entra_setup


def test_applications_only_defers_private_vault_and_password(monkeypatch):
    def application(graph, name, scope_name=None, public=False):
        return {"appId": name}, {
            "app_id": name, "sp_id": name, "scope_id": scope_name,
            "consent_type": "Admin",
        }

    graph = Mock(vault_url="")
    graph.list.return_value = [{
        "id": "foundry-sp", "appId": "foundry",
        "oauth2PermissionScopes": [{
            "isEnabled": True, "value": "user_impersonation", "id": "permission",
        }],
    }]
    monkeypatch.setattr(entra_setup, "ensure_application", application)
    monkeypatch.setattr(entra_setup, "require_scope", Mock())
    password = Mock(side_effect=AssertionError("Premature credential creation"))
    monkeypatch.setattr(entra_setup, "ensure_obo_secret", password)
    result = entra_setup.provision(graph, SimpleNamespace(
        prefix="fresh", preauthorize_azure_cli=False, grant_admin_consent=False,
        applications_only=True, rotate_obo_secret=False, tenant_id="tenant",
        subscription_id="subscription", project_id=None, profile="delegated-user",
        permitted_user_object_id=[], key_vault_subscription_id=None,
    ))
    assert result["obo_client_secret_uri"] is None
    assert result["key_vault_name"] is None
    assert result["gateway"]["app_id"] == "fresh-gateway"
    password.assert_not_called()


def test_apps_plan_needs_neither_vault_nor_project(tmp_path, capsys):
    entra_setup.main([
        "provision", "--tenant-id", "11111111-1111-4111-8111-111111111111",
        "--subscription-id", "22222222-2222-4222-8222-222222222222",
        "--prefix", "fresh", "--output", str(tmp_path / "receipt.json"),
        "--applications-only",
    ])
    assert json.loads(capsys.readouterr().out)["writes_performed"] is False
    assert not (tmp_path / "receipt.json").exists()


def test_private_export_refuses_outside_local_or_overwrite(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="inside ignored"):
        control.write_private_file(tmp_path / "secret.txt", "test-secret")
    target = tmp_path / ".local" / "secret"
    target.parent.mkdir()
    target.write_text("existing", encoding="utf-8")
    with pytest.raises(FileExistsError):
        control.write_private_file(target, "replacement")
    assert target.read_text() == "existing"


@pytest.mark.skipif(os.name != "nt", reason="Windows DACL failure path")
def test_private_export_never_writes_credential_if_acl_fails(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / ".local" / "secret"

    def failed_acl(*args, **kwargs):
        assert target.read_text() == ""
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(control.subprocess, "run", failed_acl)
    with pytest.raises(RuntimeError, match="no credential written"):
        control.write_private_file(target, "must-not-be-written")
    assert not target.exists()
