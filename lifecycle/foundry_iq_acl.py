"""Explicit, isolated native document-ACL scenario; baseline Blob ingestion is unchanged.

The CLI operator is the trusted publisher of these synthetic document identities
and grants. Ordinary document text never selects a document key or ACL. This is
customer-managed push ACL ingestion, not standard Blob per-file POSIX ingestion.
Runtime reads use AKS workload identity plus the real delegated Search user token.
"""

import argparse
import base64
import json
import shutil
import time
from pathlib import Path

from lifecycle.foundry_iq import PrivateOperator, REMOTE_HTTP, definitions as baseline_definitions, parse_mcp


QUERY = "ACL permission experiment access verification codes recovery windows"
ALLOW = "ACL-ALLOW-742"
DENY = "ACL-DENY-913"
OUTSIDE = "ACL-OUTSIDE-628"
USER_HEADER = "x-ms-query-source-authorization"


def delegated_identity(token, tenant):
    """Sanity-check the operator's Azure-issued token; Search validates its signature."""
    claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
    if (claims.get("tid") != tenant or
            claims.get("aud", "").rstrip("/") != "https://search.azure.com" or
            "user_impersonation" not in claims.get("scp", "").split() or
            not claims.get("oid") or claims.get("idtyp") == "app"):
        raise ValueError("A real delegated Search user token in the configured tenant is required.")
    return claims["oid"].lower()


def definitions(data):
    isolated = {**data, "knowledge_index": data["knowledge_acl_index"],
                "knowledge_source": data["knowledge_acl_source"],
                "knowledge_base": data["knowledge_acl_base"]}
    original = baseline_definitions(isolated, "unused")
    original[f"knowledgesources/{isolated['knowledge_source']}"]["description"] = (
        "Fixed index scope over synthetic documents published with native userIds ACLs.")
    index = original[f"indexes/{isolated['knowledge_index']}"]
    index["permissionFilterOption"] = "enabled"
    index["fields"].append({
        "name": "userIds", "type": "Collection(Edm.String)", "filterable": True,
        "retrievable": False, "searchable": False, "permissionFilter": "userIds",
    })
    excluded = {**index, "name": data["knowledge_acl_excluded_index"]}
    return {
        f"indexes/{index['name']}": index,
        f"indexes/{excluded['name']}": excluded,
        f"knowledgesources/{isolated['knowledge_source']}":
            original[f"knowledgesources/{isolated['knowledge_source']}"],
        f"knowledgebases/{isolated['knowledge_base']}":
            original[f"knowledgebases/{isolated['knowledge_base']}"],
    }


def documents(records, user_oid):
    expected = {"allowed": "operator", "denied": "none", "outside": "operator"}
    if len(records) != 3 or {r["id"]: r["grant"] for r in records} != expected:
        raise ValueError("Only the three fixed synthetic publisher identities/grants are supported.")
    return [{
        "@search.action": "upload", "id": r["id"], "title": r["title"],
        "content": r["content"], "url": f"urn:synthetic:iq-acl:{r['id']}",
        "userIds": [user_oid if r["grant"] == "operator" else "none"],
    } for r in records]


