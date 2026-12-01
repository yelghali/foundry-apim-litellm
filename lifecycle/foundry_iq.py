"""Provision the native Foundry IQ demo through the existing private AKS hop.

Run after Terraform and the FastMCP deployment. Operator credentials are passed
only over kubectl stdin, never stored in the pod or used as runtime credentials.
"""

import argparse
import base64
import hashlib
import json
import shutil
import subprocess
import time
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

from azure.identity import AzureCliCredential


REMOTE_HTTP = """
import base64,json,sys,urllib.request,urllib.error
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return None
opener=urllib.request.build_opener(NoRedirect)
p=json.load(sys.stdin)
r=urllib.request.Request(p["url"],data=base64.b64decode(p["body"]) if p["body"] is not None else None,headers=p["headers"],method=p["method"])
try:
    with opener.open(r,timeout=90) as s:
        result={"status":s.status,"body":s.read().decode(),"headers":dict(s.headers)}
except urllib.error.HTTPError as e:
    result={"status":e.code,"body":e.read().decode(),"headers":dict(e.headers)}
print(json.dumps(result))
"""


def definitions(data, fingerprint):
    """Return real Search REST resources, not a local retrieval implementation."""
    index = data["knowledge_index"]
    source = data["knowledge_source"]
    field = lambda name, **kw: {"name": name, "type": "Edm.String", **kw}
    return {
        f"datasources/{index}-blob": {
            "name": f"{index}-blob",
            "type": "azureblob",
            "description": f"Managed identity source: {data['blob_account_id']}",
            "credentials": {"connectionString": f"ResourceId={data['blob_account_id']};"},
            "container": {"name": data["knowledge_container"]},
        },
        f"indexes/{index}": {
            "name": index,
            "fields": [
                field("id", key=True, filterable=True),
                field("content", searchable=True),
                field("title", searchable=True),
                field("url"),
            ],
            "semantic": {"defaultConfiguration": "default", "configurations": [{
                "name": "default",
                "prioritizedFields": {
                    "titleField": {"fieldName": "title"},
                    "prioritizedContentFields": [{"fieldName": "content"}],
                    "prioritizedKeywordsFields": [],
                },
            }]},
        },
        f"indexers/{index}-blob": {
            "name": f"{index}-blob",
            "description": f"foundry-iq:{fingerprint}",
            "dataSourceName": f"{index}-blob",
            "targetIndexName": index,
            "parameters": {
                "maxFailedItems": 0,
                "maxFailedItemsPerBatch": 0,
                "configuration": {
                    "dataToExtract": "contentAndMetadata",
                    "parsingMode": "default",
                    "executionEnvironment": "private",
                },
            },
            "fieldMappings": [
                {"sourceFieldName": "metadata_storage_path", "targetFieldName": "id",
                 "mappingFunction": {"name": "base64Encode"}},
                {"sourceFieldName": "metadata_storage_name", "targetFieldName": "title"},
                {"sourceFieldName": "metadata_storage_path", "targetFieldName": "url"},
            ],
        },
        f"knowledgesources/{source}": {
            "name": source,
            "kind": "searchIndex",
            "description": "Private Blob documents indexed by the native Azure AI Search Blob indexer.",
            "searchIndexParameters": {
                "searchIndexName": index,
                "semanticConfigurationName": "default",
                "sourceDataFields": [{"name": n} for n in ("id", "content", "title", "url")],
            },
        },
        f"knowledgebases/{data['knowledge_base']}": {
            "name": data["knowledge_base"],
            "knowledgeSources": [{"name": source}],
            "retrievalReasoningEffort": {"kind": "minimal"},
            "outputMode": "extractiveData",
        },
    }


def contains_configuration(actual, desired):
    """Ignore server defaults while detecting changes to every managed property."""
    if isinstance(desired, dict):
        return isinstance(actual, dict) and all(
            k in actual and contains_configuration(actual[k], v) for k, v in desired.items()
        )
    if isinstance(desired, list):
        return isinstance(actual, list) and len(actual) == len(desired) and all(
            contains_configuration(a, b) for a, b in zip(actual, desired)
        )
    return actual == desired


def parse_mcp(response):
    """MCP streamable HTTP permits either JSON or SSE responses."""
    try:
        value = json.loads(response)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    for line in response.splitlines():
        if line.startswith("data:"):
            value = json.loads(line[5:].strip())
            if isinstance(value, dict) and ("result" in value or "error" in value):
                return value
    raise RuntimeError("The native MCP endpoint returned no JSON-RPC response.")


