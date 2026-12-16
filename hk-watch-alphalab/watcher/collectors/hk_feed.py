"""Feed interfaces, CSV replay, failover and raw/processed storage helpers.

Live venue/market-data adapters plug in through `TickFeed`; this module does not
invent a vendor endpoint or imply that delayed APIs are real-time.
"""
from __future__ import annotations

import csv
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, Protocol

from watcher.core.indicator_engine import MarketTick
from watcher.core.session_tagger import SessionTagger

log = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class TickFeed(Protocol):
    name: str
    def __iter__(self) -> Iterator[MarketTick]: ...


class FeedError(RuntimeError):
    pass


def _project_path(path: str | Path) -> Path:
    candidate = Path(path)
    if candidate.is_absolute() or candidate.exists():
        return candidate
    return PROJECT_ROOT / candidate


def parse_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise FeedError(f"invalid ISO timestamp: {value!r}") from exc
    return SessionTagger.to_hk(parsed)


def normalize_tick(row: dict, source: str = "unknown") -> MarketTick:
    required = {"symbol", "timestamp", "price"}
    missing = required - set(row)
    if missing:
        raise FeedError(f"tick missing fields: {sorted(missing)}")
    return MarketTick(
        symbol=str(row["symbol"]).strip().upper(),
        timestamp=parse_timestamp(str(row["timestamp"])),
        price=float(row["price"]),
        volume=float(row.get("volume", 0) or 0),
        bid=float(row["bid"]) if row.get("bid") not in (None, "") else None,
        ask=float(row["ask"]) if row.get("ask") not in (None, "") else None,
        source=str(row.get("source") or source),
        vcm_active=str(row.get("vcm_active", "false")).strip().lower() in {"1", "true", "yes"},
    )


class CsvReplayFeed:
    name = "csv-replay"
    live = False

    def __init__(self, path: str | Path, source_name: str | None = None):
        self.path = Path(path)
        self.source_name = source_name or self.name

    def __iter__(self) -> Iterator[MarketTick]:
        with self.path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            for line, row in enumerate(reader, start=2):
                try:
                    yield normalize_tick(row, self.source_name)
                except (ValueError, FeedError) as exc:
                    raise FeedError(f"{self.path}:{line}: {exc}") from exc


class CallableFeed:
    """Adapter for a provider-owned live iterator without binding to a vendor."""
    live = True

    def __init__(self, name: str, iterator_factory: Callable[[], Iterator[dict]]):
        self.name = name
        self.iterator_factory = iterator_factory

    def __iter__(self) -> Iterator[MarketTick]:
        for row in self.iterator_factory():
            yield normalize_tick(row, self.name)


class FailoverFeed:
    """Use primary until it errors/ends, then continue from backup."""
    def __init__(self, primary: TickFeed, backup: TickFeed):
        self.primary = primary
        self.backup = backup
        self.name = f"{primary.name}->{backup.name}"
        self.live = bool(getattr(primary, "live", False) or getattr(backup, "live", False))
        self.active_source = primary.name
        self.switch_events: list[dict] = []

    def __iter__(self) -> Iterator[MarketTick]:
        try:
            yield from self.primary
            return
        except Exception as exc:
            event = {"from": self.primary.name, "to": self.backup.name, "error": str(exc)}
            self.switch_events.append(event)
            log.warning("feed failover %s -> %s: %s", self.primary.name, self.backup.name, exc)
            self.active_source = self.backup.name
        yield from self.backup


