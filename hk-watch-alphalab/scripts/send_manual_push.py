#!/usr/bin/env python
"""Send a manually authored message through the project's notification channels.

The GitHub Actions wrapper passes the message via environment variables so the
body is never interpolated into a shell command:

    PUSH_TITLE        plain-text title
    PUSH_CONTENT_B64  UTF-8 content, base64 encoded
    PUSH_FORMAT       "html" or "text"

Only environment-configured channels (PushPlus / webhook / Telegram) are used;
tokens are never printed.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import html
import os
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from watcher.config_loader import load_settings  # noqa: E402
from watcher.outputs.notifier import NotificationMessage, Notifier  # noqa: E402


def strip_html(value: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", "", value)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>|</h[1-6]>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def build_message(title: str, content: str, fmt: str, priority: str) -> NotificationMessage:
    fmt = (fmt or "html").strip().lower()
    if fmt not in {"html", "text"}:
        raise ValueError("format must be 'html' or 'text'")
    if fmt == "html":
        html_body = content
        text_body = strip_html(content)
    else:
        text_body = content
        html_body = (
            '<pre style="font-family:\'Courier New\',monospace;white-space:pre-wrap;'
            'background:#000014;color:#ccf7ff;padding:12px;border:2px solid #23f0ff">'
            + html.escape(content)
            + "</pre>"
        )
    return NotificationMessage(
        title=title[:120],
        html=html_body,
        text=text_body,
        priority=priority,
    )


def _decode_content(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("message content is empty")
    try:
        return base64.b64decode(raw, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as exc:
        raise ValueError("PUSH_CONTENT_B64 is not valid base64 UTF-8") from exc


def main(argv: list[str] | None = None) -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(description="Send one manual hk-watch message")
    parser.add_argument("--config-dir", default=str(PROJECT_ROOT / "watcher" / "config"))
    parser.add_argument("--title", default=os.environ.get("PUSH_TITLE", ""))
    parser.add_argument("--content-file", default="")
    parser.add_argument("--content-b64", default=os.environ.get("PUSH_CONTENT_B64", ""))
    parser.add_argument("--format", default=os.environ.get("PUSH_FORMAT", "html"))
    parser.add_argument("--priority", default=os.environ.get("PUSH_PRIORITY", "LOW"))
    args = parser.parse_args(argv)
    title = (args.title or "").strip() or "HK-WATCH 公告"
    try:
        if args.content_file:
            content = Path(args.content_file).read_text(encoding="utf-8")
        else:
            content = _decode_content(args.content_b64)
        message = build_message(title, content, args.format, args.priority)
    except (OSError, ValueError) as exc:
        print(f"manual push failed: {exc}", file=sys.stderr)
        return 2

    settings = load_settings(Path(args.config_dir) / "settings.yaml")
    notifier = Notifier(settings)
    try:
        batch = notifier.notify(message)
    finally:
        notifier.close()
    if not batch.results:
        print("manual push failed: no enabled notification channel", file=sys.stderr)
        return 1
    text = "; ".join(
        f"{r.channel}:{'OK' if r.ok else 'FAIL'}({r.detail[:160]})" for r in batch.results
    )
    print(text)
    return 0 if batch.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
