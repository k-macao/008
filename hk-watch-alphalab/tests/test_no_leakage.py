"""Anti-lookahead and session-contamination checks for the watcher core.

These tests verify that appending or modifying future bars can never change a
snapshot produced for an earlier bar, and that auction bars cannot leak into
continuous-session indicator windows.
"""

from datetime import datetime, timedelta

from watcher.core.indicator_engine import IndicatorEngine, InstrumentSpec
from watcher.core.session_tagger import HKT
from watcher.models import Bar

TARGET = "07709.HK"
BENCH = "KRX:000660"


def _ts(day: int, hour: int, minute: int) -> datetime:
    return datetime(2024, 1, day, hour, minute, tzinfo=HKT)


def _bar(timestamp: datetime, close: float, *, symbol: str, volume: float = 100.0) -> Bar:
    high = close + 0.5
    low = close - 0.5
    return Bar(
        symbol=symbol,
        timestamp=timestamp,
        open=close,
        high=high,
        low=low,
        close=close,
        volume=volume,
        turnover=close * volume,
        source="test",
    )


def _build_series(day: int, start_price: float, step: float, count: int = 16):
    target = []
    benchmark = []
    for i in range(count):
        timestamp = _ts(day, 9, 30) + timedelta(minutes=5 * i)
        target.append(
            _bar(timestamp, start_price + step * i, symbol=TARGET, volume=100 + i * 7)
        )
        benchmark.append(
            _bar(timestamp, 1000 + step * 0.5 * i, symbol=BENCH, volume=500)
        )
    return target + benchmark


def _snapshot_at(snapshots, timestamp: datetime):
    for snapshot in snapshots:
        if snapshot["symbol"] == TARGET and snapshot["timestamp"] == timestamp:
            return snapshot
    raise AssertionError(f"no target snapshot at {timestamp}")


def test_future_bars_cannot_change_earlier_snapshots():
    day2 = _build_series(2, 100.0, 0.2)
    day3 = _build_series(3, 110.0, 0.3)
    cutoff = _ts(3, 10, 15)
    prefix = day2 + [bar for bar in day3 if bar.timestamp <= cutoff]
    future = [
        bar
        for bar in day3
        if bar.timestamp > cutoff
    ]
    # Replace future closes with absurd values; earlier features must not move.
    extreme_future = [
        _bar(bar.timestamp, 999.0 if bar.symbol == TARGET else 5000.0, symbol=bar.symbol)
        for bar in future
    ]
    engine_prefix = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    prefix_snapshots = engine_prefix.process_bars(prefix)
    before = _snapshot_at(prefix_snapshots, cutoff)["metrics"]

    engine_full = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    full_snapshots = engine_full.process_bars(prefix + extreme_future)
    after = _snapshot_at(full_snapshots, cutoff)["metrics"]
    assert before == after


def test_corrupting_future_prices_does_not_change_earlier_features():
    bars = _build_series(2, 100.0, 0.2)
    cutoff = _ts(2, 10, 0)
    base = _build_series(2, 100.0, 0.2)
    altered = [
        bar
        if bar.timestamp <= cutoff
        else _bar(bar.timestamp, 1.0, symbol=bar.symbol)
        for bar in base
    ]
    e1 = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    e2 = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    a = _snapshot_at(e1.process_bars(bars), cutoff)["metrics"]
    b = _snapshot_at(e2.process_bars(altered), cutoff)["metrics"]
    assert a == b


def test_auction_bars_cannot_pollute_continuous_features():
    continuous = _build_series(2, 100.0, 0.3)
    noisy = list(continuous)
    # Insert extreme pre-open and closing-auction bars.
    noisy.extend(
        [
            _bar(_ts(2, 9, 15), 1.0, symbol=TARGET, volume=10_000_000.0),
            _bar(_ts(2, 16, 5), 999.0, symbol=TARGET, volume=10_000_000.0),
            _bar(_ts(2, 9, 20), 1.0, symbol=BENCH, volume=10_000_000.0),
            _bar(_ts(2, 16, 8), 999.0, symbol=BENCH, volume=10_000_000.0),
        ]
    )
    cutoff = _ts(2, 10, 30)
    e_clean = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    e_noisy = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    clean = _snapshot_at(e_clean.process_bars(continuous), cutoff)["metrics"]
    noisy_snapshot = _snapshot_at(e_noisy.process_bars(noisy), cutoff)["metrics"]
    assert clean == noisy_snapshot
    assert not any(
        snapshot["timestamp"] == _ts(2, 9, 15)
        for snapshot in e_noisy.process_bars(noisy)
    )


def test_benchmark_future_cannot_change_earlier_spread():
    bars = _build_series(2, 100.0, 0.3)
    cutoff = _ts(2, 10, 15)
    prefix = [bar for bar in bars if bar.timestamp <= cutoff]
    future_bench = [
        _bar(_ts(2, 10, 20), 1.0, symbol=BENCH, volume=1000.0),
        _bar(_ts(2, 10, 25), 9999.0, symbol=BENCH, volume=1000.0),
    ]
    e1 = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    e2 = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    before = _snapshot_at(e1.process_bars(prefix), cutoff)["metrics"]
    after = _snapshot_at(e2.process_bars(prefix + future_bench), cutoff)["metrics"]
    assert before == after
