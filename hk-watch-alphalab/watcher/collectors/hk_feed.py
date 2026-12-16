"""Multi-source Hong Kong / benchmark market-data feed.

Quote priority is configured in ``settings.yaml`` and defaults to:

    THS (iFinD) -> Sina -> Tencent (free) -> Yahoo (free)

Intraday-bar priority defaults to THS -> Yahoo -> Tencent -> Sina.  Sina's
public endpoints provide real-time snapshots but not reliable historical
intraday K-lines, so the Sina provider intentionally reports "unsupported"
for bars and the feed falls through to the free sources.

Only read-only market-data endpoints are used here.  There is no broker,
order-placement, cancellation or account-capital code in this module.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any
from urllib.parse import quote as urlquote

import httpx

from watcher.config_loader import Instrument, Settings, Watchlist
from watcher.core.session_tagger import HKT, to_hkt
from watcher.models import Bar, Quote

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_TIME_RE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}[ T]\d{2}:\d{2}(?::\d{2})?")


class ProviderError(RuntimeError):
    """A provider failed (network, bad response, missing token, ...)."""


class UnsupportedData(ProviderError):
    """The provider does not support this instrument/data type."""


def _now_hkt() -> datetime:
    return datetime.now(HKT)


def _first_env(names: list[str] | tuple[str, ...] | None) -> str:
    for name in names or []:
        value = os.environ.get(str(name), "").strip()
        if value:
            return value
    return ""


def _num(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text or text in {"-", "--", "N/A", "null", "None"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_dt(value: str, formats: tuple[str, ...]) -> datetime | None:
    text = str(value).strip()
    if not text:
        return None
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=HKT)
        except ValueError:
            continue
    return None


def _parse_date(value: str) -> date | None:
    text = str(value).strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _make_client(config: dict[str, Any], transport: httpx.BaseTransport | None = None) -> httpx.Client:
    timeout = float(config.get("timeout_seconds", 15) or 15)
    if transport is not None:
        return httpx.Client(timeout=timeout, transport=transport, follow_redirects=True)
    return httpx.Client(timeout=timeout, follow_redirects=True)


def resample_bars(bars: list[Bar], interval: str) -> list[Bar]:
    """Aggregate 1-minute style bars to ``interval`` (e.g. ``5m``)."""

    m = re.fullmatch(r"(\d+)m", interval.strip())
    if not m:
        return sorted(bars, key=lambda b: b.timestamp)
    minutes = int(m.group(1))
    if minutes <= 1 or not bars:
        return sorted(bars, key=lambda b: b.timestamp)
    buckets: dict[datetime, list[Bar]] = {}
    for bar in sorted(bars, key=lambda b: b.timestamp):
        ts = to_hkt(bar.timestamp)
        bucket_minute = (ts.minute // minutes) * minutes
        bucket = ts.replace(minute=bucket_minute, second=0, microsecond=0)
        buckets.setdefault(bucket, []).append(bar)
    out: list[Bar] = []
    for bucket in sorted(buckets):
        group = buckets[bucket]
        first, last = group[0], group[-1]
        out.append(
            Bar(
                symbol=first.symbol,
                timestamp=bucket,
                open=float(first.open),
                high=max(float(b.high) for b in group),
                low=min(float(b.low) for b in group),
                close=float(last.close),
                volume=sum(float(b.volume) for b in group),
                turnover=sum(float(b.turnover) for b in group),
                source=first.source,
                session=first.session,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Provider base and HTTP mixin


class BaseProvider:
    name = "base"

    def __init__(self, config: dict[str, Any], *, transport: httpx.BaseTransport | None = None) -> None:
        self.config = dict(config or {})
        self.transport = transport
        self._client: httpx.Client | None = None

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = _make_client(self.config, self.transport)
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def get_quote(self, instrument: Instrument) -> Quote:
        raise UnsupportedData(f"{self.name} does not provide quotes")

    def get_bars(
        self,
        instrument: Instrument,
        interval: str,
        start: datetime | None = None,
        end: datetime | None = None,
        range_hint: str | None = None,
    ) -> list[Bar]:
        raise UnsupportedData(f"{self.name} does not provide bars")

    def _symbol(self, instrument: Instrument) -> str:
        symbol = instrument.provider_symbol(self.name)
        if not symbol:
            raise UnsupportedData(f"{self.name}: no symbol mapping for {instrument.code}")
        return symbol


# ---------------------------------------------------------------------------
# Sina real-time snapshots


def parse_sina_quote(
    payload: str,
    instrument: Instrument,
    *,
    source: str = "sina",
    now: datetime | None = None,
) -> Quote:
    """Parse a ``hq.sinajs.cn`` HK payload.

    HK fields (observed, 2026-12): English name, Chinese name, open, previous
    close, high, low, last, change, change %, bid, ask, turnover, volume, ...,
    date, time.
    """

    fields = payload.split(",")
    if len(fields) < 19 or not fields[0].strip():
        raise ProviderError("sina: empty or malformed quote payload")
    date_text = fields[17].strip()
    time_text = fields[18].strip()
    ts = _parse_dt(
        f"{date_text} {time_text}",
        ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"),
    )
    if ts is None:
        ts = _parse_dt(date_text, ("%Y/%m/%d", "%Y-%m-%d"))
        ts = ts.replace(hour=0, minute=0) if ts is not None else (to_hkt(now) if now else _now_hkt())
    price = _num(fields[6])
    if price is None:
        raise ProviderError("sina: quote payload has no last price")
    prev_close = _num(fields[3])
    change = _num(fields[7])
    change_pct = _num(fields[8])
    if change is None and prev_close is not None:
        change = price - prev_close
    if change_pct is None and prev_close:
        change_pct = (price / prev_close - 1.0) * 100.0
    return Quote(
        symbol=instrument.code,
        price=price,
        timestamp=ts,
        source=source,
        name=fields[1].strip() or instrument.name,
        open=_num(fields[2]),
        high=_num(fields[4]),
        low=_num(fields[5]),
        prev_close=prev_close,
        volume=_num(fields[12]) or 0.0,
        turnover=_num(fields[11]) or 0.0,
        change=change,
        change_pct=change_pct,
        currency=instrument.currency or "HKD",
        raw={"sina_fields": len(fields)},
    )


class SinaProvider(BaseProvider):
    name = "sina"

    def get_quote(self, instrument: Instrument) -> Quote:
        code = self._symbol(instrument)
        # rt_hk... returns richer realtime fields; hk... is the delayed/plain
        # form.  The first 19 fields are aligned for the payloads we parse.
        if code.startswith("hk"):
            code = "rt_" + code
        url = f"https://hq.sinajs.cn/list={code}"
        headers = {
            "User-Agent": DEFAULT_UA,
            "Referer": str(self.config.get("referer", "https://finance.sina.com.cn/")),
        }
        try:
            resp = self._get_client().get(url, headers=headers)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError(f"sina request failed: {exc}") from exc
        text = resp.content.decode("gbk", errors="replace")
        match = re.search(r'="(.*)"', text)
        payload = match.group(1) if match else ""
        return parse_sina_quote(payload, instrument, now=_now_hkt())


# ---------------------------------------------------------------------------
# Tencent free quote + current-day minute bars


def parse_tencent_quote(
    payload: str,
    instrument: Instrument,
    *,
    source: str = "tencent",
    now: datetime | None = None,
) -> Quote:
    fields = payload.split("~")
    if len(fields) < 6 or not fields[1].strip():
        raise ProviderError("tencent: empty or malformed quote payload")
    price = _num(fields[3])
    if price is None:
        raise ProviderError("tencent: quote payload has no last price")
    time_idx = None
    for i, value in enumerate(fields):
        if _TIME_RE.fullmatch(value.strip()):
            time_idx = i
            break
    ts = None
    change = change_pct = high = low = None
    if time_idx is not None:
        ts = _parse_dt(
            fields[time_idx],
            ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M"),
        )

        def at(offset: int) -> float | None:
            pos = time_idx + offset
            return _num(fields[pos]) if 0 <= pos < len(fields) else None

        change = at(1)
        change_pct = at(2)
        high = at(3)
        low = at(4)
    if ts is None:
        ts = to_hkt(now) if now else _now_hkt()
    prev_close = _num(fields[4])
    if change is None and prev_close is not None:
        change = price - prev_close
    if change_pct is None and prev_close:
        change_pct = (price / prev_close - 1.0) * 100.0
    return Quote(
        symbol=instrument.code,
        price=price,
        timestamp=ts,
        source=source,
        name=fields[1].strip() or instrument.name,
        open=_num(fields[5]),
        high=high,
        low=low,
        prev_close=prev_close,
        volume=_num(fields[6]) or 0.0,
        turnover=0.0,
        change=change,
        change_pct=change_pct,
        currency=instrument.currency or "",
        raw={"tencent_fields": len(fields)},
    )


def parse_tencent_minute(
    data: dict[str, Any],
    code: str,
    instrument: Instrument,
    *,
    interval: str = "5m",
    now: datetime | None = None,
) -> list[Bar]:
    block = ((data.get("data") or {}).get(code) or {})
    inner = block.get("data") or {}
    lines = inner.get("data") or []
    if not lines:
        return []
    date_value = inner.get("date") or block.get("date") or ""
    day = _parse_date(str(date_value)) or (to_hkt(now).date() if now else _now_hkt().date())
    bars: list[Bar] = []
    prev_cum_volume = 0.0
    prev_cum_amount = 0.0
    prev_price: float | None = None
    for line in lines:
        parts = str(line).split()
        if len(parts) < 3:
            continue
        hhmm = parts[0].strip().zfill(4)
        if len(hhmm) < 4 or not hhmm.isdigit():
            continue
        price = _num(parts[1])
        if price is None:
            continue
        cum_volume = _num(parts[2]) or 0.0
        cum_amount = _num(parts[3]) if len(parts) > 3 else None
        try:
            hour, minute = int(hhmm[:2]), int(hhmm[2:4])
            ts = datetime(day.year, day.month, day.day, hour, minute, tzinfo=HKT)
        except ValueError:
            continue
        volume = max(0.0, cum_volume - prev_cum_volume)
        turnover = (
            max(0.0, (cum_amount or 0.0) - prev_cum_amount)
            if cum_amount is not None
            else 0.0
        )
        prev_cum_volume = cum_volume
        if cum_amount is not None:
            prev_cum_amount = cum_amount
        open_price = prev_price if prev_price is not None else price
        bars.append(
            Bar(
                symbol=instrument.code,
                timestamp=ts,
                open=open_price,
                high=max(open_price, price),
                low=min(open_price, price),
                close=price,
                volume=volume,
                turnover=turnover,
                source="tencent",
            )
        )
        prev_price = price
    return resample_bars(bars, interval)


class TencentProvider(BaseProvider):
    name = "tencent"

    def get_quote(self, instrument: Instrument) -> Quote:
        code = self._symbol(instrument)
        url = f"https://qt.gtimg.cn/q={code}"
        try:
            resp = self._get_client().get(url, headers={"User-Agent": DEFAULT_UA})
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError(f"tencent request failed: {exc}") from exc
        text = resp.content.decode("gbk", errors="replace")
        match = re.search(r'="(.*)"', text)
        payload = match.group(1) if match else ""
        return parse_tencent_quote(payload, instrument, now=_now_hkt())

    def get_bars(
        self,
        instrument: Instrument,
        interval: str,
        start: datetime | None = None,
        end: datetime | None = None,
        range_hint: str | None = None,
    ) -> list[Bar]:
        code = self._symbol(instrument)
        base_url = str(
            self.config.get("minute_url", "https://web.ifzq.gtimg.cn/appstock/app/minute/query")
        )
        try:
            resp = self._get_client().get(
                base_url,
                params={"code": code},
                headers={"User-Agent": DEFAULT_UA},
            )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"tencent minute request failed: {exc}") from exc
        bars = parse_tencent_minute(data, code, instrument, interval=interval, now=_now_hkt())
        return _filter_time_range(bars, start, end)


# ---------------------------------------------------------------------------
# Yahoo Finance chart API (free history fallback)


def parse_yahoo_chart(data: dict[str, Any], instrument: Instrument) -> tuple[dict[str, Any], list[Bar]]:
    chart = data.get("chart") or {}
    result = chart.get("result") or []
    if not result:
        err = (chart.get("error") or {}).get("description") or "no chart result"
        raise ProviderError(f"yahoo: {err}")
    item = result[0]
    meta = item.get("meta") or {}
    timestamps = item.get("timestamp") or []
    quotes = (item.get("indicators") or {}).get("quote") or []
    q = quotes[0] if quotes and isinstance(quotes[0], dict) else {}
    bars: list[Bar] = []
    for i, epoch in enumerate(timestamps):
        def at(key: str) -> Any:
            values = q.get(key) or []
            return values[i] if i < len(values) else None

        close = _num(at("close"))
        if close is None:
            continue
        open_ = _num(at("open"))
        high = _num(at("high"))
        low = _num(at("low"))
        volume = _num(at("volume")) or 0.0
        try:
            ts = datetime.fromtimestamp(int(epoch), tz=timezone.utc).astimezone(HKT)
        except (TypeError, ValueError, OSError):
            continue
        bars.append(
            Bar(
                symbol=instrument.code,
                timestamp=ts,
                open=open_ if open_ is not None else close,
                high=high if high is not None else close,
                low=low if low is not None else close,
                close=close,
                volume=volume,
                turnover=close * volume,
                source="yahoo",
            )
        )
    bars.sort(key=lambda b: b.timestamp)
    return meta, bars


def _filter_time_range(
    bars: list[Bar], start: datetime | None, end: datetime | None
) -> list[Bar]:
    start_hkt = to_hkt(start) if start else None
    end_hkt = to_hkt(end) if end else None
    out = []
    for bar in bars:
        ts = to_hkt(bar.timestamp)
        if start_hkt is not None and ts < start_hkt:
            continue
        if end_hkt is not None and ts > end_hkt:
            continue
        out.append(bar)
    return out


class YahooProvider(BaseProvider):
    name = "yahoo"

    def _url(self, symbol: str) -> str:
        base = str(
            self.config.get("base_url", "https://query1.finance.yahoo.com/v8/finance/chart")
        ).rstrip("/")
        return f"{base}/{urlquote(symbol, safe='')}"

    def _chart(self, symbol: str, interval: str, range_hint: str) -> dict[str, Any]:
        params = {"interval": interval, "range": range_hint, "includePrePost": "false"}
        try:
            resp = self._get_client().get(
                self._url(symbol),
                params=params,
                headers={"User-Agent": DEFAULT_UA, "Accept": "application/json"},
            )
            resp.raise_for_status()
            return resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"yahoo request failed: {exc}") from exc

    def get_quote(self, instrument: Instrument) -> Quote:
        symbol = self._symbol(instrument)
        data = self._chart(symbol, "1m", "1d")
        meta, bars = parse_yahoo_chart(data, instrument)
        price = _num(meta.get("regularMarketPrice"))
        if price is None and bars:
            price = bars[-1].close
        if price is None:
            raise ProviderError("yahoo: quote has no price")
        prev_close = _num(meta.get("chartPreviousClose")) or _num(meta.get("previousClose"))
        ts = None
        if meta.get("regularMarketTime") is not None:
            try:
                ts = datetime.fromtimestamp(
                    int(meta["regularMarketTime"]), tz=timezone.utc
                ).astimezone(HKT)
            except (TypeError, ValueError, OSError):
                ts = None
        if ts is None:
            ts = bars[-1].timestamp if bars else _now_hkt()
        change = _num(meta.get("regularMarketChange"))
        change_pct = _num(meta.get("regularMarketChangePercent"))
        if change is None and prev_close is not None:
            change = price - prev_close
        if change_pct is None and prev_close:
            change_pct = (price / prev_close - 1.0) * 100.0
        day_bars = [b for b in bars if to_hkt(b.timestamp).date() == ts.date()]
        open_ = day_bars[0].open if day_bars else None
        high = max((b.high for b in day_bars), default=None) or _num(meta.get("regularMarketDayHigh"))
        low = min((b.low for b in day_bars), default=None) or _num(meta.get("regularMarketDayLow"))
        volume = _num(meta.get("regularMarketVolume")) or sum(b.volume for b in day_bars)
        return Quote(
            symbol=instrument.code,
            price=price,
            timestamp=ts,
            source=self.name,
            name=str(meta.get("longName") or meta.get("shortName") or instrument.name),
            open=open_,
            high=high,
            low=low,
            prev_close=prev_close,
            volume=volume,
            turnover=price * volume,
            change=change,
            change_pct=change_pct,
            currency=str(meta.get("currency") or instrument.currency or ""),
            raw={"exchange": meta.get("exchangeName"), "symbol": meta.get("symbol")},
        )

    def get_bars(
        self,
        instrument: Instrument,
        interval: str,
        start: datetime | None = None,
        end: datetime | None = None,
        range_hint: str | None = None,
    ) -> list[Bar]:
        symbol = self._symbol(instrument)
        if range_hint is None:
            range_hint = str(
                self.config.get(
                    {
                        "1m": "range_1m",
                        "5m": "range_5m",
                        "1d": "range_1d",
                    }.get(interval, "range_5m"),
                    "1mo",
                )
            )
        data = self._chart(symbol, interval, range_hint)
        _, bars = parse_yahoo_chart(data, instrument)
        return _filter_time_range(bars, start, end)


# ---------------------------------------------------------------------------
# THS iFinD (primary when a valid refresh_token is configured)


def parse_ths_quote(
    data: dict[str, Any],
    instrument: Instrument,
    indicators: list[str],
    *,
    now: datetime | None = None,
) -> Quote:
    tables = data.get("tables") or []
    if not tables:
        raise ProviderError("ths: empty real_time_quotation response")
    code = instrument.provider_symbol("ths") or instrument.code
    table = next((t for t in tables if str(t.get("thscode", "")) == code), tables[0])
    rows = table.get("table") or []
    if not rows:
        raise ProviderError("ths: no rows in real_time_quotation response")
    row = rows[0]
    if isinstance(row, dict):
        values = dict(row)
    else:
        raw = [str(x) for x in row]
        fields = list(indicators)
        if len(raw) == len(fields):
            values = dict(zip(fields, raw))
        elif len(raw) == len(fields) + 1:
            values = dict(zip(fields, raw[1:]))
        else:
            values = dict(zip(fields, raw))
    price = _num(values.get("latest") or values.get("lastest_price") or values.get("price"))
    if price is None:
        raise ProviderError("ths: real_time_quotation has no latest price")
    date_text = str(values.get("tradeDate") or "").strip()
    time_text = str(values.get("tradeTime") or "").strip()
    ts = _parse_dt(
        f"{date_text} {time_text}",
        ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M"),
    )
    if ts is None:
        ts = to_hkt(now) if now else _now_hkt()
    prev_close = _num(values.get("preClose"))
    change_ratio = _num(values.get("changeRatio"))
    if change_ratio is None:
        change_ratio = _num(values.get("changePct"))
    change = _num(values.get("change"))
    if change is None and prev_close is not None:
        change = price - prev_close
    if change_ratio is None and prev_close:
        change_ratio = (price / prev_close - 1.0) * 100.0
    return Quote(
        symbol=instrument.code,
        price=price,
        timestamp=ts,
        source="ths",
        name=instrument.name,
        open=_num(values.get("open")),
        high=_num(values.get("high")),
        low=_num(values.get("low")),
        prev_close=prev_close,
        volume=_num(values.get("volume")) or 0.0,
        turnover=_num(values.get("amount")) or 0.0,
        change=change,
        change_pct=change_ratio,
        currency=instrument.currency or "",
        raw={"ths_code": code},
    )


def parse_ths_high_frequency(
    data: dict[str, Any],
    instrument: Instrument,
    indicators: list[str],
    *,
    interval: str = "5m",
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[Bar]:
    tables = data.get("tables") or []
    if not tables:
        raise ProviderError("ths: empty high_frequency response")
    bars: list[Bar] = []
    timestamp_formats = (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y%m%d%H%M%S",
        "%Y%m%d %H%M%S",
        "%Y-%m-%dT%H:%M:%S",
    )
    for table in tables:
        rows = table.get("table") or []
        for row in rows:
            if isinstance(row, dict):
                ts_text = row.get("time") or row.get("datetime") or row.get("date")
                values = row
            else:
                raw = [str(x) for x in row]
                ts_text = None
                ts_pos = None
                for i, cell in enumerate(raw):
                    if _TIME_RE.fullmatch(cell.strip()) or re.fullmatch(r"\d{14}", cell.strip()):
                        ts_text = cell
                        ts_pos = i
                        break
                if ts_pos is None:
                    continue
                values = dict(zip(indicators, raw[ts_pos + 1 :]))
                if len(values) < len(indicators):
                    values = dict(zip(indicators, raw[: len(indicators)]))
            if ts_text is None:
                ts_text = values.get("time") or values.get("datetime") or values.get("date")
            ts = _parse_dt(str(ts_text or ""), timestamp_formats)
            if ts is None:
                continue
            close = _num(values.get("close"))
            if close is None:
                continue
            open_ = _num(values.get("open"))
            high = _num(values.get("high"))
            low = _num(values.get("low"))
            volume = _num(values.get("volume")) or 0.0
            amount = _num(values.get("amount") or values.get("turnover")) or 0.0
            bars.append(
                Bar(
                    symbol=instrument.code,
                    timestamp=ts,
                    open=open_ if open_ is not None else close,
                    high=high if high is not None else close,
                    low=low if low is not None else close,
                    close=close,
                    volume=volume,
                    turnover=amount,
                    source="ths",
                )
            )
    bars = sorted(bars, key=lambda b: b.timestamp)
    bars = resample_bars(bars, interval)
    return _filter_time_range(bars, start, end)


class THSProvider(BaseProvider):
    name = "ths"
    AUTH_ERRORS = {-1010, -1003, -1300, -1301, -1302}

    def __init__(self, config: dict[str, Any], *, transport: httpx.BaseTransport | None = None) -> None:
        super().__init__(config, transport=transport)
        self._token: str | None = None
        self._token_expiry: float = 0.0

    def _login(self) -> str:
        token = _first_env(self.config.get("refresh_token_env"))
        if not token:
            raise ProviderError("ths: refresh_token not configured")
        base = str(self.config.get("base_url", "https://quantapi.51ifind.com/api/v1")).rstrip("/")
        try:
            resp = self._get_client().post(
                f"{base}/get_access_token",
                headers={"Content-Type": "application/json", "refresh_token": token},
                content=b"{}",
            )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"ths login failed: {exc}") from exc
        if int(data.get("errorcode", 0) or 0) != 0:
            raise ProviderError(
                f"ths login failed ({data.get('errorcode')}): {data.get('errmsg', '')}"
            )
        access = (data.get("data") or {}).get("access_token") or data.get("access_token")
        if not access:
            raise ProviderError("ths login response missing access_token")
        self._token = str(access)
        self._token_expiry = time.time() + 7 * 24 * 3600 - 3600
        return self._token

    def _ensure_token(self) -> str:
        if self._token and time.time() < self._token_expiry:
            return self._token
        return self._login()

    def _request(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        base = str(self.config.get("base_url", "https://quantapi.51ifind.com/api/v1")).rstrip("/")
        for attempt in (0, 1):
            token = self._ensure_token()
            try:
                resp = self._get_client().post(
                    f"{base}/{endpoint}",
                    headers={"Content-Type": "application/json", "access_token": token},
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise ProviderError(f"ths {endpoint} failed: {exc}") from exc
            if int(data.get("errorcode", 0) or 0) == 0:
                return data
            if attempt == 0 and int(data.get("errorcode", 0) or 0) in self.AUTH_ERRORS:
                self._token = None
                self._token_expiry = 0.0
                continue
            raise ProviderError(
                f"ths {endpoint} failed ({data.get('errorcode')}): {data.get('errmsg', '')}"
            )
        raise ProviderError(f"ths {endpoint} failed after auth retry")

    def get_quote(self, instrument: Instrument) -> Quote:
        code = self._symbol(instrument)
        indicators = str(
            self.config.get(
                "quote_indicators",
                "tradeDate,tradeTime,preClose,open,high,low,latest,avgPrice,changeRatio",
            )
        )
        data = self._request(
            "real_time_quotation",
            {"codes": code, "indicators": indicators},
        )
        return parse_ths_quote(
            data, instrument, [s.strip() for s in indicators.split(",") if s.strip()], now=_now_hkt()
        )

    def get_bars(
        self,
        instrument: Instrument,
        interval: str,
        start: datetime | None = None,
        end: datetime | None = None,
        range_hint: str | None = None,
    ) -> list[Bar]:
        code = self._symbol(instrument)
        end_ts = to_hkt(end) if end else _now_hkt()
        start_ts = to_hkt(start) if start else end_ts - timedelta(days=10)
        indicators = str(
            self.config.get("bar_indicators", "open,high,low,close,volume,amount")
        )
        payload = {
            "codes": code,
            "indicators": indicators,
            "starttime": start_ts.strftime("%Y-%m-%d %H:%M:%S"),
            "endtime": end_ts.strftime("%Y-%m-%d %H:%M:%S"),
        }
        data = self._request("high_frequency", payload)
        bars = parse_ths_high_frequency(
            data,
            instrument,
            [s.strip() for s in indicators.split(",") if s.strip()],
            interval=interval,
            start=start_ts,
            end=end_ts,
        )
        return bars


# ---------------------------------------------------------------------------
# Fallback feed


class FeedError(RuntimeError):
    pass


class HKFeed:
    def __init__(
        self,
        watchlist: Watchlist,
        settings: Settings,
        *,
        providers: dict[str, BaseProvider] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.watchlist = watchlist
        self.settings = settings
        self.last_errors: dict[str, list[dict[str, str]]] = {}
        if providers is not None:
            self.providers = providers
        else:
            self.providers = {}
            classes: dict[str, type[BaseProvider]] = {
                "ths": THSProvider,
                "sina": SinaProvider,
                "tencent": TencentProvider,
                "yahoo": YahooProvider,
            }
            for name, cls in classes.items():
                cfg = settings.providers.get(name, {}) or {}
                if not cfg.get("enabled", True):
                    continue
                self.providers[name] = cls(cfg, transport=transport)

    def _record(self, key: str, provider: str, message: str) -> None:
        self.last_errors.setdefault(key, []).append({"provider": provider, "error": message})

    def get_quote(self, instrument: Instrument) -> Quote:
        key = f"quote:{instrument.code}"
        self.last_errors[key] = []
        for name in self.settings.provider_order_quote:
            provider = self.providers.get(name)
            if provider is None:
                continue
            if not instrument.provider_symbol(name):
                continue
            try:
                quote = provider.get_quote(instrument)
                if quote is None:
                    raise ProviderError("returned no quote")
                return quote
            except UnsupportedData:
                continue
            except Exception as exc:  # noqa: BLE001 - fallback must be resilient
                self._record(key, name, str(exc))
                continue
        errors = self.last_errors.get(key) or []
        raise FeedError(
            f"all quote providers failed for {instrument.code}: "
            + "; ".join(f"{e['provider']}: {e['error']}" for e in errors)
        )

    def get_bars(
        self,
        instrument: Instrument,
        interval: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        range_hint: str | None = None,
    ) -> list[Bar]:
        key = f"bars:{instrument.code}"
        self.last_errors[key] = []
        interval = interval or self.settings.bars.interval
        if range_hint is None:
            range_hint = self.settings.bars.range_hint
        for name in self.settings.provider_order_bars:
            provider = self.providers.get(name)
            if provider is None:
                continue
            if not instrument.provider_symbol(name):
                continue
            try:
                bars = provider.get_bars(
                    instrument, interval, start=start, end=end, range_hint=range_hint
                )
                if not bars:
                    raise ProviderError("returned no bars")
                return bars
            except UnsupportedData:
                continue
            except Exception as exc:  # noqa: BLE001
                self._record(key, name, str(exc))
                continue
        errors = self.last_errors.get(key) or []
        raise FeedError(
            f"all bar providers failed for {instrument.code}: "
            + "; ".join(f"{e['provider']}: {e['error']}" for e in errors)
        )

    def close(self) -> None:
        for provider in self.providers.values():
            close = getattr(provider, "close", None)
            if callable(close):
                close()
