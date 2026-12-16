"""Alert fan-out: local JSONL audit plus optional webhook, PushPlus and Telegram."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import httpx

SEVERITY_RANK = {"low": 10, "medium": 20, "high": 30, "critical": 40}


class Notifier:
    def __init__(self, audit_path: str | Path = "data/alerts.jsonl", min_severity: str = "low", timeout: float = 5.0):
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass
        self.audit_path = Path(audit_path)
        self.min_severity = os.getenv("WATCHER_MIN_SEVERITY", min_severity).lower()
        self.timeout = timeout
        self.webhook_url = os.getenv("WATCHER_WEBHOOK_URL", "").strip()
        self.pushplus_token = os.getenv("pushplus_token", os.getenv("PUSHPLUS_TOKEN", "")).strip()
        self.telegram_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    def _allowed(self, severity: str) -> bool:
        return SEVERITY_RANK.get(severity, 0) >= SEVERITY_RANK.get(self.min_severity, 10)

    def notify(self, alert: dict) -> list[str]:
        if not self._allowed(str(alert.get("severity", "low"))):
            return []
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(alert, ensure_ascii=False, default=str) + "\n")
        message = (
            f"[{str(alert.get('severity', 'low')).upper()}] {alert.get('symbol')} · "
            f"{alert.get('rule_id')} · {alert.get('session_tag')} · {alert.get('timestamp')}\n"
            f"{alert.get('description', '')}\n指标: {json.dumps(alert.get('indicators', {}), ensure_ascii=False, default=str)}"
        )
        delivered = ["local_audit"]
        if self.webhook_url:
            try:
                response = httpx.post(self.webhook_url, json=alert, timeout=self.timeout)
                response.raise_for_status()
                delivered.append("webhook")
            except httpx.HTTPError:
                pass
        if self.pushplus_token:
            try:
                response = httpx.post(
                    "https://www.pushplus.plus/send",
                    json={"token": self.pushplus_token, "title": f"盯盘告警 {alert.get('symbol')}", "content": message, "template": "txt"},
                    timeout=self.timeout,
                )
                response.raise_for_status()
                if response.json().get("code") == 200:
                    delivered.append("pushplus")
            except (httpx.HTTPError, ValueError):
                pass
        if self.telegram_token and self.telegram_chat_id:
            try:
                response = httpx.post(
                    f"https://api.telegram.org/bot{self.telegram_token}/sendMessage",
                    json={"chat_id": self.telegram_chat_id, "text": message},
                    timeout=self.timeout,
                )
                response.raise_for_status()
                delivered.append("telegram")
            except httpx.HTTPError:
                pass
        return delivered

    def notify_health(self, finding) -> list[str]:
        now = datetime.now().astimezone().isoformat()
        payload = {
            "rule_id": f"health:{finding.code}", "symbol": finding.symbol,
            "severity": finding.severity, "timestamp": now,
            "session_tag": "HEALTH", "description": finding.message,
            "indicators": {"health_code": finding.code},
        }
        return self.notify(payload)