class PrivateOperator:
    def __init__(self, data, kubectl, kubeconfig, namespace, deployment):
        self.data = data
        self.credential = AzureCliCredential(subscription=data["subscription_id"], process_timeout=60)
        self.tokens = {}
        self.command = [
            kubectl, "--kubeconfig", str(kubeconfig), "-n", namespace,
            "exec", "-i", f"deployment/{deployment}", "--", "python", "-c", REMOTE_HTTP,
        ]
        self.allowed_hosts = {
            urlsplit(data["search_endpoint"]).hostname,
            urlsplit(data["blob_account_url"]).hostname,
        }

    def token(self, scope):
        access_token = self.tokens.get(scope)
        if access_token is None or access_token.expires_on <= time.time() + 300:
            access_token = self.credential.get_token(scope)
            self.tokens[scope] = access_token
        token = access_token.token
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if claims.get("tid") != self.data["tenant_id"]:
            raise RuntimeError("Azure CLI returned a token from a different tenant.")
        return token

    def request(self, method, url, *, body=None, raw=None, headers=None, missing=False):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in self.allowed_hosts or parsed.username:
            raise ValueError("Only this deployment's HTTPS Search and Blob endpoints are permitted.")
        scope = ("https://search.azure.com/.default" if
                 parsed.hostname == urlsplit(self.data["search_endpoint"]).hostname else
                 "https://storage.azure.com/.default")
        request_headers = {"Authorization": f"Bearer {self.token(scope)}",
                           "Content-Type": "application/json", **(headers or {})}
        encoded = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        request = {"method": method, "url": url, "headers": request_headers,
                   "body": base64.b64encode(encoded).decode() if encoded is not None else None}
        deadline = time.monotonic() + 180
        while True:
            result = subprocess.run(self.command, input=json.dumps(request), text=True,
                                    capture_output=True, timeout=120, check=False)
            if result.returncode:
                raise RuntimeError(f"Private AKS network hop failed: {result.stderr[-1200:]}")
            response = json.loads(result.stdout)
            if response["status"] not in (403, 429, 503) or time.monotonic() >= deadline:
                break
            time.sleep(10)
        if missing and response["status"] == 404:
            return None
        if not 200 <= response["status"] < 300:
            # HTTP error bodies contain service diagnostics, not the authorization header.
            raise RuntimeError(f"{method} {parsed.path}: HTTP {response['status']}: {response['body'][:1500]}")
        return response

    def search(self, method, path, body=None, missing=False):
        endpoint = self.data["search_endpoint"].rstrip("/")
        response = self.request(method, f"{endpoint}/{path}?api-version={self.data['search_api_version']}",
                                body=body, missing=missing)
        if response is None:
            return None
        return json.loads(response["body"]) if response["body"] else {}

    def approve_blob_link(self):
        """Approve only the exact Terraform-requested outbound Search connection."""
        import requests

        base = f"https://management.azure.com{self.data['blob_account_id']}/privateEndpointConnections"
        headers = {"Authorization": f"Bearer {self.token('https://management.azure.com/.default')}"}
        response = requests.get(f"{base}?api-version=2025-01-01", headers=headers, timeout=60)
        response.raise_for_status()
        expected = f"Foundry IQ blob indexer for {self.data['search_endpoint'].split('//')[1].split('.')[0]}"
        candidates = [
            c for c in response.json()["value"]
            if c["properties"]["privateLinkServiceConnectionState"].get("description") == expected
        ]
        for connection in candidates:
            state = connection["properties"]["privateLinkServiceConnectionState"]["status"]
            if state == "Approved":
                continue
            if state != "Pending":
                raise RuntimeError(f"The Search Blob shared private link is {state}; inspect Azure before retrying.")
            body = {"properties": {"privateLinkServiceConnectionState": {
                "status": "Approved", "description": expected}}}
            response = requests.put(
                f"https://management.azure.com{connection['id']}?api-version=2025-01-01",
                headers=headers, json=body, timeout=60,
            )
            response.raise_for_status()
        if not candidates:
            raise RuntimeError("Cannot find the Terraform-requested Search-to-Blob private link connection.")
        link = f"https://management.azure.com{self.data['search_id']}/sharedPrivateLinkResources/knowledge-blob?api-version=2025-05-01"
        deadline = time.monotonic() + 300
        while True:
            response = requests.get(link, headers=headers, timeout=60)
            response.raise_for_status()
            properties = response.json()["properties"]
            if properties.get("status") == "Approved" and properties.get("provisioningState") == "Succeeded":
                break
            if properties.get("status") in ("Rejected", "Disconnected") or time.monotonic() > deadline:
                raise RuntimeError(f"Search-to-Blob shared private link is not ready: {properties}")
            time.sleep(10)

    def mcp(self, method, params=None, request_id=1, session=None):
        headers = {"Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": "2025-03-26"}
        if session:
            headers["Mcp-Session-Id"] = session
        body = {"jsonrpc": "2.0", "method": method}
        if request_id is not None:
            body["id"] = request_id
        if params is not None:
            body["params"] = params
        response = self.request("POST", self.data["foundry_iq_mcp_url"], body=body, headers=headers)
        if request_id is None:
            return {}, session
        message = parse_mcp(response["body"])
        if "error" in message:
            raise RuntimeError(f"Native MCP {method} failed: {message['error']}")
        return message["result"], next(
            (v for k, v in response["headers"].items() if k.lower() == "mcp-session-id"), session
        )


