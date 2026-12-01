import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import yaml

from lifecycle.issue_consumer_key import main


ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("foundry_iq_example", ROOT / "examples" / "foundry_iq.py")
example = importlib.util.module_from_spec(spec)
spec.loader.exec_module(example)


@pytest.mark.parametrize("config", [
    "platform/base/litellm-config.yaml",
    "platform/overlays/delegated-user/litellm-config.yaml",
    "lifecycle/registration/components/service/litellm-config.yaml",
    "lifecycle/registration/components/delegated/litellm-config.yaml",
])
def test_iq_is_required_in_every_native_registry_without_changing_blob_obo(config):
    value = yaml.safe_load((ROOT / config).read_text())
    iq = value["mcp_servers"]["foundry_iq"]
    assert iq == {"alias": "iq", "server_id": "foundry-iq",
                  "mcp_info": {"server_name": "foundry-iq"}, "url": "os.environ/FOUNDRY_IQ_MCP_URL",
                  "transport": "http", "allow_all_keys": False}
    if "delegated" in config:
        assert value["mcp_servers"]["blob"]["auth_type"] == "oauth2_token_exchange"
        assert "auth_type" not in iq


@pytest.mark.parametrize("servers", [
    [{"server_name": "blob", "server_id": "blob-id"}],
    [{"server_name": "foundry_iq", "server_id": "foundry-iq"}],
    [{"server_name": "blob", "server_id": "blob-id"},
     {"server_name": "foundry_iq", "server_id": "foundry-iq"},
     {"server_name": "foundry_iq", "server_id": "iq-duplicate"}],
])
def test_issuer_requires_exactly_one_blob_and_iq_before_creating_key(monkeypatch, servers):
    monkeypatch.setattr("sys.argv", [
        "issue", "--certificate", "unused", "--output", str(ROOT / ".local" / "test-iq-key-not-created"),
    ])
    monkeypatch.setenv("LITELLM_ADMIN_KEY", "sk-test-only")
    agents = [{"agent_name": name, "agent_id": name} for name in ("hosted", "prompt")]
    with patch("lifecycle.issue_consumer_key.LoopbackTLS"), \
         patch("lifecycle.issue_consumer_key.requests.Session") as factory:
        session = factory.return_value.__enter__.return_value
        session.get.side_effect = [
            Mock(json=Mock(return_value=agents)), Mock(json=Mock(return_value=servers)),
        ]
        with pytest.raises(RuntimeError, match="MCP server"):
            main()
        session.post.assert_not_called()


def test_rpc_sse_requires_one_matching_id_and_enforces_size_limit():
    valid = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": []}})
    headers = {"Content-Type": "text/event-stream"}
    assert example.rpc_result(headers, "data: " + valid + "\n\n", 2) == {"tools": []}
    for text in ("data: " + valid + "\n\ndata: " + valid + "\n\n",
                 "data: " + valid.replace('"id": 2', '"id": 3') + "\n\n"):
        with pytest.raises(RuntimeError, match="ID"):
            example.rpc_result(headers, text, 2)
    with pytest.raises(RuntimeError, match="size limit"):
        example.rpc_result({}, "x" * (example.MAX_BYTES + 1), 2)


def grounding():
    return [{"ref_id": 0, "title": "orion-runbook.txt",
             "url": "https://demo.blob.core.windows.net/knowledge-data/orion-runbook.txt",
             "content": "ORION-742 rollback window: 17 minutes."}]


def tool_result(chunks):
    return {"content": [
        {"type": "text", "text": json.dumps(chunks)},
        {"type": "text", "text": json.dumps({
            "kind": "reference", "ref_id": 0, "uri": "mcp://searchindex/orion",
            "sourceData": {"title": "orion-runbook.txt",
                           "url": "https://demo.blob.core.windows.net/knowledge-data/orion-runbook.txt"},
        })},
    ]}


def test_retrieval_requires_indexed_fact_and_source_not_model_memory():
    payload = grounding()
    result = tool_result(payload)
    assert "17 minutes" in example.verify_grounding(result)
    for missing in ("content", "ref_id"):
        invalid = [dict(payload[0])]
        invalid[0].pop(missing)
        with pytest.raises(RuntimeError):
            example.verify_grounding(tool_result(invalid))
    with pytest.raises(RuntimeError, match="source reference"):
        example.verify_grounding({"content": result["content"][:1]})
    payload[0]["content"] = "ORION-742 rollback window unknown."
    with pytest.raises(RuntimeError, match="indexed Orion fact"):
        example.verify_grounding(tool_result(payload))


