import importlib.util
import json
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest

from lifecycle import workiq

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("workiq_consumer", ROOT / "examples" / "workiq.py")
consumer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(consumer)
TENANT = "00000000-0000-0000-0000-000000000001"


def replies(answer=None):
    return iter([
        ({}, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26"}})),
        ({}, ""),
        ({}, json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{
            "name": "workiq-ask", "inputSchema": {
                "type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"],
            },
        }]}})),
        ({}, json.dumps({"jsonrpc": "2.0", "id": 3, "result": answer or {
            "structuredContent": {"answer": "The verification value is BLUE-918."},
        }})),
    ])


def test_consumer_separates_all_three_credentials_and_checks_known_answer(monkeypatch, capsys):
    env = {"GATEWAY_ENDPOINT": "https://gateway/ai", "GATEWAY_ACCESS_TOKEN": "gateway-proof",
           "LITELLM_VIRTUAL_KEY": "sk-consumer", "WORKIQ_ACCESS_TOKEN": "workiq-proof",
           "WORKIQ_QUESTION": "Ask Copilot for the verification value in my test document.",
           "WORKIQ_EXPECTED_TEXT": "BLUE-918"}
    monkeypatch.setattr(consumer, "post", Mock(side_effect=lambda *args: next(sequence)))
    sequence = replies()
    with patch.dict(consumer.os.environ, env, clear=True), patch.object(consumer.requests, "Session") as factory:
        consumer.main()
    for call in consumer.post.call_args_list:
        assert call.args[2]["Authorization"] == "Bearer gateway-proof"
        assert call.args[2]["x-litellm-api-key"] == "Bearer sk-consumer"
        assert call.args[2]["x-mcp-workiq-authorization"] == "Bearer workiq-proof"
    assert consumer.post.call_args.args[3]["params"] == {
        "name": "workiq-ask", "arguments": {"question": env["WORKIQ_QUESTION"]},
    }
    assert factory.return_value.__enter__.return_value.trust_env is False
    output = capsys.readouterr().out
    assert "PASS WorkIQ" in output
    for secret in (*env.values(), "The verification value is BLUE-918."):
        assert secret not in output


@pytest.mark.parametrize("result", [
    {"isError": True, "content": [{"type": "text", "text": "BLUE-918"}]},
    {"structuredContent": {"answer": "Access denied"}},
    {"content": []},
    {"structuredContent": {"answer": "Wrong answer"}, "metadata": {"echo": "BLUE-918"}},
])
def test_consumer_rejects_errors_empty_and_wrong_answers(monkeypatch, result):
    sequence = replies(result)
    monkeypatch.setattr(consumer, "post", lambda *args: next(sequence))
    with pytest.raises(RuntimeError):
        consumer.ask(Mock(), "https://gateway", {}, "Read test document", "BLUE-918")


def test_echo_question_is_rejected_before_credentials_are_sent(monkeypatch):
    env = {"GATEWAY_ENDPOINT": "https://gateway", "GATEWAY_ACCESS_TOKEN": "gateway",
           "LITELLM_VIRTUAL_KEY": "key", "WORKIQ_ACCESS_TOKEN": "user",
           "WORKIQ_QUESTION": "Say BLUE-918", "WORKIQ_EXPECTED_TEXT": "BLUE-918"}
    with patch.dict(consumer.os.environ, env, clear=True), patch.object(consumer.requests, "Session") as session:
        with pytest.raises(ValueError, match="echo"):
            consumer.main()
        session.assert_not_called()


@pytest.mark.parametrize("url", [
    "http://gateway", "https://user:password@gateway", "https://gateway?token=x", "https://gateway#x",
])
def test_unsafe_gateway_is_rejected(url):
    with pytest.raises(ValueError):
        consumer.gateway_url(url)


def test_http_denial_and_redirects_do_not_become_success_or_leak_upstream_body():
    for status in (301, 401, 403, 500):
        session = MagicMock()
        session.post.return_value.__enter__.return_value.status_code = status
        with pytest.raises(RuntimeError, match=f"HTTP {status}"):
            consumer.post(session, "https://gateway", {}, {})
        assert session.post.call_args.args[0] == "https://gateway/workiq/mcp"
        assert session.post.call_args.kwargs["allow_redirects"] is False


def test_oauth_uses_official_public_client_and_encrypted_cache(tmp_path):
    cache = tmp_path / "cache.bin"
    with patch.object(workiq, "encrypted_token_cache") as encrypted, \
         patch.object(workiq.msal, "PublicClientApplication") as factory:
        factory.return_value.acquire_token_interactive.return_value = {"access_token": "private-token"}
        assert workiq.user_token(TENANT, str(cache), login=True) == "private-token"
        encrypted.assert_called_once_with(str(cache))
        assert factory.call_args.args == (workiq.CLIENT_ID,)
        assert factory.call_args.kwargs["authority"] == "https://login.microsoftonline.com/" + TENANT
        factory.return_value.acquire_token_interactive.assert_called_once_with(
            scopes=[workiq.SCOPE], port=12798, timeout=120)


def test_oauth_does_not_invent_identity_or_fall_back_to_cli_token(tmp_path):
    cache = tmp_path / "cache.bin"
    with pytest.raises(workiq.WorkIQError, match="cache is missing"):
        workiq.user_token(TENANT, str(cache))
    cache.touch()
    with patch.object(workiq, "encrypted_token_cache"), \
         patch.object(workiq.msal, "PublicClientApplication") as factory:
        factory.return_value.get_accounts.return_value = [{"id": "one"}, {"id": "two"}]
        with pytest.raises(workiq.WorkIQError, match="exactly one"):
            workiq.user_token(TENANT, str(cache))
        factory.return_value.acquire_token_silent.assert_not_called()
        factory.return_value.get_accounts.return_value = [{"id": "one"}]
        factory.return_value.acquire_token_silent.return_value = {
            "error_codes": [65001], "error_description": "private user information",
        }
        with pytest.raises(workiq.WorkIQError, match="AADSTS 65001") as error:
            workiq.user_token(TENANT, str(cache))
        assert "private user information" not in str(error.value)
        factory.return_value.acquire_token_silent.return_value = {
            "error": "invalid_client",
            "error_description": "AADSTS650052: resource missing for private@example.invalid",
        }
        with pytest.raises(workiq.WorkIQError, match="AADSTS 650052") as error:
            workiq.user_token(TENANT, str(cache))
        assert "private@" not in str(error.value)
