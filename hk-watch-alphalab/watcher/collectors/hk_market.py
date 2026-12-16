"""Hong Kong market-wide volume ranking for scheduled summaries.

The list is a read-only snapshot from Eastmoney's public market list.  It is
used only when a WeChat/PushPlus summary is due, because fetching the entire
market is unnecessary during the 15-minute target-watch cycles.

Default universe: HK stocks, ETFs and REITs; warrants and CBBCs are excluded.
The ranking metric is share volume (``volume``) unless configured otherwise.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable

import httpx

from watcher.core.session_tagger import HKT

EASTMONEY_CLIST_URL = "https://push2.eastmoney.com/api/qt/clist/get"
EASTMONEY_REFERER = "https://quote.eastmoney.com/"
DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

VOLUME_RATIO_HIGH = 1.5
VOLUME_RATIO_LOW = 0.7
FLAT_CHANGE_PCT = 0.05

# Eastmoney market-list filters.  t:3 is the HK equity list and t:1 is the
# HK ETF/REIT list; m:116 alone also contains warrants and CBBCs, which would
# dominate a raw share-volume ranking.
UNIVERSE_PARTS: dict[str, list[tuple[str, str]]] = {
    "hk_stocks": [("m:116+t:3", "股票")],
    "hk_etfs": [("m:116+t:1", "ETF/REIT")],
    "hk_stocks_etfs": [
        ("m:116+t:3", "股票"),
        ("m:116+t:1", "ETF/REIT"),
    ],
}
UNIVERSE_LABELS = {
    "hk_stocks": "港股股票",
    "hk_etfs": "港股ETF/REIT",
    "hk_stocks_etfs": "港股股票+ETF/REIT",
}
SORT_FIELDS = {
    "volume": "f5",
    "turnover": "f6",
}
SORT_LABELS = {
    "volume": "成交量",
    "turnover": "成交额",
}
FIELDS = (
    "f2,f3,f4,f5,f6,f7,f8,f9,f10,f12,f13,f14,f15,f16,f17,f18,"
    "f20,f21,f100,f62,f184"
)
AH_FIELDS = "f193,f191,f12,f2,f3,f5,f6,f8,f10,f62,f184,f186,f187"
AH_UNIVERSE_LABEL = "A+H 两地上市"
AH_SORT_LABEL = "H股成交量"


class MarketScanError(RuntimeError):
    """The market-wide volume ranking could not be fetched."""


def _number(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text or text in {"-", "--", "N/A", "null", "None"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _text(value: Any) -> str:
    text = str(value).strip() if value is not None else ""
    return "" if text in {"-", "--", "N/A", "null", "None"} else text


def _code(raw: Any) -> str:
    code = _text(raw).upper()
    if not code:
        return ""
    if code.endswith(".HK"):
        return code
    digits = code.zfill(5) if code.isdigit() else code
    return f"{digits}.HK"


def _fetch_universe(
    client: httpx.Client,
    *,
    fs: str,
    sort_field: str,
    page_size: int,
) -> list[dict[str, Any]]:
    params = {
        "pn": 1,
        "pz": page_size,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "fid": sort_field,
        "fs": fs,
        "fields": FIELDS,
    }
    last_error: Exception | None = None
    for _ in range(2):
        try:
            response = client.get(
                EASTMONEY_CLIST_URL,
                params=params,
                headers={"Referer": EASTMONEY_REFERER},
            )
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            rows = data.get("diff") if isinstance(data, dict) else None
            if rows is None:
                raise MarketScanError("Eastmoney response has no data.diff")
            if isinstance(rows, dict):
                rows = list(rows.values())
            if not isinstance(rows, list):
                raise MarketScanError("Eastmoney data.diff is not a list")
            return [row for row in rows if isinstance(row, dict)]
        except (httpx.HTTPError, ValueError, MarketScanError) as exc:
            last_error = exc
    raise MarketScanError(
        f"Eastmoney list request failed for {fs}: {str(last_error)[:300]}"
    )


def _normalize_row(raw: dict[str, Any], *, kind: str) -> dict[str, Any] | None:
    code = _code(raw.get("f12"))
    volume = _number(raw.get("f5"))
    turnover = _number(raw.get("f6"))
    if not code or (volume is None and turnover is None):
        return None
    name = _text(raw.get("f14")) or code
    industry = _text(raw.get("f100"))
    row: dict[str, Any] = {
        "rank": 0,
        "code": code,
        "name": name,
        "kind": kind,
        "industry": industry or None,
        "price": _number(raw.get("f2")),
        "change_pct": _number(raw.get("f3")),
        "volume": volume,
        "turnover": turnover,
        "amplitude_pct": _number(raw.get("f7")),
        "turnover_rate": _number(raw.get("f8")),
        "pe": _number(raw.get("f9")),
        "volume_ratio": _number(raw.get("f10")),
        "market_cap": _number(raw.get("f20")),
        "main_inflow": _number(raw.get("f62")),
        "main_inflow_pct": _number(raw.get("f184")),
        "signal": "",
    }
    row["signal"] = signal_for(row)
    return row


def signal_for(row: dict[str, Any]) -> str:
    """Build a compact, deterministic volume/price/flow label."""

    ratio = row.get("volume_ratio")
    change = row.get("change_pct")
    if ratio is None:
        volume_label = ""
    elif float(ratio) >= VOLUME_RATIO_HIGH:
        volume_label = "放量"
    elif float(ratio) <= VOLUME_RATIO_LOW:
        volume_label = "缩量"
    else:
        volume_label = "量平"
    if change is None:
        direction = "价—"
    elif float(change) > FLAT_CHANGE_PCT:
        direction = "涨"
    elif float(change) < -FLAT_CHANGE_PCT:
        direction = "跌"
    else:
        direction = "平"
    parts = [f"{volume_label}{direction}"]
    turnover_rate = row.get("turnover_rate")
    if turnover_rate is not None:
        parts.append(f"换手{float(turnover_rate):.2f}%")
    inflow = row.get("main_inflow")
    if inflow is not None and float(inflow) != 0:
        parts.append("主力流入" if float(inflow) > 0 else "主力流出")
    return "·".join(parts)


def _brief(row: dict[str, Any], key: str) -> dict[str, Any]:
    return {
        "code": row.get("code"),
        "name": row.get("name"),
        "kind": row.get("kind"),
        "value": row.get(key),
        "change_pct": row.get("change_pct"),
        "volume_ratio": row.get("volume_ratio"),
    }


def _top_row(rows: Iterable[dict[str, Any]], key: str, *, reverse: bool = True) -> dict[str, Any] | None:
    candidates = [row for row in rows if row.get(key) is not None]
    if not candidates:
        return None
    return sorted(candidates, key=lambda row: float(row[key]), reverse=reverse)[0]


def summarize_top_volume(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Distribution and leader details used by the summary message."""

    advances = sum(
        1
        for row in rows
        if row.get("change_pct") is not None and float(row["change_pct"]) > FLAT_CHANGE_PCT
    )
    declines = sum(
        1
        for row in rows
        if row.get("change_pct") is not None and float(row["change_pct"]) < -FLAT_CHANGE_PCT
    )
    flat = sum(
        1
        for row in rows
        if row.get("change_pct") is not None
        and abs(float(row["change_pct"])) <= FLAT_CHANGE_PCT
    )
    high_ratio = sum(
        1
        for row in rows
        if row.get("volume_ratio") is not None
        and float(row["volume_ratio"]) >= VOLUME_RATIO_HIGH
    )
    inflow_positive = sum(
        1
        for row in rows
        if row.get("main_inflow") is not None and float(row["main_inflow"]) > 0
    )
    industries: dict[str, int] = {}
    for row in rows:
        if row.get("kind") != "股票":
            continue
        industry = str(row.get("industry") or "").strip()
        if not industry:
            continue
        industries[industry] = industries.get(industry, 0) + 1
    top_industries = [
        {"industry": name, "count": count}
        for name, count in sorted(
            industries.items(), key=lambda item: (-item[1], item[0])
        )[:3]
    ]
    top_gainer = _top_row(rows, "change_pct")
    top_loser = _top_row(rows, "change_pct", reverse=False)
    top_turnover = _top_row(rows, "turnover")
    top_volume_ratio = _top_row(rows, "volume_ratio")
    top_inflow = _top_row(rows, "main_inflow")
    top_outflow = _top_row(rows, "main_inflow", reverse=False)

    def brief_or_none(row: dict[str, Any] | None, key: str) -> dict[str, Any] | None:
        return _brief(row, key) if row is not None else None

    return {
        "count": len(rows),
        "total_volume": sum(float(row.get("volume") or 0) for row in rows),
        "total_turnover": sum(float(row.get("turnover") or 0) for row in rows),
        "advancers": advances,
        "decliners": declines,
        "unchanged": flat,
        "high_volume_ratio": high_ratio,
        "main_inflow_positive": inflow_positive,
        "top_gainer": brief_or_none(top_gainer, "change_pct"),
        "top_loser": brief_or_none(top_loser, "change_pct"),
        "top_turnover": brief_or_none(top_turnover, "turnover"),
        "top_volume_ratio": brief_or_none(top_volume_ratio, "volume_ratio"),
        "top_inflow": brief_or_none(top_inflow, "main_inflow"),
        "top_outflow": brief_or_none(top_outflow, "main_inflow"),
        "top_industries": top_industries,
    }


