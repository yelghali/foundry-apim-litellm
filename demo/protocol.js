export function rpcResult(contentType, text, id) {
  if (!text.trim()) throw new Error("The gateway returned an empty MCP response. Check routing and CORS policies.");
  let value;
  if (contentType.includes("text/event-stream")) {
    const messages = text.replaceAll("\r\n", "\n").split("\n\n").flatMap(block => {
      const data = block.split("\n").filter(line => line.startsWith("data:"))
        .map(line => line.slice(5).trimStart()).join("\n");
      return data && data !== "[DONE]" ? [JSON.parse(data)] : [];
    });
    const matches = messages.filter(message => message?.id === id);
    if (matches.length !== 1) throw new Error("Missing, repeated or mismatched MCP response ID.");
    value = matches[0];
  } else {
    value = JSON.parse(text);
  }
  if (value?.jsonrpc !== "2.0" || value.id !== id || value.error ||
      !value.result || typeof value.result !== "object" || Array.isArray(value.result)) {
    throw new Error("The gateway returned an MCP JSON-RPC error.");
  }
  return value.result;
}

export function toolText(result) {
  if (result?.isError) throw new Error("The upstream MCP tool reported an error. Check permissions, billing and gateway logs.");
  if (typeof result?.structuredContent?.answer === "string") return result.structuredContent.answer;
  const text = (result?.content ?? []).filter(item => item.type === "text" && typeof item.text === "string")
    .map(item => item.text).join("\n");
  if (!text.trim()) throw new Error("The tool returned no text; this is not a successful answer.");
  return text;
}

export function headersFor(path, key, gatewayToken, workiqToken) {
  if (!key?.startsWith("sk-") || !gatewayToken) throw new Error("Sign in and load a restricted LiteLLM key first.");
  const headers = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "Authorization": `Bearer ${gatewayToken}`,
    "x-litellm-api-key": `Bearer ${key}`
  };
  if (path === "/workiq/mcp") {
    if (!workiqToken) throw new Error("WorkIQ user authentication is required.");
    headers["x-mcp-workiq-authorization"] = `Bearer ${workiqToken}`;
  }
  return headers;
}
