"""Watcher main loop / one-shot cycle.

CLI examples::

    python -m watcher.main --once
    python -m watcher.main --loop --interval 60
    python -m watcher.main --once --force-push --docs-dir docs

The watcher is strictly read-only: it fetches market data, computes causal
indicators, evaluates pre-approved rules and writes a static dashboard / sends
a PushPlus/Webhook/Telegram notification.  No broker or order API exists here.
"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import time
from datetime import datetime, time as dtime, timedelta
from html import escape as html_escape
from pathlib import Path
from typing import Any

from watcher.collectors.hk_feed import FeedError, HKFeed
from watcher.collectors.investment_council import build_investment_council
from watcher.collectors.hk_market import (
    AH_SORT_LABEL,
    AH_UNIVERSE_LABEL,
    VOLUME_RATIO_HIGH,
    SORT_LABELS,
    UNIVERSE_LABELS,
    fetch_ah_top_volume,
    fetch_hk_top_volume,
)
from watcher.collectors.transmission_live import (
    fetch_transmission_live,
    generate_ai_analysis,
)
from watcher.config_loader import (
    DEFAULT_PUSH_SLOTS_HKT,
    Instrument,
    Settings,
    Watchlist,
    load_config,
)
from watcher.core.health_guard import HealthGuard, HealthStatus
from watcher.core.indicator_engine import IndicatorEngine, InstrumentSpec
from watcher.core.rule_matcher import RuleMatcher, RuleSet, load_ruleset
from watcher.core.session_tagger import (
    HKT,
    Session,
    is_continuous_session,
    session_for,
    session_label,
    to_hkt,
)
from watcher.models import Alert, Quote, to_jsonable
from watcher.outputs.dashboard import DISCLAIMER, DashboardBuilder
from watcher.outputs.notifier import NotificationMessage, Notifier

log = logging.getLogger("hk_watch")
MAX_FALLBACK_AGE = timedelta(hours=96)
# 官方月度序列通常在下一次发布前仍是最新可得值；保留更长但仍有限的兜底窗。
INDICATOR_FALLBACK_MAX_AGE = {
    "ggr": timedelta(days=45),
    "cpi": timedelta(days=45),
}

# 每天 4 次自动推送（香港时间）：10:15 / 13:15 / 14:30 / 15:45；
# 实际以 settings.yaml 的 push.slot_times_hkt 为准，此处仅作缺省回退。
DEFAULT_SLOTS = list(DEFAULT_PUSH_SLOTS_HKT)


# ---------------------------------------------------------------------------
# state helpers


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "push": {
            "sent": {},
            "last_summary_at": None,
            "last_result": "",
        },
        "health": {"paused_by_symbol": {}},
        "health_guards": {},
        "last_cycle_at": None,
    }


def load_state(path: str | Path) -> dict[str, Any]:
    state = _default_state()
    p = Path(path)
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                state.update(raw)
        except (OSError, ValueError):
            log.warning("could not read state file %s; starting fresh", p)
    push = state.get("push")
    if not isinstance(push, dict):
        push = {}
        state["push"] = push
    push.setdefault("sent", {})
    if not isinstance(push["sent"], dict):
        push["sent"] = {}
    push.setdefault("last_summary_at", None)
    push.setdefault("last_result", "")
    health = state.get("health")
    if not isinstance(health, dict):
        health = {}
        state["health"] = health
    health.setdefault("paused_by_symbol", {})
    if not isinstance(state.get("health_guards"), dict):
        state["health_guards"] = {}
    return state


def save_state(path: str | Path, state: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(to_jsonable(state), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def _read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _snapshot_age_minutes(
    value: Any,
    now: datetime,
    max_age: timedelta = MAX_FALLBACK_AGE,
) -> int | None:
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=HKT)
    age = (now.astimezone(HKT) - timestamp.astimezone(HKT)).total_seconds()
    if age < -300 or age > max_age.total_seconds():
        return None
    return max(0, int(age // 60))


def _load_cached_market_snapshot(
    docs_dir: Path,
    key: str,
    now: datetime,
    *,
    expected: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Reuse only a recent complete ranking for the same query; preserve its timestamp."""
    cache_path = docs_dir / "data" / f"{key}_cache.json"
    cached = _read_json_file(cache_path)
    latest = _read_json_file(docs_dir / "data" / "latest.json")
    candidates = [cached, latest.get(key) if isinstance(latest, dict) else None]
    for value in candidates:
        if not isinstance(value, dict) or not value.get("rows") or value.get("fallback_used"):
            continue
        if expected and any(value.get(name) != expected_value for name, expected_value in expected.items()):
            continue
        age = _snapshot_age_minutes(value.get("as_of"), now)
        if age is None:
            continue
        snapshot = copy.deepcopy(value)
        snapshot["fallback_used"] = True
        snapshot["fallback_age_minutes"] = age
        snapshot["partial"] = True
        snapshot["errors"] = [
            f"本轮排行榜数据源暂不可用，显示上次有效数据（约 {age} 分钟前）；请留意数据时间。"
        ]
        return snapshot
    return None


def _merge_transmission_fallback(
    current: dict[str, Any], previous: dict[str, Any] | None, now: datetime
) -> dict[str, Any]:
    """Fill missing live indicators from a recent snapshot and label them stale."""
    result = copy.deepcopy(current)
    current_indicators = result.get("indicators") or {}
    previous_indicators = (previous or {}).get("indicators") or {}
    used: list[dict[str, Any]] = []
    for indicator_id, item in current_indicators.items():
        if not isinstance(item, dict) or not item.get("missing"):
            continue
        old = previous_indicators.get(indicator_id)
        if not isinstance(old, dict) or old.get("missing"):
            continue
        source_time = (
            old.get("stale_as_of") or old.get("as_of") or (previous or {}).get("as_of")
        )
        age = _snapshot_age_minutes(
            source_time, now, INDICATOR_FALLBACK_MAX_AGE.get(indicator_id, MAX_FALLBACK_AGE)
        )
        if age is None:
            continue
        cached = copy.deepcopy(old)
        base_display = str(cached.get("fresh_display") or cached.get("display") or cached.get("label") or indicator_id)
        cached["fresh_display"] = base_display
        cached["display"] = f"{base_display}（沿用上次有效数据，约 {age} 分钟前）"
        cached["missing"] = False
        cached["stale"] = True
        cached["stale_as_of"] = source_time
        cached["stale_age_minutes"] = age
        current_indicators[indicator_id] = cached
        used.append({"id": indicator_id, "label": cached.get("label", indicator_id), "source": cached.get("source") or cached.get("source_name"), "age_minutes": age, "as_of": source_time})

    if used:
        result["fallback_indicators"] = used
        result["source_note"] = str(result.get("source_note") or "") + "；部分指标沿用最近有效数据"
        for case in result.get("cases") or []:
            driver_ids = [item.get("id") for item in case.get("drivers") or []]
            target_ids = [item.get("id") for item in case.get("targets") or []]
            if driver_ids:
                driver_text = "；".join(str(current_indicators.get(key, {}).get("display", "数据缺失")) for key in driver_ids)
            else:
                driver_text = str(case.get("event") or "无实时驱动数据")
            target_text = "；".join(str(current_indicators.get(key, {}).get("display", "数据缺失")) for key in target_ids)
            case["data_line"] = f"外部/宏观指标：{driver_text}；相关港股：{target_text}"
    return result


def _stale_transmission_snapshot(previous: dict[str, Any] | None, now: datetime) -> dict[str, Any] | None:
    if not isinstance(previous, dict):
        return None
    age = _snapshot_age_minutes(previous.get("as_of"), now)
    if age is None:
        return None
    stale = copy.deepcopy(previous)
    fallback_items: list[dict[str, Any]] = []
    for indicator_id, item in (stale.get("indicators") or {}).items():
        if not isinstance(item, dict) or item.get("missing"):
            continue
        source_time = item.get("stale_as_of") or item.get("as_of") or previous.get("as_of")
        item_age = _snapshot_age_minutes(
            source_time, now, INDICATOR_FALLBACK_MAX_AGE.get(indicator_id, MAX_FALLBACK_AGE)
        )
        if item_age is None:
            continue
        base_display = str(item.get("fresh_display") or item.get("display") or item.get("label") or indicator_id)
        item["fresh_display"] = base_display
        item["display"] = f"{base_display}（沿用上次有效数据，约 {item_age} 分钟前）"
        item["stale"] = True
        item["stale_as_of"] = source_time
        item["stale_age_minutes"] = item_age
        fallback_items.append({"id": indicator_id, "label": item.get("label", indicator_id), "source": item.get("source") or item.get("source_name"), "age_minutes": item_age, "as_of": source_time})
    if not fallback_items:
        return None
    stale["fallback_used"] = True
    stale["fallback_age_minutes"] = age
    stale["fallback_indicators"] = fallback_items
    stale["errors"] = ["本轮跨市场数据采集失败，临时展示上次有效快照；请以各指标原始数据时间为准。"]
    stale["source_note"] = str(stale.get("source_note") or "") + "；本轮采集失败，沿用最近有效快照"
    return stale


