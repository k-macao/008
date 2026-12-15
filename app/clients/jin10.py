"""金十数据 MCP（j10_token）。

官方接入：
  url: https://mcp.jin10.com/mcp
  headers: {"Authorization": "Bearer <TOKEN>"}
  协议版本：2025-11-25
工具（以 tools/list 实际返回为准）：get_quote / list_flash / search_flash /
list_news / search_news / get_news / list_calendar
文档：https://mcp.jin10.com/app/
"""

from __future__ import annotations

from app.config import SERVICE_LABELS
from app.mcp_client import McpError, StreamableHttpMcpClient
from app.results import CheckResult


def build_mcp_config(token: str, url: str = "https://mcp.jin10.com/mcp") -> dict:
    return {
        "mcpServers": {
            "jin10-mcp": {
                "type": "http",
                "url": url,
                "headers": {"Authorization": f"Bearer {token}"},
            }
        }
    }


def check_jin10(token: str, url: str, timeout: float = 30.0) -> CheckResult:
    label = SERVICE_LABELS["jin10"]
    if not token:
        return CheckResult("jin10", label, skipped=True, message="未设置 j10_token，跳过")
    client = StreamableHttpMcpClient(
        url=url,
        headers={"Authorization": f"Bearer {token}"},
        protocol_version="2025-11-25",
        timeout=timeout,
    )
    try:
        init, tools = client.handshake_and_list_tools()
    except McpError as exc:
        return CheckResult("jin10", label, ok=False, message=f"连接/握手失败: {exc}")
    names = [t.get("name", "?") for t in tools]
    detail: dict = {
        "server": (init.get("serverInfo", {}) or {}).get("name", "") if isinstance(init, dict) else "",
        "tools": names,
    }
    message = f"握手成功，tools/list 返回 {len(names)} 个工具: {', '.join(names[:8])}"
    # best-effort：若有 get_quote，顺手查一下黄金报价验证数据通路（失败不影响整体判定）
    if "get_quote" in names:
        try:
            quote = client.call_tool("get_quote", {"code": "XAUUSD"})
            detail["quote_XAUUSD"] = str(quote)[:300]
            message += "；get_quote(XAUUSD) 调用成功"
        except McpError as exc:
            detail["quote_error"] = str(exc)[:300]
            message += f"；get_quote 试调用失败（不影响连通性判定）: {exc}"
    return CheckResult("jin10", label, ok=True, message=message, detail=detail)
