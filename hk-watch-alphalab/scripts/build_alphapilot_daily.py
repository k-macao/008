#!/usr/bin/env python
"""Build the optional daily research dataset from AlphaPilot and Yahoo.

AlphaPilot provides daily HK bars through its OAuth-protected MCP server.
The KRX benchmark (000660) is outside AlphaPilot's universe, so its daily
bars come from the existing Yahoo provider.  The resulting Parquet file is a
supplement for daily/offline research; the live watcher and the AlphaLab
intraday dataset still use the 5m pipeline.

Example::

    python scripts/build_alphapilot_daily.py
    python scripts/build_alphapilot_daily.py --start 2025-11-10 --end 2026-12-15
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import closing
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from watcher.collectors.alphapilot import (  # noqa: E402
    AlphaPilotClient,
    AlphaPilotError,
    alpha_symbol_for,
)
from watcher.collectors.hk_feed import YahooProvider  # noqa: E402
from watcher.config_loader import load_config  # noqa: E402
from watcher.core.session_tagger import HKT, to_hkt  # noqa: E402
from watcher.models import to_jsonable  # noqa: E402

DAILY_OUTPUT_COLUMNS = [
    "timestamp",
    "symbol",
    "benchmark_symbol",
    "leverage",
    "target_currency",
    "benchmark_currency",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "target_return_1d_pct",
    "benchmark_date",
    "benchmark_close",
    "benchmark_return_1d_pct",
    "benchmark_gap_days",
    "target_source",
    "benchmark_source",
]


def _require_pandas():
    try:
        import pandas as pd
    except ImportError as exc:  # pragma: no cover - environment error
        raise RuntimeError(
            "pandas is required: pip install -r requirements-data.txt"
        ) from exc
    return pd


def _safe_name(symbol: str) -> str:
    return symbol.replace(":", "_").replace("/", "_").replace("\\", "_")


def _parse_iso_date(value: str, label: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"{label} must be YYYY-MM-DD: {value!r}") from exc


def _year_periods(periods: Iterable[str], start: date, end: date) -> list[int]:
    """Select yearly AlphaPilot period files that overlap ``[start, end]``."""

    years: set[int] = set()
    for period in periods:
        text = str(period)
        if len(text) < 4 or not text[:4].isdigit():
            continue
        year = int(text[:4])
        if start.year <= year <= end.year:
            years.add(year)
    return sorted(years)


def _daily_range_hint(start: date, end: date) -> str:
    days = max((end - start).days, 1)
    if days <= 730:
        return "2y"
    if days <= 1825:
        return "5y"
    if days <= 3650:
        return "10y"
    return "max"


def _fetch_index(client: AlphaPilotClient, raw_dir: Path) -> dict[str, Any]:
    urls = client.data_urls(["index.json"])
    url = urls.get("index.json")
    if not url:
        raise AlphaPilotError("AlphaPilot data_urls returned no index.json URL")
    data = client.download_bytes(url)
    path = raw_dir / "alphapilot" / "index.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    try:
        index = json.loads(data.decode("utf-8"))
    except ValueError as exc:
        raise AlphaPilotError("AlphaPilot index.json is not valid JSON") from exc
    if not isinstance(index, dict):
        raise AlphaPilotError("AlphaPilot index.json is not a JSON object")
    return index


def _ensure_year_files(
    client: AlphaPilotClient,
    raw_dir: Path,
    years: list[int],
    *,
    refresh: bool,
) -> dict[int, Path]:
    directory = raw_dir / "alphapilot"
    directory.mkdir(parents=True, exist_ok=True)
    current_year = datetime.now(HKT).year
    paths = {year: directory / f"kline_1d_hk_{year}.parquet" for year in years}
    needed = [
        year
        for year, path in paths.items()
        if refresh or year >= current_year or not path.exists()
    ]
    if needed:
        keys = [f"kline/1d/hk/{year}.parquet" for year in needed]
        urls = client.data_urls(keys)
        for year, key in zip(needed, keys):
            url = urls.get(key)
            if not url:
                raise AlphaPilotError(f"AlphaPilot data_urls returned no URL for {key}")
            data = client.download_bytes(url)
            paths[year].write_bytes(data)
            print(f"[daily] downloaded {key} ({len(data)} bytes)", flush=True)
    return paths


def _load_target_daily(
    year_files: dict[int, Path],
    *,
    coin: str,
    project_symbol: str,
    start: date,
    end: date,
):
    pd = _require_pandas()
    frames = []
    for year in sorted(year_files):
        path = year_files[year]
        frame = pd.read_parquet(
            path,
            columns=["datetime", "coin", "open", "high", "low", "close", "volume"],
        )
        selected = frame[frame["coin"] == coin]
        if not selected.empty:
            frames.append(selected)
    if not frames:
        raise AlphaPilotError(
            f"AlphaPilot no longer contains {coin} in the requested HK daily files"
        )
    raw = pd.concat(frames, ignore_index=True)
    if raw.empty:
        raise AlphaPilotError(f"AlphaPilot has no daily rows for {coin}")

    dates = pd.to_datetime(raw["datetime"], errors="coerce")
    if dates.isna().any():
        raise AlphaPilotError(f"AlphaPilot has invalid timestamps for {coin}")
    day_dates = dates.dt.date
    selected = raw[(day_dates >= start) & (day_dates <= end)].copy()
    if selected.empty:
        raise AlphaPilotError(
            f"AlphaPilot has no {coin} daily rows between {start} and {end}"
        )
    selected["timestamp"] = pd.to_datetime(selected["datetime"]).dt.normalize().dt.tz_localize(HKT)
    target = pd.DataFrame(
        {
            "timestamp": selected["timestamp"],
            "symbol": project_symbol,
            "open": selected["open"].astype(float),
            "high": selected["high"].astype(float),
            "low": selected["low"].astype(float),
            "close": selected["close"].astype(float),
            "volume": selected["volume"].astype(float),
        }
    )
    target = (
        target.sort_values("timestamp")
        .drop_duplicates("timestamp", keep="last")
        .reset_index(drop=True)
    )
    return target


def _benchmark_to_frame(bars: list[Any], *, benchmark_symbol: str):
    pd = _require_pandas()
    rows = []
    for bar in bars:
        rows.append(
            {
                "timestamp": pd.Timestamp(to_hkt(bar.timestamp).date(), tz=HKT),
                "open": float(bar.open),
                "high": float(bar.high),
                "low": float(bar.low),
                "close": float(bar.close),
                "volume": float(bar.volume),
            }
        )
    frame = pd.DataFrame(rows)
    if frame.empty:
        raise AlphaPilotError(f"benchmark provider returned no daily bars for {benchmark_symbol}")
    return (
        frame.sort_values("timestamp")
        .drop_duplicates("timestamp", keep="last")
        .reset_index(drop=True)
    )


def _write_raw_daily(path: Path, frame: Any, *, symbol: str, source: str) -> None:
    raw = frame.copy()
    raw.insert(0, "date", raw["timestamp"].dt.strftime("%Y-%m-%d"))
    raw["symbol"] = symbol
    raw["source"] = source
    columns = ["date", "symbol", "open", "high", "low", "close", "volume", "source"]
    path.parent.mkdir(parents=True, exist_ok=True)
    raw[columns].to_csv(path, index=False)


def merge_daily_research(
    target_daily: Any,
    benchmark_daily: Any,
    *,
    symbol: str,
    benchmark_symbol: str,
    leverage: float,
    target_currency: str = "",
    benchmark_currency: str = "",
):
    """Align daily target bars with the latest causal benchmark close."""

    pd = _require_pandas()
    target = target_daily.copy()
    benchmark = benchmark_daily.copy()
    if target.empty:
        raise ValueError("target daily data is empty")
    if benchmark.empty:
        raise ValueError("benchmark daily data is empty")

    def _day(series):
        timestamps = pd.to_datetime(series, utc=True)
        return (
            timestamps.dt.tz_convert(HKT)
            .dt.tz_localize(None)
            .dt.normalize()
            .astype("datetime64[ns]")
        )

    target["date"] = _day(target["timestamp"])
    benchmark["date"] = _day(benchmark["timestamp"])
    target = target.sort_values("date").reset_index(drop=True)
    benchmark = benchmark.sort_values("date").reset_index(drop=True)

    target["target_return_1d_pct"] = (
        target["close"].astype(float).pct_change(fill_method=None) * 100.0
    )
    benchmark["benchmark_return_1d_pct"] = (
        benchmark["close"].astype(float).pct_change(fill_method=None) * 100.0
    )

    benchmark = benchmark.rename(
        columns={"date": "benchmark_date", "close": "benchmark_close"}
    )
    merged = pd.merge_asof(
        target,
        benchmark[["benchmark_date", "benchmark_close", "benchmark_return_1d_pct"]],
        left_on="date",
        right_on="benchmark_date",
        direction="backward",
        allow_exact_matches=True,
    )
    merged["benchmark_gap_days"] = (merged["date"] - merged["benchmark_date"]).dt.days
    merged["benchmark_date"] = merged["benchmark_date"].dt.date
    merged["symbol"] = symbol
    merged["benchmark_symbol"] = benchmark_symbol
    merged["leverage"] = float(leverage)
    merged["target_currency"] = target_currency
    merged["benchmark_currency"] = benchmark_currency
    merged["target_source"] = "alphapilot"
    merged["benchmark_source"] = "yahoo"
    merged = merged.drop(columns=["date"])
    return merged[DAILY_OUTPUT_COLUMNS].sort_values("timestamp").reset_index(drop=True)


def build_daily_dataset(
    *,
    config_dir: str | Path,
    out_path: str | Path,
    raw_dir: str | Path,
    start: date | None = None,
    end: date | None = None,
    symbols: list[str] | None = None,
    home: str | Path | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    pd = _require_pandas()
    watchlist, settings = load_config(config_dir)
    targets = watchlist.targets()
    if symbols:
        wanted = {item.strip() for item in symbols if item.strip()}
        targets = [inst for inst in targets if inst.code in wanted]
        missing_symbols = sorted(wanted - {inst.code for inst in targets})
        if missing_symbols:
            raise ValueError(f"symbols not in watchlist: {missing_symbols}")
    if not targets:
        raise ValueError("no target symbols selected")

    alpha_symbols = {inst.code: alpha_symbol_for(inst) for inst in targets}
    alpha_config = (settings.providers.get("alphapilot") or {}) if settings.providers else {}
    oauth_home = (
        home
        or os.environ.get("ALPHAPILOT_HOME")
        or alpha_config.get("oauth_home")
        or None
    )
    mcp_url = str(alpha_config.get("mcp_url") or "https://api.alphapilot.tech/mcp")
    timeout = float(alpha_config.get("timeout_seconds") or 30)
    raw_root = Path(raw_dir)
    out = Path(out_path)
    yahoo = YahooProvider(settings.providers.get("yahoo", {}) or {})

    with AlphaPilotClient(
        home=oauth_home, mcp_url=mcp_url, timeout=timeout
    ) as client, closing(yahoo):
        index = _fetch_index(client, raw_root)
        try:
            series = index["series"]["kline/1d/hk"]
            coins = series["coins"]
            periods = series["periods"]
        except (KeyError, TypeError) as exc:
            raise AlphaPilotError("AlphaPilot index has no HK daily series") from exc

        coverage: dict[str, list[date]] = {}
        for code, coin in alpha_symbols.items():
            value = coins.get(coin)
            if not value or len(value) < 2:
                raise AlphaPilotError(
                    f"AlphaPilot has no HK daily coverage for {code} mapped to {coin}"
                )
            coverage[code] = [
                pd.Timestamp(value[0]).date(),
                pd.Timestamp(value[-1]).date(),
            ]

        start_date = start or min(value[0] for value in coverage.values())
        end_date = end or datetime.now(HKT).date()
        if start_date > end_date:
            raise ValueError(f"start date {start_date} is after end date {end_date}")

        years = _year_periods(periods, start_date, end_date)
        if not years:
            raise AlphaPilotError(
                f"AlphaPilot has no HK daily period files for {start_date}..{end_date}"
            )
        year_files = _ensure_year_files(client, raw_root, years, refresh=refresh)

        target_frames = []
        for target in targets:
            coin = alpha_symbols[target.code]
            first_date, last_date = coverage[target.code]
            selected_start = max(start_date, first_date)
            selected_end = min(end_date, last_date)
            if selected_start > selected_end:
                raise AlphaPilotError(
                    f"no overlap for {target.code} between requested dates and AlphaPilot coverage"
                )
            target_daily = _load_target_daily(
                year_files,
                coin=coin,
                project_symbol=target.code,
                start=selected_start,
                end=selected_end,
            )
            _write_raw_daily(
                raw_root / f"{_safe_name(target.code)}_1d.csv",
                target_daily,
                symbol=target.code,
                source="alphapilot",
            )

            benchmark = watchlist.benchmark_for(target.code)
            if benchmark is None:
                raise ValueError(f"{target.code} has no configured benchmark")
            target_min = target_daily["timestamp"].min().date()
            target_max = target_daily["timestamp"].max().date()
            bench_start = datetime.combine(
                target_min - timedelta(days=14), dtime.min, tzinfo=HKT
            )
            bench_end = datetime.combine(target_max, dtime.max, tzinfo=HKT)
            benchmark_bars = yahoo.get_bars(
                benchmark,
                "1d",
                start=bench_start,
                end=bench_end,
                range_hint=_daily_range_hint(target_min - timedelta(days=14), target_max),
            )
            benchmark_daily = _benchmark_to_frame(
                benchmark_bars, benchmark_symbol=benchmark.code
            )
            _write_raw_daily(
                raw_root / f"{_safe_name(benchmark.code)}_1d.csv",
                benchmark_daily,
                symbol=benchmark.code,
                source="yahoo",
            )
            merged = merge_daily_research(
                target_daily,
                benchmark_daily,
                symbol=target.code,
                benchmark_symbol=benchmark.code,
                leverage=target.leverage,
                target_currency=target.currency,
                benchmark_currency=benchmark.currency,
            )
            target_frames.append(merged)
            print(
                f"[daily] {target.code}: {len(target_daily)} AlphaPilot bars "
                f"({target_daily['timestamp'].min().date()}.."
                f"{target_daily['timestamp'].max().date()}); "
                f"{len(benchmark_daily)} benchmark bars",
                flush=True,
            )

        if not target_frames:
            raise RuntimeError("no target daily data produced dataset rows")
        combined = pd.concat(target_frames, ignore_index=True)
        combined = combined.sort_values(["symbol", "timestamp"]).reset_index(drop=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        combined.to_parquet(out, index=False)

        summary = {
            "out": str(out),
            "rows": int(len(combined)),
            "symbols": sorted(combined["symbol"].unique().tolist()),
            "benchmarks": sorted(combined["benchmark_symbol"].unique().tolist()),
            "first_date": combined["timestamp"].min().date().isoformat(),
            "last_date": combined["timestamp"].max().date().isoformat(),
            "target_source": "alphapilot",
            "benchmark_source": "yahoo",
            "columns": list(combined.columns),
        }
        print(f"[daily] wrote {summary['rows']} rows -> {out}", flush=True)
        return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build optional HK daily research parquet from AlphaPilot + Yahoo"
    )
    parser.add_argument("--config-dir", default=str(PROJECT_ROOT / "watcher" / "config"))
    parser.add_argument(
        "--out",
        default=str(PROJECT_ROOT / "data" / "processed" / "hk_daily_research.parquet"),
    )
    parser.add_argument("--raw-dir", default=str(PROJECT_ROOT / "data" / "raw"))
    parser.add_argument("--start", help="inclusive date YYYY-MM-DD")
    parser.add_argument("--end", help="inclusive date YYYY-MM-DD")
    parser.add_argument("--home", help="AlphaPilot OAuth home (default ~/.alphapilot)")
    parser.add_argument(
        "--symbols",
        help="comma-separated project target symbols; default all watchlist targets",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="redownload historical AlphaPilot year files as well as the current year",
    )
    args = parser.parse_args(argv)
    try:
        start = _parse_iso_date(args.start, "--start") if args.start else None
        end = _parse_iso_date(args.end, "--end") if args.end else None
        symbols = [item.strip() for item in (args.symbols or "").split(",") if item.strip()]
        summary = build_daily_dataset(
            config_dir=args.config_dir,
            out_path=args.out,
            raw_dir=args.raw_dir,
            start=start,
            end=end,
            symbols=symbols,
            home=args.home,
            refresh=args.refresh,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"daily dataset build failed: {exc}", file=sys.stderr)
        return 1
    print(to_jsonable(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