def _prune_sent(sent: dict[str, Any], today: datetime) -> None:
    cutoff = today.date() - timedelta(days=14)
    for day in list(sent.keys()):
        try:
            if datetime.strptime(str(day), "%Y-%m-%d").date() < cutoff:
                sent.pop(day, None)
        except ValueError:
            sent.pop(day, None)


# ---------------------------------------------------------------------------
# schedule helpers


def _parse_slot(slot: str) -> dtime:
    hh, mm = str(slot).strip().split(":")
    return dtime(int(hh), int(mm))


def _due_slot(
    now_hkt: datetime,
    slots: list[str],
    grace_minutes: int,
    sent_today: list[str],
) -> str | None:
    due: list[tuple[datetime, str]] = []
    for slot in slots:
        try:
            slot_time = _parse_slot(slot)
        except (TypeError, ValueError):
            continue
        slot_dt = now_hkt.replace(
            hour=slot_time.hour, minute=slot_time.minute, second=0, microsecond=0
        )
        if slot in sent_today:
            continue
        if slot_dt <= now_hkt < slot_dt + timedelta(minutes=max(grace_minutes, 0)):
            due.append((slot_dt, slot))
    if not due:
        return None
    due.sort()
    return due[-1][1]


def _next_slot(now_hkt: datetime, slots: list[str]) -> str:
    parsed: list[tuple[dtime, str]] = []
    for slot in slots:
        try:
            parsed.append((_parse_slot(slot), slot))
        except (TypeError, ValueError):
            continue
    parsed.sort()
    for offset in range(0, 10):
        day = now_hkt.date() + timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        for slot_time, slot in parsed:
            candidate = datetime.combine(day, slot_time).replace(tzinfo=HKT)
            if candidate > now_hkt:
                if offset == 0:
                    return slot
                return candidate.strftime("%m-%d %H:%M")
    return "--"


def _push_payload(
    settings: Settings,
    state: dict[str, Any],
    now_hkt: datetime,
) -> dict[str, Any]:
    today = now_hkt.strftime("%Y-%m-%d")
    sent_today = list((state.get("push", {}).get("sent", {}) or {}).get(today, []))
    push = state.get("push", {}) or {}
    return {
        "enabled": bool(settings.push.enabled),
        "slots": list(settings.push.slot_times_hkt or DEFAULT_SLOTS),
        "sent_today": sent_today,
        "next_slot": _next_slot(now_hkt, list(settings.push.slot_times_hkt or DEFAULT_SLOTS)),
        "last_summary_at": push.get("last_summary_at"),
        "last_result": push.get("last_result") or "",
    }


# ---------------------------------------------------------------------------
# health aggregation


def _make_guards(
    watchlist: Watchlist, settings: Settings, state: dict[str, Any]
) -> dict[str, HealthGuard]:
    snapshots = state.get("health_guards", {}) or {}
    guards: dict[str, HealthGuard] = {}
    for inst in watchlist.targets():
        guard = HealthGuard(
            max_delay_seconds=settings.health.max_delay_seconds,
            heartbeat_timeout_seconds=settings.health.heartbeat_timeout_seconds,
            max_jump_pct=settings.health.max_jump_pct,
            jump_window_seconds=settings.health.jump_window_seconds,
        )
        guard.restore(snapshots.get(inst.code))
        guards[inst.code] = guard
    return guards


def _aggregate_health(
    statuses: dict[str, HealthStatus],
    *,
    market_open: bool,
    bars_missing: list[str],
    target_source: str | None,
) -> dict[str, Any]:
    values = list(statuses.values())
    paused = any(v.paused for v in values)
    stale = any(v.stale for v in values)
    no_heartbeat = any(v.no_heartbeat for v in values)
    jump = any(v.jump for v in values)
    statuses_healthy = all(v.healthy for v in values) if values else True
    healthy = statuses_healthy and not bars_missing
    reasons: list[str] = []
    if not market_open:
        reasons.append("非交易时段，不判定行情延迟")
    else:
        for v in values:
            if v.reason and v.reason != "行情正常" and v.reason not in reasons:
                reasons.append(v.reason)
    if bars_missing:
        reasons.append("历史K线缺失: " + ",".join(bars_missing))
    source = target_source
    if source is None:
        sources = [v.source for v in values if v.source]
        source = sources[0] if sources else None
    delays = [v.delay_seconds for v in values if v.delay_seconds is not None]
    heartbeats = [v.heartbeat_age_seconds for v in values if v.heartbeat_age_seconds is not None]
    return {
        "healthy": healthy,
        "paused": paused,
        "stale": stale,
        "no_heartbeat": no_heartbeat,
        "jump": jump,
        "delay_seconds": max(delays) if delays else None,
        "heartbeat_age_seconds": max(heartbeats) if heartbeats else None,
        "reason": "；".join(reasons) if reasons else "行情正常",
        "source": source,
        "market_open": market_open,
        "events": [],
        "by_symbol": {
            code: {
                "healthy": v.healthy,
                "paused": v.paused,
                "stale": v.stale,
                "no_heartbeat": v.no_heartbeat,
                "jump": v.jump,
                "delay_seconds": v.delay_seconds,
                "heartbeat_age_seconds": v.heartbeat_age_seconds,
                "reason": v.reason,
                "source": v.source,
            }
            for code, v in statuses.items()
        },
    }


# ---------------------------------------------------------------------------
# payload formatting


def _quote_payload(quote: Quote | None) -> dict[str, Any] | None:
    if quote is None:
        return None
    return {
        "price": quote.price,
        "change": quote.change,
        "change_pct": quote.change_pct,
        "open": quote.open,
        "high": quote.high,
        "low": quote.low,
        "prev_close": quote.prev_close,
        "volume": quote.volume,
        "turnover": quote.turnover,
        "timestamp": quote.timestamp,
        "source": quote.source,
        "name": quote.name,
        "currency": quote.currency,
    }


def _benchmark_quote_payload(
    watchlist: Watchlist, code: str, quotes: dict[str, Quote]
) -> dict[str, Any] | None:
    benchmark = watchlist.benchmark_for(code)
    if benchmark is None:
        return None
    quote = quotes.get(benchmark.code)
    if quote is None:
        return None
    return {
        "code": benchmark.code,
        "name": benchmark.name,
        "price": quote.price,
        "change_pct": quote.change_pct,
        "timestamp": quote.timestamp,
        "source": quote.source,
    }


def _sparkline(bars: list[Any], *, max_points: int = 120) -> list[dict[str, Any]]:
    continuous = [b for b in bars if is_continuous_session(session_for(b.timestamp))]
    if not continuous:
        return []
    latest_date = max(to_hkt(b.timestamp).date() for b in continuous)
    day_bars = [
        b for b in continuous if to_hkt(b.timestamp).date() == latest_date
    ]
    day_bars = sorted(day_bars, key=lambda b: b.timestamp)[-max_points:]
    return [{"t": b.timestamp, "c": float(b.close)} for b in day_bars]


def _rules_payload(ruleset: RuleSet) -> list[dict[str, Any]]:
    result = []
    for rule in ruleset.rules:
        result.append(
            {
                "id": rule.id,
                "name": rule.name,
                "enabled": rule.enabled,
                "priority": rule.priority,
                "conditions": [
                    {"metric": c.metric, "op": c.op, "value": c.value}
                    for c in rule.conditions
                ],
                "cooldown_seconds": rule.cooldown_seconds,
                "reset_metric": rule.reset_metric,
                "reset_below": rule.reset_below,
                "reset_above": rule.reset_above,
            }
        )
    return result


def _fmt_price(value: Any) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "--"
    a = abs(n)
    digits = 0 if a >= 1000 else 3 if a >= 1 else 4
    return f"{n:,.{digits}f}"


def _fmt_pct(value: Any) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "--"
    return f"{n:+.2f}%"


def _fmt_ratio(value: Any) -> str:
    try:
        return f"{float(value):.2f}x"
    except (TypeError, ValueError):
        return "--"


def _alert_time(value: Any) -> str:
    try:
        return datetime.fromisoformat(str(value)).astimezone(HKT).strftime("%H:%M")
    except (TypeError, ValueError):
        return "--"


