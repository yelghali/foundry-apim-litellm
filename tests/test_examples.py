"""Offline protocol regression tests; never require tokens or a running gateway."""

import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = []
for name in ("shared_service", "dedicated_service", "delegated_user"):
    spec = importlib.util.spec_from_file_location(name, ROOT / "examples" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    EXAMPLES.append(module)


def response(payload=None, *, status=200, headers=None, text=""):
    value = Mock(status_code=status, headers=headers or {}, text=text)
    value.json.return_value = payload
    return value


def rpc(request_id, result):
    return response({"jsonrpc": "2.0", "id": request_id, "result": result})


def task(state="completed", text="EXACT"):
    return {"id": "task-1", "status": {"state": state},
            "artifacts": [{"parts": [{"text": text}]}]}


class ConsumerTests(unittest.TestCase):
    def test_focused_hosted_async_polls_actual_artifact(self):
        spec = importlib.util.spec_from_file_location("hosted_a2a_async", ROOT / "examples" / "hosted_a2a_async.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        env = {"GATEWAY_ENDPOINT": "https://gateway/ai", "GATEWAY_ACCESS_TOKEN": "caller",
               "LITELLM_VIRTUAL_KEY": "consumer"}
        for wrapped, artifact in ((True, "391"), (False, "391"), (False, "wrong")):
            session = Mock()
            completed = task(text=artifact)
            session.post.side_effect = [rpc(1, {"task": task("submitted", "")}),
                                        rpc(2, {"task": completed} if wrapped else completed)]
            with self.subTest(wrapped=wrapped, artifact=artifact):
                with patch.dict(os.environ, env, clear=True), patch.object(module.requests, "Session") as factory:
                    factory.return_value.__enter__.return_value = session
                    if artifact == "391":
                        module.main()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "artifact must equal 391"):
                            module.main()
                calls = session.post.call_args_list
                self.assertEqual(len(calls), 2)
                self.assertTrue(calls[0].kwargs["json"]["params"]["configuration"]["returnImmediately"])
                self.assertEqual(calls[1].kwargs["json"]["params"], {"id": "task-1"})
                self.assertEqual(calls[1].kwargs["json"]["method"], "GetTask")
                self.assertEqual(calls[0].args[0], "https://gateway/ai/a2a/hosted")
                for call in calls:
                    self.assertEqual(call.kwargs["headers"]["A2A-Version"], "1.0")
                    self.assertFalse(call.kwargs["allow_redirects"])

    def test_focused_hosted_blocking_checks_completed_task_or_agent_message(self):
        spec = importlib.util.spec_from_file_location("hosted_a2a_blocking", ROOT / "examples" / "hosted_a2a_blocking.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        env = {"GATEWAY_ENDPOINT": "https://gateway/ai", "GATEWAY_ACCESS_TOKEN": "caller",
               "LITELLM_VIRTUAL_KEY": "consumer"}
        for result, succeeds in (({"task": task(text="391")}, True), (task(text="391"), True),
                                 ({"message": {"role": "ROLE_AGENT", "messageId": "msg-1",
                                               "parts": [{"text": "391"}]}}, True),
                                 ({"task": task(text="wrong")}, False)):
            session = Mock()
            session.post.return_value = rpc(1, result)
            with self.subTest(result=result):
                with patch.dict(os.environ, env, clear=True), patch.object(module.requests, "Session") as factory:
                    factory.return_value.__enter__.return_value = session
                    if succeeds:
                        module.main()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "must equal 391"):
                            module.main()
                session.post.assert_called_once()
                call = session.post.call_args
                self.assertFalse(call.kwargs["json"]["params"]["configuration"]["returnImmediately"])
                self.assertEqual(call.kwargs["headers"]["A2A-Version"], "1.0")
                self.assertEqual(call.args[0], "https://gateway/ai/a2a/hosted")

    def test_main_requires_actual_model_assistant_output(self):
        environment = {"GATEWAY_ENDPOINT": "https://gateway/ai", "GATEWAY_ACCESS_TOKEN": "caller",
                       "LITELLM_VIRTUAL_KEY": "consumer", "MCP_EXPECTED_CLIENT_ID": "client",
                       "MCP_EXPECTED_PRINCIPAL_ID": "principal", "GATEWAY_OBO_CLIENT_ID": "obo",
                       "MCP_EXPECTED_USER_ID": "user"}
        for module in EXAMPLES:
            for role, content in (("assistant", "MODEL_OK"), ("user", "MODEL_OK"),
                                  ("assistant", "wrong")):
                session = Mock()
                session.post.return_value = response({"choices": [{"message": {"role": role, "content": content}}]})
                with self.subTest(module=module.__name__, role=role, content=content):
                    with (patch.dict(os.environ, environment, clear=True),
                          patch.object(module.uuid, "uuid4", return_value=Mock(hex="marker")),
                          patch.object(module.requests, "Session") as factory,
                          patch.object(module, "mcp") as mcp_call,
                          patch.object(module, "responses"),
                          patch.object(module, "a2a")):
                        factory.return_value.__enter__.return_value = session
                        if role == "assistant" and content == "MODEL_OK":
                            module.main()
                            mcp_call.assert_called_once()
                            self.assertEqual(session.post.call_args.kwargs["headers"], {
                                "Authorization": "Bearer caller", "x-litellm-api-key": "Bearer consumer",
                            })
                        else:
                            with self.assertRaisesRegex(RuntimeError, "exact assistant marker"):
                                module.main()
                            mcp_call.assert_not_called()

    def test_gateway_rejects_unsafe_urls_before_any_request(self):
        for module in EXAMPLES:
            for url in ("http://gateway/ai", "https://user:secret@gateway/ai",
                        "https://gateway/ai?token=secret", "https://gateway/ai#secret"):
                with self.subTest(module=module.__name__, url=url), self.assertRaises(ValueError):
                    module.gateway_url(url)
            self.assertEqual(module.gateway_url("https://gateway/ai/"), "https://gateway/ai")

    def test_rpc_accepts_matching_sse_and_rejects_errors_and_wrong_ids(self):
        for module in EXAMPLES:
            with self.subTest(module=module.__name__):
                sse = response(headers={"Content-Type": "text/event-stream"},
                               text='event: message\r\ndata: {"id":1,"result":{"ok":true}}\r\n\r\n')
                self.assertEqual(module.rpc_result(sse, 1), {"ok": True})
                for payload in ({"id": 2, "result": {}}, {"id": 1, "error": {"message": "secret"}},
                                {"id": 1, "result": None}):
                    with self.assertRaises(RuntimeError):
                        module.rpc_result(response(payload), 1)

    def test_mcp_checks_backend_identity_scope_and_blob(self):
        for module in EXAMPLES:
            delegated = module.__name__ == "delegated_user"
            correct = {"oid": "principal", "azp": "client",
                       "authentication_mode": "user-obo" if delegated else "service", "scp": "tools.read"}
            cases = [correct, {**correct, "oid": "other"}, {**correct, "azp": "other"},
                     {**correct, "authentication_mode": "wrong"}]
            if delegated:
                cases.append({**correct, "scp": "other"})
            for claims in cases:
                with self.subTest(module=module.__name__, claims=claims):
                    session = Mock()
                    session.post.side_effect = [
                        rpc(1, {"protocolVersion": "2025-03-26"}), response(status=202),
                        rpc(2, {"tools": [{"name": "blob_whoami"}, {"name": "blob_read_blob"}]}),
                        rpc(3, {"content": [{"type": "text", "text": json.dumps(claims)}]}),
                        rpc(4, {"content": [{"type": "text", "text": "MCP_WORKLOAD_IDENTITY_OK"}]}),
                    ]
                    if claims == correct:
                        module.mcp(session, "https://gateway/ai", {}, "client", "principal")
                        self.assertEqual(session.post.call_count, 5)
                        self.assertEqual(session.post.call_args.kwargs["json"]["params"]["arguments"],
                                         {"name": "gateway-check.txt"})
                    else:
                        with self.assertRaisesRegex(RuntimeError, "identity mismatch|scope"):
                            module.mcp(session, "https://gateway/ai", {}, "client", "principal")
                        self.assertEqual(session.post.call_count, 4)

    def test_responses_requires_assistant_marker_and_server_reference(self):
        for module in EXAMPLES:
            for role, name, status in (("assistant", "demo-hosted", "completed"),
                                       ("user", "demo-hosted", "completed"),
                                       ("assistant", "wrong", "completed"),
                                       ("assistant", "demo-hosted", "in_progress")):
                session = Mock()
                session.post.return_value = response({
                    "status": status, "agent_reference": {"name": name},
                    "output": [{"type": "message", "role": role,
                                "content": [{"type": "output_text", "text": "EXACT"}]}],
                })
                with self.subTest(module=module.__name__, role=role, name=name, status=status):
                    if (role, name, status) == ("assistant", "demo-hosted", "completed"):
                        module.responses(session, "https://gateway/ai", {}, "hosted-agent-responses", "demo-hosted", "EXACT")
                    else:
                        with self.assertRaises(RuntimeError):
                            module.responses(session, "https://gateway/ai", {}, "hosted-agent-responses", "demo-hosted", "EXACT")

    def test_a2a_background_polls_wrapped_or_direct_task_and_checks_artifact(self):
        for module in EXAMPLES:
            for wrapped in (True, False):
                with self.subTest(module=module.__name__, wrapped=wrapped):
                    session = Mock()
                    completed = task()
                    session.post.side_effect = [
                        rpc(1, {"task": task("submitted", "")}),
                        rpc(2, {"task": completed} if wrapped else completed),
                    ]
                    module.a2a(session, "https://gateway/ai", {}, "prompt", "EXACT", True)
                    calls = session.post.call_args_list
                    self.assertTrue(calls[0].kwargs["json"]["params"]["configuration"]["returnImmediately"])
                    self.assertEqual(calls[1].kwargs["json"]["method"], "GetTask")
                    for call in calls:
                        self.assertEqual(call.kwargs["headers"]["A2A-Version"], "1.0")
                        self.assertFalse(call.kwargs["allow_redirects"])
                    session.post.side_effect = [rpc(1, {"task": task("submitted", "")}),
                                                rpc(2, task(text="wrong"))]
                    with self.assertRaisesRegex(RuntimeError, "exact marker"):
                        module.a2a(session, "https://gateway/ai", {}, "prompt", "EXACT", True)

    def test_a2a_blocking_accepts_native_message_or_completed_task_not_history(self):
        for module in EXAMPLES:
            for result in ({"task": task()}, task(), {"message": {"role": "ROLE_AGENT", "parts": [{"text": "EXACT"}]}}):
                with self.subTest(module=module.__name__, result=result):
                    session = Mock()
                    session.post.return_value = rpc(1, result)
                    module.a2a(session, "https://gateway/ai", {}, "hosted", "EXACT", False)
                    self.assertFalse(session.post.call_args.kwargs["json"]["params"]["configuration"]["returnImmediately"])
            session = Mock()
            session.post.return_value = rpc(1, {"task": {**task(text=""), "history": [{"parts": [{"text": "EXACT"}]}]}})
            with self.assertRaisesRegex(RuntimeError, "exact marker"):
                module.a2a(session, "https://gateway/ai", {}, "hosted", "EXACT", False)

    def test_a2a_failure_and_deadline_stop_polling(self):
        for module in EXAMPLES:
            session = Mock()
            session.post.side_effect = [rpc(1, {"task": task("submitted")}), rpc(2, task("failed"))]
            with self.assertRaisesRegex(RuntimeError, "failed"):
                module.a2a(session, "https://gateway/ai", {}, "hosted", "EXACT", True)
            session.post.side_effect = [rpc(1, {"task": task("submitted")})]
            with patch.object(module.time, "monotonic", side_effect=[0, 0, 181]):
                with self.assertRaisesRegex(TimeoutError, "deadline"):
                    module.a2a(session, "https://gateway/ai", {}, "hosted", "EXACT", True)

    def test_http_failure_does_not_expose_server_body(self):
        for module in EXAMPLES:
            session = Mock()
            session.post.return_value = response(status=401, text="secret-token")
            with self.assertRaisesRegex(RuntimeError, "^/v1/responses: HTTP 401$"):
                module.post(session, "https://gateway/ai", "/v1/responses", {}, {})
            summary = module.response_summary(response({
                "status": "incomplete", "error": {"code": "limit", "message": "never print this"},
                "output": [{"type": "message", "role": "assistant", "content": [{
                    "type": "output_text", "text": "391 Bearer other-secret caller-token sk-key-secret",
                }]}],
            }), {"Authorization": "Bearer caller-token"})
            self.assertIn("391", summary)
            self.assertIn("incomplete", summary)
            self.assertIn("limit", summary)
            for secret in ("other-secret", "caller-token", "sk-key-secret", "never print this"):
                self.assertNotIn(secret, summary)


if __name__ == "__main__":
    unittest.main()
