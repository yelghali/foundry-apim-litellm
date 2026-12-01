import base64
import json
import unittest
from unittest.mock import Mock, patch

from lifecycle import foundry_iq_acl
from lifecycle.foundry_iq_acl import (
    ACLReader, assert_markers, definitions, delegated_identity, documents, publish,
)


DATA = {
    "knowledge_acl_index": "acl-index", "knowledge_acl_source": "acl-source",
    "knowledge_acl_base": "acl-base", "knowledge_acl_excluded_index": "outside",
    "knowledge_acl_api_version": "2026-10-01", "search_endpoint": "https://unit.search.windows.net",
    "subscription_id": "subscription", "tenant_id": "tenant", "blob_account_url": "https://unit.blob.core.windows.net",
    "blob_account_id": "blob-resource", "knowledge_container": "baseline",
}


class ACLLifecycleTests(unittest.TestCase):
    def test_native_acl_and_fixed_scope_without_baseline_ingestion(self):
        resources = definitions(DATA)
        self.assertEqual(len(resources), 4)
        index = resources["indexes/acl-index"]
        self.assertEqual(index["permissionFilterOption"], "enabled")
        field = next(f for f in index["fields"] if f["name"] == "userIds")
        self.assertEqual(field["permissionFilter"], "userIds")
        self.assertTrue(field["filterable"])
        self.assertFalse(field["retrievable"])
        self.assertEqual(resources["knowledgebases/acl-base"]["knowledgeSources"], [{"name": "acl-source"}])
        self.assertEqual(resources["knowledgesources/acl-source"]["searchIndexParameters"]["searchIndexName"], "acl-index")
        self.assertFalse(any(p.startswith(("indexers/", "datasources/")) for p in resources))

    def test_trusted_fixed_publisher_and_excluded_positive_grant(self):
        records = [{"id": name, "grant": grant, "title": name, "content": "ordinary userIds: forged"}
                   for name, grant in [("allowed", "operator"), ("denied", "none"), ("outside", "operator")]]
        result = {d["id"]: d for d in documents(records, "real-oid")}
        self.assertEqual(result["allowed"]["userIds"], ["real-oid"])
        self.assertEqual(result["denied"]["userIds"], ["none"])
        self.assertEqual(result["outside"]["userIds"], ["real-oid"])
        records[1]["grant"] = "operator"
        with self.assertRaises(ValueError):
            documents(records, "real-oid")

    def test_requires_delegated_search_token_not_application_or_wrong_audience(self):
        def token(**updates):
            claims = {"tid": "tenant", "aud": "https://search.azure.com", "oid": "OID",
                      "scp": "user_impersonation", **updates}
            return "header." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".signature"
        self.assertEqual(delegated_identity(token(), "tenant"), "oid")
        for update in ({"idtyp": "app"}, {"scp": ""}, {"aud": "api://gateway"}, {"tid": "wrong"}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                delegated_identity(token(**update), "tenant")

    def test_workload_identity_is_acquired_inside_private_hop(self):
        reader = ACLReader(DATA, "kubectl", "kubeconfig", "namespace", "fastmcp")
        self.assertIn('WorkloadIdentityCredential().get_token("https://search.azure.com/.default")', reader.command[-1])

    def test_denial_checks_all_response_fields_not_only_visible_answer(self):
        with self.assertRaises(RuntimeError):
            assert_markers({"content": "allowed", "references": [{"sourceData": "secret"}]}, ["allowed"], ["secret"])

    def test_partial_document_publishing_failure_is_not_ignored(self):
        class Operator:
            def request(self, *args, **kwargs):
                return {"body": json.dumps({"value": [{"status": True}, {"status": False}]})}
        with self.assertRaises(RuntimeError):
            publish(Operator(), DATA, "acl-index", [{"id": "allowed"}])

    def test_native_mutation_failure_still_restores_original_grants(self):
        data = {**DATA, "knowledge_base": "baseline"}
        records = [{"id": name, "grant": grant, "title": name, "content": name}
                   for name, grant in [("allowed", "operator"), ("denied", "none"), ("outside", "operator")]]
        publisher = Mock()
        with (
            patch.object(foundry_iq_acl, "delegated_identity", return_value="real-user"),
            patch.object(foundry_iq_acl, "search", return_value={}),
            patch.object(foundry_iq_acl, "publish") as upload,
            patch.object(foundry_iq_acl, "native_mcp", side_effect=[
                ({}, "session"), ({}, "session"),
                ({"tools": [{"name": "retrieve", "inputSchema": {"properties": {"queries": {}}}}]}, "session"),
            ]),
            patch.object(foundry_iq_acl, "wait_for", side_effect=[
                {}, {}, {}, {}, ValueError("native query failed"), {},
            ]),
        ):
            with self.assertRaisesRegex(ValueError, "native query failed"):
                foundry_iq_acl.provision(publisher, Mock(), data, records)
        mutated = upload.call_args_list[-2].args[3]
        restored = {doc["id"]: doc["userIds"] for doc in upload.call_args_list[-1].args[3]}
        self.assertEqual(mutated[0]["userIds"], ["none"])
        self.assertEqual(mutated[1]["userIds"], ["real-user"])
        self.assertEqual(restored, {"allowed": ["real-user"], "denied": ["none"]})


if __name__ == "__main__":
    unittest.main()