def _fmt_scaled(value: Any, unit: str = "", *, signed: bool = False) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "--"
    if number != number:
        return "--"
    prefix = "+" if signed and number > 0 else ""
    magnitude = abs(number)
    if magnitude >= 100_000_000:
        core = f"{number / 100_000_000:.2f}亿"
    elif magnitude >= 10_000:
        core = f"{number / 10_000:.1f}万"
    else:
        core = f"{number:.0f}"
    return f"{prefix}{core}{unit}"


def _brief_label(brief: Any, value_formatter: Any) -> str:
    if not isinstance(brief, dict):
        return ""
    name = str(brief.get("name") or brief.get("code") or "--")
    return f"{name} {value_formatter(brief.get('value'))}"


def _market_time(value: Any) -> str:
    try:
        return datetime.fromisoformat(str(value)).astimezone(HKT).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return "--"


def _render_top_volume(
    top_volume: dict[str, Any],
    highlights: set[str],
) -> tuple[list[str], list[str]]:
    rows = top_volume.get("rows") or []
    errors = [str(item) for item in (top_volume.get("errors") or []) if item]
    label = str(top_volume.get("universe_label") or top_volume.get("universe") or "")
    sort_label = str(top_volume.get("sort_label") or top_volume.get("sort_by") or "成交量")
    as_of = _market_time(top_volume.get("as_of"))
    title = "港股成交量 TOP30"
    source = f"来源：东方财富 · {as_of} HKT · {sort_label} · {label}（不含窝轮/牛熊证）"
    html_parts: list[str] = []
    text_lines: list[str] = [""]
    if not rows:
        message = f"{title}：未获取到排行数据"
        if errors:
            message += f"（{'; '.join(errors)[:180]}）"
        html_parts.append(
            f"<div style='margin-top:10px;border-top:1px dotted #23f0ff;padding-top:6px;"
            f"color:#ffd74a'>{html_escape(message)}</div>"
        )
        text_lines.append(message)
        return html_parts, text_lines

    summary = top_volume.get("summary") or {}
    summary_line = (
        f"合计成交量 {_fmt_scaled(summary.get('total_volume'), '股')} · "
        f"成交额 {_fmt_scaled(summary.get('total_turnover'), '港元')}；"
        f"上涨 {summary.get('advancers', 0)} / 下跌 {summary.get('decliners', 0)}；"
        f"量比≥{VOLUME_RATIO_HIGH:.1f} {summary.get('high_volume_ratio', 0)}只；"
        f"主力净流入 {summary.get('main_inflow_positive', 0)}只"
    )
    leader_parts: list[str] = []
    if summary.get("top_turnover"):
        leader_parts.append(
            "成交额第一 " + _brief_label(summary["top_turnover"], lambda v: _fmt_scaled(v, "港元"))
        )
    if summary.get("top_volume_ratio"):
        leader_parts.append(
            "量比最高 " + _brief_label(summary["top_volume_ratio"], _fmt_ratio)
        )
    if summary.get("top_inflow"):
        leader_parts.append(
            "主力流入 " + _brief_label(summary["top_inflow"], lambda v: _fmt_scaled(v, "港元", signed=True))
        )
    leaders_line = " · ".join(leader_parts)
    mover_parts: list[str] = []
    if summary.get("top_gainer"):
        mover_parts.append("涨幅第一 " + _brief_label(summary["top_gainer"], _fmt_pct))
    if summary.get("top_loser"):
        mover_parts.append("跌幅第一 " + _brief_label(summary["top_loser"], _fmt_pct))
    industries = [
        f"{item.get('industry')} {item.get('count')}"
        for item in (summary.get("top_industries") or [])
        if isinstance(item, dict) and item.get("industry")
    ]
    if industries:
        mover_parts.append("行业 " + "、".join(industries))
    mover_line = " · ".join(mover_parts)
    target_hits = [
        f"#{row.get('rank')} {row.get('code')}"
        for row in rows
        if str(row.get("code") or "") in highlights
    ]
    partial_note = ""
    if top_volume.get("fallback_used"):
        age = int(top_volume.get("fallback_age_minutes") or 0)
        partial_note = f"本轮源站未连接，暂用上次成功排行（约 {age} 分钟前；数据时间见上方），仅作参考。"
    elif errors:
        partial_note = "部分数据源暂不可用：" + "; ".join(errors)[:160]

    html_parts.append(
        "<div style='margin-top:12px;border-top:1px dotted #23f0ff;padding-top:8px'></div>"
    )
    html_parts.append(
        f"<div style='color:#ffd74a;font-weight:bold'>{title}</div>"
    )
    html_parts.append(
        f"<div style='color:#7d91b3;font-size:11px'>{html_escape(source)}</div>"
    )
    html_parts.append(
        f"<div style='font-size:11px;margin-top:3px'>{html_escape(summary_line)}</div>"
    )
    if leaders_line:
        html_parts.append(
            f"<div style='font-size:11px;color:#23f0ff'>{html_escape(leaders_line)}</div>"
        )
    if mover_line:
        html_parts.append(
            f"<div style='font-size:11px;color:#7d91b3'>{html_escape(mover_line)}</div>"
        )
    if target_hits:
        html_parts.append(
            f"<div style='font-size:11px;color:#ffd74a'>★ 自选股 "
            f"{html_escape('、'.join(target_hits))}</div>"
        )
    if partial_note:
        html_parts.append(
            f"<div style='font-size:11px;color:#ff5c5c'>{html_escape(partial_note)}</div>"
        )

    text_lines.append(f"{title} · {source}")
    text_lines.append(summary_line)
    if leaders_line:
        text_lines.append(leaders_line)
    if mover_line:
        text_lines.append(mover_line)
    if target_hits:
        text_lines.append("★ 自选股 " + "、".join(target_hits))
    if partial_note:
        text_lines.append(partial_note)

    html_parts.append(
        "<div style='overflow-x:auto'><table width='100%' cellspacing='0' "
        "cellpadding='3' style='border-collapse:collapse;font-size:10px;"
        "margin-top:4px'><tr>"
        "<th align='left'>#</th><th align='left'>股票</th>"
        "<th align='right'>现价</th><th align='right'>涨跌</th>"
        "<th align='right'>成交量(股)</th><th align='right'>成交额(港元)</th>"
        "<th align='right'>量比</th><th align='right'>主力净额(港元)</th></tr>"
    )
    text_lines.append("")
    for row in rows:
        code = str(row.get("code") or "")
        name = str(row.get("name") or code)
        kind = str(row.get("kind") or "")
        signal = str(row.get("signal") or "")
        price = _fmt_price(row.get("price"))
        change = _fmt_pct(row.get("change_pct"))
        volume = _fmt_scaled(row.get("volume"))
        turnover = _fmt_scaled(row.get("turnover"))
        ratio = _fmt_ratio(row.get("volume_ratio"))
        flow = _fmt_scaled(row.get("main_inflow"), signed=True)
        change_value = row.get("change_pct")
        change_color = (
            "#ff5c5c" if isinstance(change_value, (int, float)) and change_value > 0
            else "#5dff5d" if isinstance(change_value, (int, float)) and change_value < 0
            else "#ccf7ff"
        )
        flow_value = row.get("main_inflow")
        flow_color = (
            "#ff5c5c" if isinstance(flow_value, (int, float)) and flow_value > 0
            else "#5dff5d" if isinstance(flow_value, (int, float)) and flow_value < 0
            else "#ccf7ff"
        )
        is_target = code in highlights
        star = "★ " if is_target else ""
        if is_target:
            name_html = f"<font color='#ffd74a'><b>{html_escape(name)}</b></font>"
        else:
            name_html = f"<b>{html_escape(name)}</b>"
        kind_suffix = f" · {html_escape(kind)}" if kind and kind != "股票" else ""
        signal_html = (
            f"<br><font color='#7d91b3'>{html_escape(signal)}</font>"
            if signal
            else ""
        )
        html_parts.append(
            "<tr>"
            f"<td>{html_escape(str(row.get('rank') or ''))}</td>"
            f"<td>{star}{name_html}<br>"
            f"<font color='#7d91b3'>{html_escape(code)}{kind_suffix}</font>"
            f"{signal_html}</td>"
            f"<td align='right'>{price}</td>"
            f"<td align='right'><font color='{change_color}'>{change}</font></td>"
            f"<td align='right'>{volume}</td>"
            f"<td align='right'>{turnover}</td>"
            f"<td align='right'>{ratio}</td>"
            f"<td align='right'><font color='{flow_color}'>{flow}</font></td>"
            "</tr>"
        )
        text_lines.append(
            f"{str(row.get('rank') or '').rjust(2, '0')} {star}{name} {code} "
            f"{price} {change} | 量 {volume}股 额 {turnover}港元 "
            f"量比 {ratio} 主力 {_fmt_scaled(row.get('main_inflow'), '港元', signed=True)} | {signal}"
        )
    html_parts.append("</table></div>")
    return html_parts, text_lines


