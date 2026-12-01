import importlib.util
from pathlib import Path

import yaml
import pytest


ROOT = Path(__file__).parents[1]


def test_azd_targets_existing_project_and_declares_real_hosted_protocols():
    project = yaml.safe_load((ROOT / "agents/azure.yaml").read_text())
    services = project["services"]
    assert services["existing-project"]["endpoint"] == "${FOUNDRY_PROJECT_ENDPOINT}"
    assert project["infra"] == {"provider": "microsoft.foundry"}
    hosted = services["hosted"]
    assert hosted["kind"] == "hosted"
    assert hosted["protocols"] == [
        {"protocol": "a2a", "version": "1.0.0"},
        {"protocol": "responses", "version": "2.0.0"},
    ]
    assert hosted["agentEndpoint"]["protocols"] == ["responses", "a2a"]
    assert hosted["image"] == "${HOSTED_AGENT_IMAGE}"
    assert hosted["docker"]["imagePassthrough"] is True
    assert "project" not in hosted
    assert "hooks" not in hosted
    assert project["hooks"]["predeploy"] == {
        "shell": "pwsh",
        "run": "hooks/Initialize-FoundryIQ.ps1",
        "continueOnError": False,
        "interactive": False,
    }
    # The validated azd prompt schema rejects container protocol/endpoint fields.
    assert services["prompt"]["kind"] == "prompt"
    assert "agentEndpoint" not in services["prompt"]
    assert "protocols" not in services["prompt"]


def test_operator_tunnel_refuses_arbitrary_connect_targets(monkeypatch):
    module_path = ROOT / "scripts/private_operator_proxy.py"
    spec = importlib.util.spec_from_file_location("private_proxy", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("FOUNDRY_HOST", "demo.services.ai.azure.com")
    handler = object.__new__(module.Tunnel)
    handler.path = "attacker.example:443"
    errors = []
    handler.send_error = lambda status, message: errors.append(status)
    handler.do_CONNECT()
    assert errors == [403]


def test_prompt_publisher_rejects_non_foundry_endpoint_before_authentication(monkeypatch):
    from lifecycle import publish_prompt_endpoint
    from unittest.mock import Mock

    identity = Mock()
    monkeypatch.setattr(publish_prompt_endpoint, "AzureCliCredential", identity)
    monkeypatch.setattr("sys.argv", [
        "publish", "--project-endpoint", "https://unrelated.example/api/projects/demo",
        "--tenant-id", "test", "--version", "1", "--apply",
    ])
    with pytest.raises(ValueError, match="Foundry project HTTPS"):
        publish_prompt_endpoint.main()
    identity.assert_not_called()
