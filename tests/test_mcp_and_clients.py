import json

import httpx

from app.clients.jin10 import check_jin10
from app.clients.sina import check_sina
from app.mcp_client import McpError, StreamableHttpMcpClient, parse_mcp_response


def response(payload, status=200, headers=None):
    return httpx.Response(status, json=payload, headers=headers or {})


def test_parse_json_and_sse():
    assert parse_mcp_response('{"jsonrpc":"2.0","id":1,"result":{"ok":true}}')["result"]["ok"]
    parsed = parse_mcp_response('event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n\n', "text/event-stream")
    assert parsed["result"] == {"tools": []}


def test_mcp_handshake_builds_requests_and_extracts_tools(monkeypatch):
    calls = []
    def fake_post(url, headers, json, timeout):
        calls.append((url, headers, json))
        method = json["method"]
        if method == "initialize":
            return response({"jsonrpc": "2.0", "id": json["id"], "result": {"protocolVersion": "2025-03-26", "serverInfo": {"name": "test"}}}, headers={"mcp-session-id": "sess-1"})
        if method == "tools/list":
            return response({"jsonrpc": "2.0", "id": json["id"], "result": {"tools": [{"name": "get_quote"}]}})
        return httpx.Response(202, headers={})
    monkeypatch.setattr(httpx, "post", fake_post)
    client = StreamableHttpMcpClient("https://example.test/mcp", headers={"X-Auth-Token": "abc"})
    _, tools = client.handshake_and_list_tools()
    assert tools[0]["name"] == "get_quote"
    assert [call[2]["method"] for call in calls] == ["initialize", "notifications/initialized", "tools/list"]
    assert calls[-1][1]["Mcp-Session-Id"] == "sess-1"
    assert calls[0][1]["X-Auth-Token"] == "abc"


def test_sina_smoke_success(monkeypatch):
    def fake_post(url, headers, json, timeout):
        method = json["method"]
        payload = {"jsonrpc": "2.0", "id": json.get("id"), "result": {}}
        if method == "initialize":
            payload["result"] = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "sina"}}
        if method == "tools/list":
            payload["result"] = {"tools": [{"name": "news"}]}
        return response(payload)
    monkeypatch.setattr(httpx, "post", fake_post)
    result = check_sina("test-token", "https://sina.test/mcp")
    assert result.ok and result.detail["tools"] == ["news"]


def test_jin10_smoke_success_and_optional_quote(monkeypatch):
    def fake_post(url, headers, json, timeout):
        assert headers["Authorization"] == "Bearer test-token"
        method = json["method"]
        payload = {"jsonrpc": "2.0", "id": json.get("id"), "result": {}}
        if method == "initialize":
            payload["result"] = {"protocolVersion": "2025-11-25", "serverInfo": {"name": "jin10"}}
        elif method == "tools/list":
            payload["result"] = {"tools": [{"name": "get_quote"}]}
        else:
            payload["result"] = {"content": [{"text": "ok"}]}
        return response(payload)
    monkeypatch.setattr(httpx, "post", fake_post)
    result = check_jin10("test-token", "https://jin10.test/mcp")
    assert result.ok and "get_quote" in result.message
    assert "quote_XAUUSD" in result.detail


def test_mcp_http_auth_failure(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(401, text="no"))
    client = StreamableHttpMcpClient("https://mcp.test")
    try:
        client.initialize()
    except McpError as exc:
        assert "认证失败" in str(exc)
    else:
        raise AssertionError("expected MCP auth error")
