"""通用 MCP Streamable HTTP 客户端（JSON-RPC 2.0）。

新浪财经 MCP 与金十数据 MCP 都走 Streamable HTTP，
只是 URL / 认证头 / 协议版本不同，故抽成一个共享客户端。

流程：initialize → notifications/initialized → tools/list → tools/call
响应可能是纯 JSON，也可能是 SSE（text/event-stream），两种都解析。
"""

from __future__ import annotations

import json

import httpx


class McpError(RuntimeError):
    pass


def parse_mcp_response(text: str, content_type: str = "") -> dict:
    """解析 MCP 响应：纯 JSON 或 SSE 中的 data: 行。"""
    text = (text or "").strip()
    if not text:
        raise McpError("空响应")
    if "text/event-stream" not in (content_type or "") and text.startswith("{"):
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise McpError(f"JSON 解析失败: {exc}") from exc
    # SSE：收集所有 data: 行的 JSON，返回带 result/error 的那条（优先最后一条）
    candidates: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload and payload != "[DONE]":
                try:
                    candidates.append(json.loads(payload))
                except json.JSONDecodeError:
                    continue
    if not candidates:
        raise McpError(f"无法解析响应（前 200 字）: {text[:200]}")
    for item in reversed(candidates):
        if "result" in item or "error" in item:
            return item
    return candidates[-1]


class StreamableHttpMcpClient:
    def __init__(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        protocol_version: str = "2025-03-26",
        timeout: float = 30.0,
        client_name: str = "008-test-env",
        client_version: str = "0.1.0",
    ) -> None:
        self.url = url
        self.protocol_version = protocol_version
        self.timeout = timeout
        self.client_name = client_name
        self.client_version = client_version
        self._session_id: str | None = None
        self._headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **(headers or {}),
        }
        self._next_id = 1

    def _post(self, payload: dict | None) -> dict | None:
        headers = dict(self._headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        try:
            resp = httpx.post(self.url, headers=headers, json=payload, timeout=self.timeout)
        except httpx.TimeoutException as exc:
            raise McpError(f"请求超时: {exc}") from exc
        except httpx.HTTPError as exc:
            raise McpError(f"网络错误: {exc}") from exc
        session = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id")
        if session:
            self._session_id = session
        if resp.status_code in (401, 403):
            raise McpError(f"认证失败 HTTP {resp.status_code}（检查 token 是否正确）")
        if resp.status_code >= 400:
            raise McpError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        if payload is None or "id" not in payload:
            return None  # notification，无需解析
        data = parse_mcp_response(resp.text, resp.headers.get("content-type", ""))
        if "error" in data:
            err = data["error"]
            raise McpError(f"MCP error: {err.get('message', err)}")
        return data

    def _request(self, method: str, params: dict | None = None) -> dict:
        req_id = self._next_id
        self._next_id += 1
        data = self._post(
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
        )
        if data is None:
            raise McpError(f"{method} 无响应")
        return data.get("result", {})

    def initialize(self) -> dict:
        return self._request(
            "initialize",
            {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": self.client_name, "version": self.client_version},
            },
        )

    def notify_initialized(self) -> None:
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def list_tools(self) -> list[dict]:
        result = self._request("tools/list", {})
        return result.get("tools", [])

    def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        return self._request("tools/call", {"name": name, "arguments": arguments or {}})

    def handshake_and_list_tools(self) -> tuple[dict, list[dict]]:
        init = self.initialize()
        self.notify_initialized()
        tools = self.list_tools()
        return init, tools
