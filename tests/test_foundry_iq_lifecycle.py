import copy
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from lifecycle.foundry_iq import (
    REMOTE_HTTP,
    PrivateOperator,
    contains_configuration,
    definitions,
    parse_mcp,
    provision,
)


DATA = {
    "knowledge_index": "demo-knowledge",
    "knowledge_source": "demo-blob-source",
    "knowledge_base": "demo-knowledge",
    "knowledge_container": "knowledge-data",
    "blob_account_id": "/subscriptions/demo/storageAccounts/blob",
    "blob_account_url": "https://demo.blob.core.windows.net/",
    "foundry_iq_mcp_url": "https://demo.search.windows.net/knowledgebases/demo-knowledge/mcp?api-version=2025-11-01-preview",
}


class Operator:
    def __init__(self):
        self.resources = {}
        self.writes = []
        self.runs = 0
        self.approved = False

    def approve_blob_link(self):
        self.approved = True

    def request(self, method, url, **kwargs):
        assert self.approved
        self.writes.append(url)

    def search(self, method, path, body=None, missing=False):
        if path.endswith("/docs/$count"):
            return 2
        if path.endswith("/run"):
            self.runs += 1
            return {}
        if path.endswith("/status"):
            return {"lastResult": {"status": "success", "itemsFailed": 0,
                                   "itemsProcessed": 2, "startTime": str(self.runs)}}
        if method == "PUT":
            self.resources[path] = copy.deepcopy(body)
            return {}
        return self.resources.get(path)

    def mcp(self, method, params=None, **kwargs):
        if method == "tools/list":
            return {"tools": [{"name": "knowledge_base_retrieve",
                               "inputSchema": {"properties": {"queries": {"type": "array", "items": {"type": "string"}}}}}]}, None
        if method == "tools/call":
            assert params["arguments"] == {
                "queries": ["Orion deployment rollback window and recovery verification code"]
            }
            return {"content": [{"type": "text", "text": json.dumps([{
                "ref_id": 0, "title": "orion-runbook.txt",
                "content": "ORION-742 rollback window 17 minutes",
                "url": "https://demo.blob.core.windows.net/knowledge-data/orion-runbook.txt",
            }])}]}, None
        return {}, None


def test_native_private_pipeline_and_idempotent_second_run():
    operator = Operator()
    documents = {"orion-runbook.txt": b"ORION-742 rollback 17 minutes"}
    first = provision(operator, DATA, documents)
    assert first["source_changed"]
    assert len(operator.writes) == 1
    assert len(operator.resources) == 5
    second = provision(operator, DATA, documents)
    assert not second["source_changed"]
    assert not second["configuration_changed"]
    assert len(operator.writes) == 1
    assert operator.runs == 0
    indexer = operator.resources["indexers/demo-knowledge-blob"]
    assert indexer["parameters"]["configuration"]["executionEnvironment"] == "private"
    assert operator.resources["knowledgebases/demo-knowledge"]["outputMode"] == "extractiveData"
    assert "models" not in operator.resources["knowledgebases/demo-knowledge"]


def test_changed_blob_content_runs_real_indexer():
    operator = Operator()
    provision(operator, DATA, {"orion-runbook.txt": b"first"})
    provision(operator, DATA, {"orion-runbook.txt": b"second"})
    assert operator.runs == 1
    assert len(operator.writes) == 2


def test_indexer_failure_prevents_readiness():
    operator = Operator()
    original = operator.search

    def search(method, path, *args, **kwargs):
        if path.endswith("/status"):
            return {"lastResult": {"status": "persistentFailure", "errorMessage": "Blob denied"}}
        return original(method, path, *args, **kwargs)

    operator.search = search
    with pytest.raises(RuntimeError, match="Blob denied"):
        provision(operator, DATA, {"orion-runbook.txt": b"demo"})


def test_server_defaults_do_not_hide_managed_configuration_drift():
    desired = definitions(DATA, "hash")["knowledgesources/demo-blob-source"]
    actual = copy.deepcopy(desired)
    actual["@odata.etag"] = "server-generated"
    assert contains_configuration(actual, desired)
    actual["searchIndexParameters"]["searchIndexName"] = "other"
    assert not contains_configuration(actual, desired)


@pytest.mark.parametrize("body", [
    '{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}',
    'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n\n',
])
def test_native_mcp_json_and_sse(body):
    assert parse_mcp(body)["result"] == {"tools": []}


def test_unindexed_or_uncited_content_cannot_report_ready():
    operator = Operator()
    original = operator.mcp

    def mcp(method, *args, **kwargs):
        if method == "tools/call":
            return {"content": [{"text": "ORION-742 rollback window 17 minutes"}]}, None
        return original(method, *args, **kwargs)

    operator.mcp = mcp
    with pytest.raises(RuntimeError, match="source reference"):
        provision(operator, DATA, {"orion-runbook.txt": b"demo"})


def test_private_hop_does_not_follow_redirect_or_forward_bearer():
    requests = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization")))
            self.send_response(302 if self.path == "/initial" else 200)
            self.send_header("Location", "/capture")
            self.end_headers()

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Redirect) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            response = subprocess.run(
                [sys.executable, "-c", REMOTE_HTTP],
                input=json.dumps({
                    "url": f"http://127.0.0.1:{server.server_port}/initial",
                    "method": "GET", "body": None,
                    "headers": {"Authorization": "Bearer synthetic-test-token"},
                }),
                text=True, capture_output=True, check=True, timeout=10,
            )
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert json.loads(response.stdout)["status"] == 302
    assert requests == [("/initial", "Bearer synthetic-test-token")]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_private_operator_rejects_all_redirects(monkeypatch, status):
    operator = PrivateOperator.__new__(PrivateOperator)
    operator.data = {"search_endpoint": "https://demo.search.windows.net"}
    operator.allowed_hosts = {"demo.search.windows.net"}
    operator.command = ["synthetic-kubectl"]
    operator.token = lambda scope: "synthetic-test-token"
    calls = []

    def run(command, **kwargs):
        calls.append(json.loads(kwargs["input"]))
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({
                "status": status, "body": "", "headers": {"Location": "https://other.invalid/capture"},
            }),
        )

    monkeypatch.setattr("lifecycle.foundry_iq.subprocess.run", run)
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        operator.request("GET", "https://demo.search.windows.net/indexes")
    assert len(calls) == 1
    assert calls[0]["url"] == "https://demo.search.windows.net/indexes"
