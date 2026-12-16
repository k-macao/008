#!/usr/bin/env python
"""Build the offline AlphaLab dataset from the configured market-data providers.

Example::

    python scripts/build_dataset.py --range 60d
    python scripts/build_dataset.py --out data/processed/hk_watch_dataset.parquet

Raw bars are written to ``data/raw/``.  The processed dataset contains only
continuous-session target bars plus strictly causal indicator columns; the
benchmark's 15-minute return is exposed as ``ref_index_ret`` as required by
the AlphaLab objective.
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from watcher.collectors.hk_feed import HKFeed  # noqa: E402
from watcher.config_loader import load_config  # noqa: E402
from watcher.core.indicator_engine import (  # noqa: E402
    SUPPORTED_METRICS,
    IndicatorEngine,
    InstrumentSpec,
)
from watcher.core.session_tagger import HKT, to_hkt  # noqa: E402
from watcher.models import to_jsonable  # noqa: E402

CORE_COLUMNS = [
    "timestamp",
    "symbol",
    "session",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "turnover",
    "ref_index_ret",
]
FEATURE_COLUMNS = sorted(SUPPORTED_METRICS)


def _safe_name(symbol: str) -> str:
    return symbol.replace(":", "_").replace("/", "_").replace("\\", "_")


def _write_raw_bars(path: Path, bars: list[Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "timestamp",
        "symbol",
        "session",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "turnover",
        "source",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for bar in sorted(bars, key=lambda b: to_hkt(b.timestamp)):
            writer.writerow(
                {
                    "timestamp": to_hkt(bar.timestamp).isoformat(),
                    "symbol": bar.symbol,
                    "session": bar.session or "",
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                    "turnover": bar.turnover,
                    "source": bar.source,
                }
            )


def build_dataset(
    *,
    config_dir: str | Path,
    out_path: str | Path,
    raw_dir: str | Path,
    range_hint: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    try:
        import pandas as pd
    except ImportError as exc:  # pragma: no cover - environment error
        raise RuntimeError(
            "pandas is required: pip install -r requirements-data.txt"
        ) from exc

    watchlist, settings = load_config(config_dir)
    now_hkt = to_hkt(now) if now is not None else datetime.now(HKT)
    end = now_hkt
    start = end - timedelta(days=61)
    feed = HKFeed(watchlist, settings)
    try:
        instruments = watchlist.all_instruments()
        bars_by: dict[str, list[Any]] = {}
        for inst in instruments:
            bars = feed.get_bars(
                inst,
                interval=settings.bars.interval,
                start=start,
                end=end,
                range_hint=range_hint,
            )
            bars_by[inst.code] = bars
            _write_raw_bars(
                Path(raw_dir) / f"{_safe_name(inst.code)}_{settings.bars.interval}.csv",
                bars,
            )
            print(
                f"[dataset] {inst.code}: {len(bars)} bars "
                f"({to_hkt(bars[0].timestamp).isoformat() if bars else 'n/a'} .. "
                f"{to_hkt(bars[-1].timestamp).isoformat() if bars else 'n/a'})"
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
        combined = [bar for bars in bars_by.values() for bar in bars]
        snapshots = engine.process_bars(combined)

        bar_index = {
            (bar.symbol, to_hkt(bar.timestamp)): bar
            for bars in bars_by.values()
            for bar in bars
        }
        rows: list[dict[str, Any]] = []
        for snapshot in snapshots:
            ts = to_hkt(snapshot["timestamp"])
            bar = bar_index.get((snapshot["symbol"], ts))
            if bar is None:
                continue
            metrics = snapshot["metrics"]
            row: dict[str, Any] = {
                "timestamp": ts,
                "symbol": bar.symbol,
                "session": snapshot["session"],
                "open": float(bar.open),
                "high": float(bar.high),
                "low": float(bar.low),
                "close": float(bar.close),
                "volume": float(bar.volume),
                "turnover": float(bar.turnover),
                "ref_index_ret": metrics.get("benchmark_15m_ret_pct"),
            }
            for column in FEATURE_COLUMNS:
                row[column] = metrics.get(column)
            rows.append(row)

        if not rows:
            raise RuntimeError("no continuous-session target bars produced dataset rows")

        df = pd.DataFrame(rows)
        df = df.sort_values(["symbol", "timestamp"]).reset_index(drop=True)
        ordered = ["timestamp", "symbol", "session"] + [
            c for c in CORE_COLUMNS[3:] if c in df.columns
        ] + [c for c in FEATURE_COLUMNS if c not in CORE_COLUMNS]
        df = df[ordered]
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(out_path, index=False)
        date_values = sorted({to_hkt(ts).date().isoformat() for ts in df["timestamp"]})
        summary = {
            "out": str(out_path),
            "rows": int(len(df)),
            "symbols": sorted(df["symbol"].unique().tolist()),
            "first_date": date_values[0] if date_values else None,
            "last_date": date_values[-1] if date_values else None,
            "trading_days": len(date_values),
            "columns": list(df.columns),
        }
        print(
            f"[dataset] wrote {summary['rows']} rows, {summary['trading_days']} days -> {out_path}"
        )
        return summary
    finally:
        feed.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build hk_watch_dataset.parquet")
    parser.add_argument("--config-dir", default=str(PROJECT_ROOT / "watcher" / "config"))
    parser.add_argument(
        "--out",
        default=str(PROJECT_ROOT / "data" / "processed" / "hk_watch_dataset.parquet"),
    )
    parser.add_argument(
        "--raw-dir", default=str(PROJECT_ROOT / "data" / "raw")
    )
    parser.add_argument(
        "--range",
        default="60d",
        help="provider range hint (Yahoo 5m supports up to 60d)",
    )
    args = parser.parse_args(argv)
    try:
        summary = build_dataset(
            config_dir=args.config_dir,
            out_path=args.out,
            raw_dir=args.raw_dir,
            range_hint=args.range,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"dataset build failed: {exc}", file=sys.stderr)
        return 1
    print(to_jsonable(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