def provision(operator, data, documents, *, timeout=600):
    if not documents:
        raise ValueError("No demo knowledge documents were found.")
    print("Foundry IQ: ensuring the approved private Search-to-Blob connection.", flush=True)
    operator.approve_blob_link()
    fingerprint = hashlib.sha256(b"".join(
        name.encode() + b"\0" + content for name, content in sorted(documents.items())
    )).hexdigest()
    resources = definitions(data, fingerprint)
    indexer_path = f"indexers/{data['knowledge_index']}-blob"
    previous = operator.search("GET", indexer_path, missing=True)
    source_changed = previous is None or previous.get("description") != f"foundry-iq:{fingerprint}"
    if source_changed:
        print(f"Foundry IQ: seeding {len(documents)} Blob documents.", flush=True)
        for name, content in documents.items():
            url = f"{data['blob_account_url'].rstrip('/')}/{data['knowledge_container']}/{quote(name)}"
            operator.request("PUT", url, raw=content, headers={
                "x-ms-version": "2023-11-03", "x-ms-blob-type": "BlockBlob",
                "x-ms-date": format_datetime(datetime.now(timezone.utc), usegmt=True),
                "Content-Type": "text/plain; charset=utf-8",
            })
    changed = False
    print("Foundry IQ: reconciling native Search index, indexer, source, and knowledge base.", flush=True)
    for path, body in resources.items():
        current = previous if path == indexer_path else operator.search("GET", path, missing=True)
        # Search intentionally redacts credentials on GET. The ResourceId contains no secret.
        compare = {k: v for k, v in body.items() if not (path.startswith("datasources/") and k == "credentials")}
        if current is None or not contains_configuration(current, compare):
            operator.search("PUT", path, body)
            changed = True
    status = operator.search("GET", f"{indexer_path}/status")
    deadline = time.monotonic() + timeout
    while previous is not None and (source_changed or changed) and (status.get("lastResult") or {}).get("status") == "inProgress":
        if time.monotonic() > deadline:
            raise RuntimeError("Timed out waiting for the previous Blob indexing run.")
        time.sleep(10)
        status = operator.search("GET", f"{indexer_path}/status")
    old_start = (status.get("lastResult") or {}).get("startTime")
    in_progress = (status.get("lastResult") or {}).get("status") == "inProgress"
    rerun = previous is not None and (source_changed or changed or (status.get("lastResult") or {}).get("status") not in ("success", "inProgress"))
    if rerun and not in_progress:
        operator.search("POST", f"{indexer_path}/run")
    while True:
        status = operator.search("GET", f"{indexer_path}/status")
        last = status.get("lastResult") or {}
        fresh = not rerun or in_progress or last.get("startTime") != old_start
        if fresh and last.get("status") == "success" and last.get("itemsFailed", 0) == 0:
            break
        if last.get("status") == "persistentFailure":
            raise RuntimeError(f"Native Blob indexer failed: {json.dumps(last)[:1800]}")
        if time.monotonic() > deadline:
            raise RuntimeError(f"Timed out waiting for the native Blob indexer: {json.dumps(last)[:1800]}")
        if fresh and last.get("status") == "transientFailure":
            # New RBAC grants and the approved outbound link can take time to propagate.
            time.sleep(20)
            old_start = last.get("startTime")
            rerun, in_progress = True, False
            operator.search("POST", f"{indexer_path}/run")
        time.sleep(10)
    count = operator.search("GET", f"indexes/{data['knowledge_index']}/docs/$count")
    if not isinstance(count, int) or count < len(documents):
        raise RuntimeError("The native Blob indexer did not index all demo documents.")
    print(f"Foundry IQ: {count} indexed documents; verifying native MCP retrieval.", flush=True)
    initialized, session = operator.mcp("initialize", {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "foundry-iq-lifecycle", "version": "1.0"},
    })
    operator.mcp("notifications/initialized", request_id=None, session=session)
    tools, session = operator.mcp("tools/list", request_id=2, session=session)
    tool = next((t for t in tools["tools"] if t["name"] == "knowledge_base_retrieve"), None)
    if tool is None:
        raise RuntimeError("The native MCP endpoint did not expose knowledge_base_retrieve.")
    # Native MCP supplies its own authoritative schema; never substitute a fake retriever.
    result, _ = operator.mcp("tools/call", {
        "name": tool["name"],
        "arguments": {"queries": ["Orion deployment rollback window and recovery verification code"]},
    }, request_id=3, session=session)
    rendered = json.dumps(result)
    if result.get("isError") or "ORION-742" not in rendered or "17 minutes" not in rendered:
        raise RuntimeError(f"Native MCP retrieval did not return the indexed Orion facts: {rendered[:1800]}")
    chunks = []
    for item in result.get("content", []):
        if item.get("type") == "text":
            try:
                grounding = json.loads(item["text"])
            except json.JSONDecodeError:
                continue
            if isinstance(grounding, list):
                chunks.extend(chunk for chunk in grounding if isinstance(chunk, dict))
    cited = any(
        chunk.get("ref_id") is not None
        and "orion-runbook.txt" in str(chunk.get("title", "")) + str(chunk.get("url", ""))
        and all(fact in chunk.get("content", "") for fact in ("ORION-742", "17 minutes"))
        for chunk in chunks
    )
    if not cited:
        raise RuntimeError("Native MCP retrieval did not include the indexed facts and Blob source reference in one grounding chunk.")
    return {
        "mcp_url": data["foundry_iq_mcp_url"], "native_tool": tool,
        "indexer_status": last["status"], "documents_processed": last.get("itemsProcessed"),
        "indexer_result": last, "indexed_documents": count,
        "knowledge_source": resources[f"knowledgesources/{data['knowledge_source']}"],
        "blob_container": data["knowledge_container"],
        "source_changed": source_changed, "configuration_changed": changed,
        "marker_verified": "ORION-742", "retrieval": result,
        "protocol_version": initialized.get("protocolVersion"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, default=Path(".local/infrastructure.json"))
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--kubeconfig", type=Path, default=Path(".local/kubeconfig"))
    parser.add_argument("--namespace", default="gateway-shared")
    parser.add_argument("--deployment", default="fastmcp")
    parser.add_argument("--kubectl", default=shutil.which("kubectl"))
    parser.add_argument("--output", type=Path, default=Path(".local/foundry-iq-verification.json"))
    args = parser.parse_args(argv)
    if not args.kubectl:
        parser.error("kubectl must be on PATH or supplied with --kubectl.")
    contract = json.loads(args.contract.read_text(encoding="utf-8-sig"))
    data = contract["data"]
    for field in ("subscription_id", "tenant_id", "search_id", "search_endpoint", "search_api_version",
                  "knowledge_index", "knowledge_source", "knowledge_base", "knowledge_container",
                  "foundry_iq_mcp_url", "blob_account_id", "blob_account_url"):
        if not data.get(field):
            parser.error(f"Missing infrastructure data.{field}; apply Terraform and re-export the contract.")
    documents = {p.name: p.read_bytes() for p in (Path(__file__).resolve().parents[1] / "data" / "knowledge").glob("*.txt")}
    operator = PrivateOperator(data, args.kubectl, args.kubeconfig, args.namespace, args.deployment)
    result = provision(operator, data, documents)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Native Foundry IQ ready: {data['knowledge_base']}; marker ORION-742 verified. Evidence: {args.output}")


if __name__ == "__main__":
    main()
