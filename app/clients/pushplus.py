"""微信 PushPlus（pushplus_token）。

接口：POST https://www.pushplus.plus/send（JSON body）
  {"token": ..., "title": ..., "content": ..., "template": "txt", "channel": "wechat"}
返回码：200 受理成功（异步）、903 token 无效、905 未实名、888 积分不足、
900 账号受限、401 未授权、403 IP 未授权。
文档：https://www.pushplus.plus/doc/guide/api.html

默认 dry-run 不实际发送，避免误发；设置 send=True（CLI --send-pushplus /
环境变量 PUSHPLUS_SEND=1）才真正发送。
"""

from __future__ import annotations

import httpx

from app.config import SERVICE_LABELS
from app.results import CheckResult

PUSHPLUS_URL = "https://www.pushplus.plus/send"

CODE_HINTS = {
    200: "受理成功（异步发送）",
    302: "未登录",
    401: "未授权（检查开放接口是否启用）",
    403: "请求 IP 未授权（检查开放接口白名单）",
    500: "系统异常",
    600: "数据异常",
    805: "无权查看",
    888: "积分不足，需充值",
    900: "账号受限（请求过多，停止发送）",
    903: "无效的用户令牌（token 不正确）",
    905: "未实名认证",
    999: "服务端校验错误",
}


def send_pushplus(
    token: str,
    title: str,
    content: str,
    template: str = "txt",
    channel: str = "wechat",
    timeout: float = 30.0,
) -> tuple[int, dict]:
    payload = {
        "token": token,
        "title": title,
        "content": content,
        "template": template,
        "channel": channel,
    }
    resp = httpx.post(PUSHPLUS_URL, json=payload, timeout=timeout)
    resp.raise_for_status()
    try:
        data = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"PushPlus 返回非 JSON: {resp.text[:200]}") from exc
    return int(data.get("code", -1)), data


def check_pushplus(token: str, send: bool = False, timeout: float = 30.0) -> CheckResult:
    label = SERVICE_LABELS["pushplus"]
    if not token:
        return CheckResult("pushplus", label, skipped=True, message="未设置 pushplus_token，跳过")
    if not send:
        return CheckResult(
            "pushplus",
            label,
            ok=True,
            skipped=True,
            message="dry-run：token 已设置，未实际发送（加 --send-pushplus 或 PUSHPLUS_SEND=1 实际发送）",
        )
    try:
        code, data = send_pushplus(
            token,
            title="008 测试环境连通性测试",
            content="PushPlus 连通性测试消息（008 测试环境）",
            timeout=timeout,
        )
    except (httpx.HTTPError, RuntimeError) as exc:
        return CheckResult("pushplus", label, ok=False, message=f"发送请求失败: {exc}")
    hint = CODE_HINTS.get(code, "")
    if code == 200:
        return CheckResult(
            "pushplus",
            label,
            ok=True,
            message=f"发送已受理（code=200 {hint}），流水号 data={str(data.get('data', ''))[:40]}",
            detail={"code": code, "data": str(data.get("data", ""))[:80]},
        )
    return CheckResult(
        "pushplus",
        label,
        ok=False,
        message=f"发送被拒绝 code={code} {hint}；msg={data.get('msg', '')}",
        detail={"code": code, "msg": str(data.get("msg", ""))[:200]},
    )