def append_raw_tick(path: str | Path, tick: MarketTick, received_at: datetime | None = None) -> None:
    """Append immutable normalized source record as JSON Lines."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "symbol": tick.symbol,
        "timestamp": SessionTagger.to_hk(tick.timestamp).isoformat(),
        "received_at": SessionTagger.to_hk(received_at or datetime.now().astimezone()).isoformat(),
        "price": tick.price,
        "volume": tick.volume,
        "bid": tick.bid,
        "ask": tick.ask,
        "source": tick.source,
        "vcm_active": tick.vcm_active,
    }
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def process_raw_jsonl(
    raw_path: str | Path,
    output_path: str | Path,
    holidays: set | None = None,
    watchlist_path: str | Path = "watcher/config/watchlist.yaml",
    sessions_path: str | Path = "watcher/config/sessions.yaml",
    max_link_age_seconds: float = 30.0,
) -> int:
    """Tag raw JSONL and write Parquet with strictly causal session features."""
    try:
        import pandas as pd
        import yaml
    except ImportError as exc:
        raise RuntimeError("Parquet processing requires pandas, pyarrow and PyYAML; install requirements.txt") from exc
    from watcher.core.session_tagger import SessionTagger

    session_path = _project_path(sessions_path)
    session_config = yaml.safe_load(session_path.read_text(encoding="utf-8")) if session_path.exists() else {}
    session_config = session_config or {}
    holiday_dates = holidays if holidays is not None else {
        datetime.fromisoformat(str(day)).date() for day in session_config.get("holidays", [])
    }
    half_days = {datetime.fromisoformat(str(day)).date() for day in session_config.get("half_days", [])}
    tagger = SessionTagger(holidays=holiday_dates, half_days=half_days, sessions=session_config.get("sessions"))
    rows: list[dict] = []
    with Path(raw_path).open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                tick = normalize_tick(row, str(row.get("source", "unknown")))
            except (json.JSONDecodeError, ValueError, FeedError) as exc:
                log.warning("skip malformed raw row %s:%d: %s", raw_path, line_no, exc)
                continue
            session = tagger.classify(tick.timestamp, vcm_active=tick.vcm_active)
            rows.append({
                "symbol": tick.symbol,
                "timestamp": SessionTagger.to_hk(tick.timestamp),
                "received_at": row.get("received_at"),
                "price": tick.price,
                "volume": tick.volume,
                "bid": tick.bid,
                "ask": tick.ask,
                "source": tick.source,
                "vcm_active": tick.vcm_active,
                "session_tag": session.tag,
                "trading_day": session.trading_day,
                "session_reason": session.reason,
                "timezone": "Asia/Hong_Kong",
            })
    target_path = Path(output_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame(rows)
    if not frame.empty:
        frame = frame.sort_values(["symbol", "timestamp"], kind="stable").reset_index(drop=True)
        frame["_row_id"] = frame.index
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True).dt.tz_convert("Asia/Hong_Kong")
        frame["trading_date"] = frame["timestamp"].dt.date.astype(str)
        # Treat VCM as a pause inside its continuous session, not a new VWAP window.
        feature_session = frame["session_tag"].copy()
        vcm = frame["session_tag"] == "VCM"
        feature_session.loc[vcm & (frame["timestamp"].dt.hour < 12)] = "CONTINUOUS_AM"
        feature_session.loc[vcm & (frame["timestamp"].dt.hour >= 12)] = "CONTINUOUS_PM"
        frame["session_key"] = frame["trading_date"] + ":" + feature_session
        grouped = frame.groupby(["symbol", "session_key"], sort=False, group_keys=False)
        frame["volume_baseline"] = grouped["volume"].transform(
            lambda series: series.shift(1).rolling(window=20, min_periods=1).mean()
        )
        frame["volume_ratio"] = frame["volume"] / frame["volume_baseline"].where(frame["volume_baseline"] > 0)
        frame["_pv"] = frame["price"] * frame["volume"]
        frame["_cum_pv"] = grouped["_pv"].cumsum()
        frame["_cum_volume"] = grouped["volume"].cumsum()
        frame["vwap"] = frame["_cum_pv"] / frame["_cum_volume"].where(frame["_cum_volume"] > 0)
        frame["vwap_deviation_pct"] = (frame["price"] / frame["vwap"] - 1.0) * 100
        frame["session_open_price"] = grouped["price"].transform("first")
        frame["price_change_pct"] = (frame["price"] / frame["session_open_price"] - 1.0) * 100
        frame["linked_deviation_pct"] = float("nan")

        watch_path = _project_path(watchlist_path)
        watchlist = yaml.safe_load(watch_path.read_text(encoding="utf-8")) if watch_path.exists() else {}
        weighted_sum = pd.Series(0.0, index=frame.index)
        weight_total = pd.Series(0.0, index=frame.index)
        for instrument in (watchlist or {}).get("instruments", []):
            target_symbol = str(instrument.get("symbol", "")).upper()
            target_rows = frame[frame["symbol"] == target_symbol]
            if target_rows.empty:
                continue
            for link in instrument.get("links", []):
                link_symbol = str(link.get("symbol", "")).upper()
                weight = float(link.get("weight", 1.0))
                if not link_symbol or weight <= 0:
                    continue
                source = frame[frame["symbol"] == link_symbol][["timestamp", "session_key", "price"]].copy()
                if source.empty:
                    continue
                source["link_base"] = source.groupby("session_key", sort=False)["price"].transform("first")
                source["link_return_pct"] = (source["price"] / source["link_base"] - 1.0) * 100
                left = target_rows[["_row_id", "timestamp", "session_key"]].sort_values("timestamp")
                right = source[["timestamp", "session_key", "link_return_pct"]].sort_values("timestamp")
                aligned = pd.merge_asof(
                    left, right, on="timestamp", by="session_key", direction="backward",
                    tolerance=pd.Timedelta(seconds=max_link_age_seconds), allow_exact_matches=True,
                )
                valid = aligned["link_return_pct"].notna()
                row_ids = aligned.loc[valid, "_row_id"].astype(int)
                weighted_sum.loc[row_ids] += aligned.loc[valid, "link_return_pct"].to_numpy() * weight
                weight_total.loc[row_ids] += weight
        valid_links = weight_total > 0
        frame.loc[valid_links, "linked_deviation_pct"] = (
            frame.loc[valid_links, "price_change_pct"] - weighted_sum.loc[valid_links] / weight_total.loc[valid_links]
        )
        frame = frame.drop(columns=["_pv", "_cum_pv", "_cum_volume", "_row_id"])
    frame.to_parquet(target_path, index=False)
    return len(rows)


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Process raw tick JSONL into session-tagged Parquet")
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--watchlist", type=Path, default=Path("watcher/config/watchlist.yaml"))
    parser.add_argument("--sessions", type=Path, default=Path("watcher/config/sessions.yaml"))
    args = parser.parse_args()
    count = process_raw_jsonl(args.raw, args.output, watchlist_path=args.watchlist, sessions_path=args.sessions)
    print(f"Wrote {count} rows to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
