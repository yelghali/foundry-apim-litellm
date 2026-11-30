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
    mcp = Mock(json=Mock(return_value=[{"server_name": "blob", "server_id": "blob-id"}]))
    issued = Mock(json=Mock(return_value={"key": "sk-consumer-test-only"}))
    with patch("lifecycle.issue_consumer_key.LoopbackTLS"), \
         patch("lifecycle.issue_consumer_key.requests.Session") as factory, \
         patch("lifecycle.issue_consumer_key.subprocess.run", return_value=Mock(returncode=1)):
        session = factory.return_value.__enter__.return_value
        session.get.side_effect = [agents, mcp]
        session.post.side_effect = [issued, Mock()]
        with pytest.raises(RuntimeError, match="revoked"):
            main()
        assert session.post.call_args.args[0].endswith("/key/delete")
        assert session.post.call_args.kwargs["json"] == {"keys": ["sk-consumer-test-only"]}
        assert not output.exists()
    text = capsys.readouterr().out
    assert "sk-admin-test-only" not in text and "sk-consumer-test-only" not in text
