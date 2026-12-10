import os
from unittest.mock import Mock, patch

import pytest

from lifecycle.issue_consumer_key import main


def test_remote_admin_url_is_rejected_before_credentials_are_sent(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", [
        "issue", "--admin-url", "https://unrelated.example", "--certificate", "unused",
        "--output", str(tmp_path / "key"),
    ])
    with patch("lifecycle.issue_consumer_key.requests.Session") as session:
        with pytest.raises(ValueError, match="loopback"):
            main()
        session.assert_not_called()


@pytest.mark.parametrize("filename,option,expected_alias", [
    ("consumer-shared.key", [], "consumer-shared"),
    ("consumer-shared-iq.key", [], "consumer-shared-iq"),
    ("consumer-shared-iq.key", ["--key-alias", "explicit-iq-upgrade"], "explicit-iq-upgrade"),
])
def test_new_output_filename_or_explicit_alias_preserves_restricted_grants(
        tmp_path, monkeypatch, filename, option, expected_alias):
    monkeypatch.setattr("sys.argv", [
        "issue", "--certificate", "unused", "--output", str(tmp_path / filename), *option,
    ])
    monkeypatch.setenv("LITELLM_ADMIN_KEY", "sk-admin-test-only")
    agents = [{"agent_name": name, "agent_id": name + "-id"} for name in ("hosted", "prompt")]
    servers = [{"server_name": "blob", "server_id": "blob-id"},
               {"server_name": "foundry_iq", "server_id": "foundry-iq"}]
    with patch("lifecycle.issue_consumer_key.LoopbackTLS"), \
         patch("lifecycle.issue_consumer_key.requests.Session") as factory:
        session = factory.return_value.__enter__.return_value
        session.get.side_effect = [
            Mock(json=Mock(return_value=agents)), Mock(json=Mock(return_value=servers)),
        ]
        session.post.return_value = Mock(json=Mock(return_value={}))
        with pytest.raises(RuntimeError, match="did not return a consumer key"):
            main()
        session.post.assert_called_once()
        assert session.post.call_args.kwargs["json"] == {
            "key_alias": expected_alias,
            "models": ["enterprise-chat", "hosted-agent-responses", "prompt-agent-responses"],
            "object_permission": {
                "agents": ["hosted-id", "prompt-id"],
                "mcp_servers": ["blob-id", "foundry-iq"],
            },
        }
        assert not (tmp_path / filename).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows credential-file ACL regression")
def test_failed_key_file_protection_revokes_only_newly_issued_key(tmp_path, monkeypatch, capsys):
    output = tmp_path / "consumer.key"
    monkeypatch.setattr("sys.argv", [
        "issue", "--admin-url", "https://localhost:5440", "--certificate", "unused",
        "--output", str(output),
    ])
    monkeypatch.setenv("LITELLM_ADMIN_KEY", "sk-admin-test-only")
    agents = Mock(json=Mock(return_value=[
        {"agent_name": "hosted", "agent_id": "hosted-id"},
        {"agent_name": "prompt", "agent_id": "prompt-id"},
    ]))
    mcp = Mock(json=Mock(return_value=[
        {"server_name": "blob", "server_id": "blob-id"},
        {"server_name": "foundry_iq", "server_id": "foundry-iq"},
    ]))
    issued = Mock(json=Mock(return_value={"key": "sk-consumer-test-only"}))
    with patch("lifecycle.issue_consumer_key.LoopbackTLS"), \
         patch("lifecycle.issue_consumer_key.requests.Session") as factory, \
         patch("lifecycle.issue_consumer_key.subprocess.run", return_value=Mock(returncode=1)):
        session = factory.return_value.__enter__.return_value
        session.get.side_effect = [agents, mcp]
        session.post.side_effect = [issued, Mock()]
        with pytest.raises(RuntimeError, match="revoked"):
            main()
        assert session.post.call_args_list[0].kwargs["json"]["object_permission"] == {
            "agents": ["hosted-id", "prompt-id"],
            "mcp_servers": ["blob-id", "foundry-iq"],
        }
        assert session.post.call_args.args[0].endswith("/key/delete")
        assert session.post.call_args.kwargs["json"] == {"keys": ["sk-consumer-test-only"]}
        assert not output.exists()
    text = capsys.readouterr().out
    assert "sk-admin-test-only" not in text and "sk-consumer-test-only" not in text


@pytest.mark.parametrize("include_workiq", [False, True])
def test_workiq_grant_is_explicit_and_never_implicit(tmp_path, monkeypatch, include_workiq):
    monkeypatch.setattr("sys.argv", [
        "issue", "--certificate", "unused", "--output", str(tmp_path / "workiq.key"),
        *(["--include-workiq"] if include_workiq else []),
    ])
    monkeypatch.setenv("LITELLM_ADMIN_KEY", "sk-admin-test-only")
    agents = [{"agent_name": name, "agent_id": name + "-id"} for name in ("hosted", "prompt")]
    servers = [{"server_name": "blob", "server_id": "blob-id"},
               {"server_name": "foundry_iq", "server_id": "foundry-iq"},
               {"server_name": "workiq", "server_id": "workiq"}]
    with patch("lifecycle.issue_consumer_key.LoopbackTLS"), \
         patch("lifecycle.issue_consumer_key.requests.Session") as factory:
        session = factory.return_value.__enter__.return_value
        session.get.side_effect = [Mock(json=Mock(return_value=agents)), Mock(json=Mock(return_value=servers))]
        session.post.return_value = Mock(json=Mock(return_value={}))
        with pytest.raises(RuntimeError, match="did not return a consumer key"):
            main()
        granted = session.post.call_args.kwargs["json"]["object_permission"]["mcp_servers"]
        assert granted == ["blob-id", "foundry-iq"] + (["workiq"] if include_workiq else [])


def test_model_tool_demo_mode_never_grants_agent_models_or_queries_agent_registry(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", [
        "issue", "--certificate", "unused", "--output", str(tmp_path / "demo.key"),
        "--include-workiq", "--models-and-tools-only",
    ])
    monkeypatch.setenv("LITELLM_ADMIN_KEY", "sk-admin-test-only")
    servers = [{"server_name": "blob", "server_id": "blob-id"},
               {"server_name": "foundry_iq", "server_id": "foundry-iq"},
               {"server_name": "workiq", "server_id": "workiq"}]
    with patch("lifecycle.issue_consumer_key.LoopbackTLS"), \
         patch("lifecycle.issue_consumer_key.requests.Session") as factory:
        session = factory.return_value.__enter__.return_value
        session.get.return_value = Mock(json=Mock(return_value=servers))
        session.post.return_value = Mock(json=Mock(return_value={}))
        with pytest.raises(RuntimeError, match="did not return a consumer key"):
            main()
        session.get.assert_called_once()
        assert session.get.call_args.args[0].endswith("/v1/mcp/server")
        assert session.post.call_args.kwargs["json"] == {
            "key_alias": "demo", "models": ["enterprise-chat"],
            "object_permission": {"agents": [], "mcp_servers": ["blob-id", "foundry-iq", "workiq"]},
            "allowed_routes": ["/v1/chat/completions", "/chat/completions", "mcp_routes"],
        }
