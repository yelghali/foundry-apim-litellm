import test from "node:test";
import assert from "node:assert/strict";
import { rpcResult, toolText, headersFor } from "../protocol.js";

test("MCP JSON and SSE must have exactly the requested response ID", () => {
  const message = JSON.stringify({ jsonrpc: "2.0", id: 2, result: { tools: [] } });
  assert.deepEqual(rpcResult("application/json", message, 2), { tools: [] });
  assert.deepEqual(rpcResult("text/event-stream", `data: ${message}\n\n`, 2), { tools: [] });
  assert.throws(() => rpcResult("application/json", message, 3));
  assert.throws(() => rpcResult("text/event-stream", `data: ${message}\n\ndata: ${message}\n\n`, 2));
  assert.throws(() => rpcResult("application/json", '{"jsonrpc":"2.0","id":2,"error":{"code":-1}}', 2));
  assert.throws(() => rpcResult("application/json", "", 2), /empty MCP response/);
});

test("WorkIQ proof is never attached to model or Foundry IQ requests", () => {
  for (const path of ["/iq/mcp", "/v1/chat/completions"]) {
    assert.equal(headersFor(path, "sk-test", "gateway", "workiq")["x-mcp-workiq-authorization"], undefined);
  }
  assert.equal(headersFor("/workiq/mcp", "sk-test", "gateway", "workiq")["x-mcp-workiq-authorization"], "Bearer workiq");
  assert.throws(() => headersFor("/workiq/mcp", "sk-test", "gateway", ""));
  assert.throws(() => headersFor("/iq/mcp", "", "gateway", ""));
});

test("a tool error or empty result cannot be shown as an answer", () => {
  assert.throws(() => toolText({ isError: true, content: [{ type: "text", text: "not an answer" }] }));
  assert.throws(() => toolText({ content: [] }));
  assert.equal(toolText({ structuredContent: { answer: "actual answer" } }), "actual answer");
});