def _fetch_ah_list(client: httpx.Client, *, page_size: int) -> list[dict[str, Any]]:
    params = {
        "pn": 1,
        "pz": page_size,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "fid": "f5",
        "fs": "b:DLMK0101",
        "fields": AH_FIELDS,
    }
    last_error: Exception | None = None
    for _ in range(2):
        try:
            response = client.get(
                EASTMONEY_CLIST_URL,
                params=params,
                headers={"Referer": EASTMONEY_REFERER},
            )
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            rows = data.get("diff") if isinstance(data, dict) else None
            if rows is None:
                raise MarketScanError("Eastmoney AH response has no data.diff")
            if isinstance(rows, dict):
                rows = list(rows.values())
            if not isinstance(rows, list):
                raise MarketScanError("Eastmoney AH data.diff is not a list")
            return [row for row in rows if isinstance(row, dict)]
        except (httpx.HTTPError, ValueError, MarketScanError) as exc:
            last_error = exc
    raise MarketScanError(
        f"Eastmoney AH list request failed: {str(last_error)[:300]}"
    )


def _normalize_ah_row(raw: dict[str, Any]) -> dict[str, Any] | None:
    h_code = _code(raw.get("f12"))
    a_code = _text(raw.get("f191"))
    h_volume = _number(raw.get("f5"))
    if not h_code or not a_code or h_volume is None or h_volume <= 0:
        return None
    if a_code.isdigit():
        a_code = a_code.zfill(6)
    name = _text(raw.get("f193")) or _text(raw.get("f14")) or h_code
    row: dict[str, Any] = {
        "rank": 0,
        "name": name,
        "kind": "A+H",
        "a_code": a_code,
        "h_code": h_code,
        "a_price": _number(raw.get("f186")),
        "a_change_pct": _number(raw.get("f187")),
        "h_price": _number(raw.get("f2")),
        "h_change_pct": _number(raw.get("f3")),
        "h_volume": h_volume,
        "h_turnover": _number(raw.get("f6")),
        "h_turnover_rate": _number(raw.get("f8")),
        "h_volume_ratio": _number(raw.get("f10")),
        "h_main_inflow": _number(raw.get("f62")),
        "h_main_inflow_pct": _number(raw.get("f184")),
        "signal": "",
    }
    row["signal"] = signal_for(
        {
            "volume_ratio": row["h_volume_ratio"],
            "change_pct": row["h_change_pct"],
            "turnover_rate": row["h_turnover_rate"],
            "main_inflow": row["h_main_inflow"],
        }
    )
    return row


