"""新浪财经 MCP（sina_token）。

官方接入：Streamable HTTP（推荐）
  url: https://mcp.finance.sina.com.cn/mcp-http
  headers: {"X-Auth-Token": "<TOKEN>"}
SSE 备用：https://mcp.finance.sina.com.cn/sse?token=<TOKEN>
文档：https://zyhub.finance.sina.cn/help/mcp
"""

from __future__ import annotations

from app.config import SERVICE_LABELS
from app.mcp_client import McpError, StreamableHttpMcpClient
from app.results import CheckResult


def build_mcp_config(token: str, url: str = "https://mcp.finance.sina.com.cn/mcp-http") -> dict:
    """生成 Cursor / CherryStudio 等客户端的 MCP 配置（不要把真实 token 提交到 git）。"""
    return {
        "mcpServers": {
            "sinafinance-http": {
                "type": "streamable-http",
                "url": url,
                "headers": {"X-Auth-Token": token},
            }
        }
    }


def check_sina(token: str, url: str, timeout: float = 30.0) -> CheckResult:
    label = SERVICE_LABELS["sina"]
    if not token:
        return CheckResult("sina", label, skipped=True, message="未设置 sina_token，跳过")
    client = StreamableHttpMcpClient(
        url=url,
        headers={"X-Auth-Token": token},
        protocol_version="2025-03-26",
        timeout=timeout,
    )
    try:
        init, tools = client.handshake_and_list_tools()
    except McpError as exc:
        return CheckResult("sina", label, ok=False, message=f"连接/握手失败: {exc}")
    names = [t.get("name", "?") for t in tools]
    server_info = init.get("serverInfo", {}) if isinstance(init, dict) else {}
    return CheckResult(
        "sina",
        label,
        ok=True,
        message=f"握手成功，tools/list 返回 {len(names)} 个工具: {', '.join(names[:8])}"
        + ("…" if len(names) > 8 else ""),
        detail={
            "server": server_info.get("name", ""),
            "server_version": server_info.get("version", ""),
            "protocol": init.get("protocolVersion", "") if isinstance(init, dict) else "",
            "tools": names,
        },
    )
