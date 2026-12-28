import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def consumer(monkeypatch):
    path = Path(__file__).parents[1] / "examples" / "query_inference_logs.py"
    spec = importlib.util.spec_from_file_location("query_inference_logs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("LITELLM_ADMIN_URL", "https://operator.example/private")
    monkeypatch.setenv("LITELLM_LOG_QUERY_KEY", "operator-secret")
    session = Mock()
    session.__enter__ = Mock(return_value=session)
    session.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(module.requests, "Session", lambda: session)
    return module, session


def row(index, outcome="success", **audit):
    return {
        "request_id": f"native-{index}", "startTime": "2026-12-01T12:00:00",
        "status": "success", "api_key": "SECRET-HASH", "user": "secret@example.com",
        "metadata": {"spend_logs_metadata": {"gateway_audit": {
            "provider_outcome": outcome, "litellm_call_id": f"native-{index}",
            "caller": {"key_alias": "team-safe", "user_id": "secret@example.com"},
            **audit,
        }}},
    }


def response(rows, total=None, capped=False, status=200):
    result = Mock(status_code=status)
    result.json.return_value = {"data": rows, "total": len(rows) if total is None else total, "total_is_capped": capped}
    return result


ARGS = ["--start", "2026-12-01T00:00:00Z", "--end", "2026-12-02T00:00:00Z", "--summary"]


def test_multiple_pages_exact_counts_no_native_success_filter(consumer, capsys):
    module, session = consumer
    session.get.side_effect = [
        response([row(i) for i in range(1000)], total=1001),
        response([row(1000, "completion_filtered")], total=1001),
    ]
    module.main(ARGS)
    result = json.loads(capsys.readouterr().out)
    assert result["counts_by_outcome"]["success"] == 1000
    assert result["counts_by_outcome"]["completion_filtered"] == 1
    assert result["selected_native_log_rows"] == 1001
    assert result["counts_by_authenticated_key_alias"] == {"team-safe": 1001}
    assert session.get.call_args.kwargs["params"]["page"] == 2
    for call in session.get.call_args_list:
        assert call.args == ("https://operator.example/private/spend/logs/v2",)
        assert call.kwargs["allow_redirects"] is False
        assert call.kwargs["verify"] is True
        assert "status_filter" not in call.kwargs["params"]
        assert call.kwargs["headers"] == {"Authorization": "Bearer operator-secret"}


@pytest.mark.parametrize("kind", ["bound", "short", "duplicate", "changed"])
def test_incomplete_queries_never_emit_summary(consumer, capsys, kind):
    module, session = consumer
    first = [row(i) for i in range(1000)]
    pages = {
        "bound": [response(first, total=1001)],
        "short": [response([row(1)], total=2)],
        "duplicate": [response(first, total=1001), response([row(0)], total=1001)],
        "changed": [response(first, total=1001), response([row(1000)], total=1002)],
    }
    session.get.side_effect = pages[kind]
    with pytest.raises(RuntimeError, match="Incomplete"):
        module.main(ARGS + (["--max-pages", "1"] if kind == "bound" else []))
    assert capsys.readouterr().out == ""


def test_capped_total_pages_until_short_page_not_advertised_total(consumer, capsys):
    module, session = consumer
    session.get.side_effect = [
        response([row(i) for i in range(1000)], total=1000, capped=True),
        response([row(1000)], total=1000, capped=True),
    ]
    module.main(ARGS)
    result = json.loads(capsys.readouterr().out)
    assert result["total_matching_records"] == 1001
    assert result["unique_logical_calls"] == 1001
    assert session.get.call_count == 2


def test_capped_full_page_at_bound_is_incomplete(consumer, capsys):
    module, session = consumer
    session.get.return_value = response([row(i) for i in range(1000)], total=1000, capped=True)
    with pytest.raises(RuntimeError, match="max-pages"):
        module.main(ARGS + ["--max-pages", "1"])
    assert not capsys.readouterr().out


def test_record_counts_do_not_pretend_retry_rows_are_unique_calls(consumer, capsys):
    module, session = consumer
    session.get.return_value = response([row(1, "error", litellm_call_id="logical"),
                                        row(2, litellm_call_id="logical")])
    module.main(ARGS)
    result = json.loads(capsys.readouterr().out)
    assert result["total_matching_records"] == 2
    assert result["unique_logical_calls"] == 1
    assert result["counts_by_outcome"]["error"] == 1
    assert result["counts_by_outcome"]["success"] == 1


def test_query_preserves_named_provider_ids_without_unknown_placeholders(consumer, capsys):
    module, session = consumer
    session.get.return_value = response([row(1, backend_request_ids=[
        {"apim-request-id": "azure-first", "request-id": "azure-second",
         "unrecognized-header": "not-an-id"},
        {"x-ms-request-id": "azure-third", "x-request-id": "not a valid ID"},
        {"x-request-id": "azure-fourth"},
        {"unrecognized-header": "not-an-id"},
    ])])
    module.main(ARGS)
    assert json.loads(capsys.readouterr().out)["rows"][0]["azure_request_ids"] == [
        {"apim-request-id": "azure-first", "request-id": "azure-second"},
        {"x-ms-request-id": "azure-third"},
        {"x-request-id": "azure-fourth"},
    ]


def test_missing_audit_unknown_filtered_200_and_secrets_never_output(consumer, capsys):
    module, session = consumer
    legacy = row(0)
    legacy["metadata"] = {"gateway_audit": {"provider_outcome": "success"}, "secret": "RAW-SECRET"}
    filtered = row(1, "completion_filtered",
                   content_filter={"completion": {"violence": {"filtered": True}}},
                   azure_content_filter_policy={"configured_policy_name": "configured-safe", "source": "deployment_config"})
    session.get.return_value = response([legacy, filtered])
    module.main(ARGS)
    text = capsys.readouterr().out
    result = json.loads(text)
    assert result["counts_by_outcome"]["success"] == 0
    assert result["counts_by_outcome"]["unknown"] == 1
    assert result["counts_by_outcome"]["completion_filtered"] == 1
    assert result["classification_coverage"] == {"classified_rows": 1, "unknown_rows": 1}
    assert result["rows"][1]["blocked_categories"] == ["violence"]
    assert result["rows"][1]["configured_policy"] == "configured-safe"
    for secret in ("SECRET-HASH", "RAW-SECRET", "secret@example.com", "operator-secret"):
        assert secret not in text


def test_blocked_400_innererror_filter_result_blocklists_and_shields(consumer, capsys):
    module, session = consumer
    blocked = row(1, "prompt_blocked", provider_status_code=400, content_filter={
        "content_filter_result": {
            "custom_blocklists": [
                {"id": "blocked-input-list", "filtered": True, "text": "PRIVATE PROMPT"},
                {"id": "unmatched-list", "filtered": False},
                {"id": "secret@example.com", "filtered": True},
            ],
            "indirect_attack": {"detected": True, "filtered": True},
            "jailbreak": {"detected": True, "filtered": False},
            "violence": {"filtered": True, "severity": "high"},
            "arbitrary-secret": {"filtered": True},
        },
    })
    session.get.return_value = response([blocked])
    module.main(ARGS)
    text = capsys.readouterr().out
    record = json.loads(text)["rows"][0]
    assert record["outcome"] == "prompt_blocked"
    assert record["blocked_categories"] == ["indirect_attack", "violence"]
    assert record["matched_blocklists"] == ["blocked-input-list"]
    assert record["shield_detections"] == [
        {"category": "indirect_attack", "detected": True, "filtered": True},
        {"category": "jailbreak", "detected": True, "filtered": False},
    ]
    for secret in ("PRIVATE PROMPT", "unmatched-list", "secret@example.com", "arbitrary-secret"):
        assert secret not in text


@pytest.mark.parametrize("wrapper", ["completion", "content_filter_result", "content_filter_results", "prompt_filter_results"])
def test_all_explicit_provider_filter_locations(consumer, wrapper):
    module, _ = consumer
    flags = {"custom_blocklists": [{"id": "safe-rule", "filtered": True}],
             "indirect_attack": {"detected": True, "blocked": True}}
    value = [{"prompt_index": 0, "content_filter_results": flags}] if wrapper == "prompt_filter_results" else flags
    record = module.project(row(1, "prompt_blocked", content_filter={wrapper: value}))
    assert record["matched_blocklists"] == ["safe-rule"]
    assert record["blocked_categories"] == ["indirect_attack"]


def test_strict_local_window_and_exact_alias_outcome_filter(consumer, capsys):
    module, session = consumer
    before = row(0)
    before["startTime"] = "2026-12-01T11:59:59Z"
    session.get.return_value = response([before, row(1, "prompt_blocked"), row(2)])
    module.main(["--start", "2026-12-01T12:00:00Z", "--end", "2026-12-01T12:00:00Z",
                 "--key-alias", "team-safe", "--outcome", "prompt_blocked", "--summary"])
    result = json.loads(capsys.readouterr().out)
    assert result["native_rows_scanned"] == 3
    assert result["selected_native_log_rows"] == 1
    assert result["rows"][0]["native_request_id"] == "native-1"
    assert "key_alias" not in session.get.call_args.kwargs["params"]


@pytest.mark.parametrize("base", [
    "http://operator.example", "https://user:secret@operator.example",
    "https://operator.example?key=secret", "https://operator.example/#fragment",
    "https://operator.example/%2e%2e/other", "https://operator.example\\@evil.example",
    "https://operator.example//evil",
])
def test_auth_destination_guards_before_network(consumer, monkeypatch, base):
    module, session = consumer
    monkeypatch.setenv("LITELLM_ADMIN_URL", base)
    with pytest.raises(ValueError):
        module.main(ARGS)
    session.get.assert_not_called()


@pytest.mark.parametrize("status", [302, 401, 403, 500])
def test_http_errors_never_read_body_or_follow_redirects(consumer, status, capsys):
    module, session = consumer
    reply = response([], status=status)
    session.get.return_value = reply
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        module.main(ARGS)
    reply.json.assert_not_called()
    assert session.get.call_args.kwargs["allow_redirects"] is False
    assert not capsys.readouterr().out


def test_demo_header_private_ca_and_loopback_proxy_bypass(consumer, monkeypatch):
    module, session = consumer
    monkeypatch.setenv("LITELLM_ADMIN_URL", "https://127.0.0.1:444")
    monkeypatch.setenv("LITELLM_CA_CERTIFICATE", str(Path(__file__)))
    session.get.return_value = response([])
    module.main(ARGS + ["--key-header", "x-litellm-api-key"])
    assert session.trust_env is False
    assert session.get.call_args.kwargs["headers"] == {"x-litellm-api-key": "Bearer operator-secret"}
    assert session.get.call_args.kwargs["verify"] == str(Path(__file__))


def test_remote_proxy_environment_not_disabled(consumer):
    module, session = consumer
    session.trust_env = True
    session.get.return_value = response([])
    module.main(ARGS)
    assert session.trust_env is True


@pytest.mark.parametrize("date", ["2026-12-01", "2026-12-01T00:00:00", "2026-12-01T00:00:00+01:00"])
def test_explicit_utc_required(consumer, date):
    module, session = consumer
    with pytest.raises(ValueError, match="UTC"):
        module.main(["--start", date, "--end", "2026-12-02T00:00:00Z"])
    session.get.assert_not_called()
