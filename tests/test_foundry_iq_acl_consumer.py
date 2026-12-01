import importlib.util
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    "iq_acl_consumer", Path(__file__).parents[1] / "examples" / "foundry_iq_acl.py")
consumer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(consumer)


def result(content="ACL-ALLOW-742"):
    import json
    return {"content": [
        {"type": "text", "text": json.dumps([
            {"ref_id": "source-1", "content": content}])},
        {"type": "text", "text": json.dumps({
            "kind": "reference", "ref_id": "source-1",
            "sourceData": {"title": "allowed.txt"}})},
    ]}


def test_native_citation_required_and_no_model_authorizes():
    consumer.verify_allowed(result())
    with pytest.raises(RuntimeError, match="citation"):
        consumer.verify_allowed({"content": result()["content"][:1]})


@pytest.mark.parametrize("marker", [consumer.DENIED, consumer.OUTSIDE])
def test_forbidden_content_rejected_in_any_native_field(marker):
    value = result()
    value["unexpected"] = {"reference": marker}
    with pytest.raises(RuntimeError, match="leaked"):
        consumer.verify_allowed(value)
    with pytest.raises(RuntimeError, match="leaked"):
        consumer.verify_empty(value)


def test_denied_specific_query_empty_or_only_verified_authorized_grounding():
    consumer.verify_empty({"content": []})
    consumer.verify_empty(result())
    with pytest.raises(RuntimeError, match="Allowed"):
        consumer.verify_empty(result("unknown content"))