class ACLReader(PrivateOperator):
    """Use workload identity in the existing private pod, never operator auth for reads."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.command[-1] = REMOTE_HTTP.replace(
            'r=urllib.request.Request(',
            'from azure.identity import WorkloadIdentityCredential\n'
            'p["headers"]["Authorization"]="Bearer "+WorkloadIdentityCredential().get_token('
            '"https://search.azure.com/.default").token\nr=urllib.request.Request(',
        )

    def token(self, scope):
        return "runtime-workload-identity-acquired-inside-private-pod"


def search(operator, data, method, path, body=None, user_token=None):
    headers = {USER_HEADER: user_token} if user_token else None
    response = operator.request(
        method, f"{data['search_endpoint'].rstrip('/')}/{path}?api-version={data['knowledge_acl_api_version']}",
        body=body, headers=headers,
    )
    return json.loads(response["body"]) if response["body"] else {}


def publish(operator, data, index, values):
    response = search(operator, data, "POST", f"indexes/{index}/docs/index", {"value": values})
    if not response.get("value") or not all(item.get("status") for item in response["value"]):
        raise RuntimeError(f"Synthetic ACL publishing failed: {response}")


def native_mcp(reader, data, user_token, method, params=None, request_id=1, session=None):
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-03-26",
               USER_HEADER: user_token}
    if session:
        headers["Mcp-Session-Id"] = session
    body = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        body["id"] = request_id
    if params is not None:
        body["params"] = params
    response = reader.request("POST", data["foundry_iq_acl_mcp_url"], body=body, headers=headers)
    if request_id is None:
        return {}, session
    message = parse_mcp(response["body"])
    if "error" in message:
        raise RuntimeError(f"Native ACL MCP {method} failed: {message['error']}")
    return message["result"], next(
        (v for k, v in response["headers"].items() if k.lower() == "mcp-session-id"), session)


def assert_markers(value, allowed, denied):
    text = json.dumps(value)
    if any(marker not in text for marker in allowed) or any(marker in text for marker in denied):
        raise RuntimeError("Native ACL/index-scope result did not match the expected synthetic markers.")


def wait_for(operation, allowed, denied, timeout=180):
    deadline = time.monotonic() + timeout
    while True:
        result = operation()
        try:
            assert_markers(result, allowed, denied)
            return result
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(5)


def provision(publisher, reader, data, records):
    # Require the baseline explicitly; never provision or reconfigure it here.
    search(publisher, data, "GET", f"knowledgebases/{data['knowledge_base']}")
    user_token = publisher.token("https://search.azure.com/.default")
    user_oid = delegated_identity(user_token, data["tenant_id"])
    resources = definitions(data)
    print("ACL: ensuring isolated native indexes, source and knowledge base.", flush=True)
    for path, body in resources.items():
        search(publisher, data, "PUT", path, body)
    docs = documents(records, user_oid)
    print("ACL: publishing trusted synthetic records and grants.", flush=True)
    index = data["knowledge_acl_index"]
    publish(publisher, data, index, [d for d in docs if d["id"] != "outside"])
    publish(publisher, data, data["knowledge_acl_excluded_index"],
            [d for d in docs if d["id"] == "outside"])
    direct = lambda: search(reader, data, "POST", f"indexes/{index}/docs/search",
                            {"search": "*", "select": "id,content,title"}, user_token)
    direct_initial = wait_for(direct, [ALLOW], [DENY, OUTSIDE])
    print("ACL: native direct-index grant filtering verified.", flush=True)
    outside = wait_for(lambda: search(
        reader, data, "POST", f"indexes/{data['knowledge_acl_excluded_index']}/docs/search",
        {"search": "*", "select": "id,content,title"}, user_token), [OUTSIDE], [])
    kb = lambda: search(reader, data, "POST", f"knowledgebases/{data['knowledge_acl_base']}/retrieve", {
        "intents": [{"type": "semantic", "search": QUERY}],
        "retrievalReasoningEffort": {"kind": "minimal"}, "outputMode": "extractiveData",
    }, user_token)
    kb_initial = wait_for(kb, [ALLOW], [DENY, OUTSIDE])
    print("ACL: native knowledge-base grant filtering and fixed index scope verified.", flush=True)
    initialized, session = native_mcp(reader, data, user_token, "initialize", {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "iq-acl-native-verifier", "version": "1"},
    })
    native_mcp(reader, data, user_token, "notifications/initialized", request_id=None, session=session)
    tools, session = native_mcp(reader, data, user_token, "tools/list", request_id=2, session=session)
    tool = next(t for t in tools["tools"] if "queries" in t.get("inputSchema", {}).get("properties", {}))
    mcp = lambda: native_mcp(reader, data, user_token, "tools/call", {
        "name": tool["name"], "arguments": {"queries": [QUERY]}}, request_id=3, session=session)[0]
    mcp_initial = wait_for(mcp, [ALLOW], [DENY, OUTSIDE])
    print("ACL: native MCP filtering verified; swapping grants with the same delegated user.", flush=True)
    # Same token and document content, different indexed grants: engine enforcement.
    try:
        publish(publisher, data, index, [
            {"@search.action": "merge", "id": "allowed", "userIds": ["none"]},
            {"@search.action": "merge", "id": "denied", "userIds": [user_oid]},
        ])
        direct_mutated = wait_for(direct, [DENY], [ALLOW, OUTSIDE])
        kb_mutated = wait_for(kb, [DENY], [ALLOW, OUTSIDE])
        mcp_mutated = wait_for(mcp, [DENY], [ALLOW, OUTSIDE])
    finally:
        publish(publisher, data, index, [d for d in docs if d["id"] != "outside"])
        direct_restored = wait_for(direct, [ALLOW], [DENY, OUTSIDE])
    kb_restored = wait_for(kb, [ALLOW], [DENY, OUTSIDE])
    mcp_restored = wait_for(mcp, [ALLOW], [DENY, OUTSIDE])
    readback = {path: search(publisher, data, "GET", path) for path in resources}
    return {
        "api_version": data["knowledge_acl_api_version"], "mcp_url": data["foundry_iq_acl_mcp_url"],
        "caller_auth": "AKS WorkloadIdentityCredential", "user_auth": "real delegated Search token",
        "user_oid": user_oid, "token_recorded": False, "native_tool": tool,
        "protocol_version": initialized.get("protocolVersion"),
        "knowledge_base": readback[f"knowledgebases/{data['knowledge_acl_base']}"],
        "knowledge_source": readback[f"knowledgesources/{data['knowledge_acl_source']}"],
        "resource_readback": readback,
        "initial": {"direct": direct_initial, "kb": kb_initial, "mcp": mcp_initial},
        "mutated_same_user": {"direct": direct_mutated, "kb": kb_mutated, "mcp": mcp_mutated},
        "restored": {"direct": direct_restored, "kb": kb_restored, "mcp": mcp_restored},
        "excluded_index_direct": outside, "markers": {"allowed": ALLOW, "denied": DENY, "outside": OUTSIDE},
        "publisher_policy": "Fixed synthetic keys; delegated operator chooses grants. No content-derived ACLs.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--contract", type=Path, default=Path(".local/infrastructure.json"))
    parser.add_argument("--kubeconfig", type=Path, default=Path(".local/kubeconfig"))
    parser.add_argument("--namespace", default="gateway-shared")
    parser.add_argument("--deployment", default="litellm")
    parser.add_argument("--kubectl", default=shutil.which("kubectl"))
    parser.add_argument("--output", type=Path, default=Path(".local/foundry-iq-acl-verification.json"))
    args = parser.parse_args(argv)
    data = json.loads(args.contract.read_text(encoding="utf-8-sig"))["data"]
    for field in ("knowledge_acl_index", "knowledge_acl_source", "knowledge_acl_base",
                  "knowledge_acl_excluded_index", "knowledge_acl_api_version", "foundry_iq_acl_mcp_url"):
        if not data.get(field):
            parser.error(f"Missing infrastructure data.{field}; apply and export Terraform outputs first.")
    if not args.kubectl:
        parser.error("kubectl must be on PATH or supplied explicitly.")
    records = json.loads((Path(__file__).resolve().parents[1] / "data" / "knowledge-acl" /
                          "documents.json").read_text(encoding="utf-8"))
    arguments = (data, args.kubectl, args.kubeconfig, args.namespace, args.deployment)
    result = provision(PrivateOperator(*arguments), ACLReader(*arguments), data, records)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Native ACL KB and MCP grant mutation/restoration verified. Evidence: {args.output}")


if __name__ == "__main__":
    main()
