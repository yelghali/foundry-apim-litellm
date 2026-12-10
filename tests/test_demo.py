import argparse
import json
from unittest.mock import patch

import pytest

from lifecycle.demo import configure, redirect_uri


@pytest.mark.parametrize("value", [
    "http://untrusted.example/callback", "https://user:secret@example.com/",
    "https://example.com/?token=value", "https://example.com/#token", "/callback",
])
def test_spa_redirect_rejects_non_tls_remote_or_credential_bearing_urls(value):
    with pytest.raises(ValueError):
        redirect_uri(value)


def demo_args(tmp_path, apply=False):
    identity = tmp_path / "identity.json"
    identity.write_text(json.dumps({
        "tenant_id": "tenant", "test_client": {"app_id": "public-client", "object_id": "owned-object"},
        "gateway": {"audience": "api://gateway"},
    }))
    contract = tmp_path / "contract.json"
    contract.write_text(json.dumps({"profile_endpoints": {"shared": "https://gateway.example/ai-shared"}}))
    return argparse.Namespace(identity=identity, contract=contract, redirect_uri=["http://localhost:8080/"],
                              output_directory=tmp_path, apply=apply)


def test_demo_plan_does_not_authenticate_or_change_directory(tmp_path):
    with patch("lifecycle.demo.GraphClient") as graph, patch("lifecycle.demo.AzureCliCredential") as credential:
        configure(demo_args(tmp_path))
        graph.assert_not_called()
        credential.assert_not_called()


def test_spa_configuration_preserves_permissions_and_redirects_without_granting_admin_consent(tmp_path):
    args = demo_args(tmp_path, apply=True)
    app = {
        "id": "owned-object", "appId": "public-client",
        "spa": {"redirectUris": ["https://existing.example/demo/"]},
        "requiredResourceAccess": [{"resourceAppId": "gateway", "resourceAccess": [{"id": "gateway-scope", "type": "Scope"}]}],
    }
    with patch("lifecycle.demo.AzureCliCredential"), patch("lifecycle.demo.GraphClient") as factory:
        graph = factory.return_value
        graph.request.side_effect = [app, {}, {}]
        graph.list.return_value = [{"oauth2PermissionScopes": [{
            "value": "WorkIQAgent.Ask", "id": "workiq-scope", "isEnabled": True,
        }]}]
        configure(args)
        writes = [call for call in graph.request.call_args_list if call.args[0] != "GET"]
        assert [call.args[0] for call in writes] == ["PATCH", "PATCH"]
        assert all(call.args[1] == "/applications/owned-object" for call in writes)
        assert writes[0].args[2]["requiredResourceAccess"][0] == {
            "resourceAppId": "gateway", "resourceAccess": [{"id": "gateway-scope", "type": "Scope"}],
        }
        assert writes[1].args[2]["spa"]["redirectUris"] == [
            "https://existing.example/demo/", "http://localhost:8080/",
        ]
    exported = json.loads((tmp_path / "demo-local.json").read_text())
    assert set(exported) == {"tenantId", "clientId", "gatewayScope", "gatewayUrl", "redirectUri", "modelAlias"}