def _ah_brief(row: dict[str, Any] | None, key: str) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "name": row.get("name"),
        "a_code": row.get("a_code"),
        "h_code": row.get("h_code"),
        "value": row.get(key),
        "h_change_pct": row.get("h_change_pct"),
        "h_volume_ratio": row.get("h_volume_ratio"),
    }


def summarize_ah_top_volume(rows: list[dict[str, Any]]) -> dict[str, Any]:
    advances = sum(
        1
        for row in rows
        if row.get("h_change_pct") is not None
        and float(row["h_change_pct"]) > FLAT_CHANGE_PCT
    )
    declines = sum(
        1
        for row in rows
        if row.get("h_change_pct") is not None
        and float(row["h_change_pct"]) < -FLAT_CHANGE_PCT
    )
    high_ratio = sum(
        1
        for row in rows
        if row.get("h_volume_ratio") is not None
        and float(row["h_volume_ratio"]) >= VOLUME_RATIO_HIGH
    )
    inflow_positive = sum(
        1
        for row in rows
        if row.get("h_main_inflow") is not None
        and float(row["h_main_inflow"]) > 0
    )
    return {
        "count": len(rows),
        "total_h_volume": sum(float(row.get("h_volume") or 0) for row in rows),
        "total_h_turnover": sum(float(row.get("h_turnover") or 0) for row in rows),
        "advancers": advances,
        "decliners": declines,
        "high_volume_ratio": high_ratio,
        "main_inflow_positive": inflow_positive,
        "top_h_volume": _ah_brief(_top_row(rows, "h_volume"), "h_volume"),
        "top_h_turnover": _ah_brief(_top_row(rows, "h_turnover"), "h_turnover"),
        "top_h_volume_ratio": _ah_brief(
            _top_row(rows, "h_volume_ratio"), "h_volume_ratio"
        ),
    }