def _ah_brief_label(brief: Any, value_formatter: Any) -> str:
    if not isinstance(brief, dict):
        return ""
    name = str(brief.get("name") or brief.get("h_code") or "--")
    return f"{name} {value_formatter(brief.get('value'))}"


def _render_ah_top_volume(
    ah_top_volume: dict[str, Any],
) -> tuple[list[str], list[str]]:
    rows = ah_top_volume.get("rows") or []
    errors = [str(item) for item in (ah_top_volume.get("errors") or []) if item]
    label = str(ah_top_volume.get("universe_label") or ah_top_volume.get("universe") or "")
    sort_label = str(ah_top_volume.get("sort_label") or ah_top_volume.get("sort_by") or AH_SORT_LABEL)
    as_of = _market_time(ah_top_volume.get("as_of"))
    title = f"{label} · {sort_label} TOP10"
    source = f"来源：东方财富 AH股（约15分钟延迟） · {as_of} HKT · 按H股成交量（股）"
    html_parts: list[str] = []
    text_lines: list[str] = [""]
    if not rows:
        message = f"{title}：未获取到排行数据"
        if errors:
            message += f"（{'; '.join(errors)[:180]}）"
        html_parts.append(
            f"<div style='margin-top:10px;border-top:1px dotted #23f0ff;padding-top:6px;"
            f"color:#ffd74a'>{html_escape(message)}</div>"
        )
        text_lines.append(message)
        return html_parts, text_lines

    summary = ah_top_volume.get("summary") or {}
    summary_line = (
        f"H股合计成交量 {_fmt_scaled(summary.get('total_h_volume'), '股')} · "
        f"H成交额 {_fmt_scaled(summary.get('total_h_turnover'), '港元')}；"
        f"上涨 {summary.get('advancers', 0)} / 下跌 {summary.get('decliners', 0)}；"
        f"H量比≥{VOLUME_RATIO_HIGH:.1f} {summary.get('high_volume_ratio', 0)}只；"
        f"H主力净流入 {summary.get('main_inflow_positive', 0)}只"
    )
    leader_parts: list[str] = []
    if summary.get("top_h_volume"):
        leader_parts.append(
            "H成交量第一 " + _ah_brief_label(summary["top_h_volume"], lambda v: _fmt_scaled(v, "股"))
        )
    if summary.get("top_h_turnover"):
        leader_parts.append(
            "H成交额第一 " + _ah_brief_label(summary["top_h_turnover"], lambda v: _fmt_scaled(v, "港元"))
        )
    if summary.get("top_h_volume_ratio"):
        leader_parts.append(
            "H量比最高 " + _ah_brief_label(summary["top_h_volume_ratio"], _fmt_ratio)
        )
    leaders_line = " · ".join(leader_parts)
    if ah_top_volume.get("fallback_used"):
        age = int(ah_top_volume.get("fallback_age_minutes") or 0)
        partial_note = f"本轮源站未连接，暂用上次成功排行（约 {age} 分钟前；数据时间见上方），仅作参考。"
    else:
        partial_note = "部分数据源暂不可用：" + "; ".join(errors)[:160] if errors else ""

    html_parts.append(
        "<div style='margin-top:12px;border-top:1px dotted #23f0ff;padding-top:8px'></div>"
    )
    html_parts.append(f"<div style='color:#ffd74a;font-weight:bold'>{html_escape(title)}</div>")
    html_parts.append(f"<div style='color:#7d91b3;font-size:11px'>{html_escape(source)}</div>")
    html_parts.append(
        f"<div style='font-size:11px;margin-top:3px'>{html_escape(summary_line)}</div>"
    )
    if leaders_line:
        html_parts.append(
            f"<div style='font-size:11px;color:#23f0ff'>{html_escape(leaders_line)}</div>"
        )
    if partial_note:
        html_parts.append(
            f"<div style='font-size:11px;color:#ff5c5c'>{html_escape(partial_note)}</div>"
        )

    text_lines.append(f"{title} · {source}")
    text_lines.append(summary_line)
    if leaders_line:
        text_lines.append(leaders_line)
    if partial_note:
        text_lines.append(partial_note)

    html_parts.append(
        "<div style='overflow-x:auto'><table width='100%' cellspacing='0' "
        "cellpadding='3' style='border-collapse:collapse;font-size:10px;"
        "margin-top:4px'><tr>"
        "<th align='left'>#</th><th align='left'>A+H 公司</th>"
        "<th align='right'>H股(港元)</th><th align='right'>A股(人民币)</th>"
        "<th align='right'>H成交量(股)</th><th align='right'>H成交额(港元)</th>"
        "<th align='right'>H量比</th></tr>"
    )
    text_lines.append("")
    for row in rows:
        name = str(row.get("name") or "")
        a_code = str(row.get("a_code") or "")
        h_code = str(row.get("h_code") or "")
        signal = str(row.get("signal") or "")
        h_price = _fmt_price(row.get("h_price"))
        h_change = _fmt_pct(row.get("h_change_pct"))
        a_price = _fmt_price(row.get("a_price"))
        a_change = _fmt_pct(row.get("a_change_pct"))
        h_volume = _fmt_scaled(row.get("h_volume"))
        h_turnover = _fmt_scaled(row.get("h_turnover"))
        h_ratio = _fmt_ratio(row.get("h_volume_ratio"))
        h_change_value = row.get("h_change_pct")
        a_change_value = row.get("a_change_pct")
        h_change_color = (
            "#ff5c5c" if isinstance(h_change_value, (int, float)) and h_change_value > 0
            else "#5dff5d" if isinstance(h_change_value, (int, float)) and h_change_value < 0
            else "#ccf7ff"
        )
        a_change_color = (
            "#ff5c5c" if isinstance(a_change_value, (int, float)) and a_change_value > 0
            else "#5dff5d" if isinstance(a_change_value, (int, float)) and a_change_value < 0
            else "#ccf7ff"
        )
        html_parts.append(
            "<tr>"
            f"<td>{html_escape(str(row.get('rank') or ''))}</td>"
            f"<td><b>{html_escape(name)}</b><br>"
            f"<font color='#7d91b3'>H {html_escape(h_code)} · A {html_escape(a_code)}</font>"
            f"<br><font color='#7d91b3'>H {html_escape(signal)}</font></td>"
            f"<td align='right'>{h_price} "
            f"<font color='{h_change_color}'>{h_change}</font></td>"
            f"<td align='right'>{a_price} "
            f"<font color='{a_change_color}'>{a_change}</font></td>"
            f"<td align='right'>{h_volume}</td>"
            f"<td align='right'>{h_turnover}</td>"
            f"<td align='right'>{h_ratio}</td>"
            "</tr>"
        )
        text_lines.append(
            f"{str(row.get('rank') or '').rjust(2, '0')} {name} "
            f"H {h_code} A {a_code} | H {h_price} {h_change} | A {a_price} {a_change} | "
            f"H量 {h_volume}股 额 {h_turnover}港元 量比 {h_ratio} | H {signal}"
        )
    html_parts.append("</table></div>")
    return html_parts, text_lines


TRANSMISSION_CONTENT_FILE = (
    Path(__file__).resolve().parent / "content" / "transmission.json"
)


