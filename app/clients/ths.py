"""同花顺 iFinD（ths_token，即 refresh_token）。

流程：
  1. POST https://quantapi.51ifind.com/api/v1/get_access_token
     headers: {"refresh_token": "<ths_token>", "Content-Type": "application/json"}
     → data.access_token（24 小时有效）
  2. 后续接口带 header {"access_token": ...} 调用 quantapi.51ifind.com/api/v1/*

refresh_token 获取：iFinD 超级命令客户端 → 工具 → refresh_token 查询，
或登录 https://quantapi.51ifind.com 在账号信息中查看。

本测试只做第 1 步（换取 access_token），不消耗行情/基础数据额度。
"""

from __future__ import annotations

import httpx

from app.config import SERVICE_LABELS, mask_token
from app.results import CheckResult

THS_BASE = "https://quantapi.51ifind.com/api/v1"
GET_ACCESS_TOKEN_URL = f"{THS_BASE}/get_access_token"


class ThsError(RuntimeError):
    pass


def exchange_access_token(refresh_token: str, timeout: float = 30.0) -> str:
    headers = {"refresh_token": refresh_token, "Content-Type": "application/json"}
    try:
        resp = httpx.post(GET_ACCESS_TOKEN_URL, headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:
        raise ThsError(f"网络错误: {exc}") from exc
    if resp.status_code >= 400:
        raise ThsError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise ThsError(f"返回非 JSON: {resp.text[:200]}") from exc
    errorcode = data.get("errorcode")
    if errorcode not in (0, None):
        raise ThsError(f"errorcode={errorcode} errmsg={data.get('errmsg', '')}")
    access_token = (data.get("data") or {}).get("access_token", "")
    if not access_token:
        raise ThsError(f"未返回 access_token: {str(data)[:300]}")
    return access_token


def check_ths(token: str, timeout: float = 30.0) -> CheckResult:
    label = SERVICE_LABELS["ths"]
    if not token:
        return CheckResult("ths", label, skipped=True, message="未设置 ths_token，跳过")
    try:
        access_token = exchange_access_token(token, timeout=timeout)
    except ThsError as exc:
        return CheckResult(
            "ths",
            label,
            ok=False,
            message=f"refresh_token 换取 access_token 失败: {exc}（确认 ths_token 填的是 refresh_token）",
        )
    return CheckResult(
        "ths",
        label,
        ok=True,
        message=f"refresh_token → access_token 交换成功（access_token={mask_token(access_token)}，24h 有效）",
        detail={"access_token_masked": mask_token(access_token)},
    )