def fetch_ah_top_volume(
    *,
    limit: int = 10,
    timeout_seconds: float = 15.0,
    now: datetime | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """A+H dual-listed companies ranked by H-share volume."""

    if limit < 1:
        raise ValueError("limit must be positive")
    page_size = min(max(limit * 2, 20), 100)
    with httpx.Client(
        timeout=timeout_seconds,
        transport=transport,
        follow_redirects=True,
        headers={"User-Agent": DEFAULT_UA},
    ) as client:
        raw_rows = _fetch_ah_list(client, page_size=page_size)
    rows_by_code: dict[str, dict[str, Any]] = {}
    for raw in raw_rows:
        row = _normalize_ah_row(raw)
        if row is None:
            continue
        rows_by_code[str(row["h_code"])] = row
    rows = sorted(
        rows_by_code.values(),
        key=lambda row: float(row.get("h_volume") or 0),
        reverse=True,
    )[:limit]
    if not rows:
        raise MarketScanError("could not fetch any A+H stock rows")
    for index, row in enumerate(rows, 1):
        row["rank"] = index
    as_of = now.astimezone(HKT) if now is not None else datetime.now(HKT)
    return {
        "as_of": as_of.isoformat(),
        "source": "eastmoney_ah",
        "universe": "ah",
        "universe_label": AH_UNIVERSE_LABEL,
        "sort_by": "h_volume",
        "sort_label": AH_SORT_LABEL,
        "count": len(rows),
        "partial": False,
        "errors": [],
        "rows": rows,
        "summary": summarize_ah_top_volume(rows),
    }


def fetch_hk_top_volume(
    *,
    limit: int = 30,
    universe: str = "hk_stocks_etfs",
    sort_by: str = "volume",
    timeout_seconds: float = 15.0,
    now: datetime | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Fetch and rank HK stocks/ETFs by volume (or turnover).

    A failure of one part of the universe returns the successful part with
    ``partial`` set and the error strings recorded.  Only a total failure
    raises :class:`MarketScanError`.
    """

    if universe not in UNIVERSE_PARTS:
        raise ValueError(
            f"unsupported market universe {universe!r}; use {sorted(UNIVERSE_PARTS)}"
        )
    if sort_by not in SORT_FIELDS:
        raise ValueError(f"unsupported sort {sort_by!r}; use {sorted(SORT_FIELDS)}")
    if limit < 1:
        raise ValueError("limit must be positive")

    page_size = min(max(limit, 50), 100)
    sort_field = SORT_FIELDS[sort_by]
    rows_by_code: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    with httpx.Client(
        timeout=timeout_seconds,
        transport=transport,
        follow_redirects=True,
        headers={"User-Agent": DEFAULT_UA},
    ) as client:
        for fs, kind in UNIVERSE_PARTS[universe]:
            try:
                raw_rows = _fetch_universe(
                    client, fs=fs, sort_field=sort_field, page_size=page_size
                )
            except MarketScanError as exc:
                errors.append(str(exc))
                continue
            for raw in raw_rows:
                row = _normalize_row(raw, kind=kind)
                if row is None:
                    continue
                existing = rows_by_code.get(str(row["code"]))
                if existing is None or (row.get(sort_by) or 0) > (existing.get(sort_by) or 0):
                    rows_by_code[str(row["code"])] = row

    rows = sorted(
        rows_by_code.values(),
        key=lambda row: (float(row.get(sort_by) or 0), float(row.get("volume") or 0)),
        reverse=True,
    )
    rows = rows[:limit]
    if not rows:
        detail = "; ".join(errors)[:500]
        raise MarketScanError(
            "could not fetch any Hong Kong market rows" + (f": {detail}" if detail else "")
        )
    for index, row in enumerate(rows, 1):
        row["rank"] = index
    selected = [row for row in rows if (row.get(sort_by) or 0) > 0]
    if not selected:
        raise MarketScanError(f"no rows with {SORT_LABELS[sort_by]} data")
    rows = selected
    for index, row in enumerate(rows, 1):
        row["rank"] = index
    as_of = now.astimezone(HKT) if now is not None else datetime.now(HKT)
    return {
        "as_of": as_of.isoformat(),
        "source": "eastmoney",
        "universe": universe,
        "universe_label": UNIVERSE_LABELS[universe],
        "sort_by": sort_by,
        "sort_label": SORT_LABELS[sort_by],
        "count": len(rows),
        "partial": bool(errors),
        "errors": errors,
        "rows": rows,
        "summary": summarize_top_volume(rows),
    }