def _load_transmission_content() -> dict[str, Any]:
    try:
        return json.loads(TRANSMISSION_CONTENT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _render_transmission_column(
    page_url: str,
) -> tuple[list[str], list[str]]:
    content = _load_transmission_content()
    focus = content.get("focus") or []
    cases = content.get("cases") or []
    tips = content.get("tips") or []
    if not cases:
        return [], []
    html_parts: list[str] = [
        "<div style='margin-top:12px;border-top:1px dotted #23f0ff;padding-top:8px'>"
    ]
    html_parts.append(
        f"<div style='color:#ffd74a;font-weight:bold'>跨市场传导 · {len(cases)} 条框架</div>"
    )
    if page_url:
        html_parts.append(
            f"<div style='font-size:11px;margin-top:3px'><a href='{html_escape(page_url)}' "
            f"style='color:#5dff5d'>打开跨市场传导栏目 →</a></div>"
        )
    text_lines: list[str] = ["", f"跨市场传导 · {len(cases)} 条框架"]
    if page_url:
        text_lines.append(f"完整栏目: {page_url}")

    if focus:
        html_parts.append(
            "<div style='margin-top:8px;color:#ffd74a'><b>重点拆解</b></div>"
        )
        text_lines.append("【重点拆解】")
    for item in focus:
        title = str(item.get("title") or "")
        html_parts.append(
            f"<div style='margin-top:6px;color:#ffd74a'><b>{html_escape(title)}</b></div>"
        )
        text_lines.append(title)
        for paragraph in item.get("paragraphs") or []:
            html_parts.append(
                f"<div style='font-size:11px;margin-top:2px'>{html_escape(str(paragraph))}</div>"
            )
            text_lines.append(str(paragraph))
        for bullet in item.get("bullets") or []:
            html_parts.append(
                f"<div style='font-size:11px;color:#7d91b3;margin-top:2px'>• "
                f"{html_escape(str(bullet))}</div>"
            )
            text_lines.append(f"• {bullet}")

    html_parts.append(
        f"<div style='margin-top:8px;color:#ffd74a'><b>{len(cases)} 个传导案例</b></div>"
    )
    text_lines.append(f"【{len(cases)} 个传导案例】")
    current_section = ""
    for case in cases:
        section = str(case.get("section") or "")
        if section and section != current_section:
            current_section = section
            html_parts.append(
                f"<div style='margin-top:6px;color:#23f0ff'>{html_escape(section)}</div>"
            )
            text_lines.append(section)
        no = str(case.get("no") or "")
        title = str(case.get("title") or "")
        logic = str(case.get("logic") or "")
        html_parts.append(
            f"<div style='margin-top:4px'><b>{html_escape(no)} {html_escape(title)}</b></div>"
        )
        html_parts.append(
            f"<div style='font-size:11px;color:#7d91b3;margin-top:1px'>"
            f"{html_escape(logic)}</div>"
        )
        text_lines.append(f"{no} {title}")
        text_lines.append(logic)

    if tips:
        html_parts.append(
            "<div style='margin-top:8px;color:#ffd74a'><b>使用小贴士</b></div>"
        )
        text_lines.append("【使用小贴士】")
        for tip in tips:
            title = str(tip.get("title") or "")
            body = str(tip.get("body") or "")
            html_parts.append(
                f"<div style='font-size:11px;margin-top:2px'><b>{html_escape(title)}</b> "
                f"{html_escape(body)}</div>"
            )
            text_lines.append(f"{title} {body}")

    html_parts.append("</div>")
    return html_parts, text_lines


def _render_transmission_live(
    live: dict[str, Any],
) -> tuple[list[str], list[str]]:
    cases = live.get("cases") or []
    errors = [str(item) for item in (live.get("errors") or []) if item]
    fallback_indicators = live.get("fallback_indicators") or []
    as_of = _market_time(live.get("as_of"))
    source_note = str(live.get("source_note") or "")
    ai = live.get("ai") if isinstance(live.get("ai"), dict) else {}
    ai_text = str(ai.get("text") or "")
    ai_error = str(ai.get("error") or "")
    html_parts: list[str] = [
        "<div style='margin-top:12px;border-top:1px dotted #23f0ff;padding-top:8px'>",
        "<div style='color:#ffd74a;font-weight:bold'>跨市场传导 · 盘面研判</div>",
        f"<div style='font-size:11px;color:#7d91b3'>数据时间：{html_escape(as_of)} HKT"
        + (f" · {html_escape(source_note)}" if source_note else "")
        + "</div>",
    ]
    text_lines: list[str] = [
        "",
        "跨市场传导 · 盘面研判",
        f"数据时间：{as_of} HKT"
        + (f" · {source_note}" if source_note else ""),
    ]
    if errors:
        html_parts.append(
            f"<div style='font-size:11px;color:#ff5c5c'>数据缺口：{html_escape('; '.join(errors)[:240])}</div>"
        )
        text_lines.append(f"数据缺口：{'; '.join(errors)[:240]}")
    if fallback_indicators:
        names = [str(item.get("label") or item.get("id") or "指标") for item in fallback_indicators if isinstance(item, dict)]
        age = max((int(item.get("age_minutes") or 0) for item in fallback_indicators if isinstance(item, dict)), default=0)
        timestamps = [
            f"{item.get('label') or item.get('id')}"
            + (f" [{item.get('source')}]" if item.get("source") else "")
            + f": {_market_time(item.get('as_of'))} HKT"
            for item in fallback_indicators[:5]
            if isinstance(item, dict) and item.get("as_of")
        ]
        time_detail = "；原始数据时间 " + "，".join(timestamps) if timestamps else ""
        fallback_note = f"临时沿用最近有效数据：{'、'.join(names[:5])}（约 {int(age)} 分钟前{time_detail}；请留意陈旧状态）。"
        html_parts.append(f"<div style='font-size:11px;color:#ffd74a'>{html_escape(fallback_note)}</div>")
        text_lines.append(fallback_note)
    if ai_text:
        html_parts.append(
            f"<div style='font-size:11px;line-height:1.7'>"
            + "<br>".join(html_escape(part) for part in ai_text.splitlines())
            + "</div>"
        )
        text_lines.append("【盘面研判】")
        text_lines.append(ai_text)
    elif ai_error:
        html_parts.append(
            f"<div style='font-size:11px;color:#ffd74a'>本轮研判暂缺：{html_escape(ai_error)}</div>"
        )
        text_lines.append(f"本轮研判暂缺：{ai_error}")
    if cases:
        html_parts.append(
            "<div style='margin-top:6px;color:#23f0ff'><b>指标对照（20 项）</b></div>"
        )
        text_lines.append("【指标对照（20 项）】")
        for case in cases:
            no = str(case.get("no") or "")
            title = str(case.get("title") or "")
            data_line = str(case.get("data_line") or "")
            html_parts.append(
                f"<div style='margin-top:4px'><b>{html_escape(no)} {html_escape(title)}</b></div>"
            )
            html_parts.append(
                f"<div style='font-size:11px;color:#7d91b3'>"
                f"{html_escape(data_line)}</div>"
            )
            text_lines.append(f"{no} {title}")
            text_lines.append(data_line)
    html_parts.append("</div>")
    return html_parts, text_lines


def _build_summary_message(payload: dict[str, Any], settings: Settings) -> NotificationMessage:
    now_dt = datetime.fromisoformat(str(payload.get("now_hkt")))
    time_text = now_dt.strftime("%H:%M")
    health = payload.get("health") or {}
    paused = bool(health.get("paused"))
    symbols = payload.get("symbols") or []
    alerts = payload.get("alerts") or []
    top_volume = payload.get("top_volume")
    ah_top_volume = payload.get("ah_top_volume")
    page_url = str(payload.get("page_url") or "")
    title = "章鱼 AI"

    lines: list[str] = []
    html: list[str] = []
    base = (
        "font-family:'Courier New',monospace;background:#000014;color:#ccf7ff;"
        "padding:12px;border:2px solid #23f0ff;line-height:1.55;font-size:13px"
    )
    html.append(f'<div style="{base}">')
    html.append('<div style="color:#ffd74a;font-weight:bold">章鱼 AI</div>')
    html.append('<div style="color:#7d91b3;font-size:11px">作者：章鱼 AI</div>')
    html.append(
        f'<div style="color:#7d91b3">{html_escape(time_text)} HKT · '
        f'{html_escape(str(payload.get("session_label") or payload.get("session") or ""))}</div>'
    )
    status_color = "#ff5c5c" if paused else ("#5dff5d" if health.get("healthy") else "#ffd74a")
    status_text = "PAUSED" if paused else ("OK" if health.get("healthy") else "WARN")
    html.append(
        f'<div style="margin-top:6px">FEED <b style="color:{status_color}">{status_text}</b> '
        f'· {html_escape(str(health.get("reason") or ""))}</div>'
    )
    lines.append(f"章鱼 AI  {time_text} HKT")
    lines.append("作者：章鱼 AI")
    lines.append(
        f"{payload.get('session_label') or payload.get('session')} · FEED {status_text} · "
        f"{health.get('reason', '')}"
    )

    for symbol in symbols:
        quote = symbol.get("quote") or {}
        metrics = symbol.get("metrics") or {}
        name = str(symbol.get("name") or symbol.get("code") or "")
        if quote:
            price = _fmt_price(quote.get("price"))
            change = _fmt_pct(quote.get("change_pct"))
            color = "#ff5c5c" if (quote.get("change_pct") or 0) > 0 else "#5dff5d" if (quote.get("change_pct") or 0) < 0 else "#ccf7ff"
            line = (
                f"<div style='margin-top:8px'><b style='color:#ffd74a'>{html_escape(name)}</b> "
                f"{html_escape(str(symbol.get('code') or ''))}<br>"
                f"<span style='font-size:20px;color:{color};font-weight:bold'>{price}</span> "
                f"<span style='color:{color}'>{change}</span></div>"
            )
            html.append(line)
            lines.append(f"{name} {symbol.get('code')}  {price} {change}")
        else:
            html.append(
                f"<div style='margin-top:8px'><b style='color:#ffd74a'>{html_escape(name)}</b> "
                f"<span style='color:#ff5c5c'>NO SIGNAL</span></div>"
            )
            lines.append(f"{name} {symbol.get('code')}  NO SIGNAL")
        metric_line = (
            f"VWAPDEV {_fmt_pct(metrics.get('vwap_deviation_pct'))} · "
            f"VOL20M {_fmt_ratio(metrics.get('volume_ratio_20m'))} · "
            f"ATR {_fmt_ratio(metrics.get('atr_norm_move'))} · "
            f"BENCH15 {_fmt_pct(metrics.get('benchmark_15m_ret_pct'))} · "
            f"SPREAD2X {_fmt_pct(metrics.get('spread_vs_expected_2x_pct'))} · "
            f"RET15 {_fmt_pct(metrics.get('ret_15m_pct'))}"
        )
        html.append(
            f"<div style='color:#23f0ff;font-size:12px;margin-top:2px'>{html_escape(metric_line)}</div>"
        )
        lines.append(metric_line)
        if quote:
            src = f"{quote.get('source')} @ {_alert_time(quote.get('timestamp'))}"
            html.append(f"<div style='color:#7d91b3;font-size:11px'>{html_escape(src)}</div>")
            lines.append(src)

    if isinstance(top_volume, dict):
        highlight_codes = {
            str(symbol.get("code"))
            for symbol in symbols
            if isinstance(symbol, dict) and symbol.get("code")
        }
        top_html, top_text = _render_top_volume(top_volume, highlight_codes)
        html.extend(top_html)
        lines.extend(top_text)

    if isinstance(ah_top_volume, dict):
        ah_html, ah_text = _render_ah_top_volume(ah_top_volume)
        html.extend(ah_html)
        lines.extend(ah_text)

    shown_alerts = alerts
    if paused:
        shown_alerts = [a for a in alerts if a.get("kind") == "SYSTEM_HEALTH"]
    html.append(
        f"<div style='margin-top:10px;border-top:1px dotted #23f0ff;padding-top:6px'>"
        f"TODAY ALERTS: <b>{len(alerts)}</b></div>"
    )
    lines.append(f"TODAY ALERTS: {len(alerts)}")
    if paused:
        html.append(
            "<div style='color:#ff5c5c'>行情异常，业务规则告警暂停推送</div>"
        )
        lines.append("行情异常，业务规则告警暂停推送")
    for alert in shown_alerts[:12]:
        at = _alert_time(alert.get("timestamp"))
        msg = str(alert.get("message") or "")
        pri = str(alert.get("priority") or ("HIGH" if alert.get("kind") == "SYSTEM_HEALTH" else "LOW"))
        html.append(
            f"<div style='margin-top:3px'>[{html_escape(pri)}] {html_escape(at)} "
            f"{html_escape(msg)}</div>"
        )
        lines.append(f"[{pri}] {at} {msg}")
    if len(shown_alerts) > 12:
        html.append(f"<div>… 还有 {len(shown_alerts) - 12} 条，见页面</div>")
        lines.append(f"… 还有 {len(shown_alerts) - 12} 条，见页面")

    if settings.push.include_transmission:
        transmission_url = (
            f"{page_url.rstrip('/')}/transmission.html" if page_url else ""
        )
        live = payload.get("transmission_live")
        if isinstance(live, dict):
            live_html, live_text = _render_transmission_live(live)
            html.extend(live_html)
            lines.extend(live_text)
        transmission_html, transmission_text = _render_transmission_column(
            transmission_url
        )
        html.extend(transmission_html)
        lines.extend(transmission_text)

    if page_url:
        html.append(
            f"<div style='margin-top:10px'><a href='{html_escape(page_url)}' "
            f"style='color:#5dff5d'>打开 DOS 看板 →</a></div>"
        )
        lines.append(f"看板: {page_url}")
        council = payload.get("investment_council") or {}
        if council:
            council_url = f"{page_url.rstrip('/')}/discussion.html"
            html.append(
                f"<div style='margin-top:6px'><a href='{html_escape(council_url)}' "
                f"style='color:#23f0ff'>查看七席投票理由 →</a></div>"
            )
            lines.append(f"七席风格讨论与投票理由: {council_url}")
    html.append(
        f"<div style='color:#7d91b3;font-size:11px;margin-top:8px'>{html_escape(DISCLAIMER)}</div>"
    )
    html.append("</div>")
    lines.append(DISCLAIMER)
    return NotificationMessage(
        title=title[:120],
        html="".join(html),
        text="\n".join(lines),
        priority="LOW",
    )


def _batch_result_text(batch: Any) -> str:
    if not batch.results:
        return "no enabled notification channel"
    return "; ".join(
        f"{r.channel}:{'OK' if r.ok else 'FAIL'}({r.detail[:160]})" for r in batch.results
    )


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------------------
# cycle


def _collect_feed_errors(
    feed: HKFeed, key: str, symbol: str, kind: str, out: list[dict[str, str]]
) -> None:
    for entry in feed.last_errors.get(key, []) or []:
        out.append(
            {
                "symbol": symbol,
                "kind": kind,
                "provider": str(entry.get("provider", "")),
                "error": str(entry.get("error", "")),
            }
        )


def run_cycle(
    config_dir: str | Path,
    docs_dir: str | Path | None = None,
    state_file: str | Path | None = None,
    *,
    now: datetime | None = None,
    force_push: bool = False,
    no_push: bool = False,
    feed: HKFeed | None = None,
) -> dict[str, Any]:
    config_path = Path(config_dir)
    watchlist, settings = load_config(config_path)
    ruleset = load_ruleset(config_path / "rules.yaml")
    docs_path = Path(docs_dir) if docs_dir is not None else Path(settings.docs_dir)
    if state_file is not None:
        state_path = Path(state_file)
    elif docs_dir is not None:
        state_path = docs_path / "data" / "state.json"
    else:
        state_path = Path(settings.state_file)
    now_hkt = to_hkt(now) if now is not None else datetime.now(HKT)
    session = session_for(now_hkt)
    current_label = session_label(session)
    market_open = is_continuous_session(session)
    state = load_state(state_path)
    guards = _make_guards(watchlist, settings, state)

    own_feed = feed is None
    if feed is None:
        feed = HKFeed(watchlist, settings)

    fetch_errors: list[dict[str, str]] = []
    quotes: dict[str, Quote] = {}
    bars_by: dict[str, list[Any]] = {}
    try:
        instruments = watchlist.all_instruments()
        for inst in instruments:
            key = f"quote:{inst.code}"
            try:
                quote = feed.get_quote(inst)
                quotes[inst.code] = quote
                target_guard = guards.get(inst.code)
                if target_guard is not None:
                    target_guard.observe(
                        quote.timestamp,
                        price=quote.price,
                        source=quote.source,
                        now=now_hkt,
                    )
                _collect_feed_errors(feed, key, inst.code, "quote", fetch_errors)
            except Exception as exc:  # noqa: BLE001
                _collect_feed_errors(feed, key, inst.code, "quote", fetch_errors)
                fetch_errors.append(
                    {
                        "symbol": inst.code,
                        "kind": "quote",
                        "provider": "ALL",
                        "error": str(exc)[:500],
                    }
                )

        start = now_hkt - timedelta(days=settings.bars.lookback_days)
        for inst in instruments:
            key = f"bars:{inst.code}"
            try:
                bars = feed.get_bars(
                    inst,
                    interval=settings.bars.interval,
                    start=start,
                    end=now_hkt,
                    range_hint=settings.bars.range_hint,
                )
                bars_by[inst.code] = bars
                _collect_feed_errors(feed, key, inst.code, "bars", fetch_errors)
            except Exception as exc:  # noqa: BLE001
                _collect_feed_errors(feed, key, inst.code, "bars", fetch_errors)
                fetch_errors.append(
                    {
                        "symbol": inst.code,
                        "kind": "bars",
                        "provider": "ALL",
                        "error": str(exc)[:500],
                    }
                )

        statuses = {
            inst.code: guards[inst.code].check(now_hkt, market_open=market_open)
            for inst in watchlist.targets()
        }
        bars_missing = [
            inst.code for inst in instruments if not bars_by.get(inst.code)
        ]
        target_quotes = [
            q.source for code, q in quotes.items() if code in watchlist.symbols
        ]
        health = _aggregate_health(
            statuses,
            market_open=market_open,
            bars_missing=bars_missing,
            target_source=target_quotes[0] if target_quotes else None,
        )

        specs = [
            InstrumentSpec(
                code=inst.code, benchmark=inst.benchmark, leverage=inst.leverage
            )
            for inst in watchlist.targets()
        ]
        engine = IndicatorEngine(
            specs,
            atr_period=settings.indicators.atr_period,
            baseline_days=settings.indicators.baseline_days,
        )
        combined_bars = [bar for bars in bars_by.values() for bar in bars]
        snapshots = engine.process_bars(combined_bars) if combined_bars else []
        snapshots_by_symbol: dict[str, list[dict[str, Any]]] = {
            inst.code: [] for inst in watchlist.targets()
        }
        for snapshot in snapshots:
            snapshots_by_symbol.setdefault(snapshot["symbol"], []).append(snapshot)

        all_alerts: list[Alert] = []
        today = now_hkt.date()
        for inst in watchlist.targets():
            snaps = snapshots_by_symbol.get(inst.code, [])
            today_snaps = [
                snap
                for snap in snaps
                if to_hkt(snap["timestamp"]).date() == today
            ]
            matcher = RuleMatcher(ruleset)
            for snap in today_snaps:
                all_alerts.extend(
                    matcher.evaluate(
                        inst.code,
                        snap["metrics"],
                        snap["timestamp"],
                        snap["session"],
                    )
                )

        # Persist health-state transitions (deduplicated across scheduler runs).
        previous_paused = (
            (state.get("health", {}) or {}).get("paused_by_symbol", {}) or {}
        )
        health_alerts: list[Alert] = []
        for inst in watchlist.targets():
            status = statuses[inst.code]
            was_paused = bool(previous_paused.get(inst.code, False))
            if status.paused and not was_paused:
                health_alerts.append(
                    Alert(
                        kind="SYSTEM_HEALTH",
                        rule_id="SYSTEM_HEALTH",
                        rule_name="行情健康告警",
                        symbol=inst.code,
                        priority="HIGH",
                        timestamp=now_hkt,
                        message=f"{inst.code} {status.reason}；业务告警暂停",
                    )
                )
            elif not status.paused and was_paused:
                health_alerts.append(
                    Alert(
                        kind="SYSTEM_HEALTH",
                        rule_id="SYSTEM_HEALTH",
                        rule_name="行情恢复",
                        symbol=inst.code,
                        priority="MEDIUM",
                        timestamp=now_hkt,
                        message=f"{inst.code} 行情恢复；业务告警恢复",
                    )
                )
            if status.jump:
                jump_message = next(
                    (e.message for e in status.events if "JUMP" in e.message),
                    "检测到价格跳变",
                )
                health_alerts.append(
                    Alert(
                        kind="SYSTEM_HEALTH",
                        rule_id="SYSTEM_HEALTH",
                        rule_name="价格跳变告警",
                        symbol=inst.code,
                        priority="HIGH",
                        timestamp=now_hkt,
                        message=f"{inst.code} {jump_message}",
                    )
                )

        all_alerts.extend(health_alerts)
        all_alerts.sort(key=lambda alert: alert.timestamp, reverse=True)
        alerts_payload = [to_jsonable(alert) for alert in all_alerts]

        symbols_payload: list[dict[str, Any]] = []
        for inst in watchlist.targets():
            snaps = snapshots_by_symbol.get(inst.code, [])
            latest = snaps[-1] if snaps else None
            day_bars = bars_by.get(inst.code, [])
            last_bar_ts = None
            continuous = [
                bar
                for bar in day_bars
                if is_continuous_session(session_for(bar.timestamp))
            ]
            if continuous:
                last_bar_ts = max(continuous, key=lambda b: b.timestamp).timestamp
            symbols_payload.append(
                {
                    "code": inst.code,
                    "name": inst.name,
                    "role": "target",
                    "currency": inst.currency,
                    "leverage": inst.leverage,
                    "benchmark": inst.benchmark,
                    "session": session.value,
                    "session_label": current_label,
                    "quote": _quote_payload(quotes.get(inst.code)),
                    "metrics": latest["metrics"] if latest else {},
                    "metrics_timestamp": latest["timestamp"] if latest else None,
                    "metrics_session": latest["session"] if latest else None,
                    "last_bar_timestamp": last_bar_ts,
                    "sparkline": _sparkline(day_bars),
                    "benchmark_quote": _benchmark_quote_payload(
                        watchlist, inst.code, quotes
                    ),
                }
            )

        benchmarks_payload: list[dict[str, Any]] = []
        for bench in watchlist.benchmarks.values():
            benchmarks_payload.append(
                {
                    "code": bench.code,
                    "name": bench.name,
                    "currency": bench.currency,
                    "session": session.value,
                    "session_label": current_label,
                    "quote": _quote_payload(quotes.get(bench.code)),
                    "sparkline": _sparkline(bars_by.get(bench.code, [])),
                }
            )

        page_title = os.environ.get("WATCH_PAGE_TITLE", settings.page_title)
        page_url = os.environ.get("WATCH_PAGE_URL", settings.page_url) or watchlist.page_url
        payload = to_jsonable(
            {
                "generated_at": now_hkt,
                "now_hkt": now_hkt,
                "session": session.value,
                "session_label": current_label,
                "market_open": market_open,
                "watchlist_version": watchlist.version,
                "rules_version": ruleset.version,
                "rules_generated_by": ruleset.generated_by,
                "rules": _rules_payload(ruleset),
                "health": health,
                "symbols": symbols_payload,
                "benchmarks": benchmarks_payload,
                "alerts": alerts_payload,
                "push": _push_payload(settings, state, now_hkt),
                "fetch_errors": fetch_errors,
                "page_title": page_title,
                "page_url": page_url,
                "disclaimer": DISCLAIMER,
            }
        )

        # Persist state that the dashboard/summary needs before potentially pushing.
        state["health"]["paused_by_symbol"] = {
            code: status.paused for code, status in statuses.items()
        }
        state["health_guards"] = {
            code: guard.snapshot() for code, guard in guards.items()
        }
        state["last_cycle_at"] = now_hkt.isoformat()
        today_key = now_hkt.strftime("%Y-%m-%d")
        sent_today = list((state["push"].get("sent") or {}).get(today_key, []))

        push_enabled = bool(settings.push.enabled) and not no_push
        force = force_push or _env_truthy(settings.push.force_env)
        due_slot = _due_slot(
            now_hkt,
            list(settings.push.slot_times_hkt or DEFAULT_SLOTS),
            settings.push.grace_minutes,
            sent_today,
        )
        if (
            push_enabled
            and (force or due_slot)
            and settings.top_volume.enabled
        ):
            try:
                payload["top_volume"] = fetch_hk_top_volume(
                    limit=settings.top_volume.top_n,
                    universe=settings.top_volume.universe,
                    sort_by=settings.top_volume.sort_by,
                    timeout_seconds=settings.top_volume.timeout_seconds,
                    now=now_hkt,
                )
            except Exception as exc:  # noqa: BLE001 - keep the regular summary push
                cached = _load_cached_market_snapshot(
                    docs_path,
                    "top_volume",
                    now_hkt,
                    expected={
                        "universe": settings.top_volume.universe,
                        "sort_by": settings.top_volume.sort_by,
                        "requested_limit": settings.top_volume.top_n,
                    },
                )
                if cached:
                    payload["top_volume"] = cached
                else:
                    payload["top_volume"] = {
                        "as_of": now_hkt.isoformat(),
                        "source": "eastmoney",
                        "universe": settings.top_volume.universe,
                        "universe_label": UNIVERSE_LABELS.get(
                            settings.top_volume.universe, settings.top_volume.universe
                        ),
                        "sort_by": settings.top_volume.sort_by,
                        "sort_label": SORT_LABELS.get(
                            settings.top_volume.sort_by, settings.top_volume.sort_by
                        ),
                        "count": 0,
                        "partial": True,
                        "errors": ["港股成交榜暂不可用，本轮没有可用的历史数据。"],
                        "rows": [],
                        "summary": {},
                    }
                log.warning("top volume fetch failed: %s", exc)
        if (
            push_enabled
            and (force or due_slot)
            and settings.ah_volume.enabled
        ):
            try:
                payload["ah_top_volume"] = fetch_ah_top_volume(
                    limit=settings.ah_volume.top_n,
                    timeout_seconds=settings.ah_volume.timeout_seconds,
                    now=now_hkt,
                )
            except Exception as exc:  # noqa: BLE001 - keep the regular summary push
                cached = _load_cached_market_snapshot(
                    docs_path,
                    "ah_top_volume",
                    now_hkt,
                    expected={
                        "universe": "ah",
                        "sort_by": "h_volume",
                        "requested_limit": settings.ah_volume.top_n,
                    },
                )
                if cached:
                    payload["ah_top_volume"] = cached
                else:
                    payload["ah_top_volume"] = {
                        "as_of": now_hkt.isoformat(),
                        "source": "eastmoney_ah",
                        "universe": "ah",
                        "universe_label": AH_UNIVERSE_LABEL,
                        "sort_by": "h_volume",
                        "sort_label": AH_SORT_LABEL,
                        "count": 0,
                        "partial": True,
                        "errors": ["A+H H股成交榜暂不可用，本轮没有可用的历史数据。"],
                        "rows": [],
                        "summary": {},
                    }
                log.warning("AH top volume fetch failed: %s", exc)
        if (
            push_enabled
            and (force or due_slot)
            and settings.transmission_live.enabled
        ):
            previous_live = _read_json_file(docs_path / "data" / "transmission_live.json")
            try:
                live = fetch_transmission_live(
                    now=now_hkt,
                    timeout_seconds=settings.transmission_live.timeout_seconds,
                )
                live = _merge_transmission_fallback(live, previous_live, now_hkt)
            except Exception as exc:  # noqa: BLE001 - keep the regular summary push
                live = _stale_transmission_snapshot(previous_live, now_hkt)
                if live is None:
                    live = {
                        "as_of": now_hkt.isoformat(),
                        "source_note": "跨市场数据源暂不可用",
                        "indicators": {},
                        "cases": [],
                        "errors": ["本轮跨市场数据采集失败，且没有足够新的历史数据可供暂代。"],
                    }
                log.warning("transmission live fetch failed: %s", exc)
            if settings.transmission_live.ai_enabled:
                if live.get("fallback_indicators") or live.get("fallback_used"):
                    live["ai"] = {
                        "model": settings.transmission_live.ai_model,
                        "text": "",
                        "error": "含历史兜底数据，本轮暂不生成研判。",
                    }
                else:
                    live["ai"] = generate_ai_analysis(
                        live,
                        model=settings.transmission_live.ai_model,
                        timeout_seconds=settings.transmission_live.ai_timeout_seconds,
                        now=now_hkt,
                    )
            payload["transmission_live"] = live
        will_push = push_enabled and (force or due_slot)
        if will_push:
            # 七席规则投票只读取本周期已经抓取完成的行情/榜单/传导数据。
            payload["investment_council"] = build_investment_council(
                payload, now=now_hkt
            )

        def _persist_payload() -> None:
            """把本周期数据写入看板文件落盘（latest.json / state.json / transmission_live.json）。"""
            _prune_sent(state["push"].setdefault("sent", {}), now_hkt)
            save_state(state_path, state)
            DashboardBuilder(docs_path).write(payload)
            if payload.get("transmission_live"):
                live_path = docs_path / "data" / "transmission_live.json"
                live_path.parent.mkdir(parents=True, exist_ok=True)
                live_path.write_text(
                    json.dumps(
                        to_jsonable(payload["transmission_live"]),
                        ensure_ascii=False,
                        indent=2,
                        allow_nan=False,
                    )
                    + "\n",
                    encoding="utf-8",
                )
            if payload.get("investment_council"):
                council_path = docs_path / "data" / "investment_council.json"
                council_path.parent.mkdir(parents=True, exist_ok=True)
                council_path.write_text(
                    json.dumps(
                        to_jsonable(payload["investment_council"]),
                        ensure_ascii=False,
                        indent=2,
                        allow_nan=False,
                    )
                    + "\n",
                    encoding="utf-8",
                )
            for cache_key in ("top_volume", "ah_top_volume"):
                snapshot = payload.get(cache_key)
                if (
                    isinstance(snapshot, dict)
                    and snapshot.get("rows")
                    and not snapshot.get("partial")
                    and not snapshot.get("fallback_used")
                ):
                    cache_path = docs_path / "data" / f"{cache_key}_cache.json"
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_text(
                        json.dumps(to_jsonable(snapshot), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                        encoding="utf-8",
                    )

        if not will_push:
            payload["push"] = _push_payload(settings, state, now_hkt)
            if not push_enabled:
                payload["push"]["last_result"] = payload["push"].get("last_result") or "push disabled"
            else:
                payload["push"]["last_result"] = payload["push"].get("last_result") or "waiting for next slot"

        # 推送前更新数据：本周期行情/指标已在上方抓取完成，推送时才抓的
        # Top30 / AH Top10 / 跨市场传导实时数据也已抓取完毕。先把最新数据
        # 写入看板数据文件落盘，确认数据更新完成后才发送微信推送。
        _persist_payload()

        if will_push:
            message = _build_summary_message(payload, settings)
            notifier = Notifier(settings)
            failure_text = ""
            try:
                batch = notifier.notify(message)
            except Exception as exc:  # noqa: BLE001
                batch = None
                failure_text = f"notification failure: {type(exc).__name__}"
                log.exception("push failed: %s", exc)
            finally:
                notifier.close()
            if batch is None:
                result_text = failure_text or "notification failure"
                success = False
            else:
                result_text = _batch_result_text(batch)
                success = bool(batch.results) and batch.ok
            if success:
                state["push"]["last_summary_at"] = now_hkt.isoformat()
                if due_slot:
                    sent_today.append(due_slot)
                    state["push"].setdefault("sent", {})[today_key] = sorted(
                        set(sent_today)
                    )
            state["push"]["last_result"] = result_text
            payload["push"] = _push_payload(settings, state, now_hkt)
            log.info("push attempted due=%s force=%s result=%s", due_slot, force, result_text)
            # 回写推送结果与已发时段到 state.json / latest.json，保证后续周期去重；
            # 此步只落盘发送状态，不重新抓取行情（推送内容仍是上面推送前更新的数据）。
            _persist_payload()
        log.info(
            "cycle done session=%s health=%s paused=%s alerts_today=%d symbols=%d",
            session.value,
            "OK" if health.get("healthy") else "WARN",
            health.get("paused"),
            len(alerts_payload),
            len(symbols_payload),
        )
        return payload
    finally:
        if own_feed:
            feed.close()


def _print_payload(payload: dict[str, Any]) -> None:
    health = payload.get("health") or {}
    first = (payload.get("symbols") or [{}])[0]
    quote = first.get("quote") or {}
    print(
        "[hk-watch] "
        f"{str(payload.get('now_hkt'))[11:16]} HKT "
        f"session={payload.get('session')} "
        f"health={'OK' if health.get('healthy') else 'WARN'}"
        f"/paused={health.get('paused')} "
        f"{first.get('code', '--')} {quote.get('price', '--')} "
        f"({_fmt_pct(quote.get('change_pct'))}) "
        f"alerts={len(payload.get('alerts') or [])} "
        f"push={payload.get('push', {}).get('last_result') or '-'}",
        flush=True,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="HK Watch read-only intraday watcher")
    parser.add_argument("--config-dir", default="watcher/config")
    parser.add_argument("--docs-dir", default=None)
    parser.add_argument("--state-file", default=None)
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    parser.add_argument("--interval", type=float, default=60.0, help="loop interval in seconds")
    parser.add_argument("--force-push", action="store_true", help="send a summary now")
    parser.add_argument("--no-push", action="store_true", help="do not send notifications")
    parser.add_argument("--json", action="store_true", help="print the cycle payload")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:  # noqa: BLE001
        pass
    logging.basicConfig(
        level=os.environ.get("WATCH_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = build_parser().parse_args(argv)
    settings = load_config(args.config_dir)[1]
    docs_dir = Path(args.docs_dir) if args.docs_dir else Path(settings.docs_dir)
    if args.state_file:
        state_file = Path(args.state_file)
    elif args.docs_dir:
        state_file = docs_dir / "data" / "state.json"
    else:
        state_file = Path(settings.state_file)

    def cycle() -> dict[str, Any]:
        payload = run_cycle(
            args.config_dir,
            docs_dir,
            state_file,
            force_push=args.force_push,
            no_push=args.no_push,
        )
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
        else:
            _print_payload(payload)
        return payload

    if args.once:
        cycle()
        return 0
    try:
        while True:
            try:
                cycle()
            except Exception:  # noqa: BLE001
                log.exception("watcher cycle failed; retrying")
            time.sleep(max(args.interval, 5.0))
    except KeyboardInterrupt:
        log.info("watcher stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
