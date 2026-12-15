"""环境变量读取与 Token 掩码。

GitHub Secrets 变量名（小写）：
  sina_token / pushplus_token / j10_token / deepseek_token / ths_token

程序同时兼容大写写法，优先级见 TOKEN_ENV_NAMES；旧拼写 deepserk_token
仅作为向后兼容别名。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

try:  # 本地 .env 支持（CI 环境无此文件时静默跳过）
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass


# 每个服务按优先级排列的环境变量名（第一个是 GitHub Secret 原名）
TOKEN_ENV_NAMES: dict[str, list[str]] = {
    "sina": ["sina_token", "SINA_TOKEN", "SINA_MCP_TOKEN"],
    "pushplus": ["pushplus_token", "PUSHPLUS_TOKEN"],
    "jin10": ["j10_token", "J10_TOKEN", "JIN10_TOKEN", "JIN10_MCP_TOKEN", "JIN10_BEARER_TOKEN"],
    "deepseek": ["deepseek_token", "DEEPSEEK_TOKEN", "DEEPSEEK_API_KEY", "deepserk_token"],
    "ths": ["ths_token", "THS_TOKEN", "THS_REFRESH_TOKEN", "IFIND_REFRESH_TOKEN"],
}

SERVICE_LABELS: dict[str, str] = {
    "sina": "新浪财经 MCP",
    "pushplus": "微信 PushPlus",
    "jin10": "金十数据 MCP",
    "deepseek": "DeepSeek API",
    "ths": "同花顺 iFinD",
}


def mask_token(token: str | None) -> str:
    """日志脱敏：只保留前 4 / 后 4。"""
    if not token:
        return "(未设置)"
    token = token.strip()
    if len(token) <= 8:
        return "****"
    return f"{token[:4]}****{token[-4:]}"


def _first_env(names: list[str]) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


@dataclass
class Settings:
    sina_token: str = ""
    pushplus_token: str = ""
    j10_token: str = ""
    deepseek_token: str = ""
    ths_token: str = ""
    deepseek_model: str = "deepseek-flash"
    sina_mcp_url: str = "https://mcp.finance.sina.com.cn/mcp-http"
    jin10_mcp_url: str = "https://mcp.jin10.com/mcp"
    pushplus_send: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            sina_token=_first_env(TOKEN_ENV_NAMES["sina"]),
            pushplus_token=_first_env(TOKEN_ENV_NAMES["pushplus"]),
            j10_token=_first_env(TOKEN_ENV_NAMES["jin10"]),
            deepseek_token=_first_env(TOKEN_ENV_NAMES["deepseek"]),
            ths_token=_first_env(TOKEN_ENV_NAMES["ths"]),
            deepseek_model=os.environ.get("DEEPSEEK_MODEL", "deepseek-flash").strip() or "deepseek-flash",
            sina_mcp_url=os.environ.get("SINA_MCP_URL", "https://mcp.finance.sina.com.cn/mcp-http").strip()
            or "https://mcp.finance.sina.com.cn/mcp-http",
            jin10_mcp_url=os.environ.get("JIN10_MCP_URL", "https://mcp.jin10.com/mcp").strip()
            or "https://mcp.jin10.com/mcp",
            pushplus_send=os.environ.get("PUSHPLUS_SEND", "0").strip().lower() in {"1", "true", "yes"},
        )

    def token_for(self, service: str) -> str:
        return {
            "sina": self.sina_token,
            "pushplus": self.pushplus_token,
            "jin10": self.j10_token,
            "deepseek": self.deepseek_token,
            "ths": self.ths_token,
        }[service]

    def missing(self) -> list[str]:
        """返回缺失 token 的服务名列表。"""
        return [name for name in SERVICE_LABELS if not self.token_for(name)]

    def masked_summary(self) -> dict[str, str]:
        return {name: mask_token(self.token_for(name)) for name in SERVICE_LABELS}
