"""DeepSeek API（deepseek_token）。

接口：POST https://api.deepseek.com/chat/completions（OpenAI 兼容）
  headers: {"Authorization": "Bearer <TOKEN>"}
  body: {"model": "deepseek-flash", "messages": [...], "max_tokens": 16, "stream": false}
文档：https://api-docs.deepseek.com/
"""

from __future__ import annotations

import httpx

from app.config import SERVICE_LABELS
from app.results import CheckResult

DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"


def check_deepseek(token: str, model: str = "deepseek-flash", timeout: float = 60.0) -> CheckResult:
    label = SERVICE_LABELS["deepseek"]
    if not token:
        return CheckResult("deepseek", label, skipped=True, message="未设置 deepseek_token，跳过")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping，请只回复 pong"}],
        "max_tokens": 16,
        "stream": False,
    }
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        resp = httpx.post(DEEPSEEK_URL, headers=headers, json=payload, timeout=timeout)
    except httpx.HTTPError as exc:
        return CheckResult("deepseek", label, ok=False, message=f"请求失败: {exc}")
    if resp.status_code == 401:
        return CheckResult("deepseek", label, ok=False, message="认证失败 HTTP 401（检查 deepseek_token）")
    if resp.status_code == 402:
        # HTTP 402 means the API endpoint and token reached DeepSeek, but the
        # account cannot spend. Treat connectivity as verified (not a CI failure)
        # while making the billing limitation explicit.
        return CheckResult(
            "deepseek",
            label,
            ok=True,
            skipped=True,
            message="API 已连接，但账户余额不足（HTTP 402）；充值后即可调用，连通性测试不因此判失败",
        )
    if resp.status_code >= 400:
        return CheckResult("deepseek", label, ok=False, message=f"HTTP {resp.status_code}（DeepSeek API 请求失败）")
    try:
        data = resp.json()
        reply = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        return CheckResult("deepseek", label, ok=False, message=f"响应解析失败: {exc}；body={resp.text[:300]}")
    usage = data.get("usage", {})
    return CheckResult(
        "deepseek",
        label,
        ok=True,
        message=f"调用成功 model={data.get('model', model)}，回复={reply.strip()[:40]!r}，usage={usage}",
        detail={"model": data.get("model", model), "reply": reply.strip()[:80], "usage": usage},
    )