def test_repeated_tool_cursor_is_bounded(monkeypatch):
    replies = iter([
        ({}, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26"}})),
        ({}, ""),
        ({}, json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": [], "nextCursor": "again"}})),
        ({}, json.dumps({"jsonrpc": "2.0", "id": 3, "result": {"tools": [], "nextCursor": "again"}})),
    ])
    monkeypatch.setattr(example, "post", lambda *args: next(replies))
    with pytest.raises(RuntimeError, match="pagination cursor"):
        example.retrieve(Mock(), "https://gateway", {})


def test_native_tool_uses_advertised_queries_array_and_negotiated_protocol(monkeypatch):
    schema = {"type": "object", "properties": {
        "queries": {"type": "array", "items": {"type": "string"}},
    }, "required": ["queries"], "additionalProperties": False}
    calls = []

    def post(session, endpoint, path, headers, body):
        calls.append((path, dict(headers), body))
        method = body.get("method")
        if body.get("model") == "enterprise-chat":
            return {}, json.dumps({"choices": [{"message": {
                "role": "assistant", "content": "ORION-742: 17 minutes (orion-runbook.txt).",
            }}]})
        if method == "notifications/initialized":
            return {}, ""
        result = {
            "initialize": {"protocolVersion": "2025-03-26"},
            "tools/list": {"tools": [{"name": "iq-knowledge_base_retrieve", "inputSchema": schema}]},
            "tools/call": tool_result(grounding()),
        }[method]
        return {"Mcp-Session-Id": "session-one"}, json.dumps({
            "jsonrpc": "2.0", "id": body["id"], "result": result,
        })

    monkeypatch.setattr(example, "post", post)
    auth = {"Authorization": "Bearer gateway-test", "x-litellm-api-key": "Bearer key-test"}
    context = example.retrieve(Mock(), "https://gateway", auth)
    assert "17 minutes" in context and "orion-runbook.txt" in context
    assert [call[2]["method"] for call in calls] == [
        "initialize", "notifications/initialized", "tools/list", "tools/call",
    ]
    assert all(call[0] == "/iq/mcp" for call in calls)
    assert calls[-1][1]["MCP-Protocol-Version"] == "2025-03-26"
    assert calls[-1][1]["Mcp-Session-Id"] == "session-one"
    assert calls[-1][2]["params"] == {
        "name": "iq-knowledge_base_retrieve",
        "arguments": {"queries": ["Orion deployment rollback window and recovery verification code"]},
    }
    assert auth == {"Authorization": "Bearer gateway-test", "x-litellm-api-key": "Bearer key-test"}
    example.answer(Mock(), "https://gateway", auth, context)
    assert calls[-1][0] == "/v1/chat/completions"
    assert calls[-1][1] == auth
    assert context in calls[-1][2]["messages"][-1]["content"]
    with pytest.raises(RuntimeError, match="schema changed"):
        example.retrieval_arguments({"type": "object", "required": ["query"],
                                     "properties": {"query": {"type": "string"}}})


@pytest.mark.parametrize("text", [
    "The Orion deployment rollback window is 17 minutes. "
    "Deployment evidence identifier: 0. Source filename: orion-runbook.txt",
    "ORION-742: 18 minutes (orion-runbook.txt).",
    "ORION-742: 17 minutes.",
])
def test_grounded_answer_rejects_citation_id_instead_of_code_wrong_fact_or_missing_source(monkeypatch, text):
    monkeypatch.setattr(example, "post", lambda *args: ({}, json.dumps({
        "choices": [{"message": {"role": "assistant", "content": text}}],
    })))
    with pytest.raises(RuntimeError, match="retrieved fact with its source"):
        example.answer(Mock(), "https://gateway", {}, "verified grounding")


@pytest.mark.parametrize("profile", ["shared-service", "dedicated-service", "delegated-user"])
def test_rendered_profiles_activate_iq_workload_auth_including_delegated(profile):
    kubectl = shutil.which("kubectl")
    if not kubectl:
        pytest.skip("Native Kustomize rendering requires kubectl")
    rendered = subprocess.run(
        [kubectl, "kustomize", str(ROOT / "platform" / "overlays" / profile)],
        check=True, capture_output=True, text=True,
    )
    deployment = next(doc for doc in yaml.safe_load_all(rendered.stdout)
                      if doc and doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "litellm")
    hooks = next(env["value"] for env in deployment["spec"]["template"]["spec"]["containers"][0]["env"]
                 if env["name"] == "LITELLM_WORKER_STARTUP_HOOKS")
    assert "mcp_workload:install" in hooks.split(",")
