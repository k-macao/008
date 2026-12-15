"""Priority-routed read-only notifications (PushPlus / Webhook / Telegram).

All credentials come from environment variables.  Nothing here can place a
trade or touch a brokerage account.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import httpx

from watcher.config_loader import Settings

PRIORITY_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
PUSHPLUS_URL = "https://www.pushplus.plus/send"


class NotificationError(RuntimeError):
    pass


@dataclass
class NotificationResult:
    channel: str
    ok: bool
    detail: str = ""


@dataclass
class NotificationMessage:
    title: str
    html: str
    text: str
    priority: str = "LOW"


@dataclass
class NotificationBatch:
    results: list[NotificationResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.results) if self.results else False

    @property
    def any_ok(self) -> bool:
        return any(r.ok for r in self.results)

    def by_channel(self, channel: str) -> NotificationResult | None:
        for result in self.results:
            if result.channel == channel:
                return result
        return None


def _env_first(names: list[str] | tuple[str, ...] | None) -> str:
    for name in names or []:
        value = os.environ.get(str(name), "").strip()
        if value:
            return value
    return ""


def _priority_value(name: str) -> int:
    return PRIORITY_ORDER.get(str(name).upper(), 0)


class Notifier:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._transport = transport
        self._client: httpx.Client | None = None

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            kwargs: dict[str, Any] = {"follow_redirects": True}
            if self._transport is not None:
                kwargs["transport"] = self._transport
            self._client = httpx.Client(**kwargs)
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    # -------------------------------------------------------------- channels
    @staticmethod
    def send_pushplus(
        token: str,
        title: str,
        content: str,
        *,
        template: str = "html",
        client: httpx.Client | None = None,
        timeout: float = 20.0,
    ) -> str:
        if not token:
            raise NotificationError("pushplus: token is empty")
        own_client = client is None
        http_client = client or httpx.Client(follow_redirects=True)
        try:
            resp = http_client.post(
                PUSHPLUS_URL,
                json={
                    "token": token,
                    "title": title,
                    "content": content,
                    "template": template,
                    "channel": "wechat",
                },
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise NotificationError(f"pushplus request failed: {exc}") from exc
        finally:
            if own_client:
                http_client.close()
        code = int(data.get("code", -1))
        if code != 200:
            raise NotificationError(
                f"pushplus rejected code={code} msg={str(data.get('msg', ''))[:200]}"
            )
        return f"accepted data={str(data.get('data', ''))[:40]}"

    @staticmethod
    def send_webhook(
        url: str,
        message: NotificationMessage,
        *,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
    ) -> str:
        if not url:
            raise NotificationError("webhook: url is empty")
        own_client = client is None
        http_client = client or httpx.Client(follow_redirects=True)
        try:
            resp = http_client.post(
                url,
                json={
                    "source": "hk-watch-alphalab",
                    "title": message.title,
                    "text": message.text,
                    "html": message.html,
                    "priority": message.priority,
                },
                timeout=timeout,
            )
            resp.raise_for_status()
            return f"HTTP {resp.status_code}"
        except httpx.HTTPStatusError as exc:
            raise NotificationError(
                f"webhook HTTP {exc.response.status_code}"
            ) from exc
        except httpx.HTTPError as exc:
            raise NotificationError(
                f"webhook request failed: {type(exc).__name__}"
            ) from exc
        finally:
            if own_client:
                http_client.close()

    @staticmethod
    def send_telegram(
        bot_token: str,
        chat_id: str,
        text: str,
        *,
        client: httpx.Client | None = None,
        timeout: float = 15.0,
    ) -> str:
        if not bot_token or not chat_id:
            raise NotificationError("telegram: bot token or chat id is empty")
        own_client = client is None
        http_client = client or httpx.Client(follow_redirects=True)
        try:
            resp = http_client.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={"chat_id": chat_id, "text": text[:4096]},
                timeout=timeout,
            )
            resp.raise_for_status()
            return f"HTTP {resp.status_code}"
        except httpx.HTTPStatusError as exc:
            raise NotificationError(
                f"telegram HTTP {exc.response.status_code}"
            ) from exc
        except httpx.HTTPError as exc:
            raise NotificationError(
                f"telegram request failed: {type(exc).__name__}"
            ) from exc
        finally:
            if own_client:
                http_client.close()

    # ---------------------------------------------------------------- routing
    def notify(self, message: NotificationMessage) -> NotificationBatch:
        batch = NotificationBatch()
        priority = _priority_value(message.priority)
        for channel, raw_cfg in self.settings.notifications.items():
            cfg = dict(raw_cfg or {})
            if not cfg.get("enabled", False):
                continue
            if priority < _priority_value(cfg.get("min_priority", "LOW")):
                continue
            try:
                if channel == "pushplus":
                    token = _env_first(cfg.get("token_env", ["PUSHPLUS_TOKEN"]))
                    detail = self.send_pushplus(
                        token,
                        message.title,
                        message.html if str(cfg.get("template", "html")) == "html" else message.text,
                        template=str(cfg.get("template", "html")),
                        client=self._get_client(),
                        timeout=float(cfg.get("timeout_seconds", 20)),
                    )
                elif channel == "webhook":
                    url = _env_first(cfg.get("url_env", ["WATCH_WEBHOOK_URL"]))
                    detail = self.send_webhook(
                        url,
                        message,
                        client=self._get_client(),
                        timeout=float(cfg.get("timeout_seconds", 10)),
                    )
                elif channel == "telegram":
                    bot = _env_first(cfg.get("bot_token_env", ["TELEGRAM_BOT_TOKEN"]))
                    chat = _env_first(cfg.get("chat_id_env", ["TELEGRAM_CHAT_ID"]))
                    detail = self.send_telegram(
                        bot,
                        chat,
                        message.text,
                        client=self._get_client(),
                        timeout=float(cfg.get("timeout_seconds", 15)),
                    )
                else:
                    raise NotificationError(f"unknown channel {channel!r}")
                batch.results.append(NotificationResult(channel, True, detail))
            except Exception as exc:  # noqa: BLE001 - report all channel failures
                batch.results.append(NotificationResult(channel, False, str(exc)))
        return batch
