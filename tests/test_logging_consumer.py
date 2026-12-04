import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest


def test_standalone_entrypoint_does_not_shadow_requests_logging_dependency():
    script = Path(__file__).parents[1] / "examples/inference_logging.py"
    result = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.fixture
def consumer(monkeypatch):
    spec = importlib.util.spec_from_file_location("logging_consumer", Path(__file__).parents[1] / "examples/inference_logging.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("GATEWAY_ENDPOINT", "https://gateway.example/ai-shared-service")
    monkeypatch.setenv("GATEWAY_ACCESS_TOKEN", "caller-not-for-logs")
    monkeypatch.setenv("LITELLM_VIRTUAL_KEY", "consumer-not-for-logs")
    response = Mock(status_code=200, headers={"x-gateway-request-id": "d11461a1-82e8-407e-9472-6b13bb2bb573"})
    session = Mock()
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    session.post.return_value = response
    monkeypatch.setattr(module.requests, "Session", lambda: session)
    return module, session, response


def test_filtered_200_is_not_reported_as_ordinary_success(consumer, tmp_path, capsys):
    module, session, response = consumer
    response.json.return_value = {"choices": [{"finish_reason": "content_filter"}]}
    output = tmp_path / "receipt.json"
    module.main(["--case", "completion-filter", "--output", str(output)])
    receipt = json.loads(output.read_text())
    assert receipt["status_code"] == 200 and receipt["finish_reasons"] == ["content_filter"]
    sent = session.post.call_args.kwargs
    assert "AUDIT_COMPLETION_BLOCK_20261204" in sent["json"]["messages"][0]["content"]
    assert sent["allow_redirects"] is False
    visible = output.read_text() + capsys.readouterr().out
    assert "caller-not-for-logs" not in visible and "consumer-not-for-logs" not in visible


def test_prompt_block_requires_real_error_not_http_status_alone(consumer):
    module, _, response = consumer
    response.status_code = 400
    response.json.return_value = {"error": {"code": "invalid_request_error"}}
    with pytest.raises(RuntimeError, match="real Azure prompt-block"):
        module.main(["--case", "prompt-block"])
    response.json.return_value = {"error": {"code": "content_filter"}}
    module.main(["--case", "prompt-block"])
    response.json.return_value = {"error": {
        "code": "400", "provider_specific_fields": {
            "innererror": {"code": "ResponsibleAIPolicyViolation"},
        },
    }}
    module.main(["--case", "prompt-block"])


def test_stream_checks_terminal_marker_and_not_only_headers(consumer):
    module, _, response = consumer
    response.iter_lines.return_value = [
        'data: {"choices":[{"delta":{"content":"AUDIT_STREAM_OK"},"finish_reason":null}]}',
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]
    module.main(["--case", "stream"])
    response.iter_lines.return_value = [
        'data: {"choices":[{"delta":{"content":"WRONG"},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]
    with pytest.raises(RuntimeError, match="actual stream"):
        module.main(["--case", "stream"])


def test_direct_model_responses_requires_completed_assistant_output(consumer):
    module, session, response = consumer
    response.json.return_value = {
        "status": "completed", "error": None,
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "AUDIT_SAFE_OK"}]}],
    }
    module.main(["--protocol", "responses"])
    assert session.post.call_args.args[0].endswith("/v1/responses")
    assert session.post.call_args.kwargs["json"]["input"] == "Reply exactly AUDIT_SAFE_OK"
    response.json.return_value["status"] = "incomplete"
    with pytest.raises(RuntimeError, match="direct-model Responses"):
        module.main(["--protocol", "responses"])


def test_responses_stream_needs_successful_terminal_event(consumer):
    module, _, response = consumer
    response.iter_lines.return_value = [
        'data: {"type":"response.output_text.delta","delta":"AUDIT_STREAM_OK"}',
        'data: {"type":"response.completed","response":{"status":"completed"}}',
    ]
    module.main(["--protocol", "responses", "--case", "stream"])
    response.iter_lines.return_value = [
        'data: {"type":"response.output_text.delta","delta":"AUDIT_STREAM_OK"}',
        'data: {"type":"response.incomplete","response":{"status":"incomplete"}}',
    ]
    with pytest.raises(RuntimeError, match="failed or was incomplete"):
        module.main(["--protocol", "responses", "--case", "stream"])
