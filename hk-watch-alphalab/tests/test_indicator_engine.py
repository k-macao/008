from datetime import datetime, timedelta

import pytest

from watcher.core.indicator_engine import (
    SUPPORTED_METRICS,
    IndicatorEngine,
    InstrumentSpec,
)
from watcher.core.session_tagger import HKT
from watcher.models import Bar

TARGET = "07709.HK"
BENCH = "KRX:000660"


def ts(day: int, hour: int, minute: int) -> datetime:
    return datetime(2024, 1, day, hour, minute, tzinfo=HKT)


def make_bar(
    timestamp: datetime,
    close: float,
    *,
    symbol: str = TARGET,
    volume: float = 100.0,
    open_: float | None = None,
    high: float | None = None,
    low: float | None = None,
    turnover: float | None = None,
) -> Bar:
    open_ = close if open_ is None else open_
    high = max(open_, close) if high is None else high
    low = min(open_, close) if low is None else low
    if turnover is None:
        turnover = close * volume
    return Bar(
        symbol=symbol,
        timestamp=timestamp,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        turnover=turnover,
        source="test",
    )


def test_auction_bars_do_not_update_or_trigger():
    engine = IndicatorEngine([InstrumentSpec(TARGET)])
    auction = make_bar(ts(2, 9, 15), 50.0, volume=1_000_000)
    assert engine.update(auction) is None
    close_auction = make_bar(ts(2, 16, 5), 200.0, volume=1_000_000)
    assert engine.update(close_auction) is None

    snapshots = []
    for i in range(14):
        timestamp = ts(2, 9, 30) + timedelta(minutes=5 * i)
        snap = engine.update(make_bar(timestamp, 100.0, open_=100.0, high=100.0, low=100.0))
        assert snap is not None
        snapshots.append(snap)
    assert snapshots[0]["metrics"]["day_vwap"] == pytest.approx(100.0)
    assert snapshots[-1]["metrics"]["day_vwap"] == pytest.approx(100.0)
    assert all(snapshot["timestamp"].time().hour < 12 for snapshot in snapshots)


def test_vwap_and_deviation_are_causal_and_continuous_only():
    engine = IndicatorEngine([InstrumentSpec(TARGET)])
    bars = [
        make_bar(ts(2, 9, 30), 100.0, volume=100.0, open_=100.0, high=100.0, low=100.0, turnover=10_000.0),
        make_bar(ts(2, 9, 35), 102.0, volume=200.0, open_=102.0, high=102.0, low=102.0, turnover=20_400.0),
        make_bar(ts(2, 9, 40), 101.0, volume=100.0, open_=101.0, high=101.0, low=101.0, turnover=10_100.0),
    ]
    snapshots = engine.process_bars(bars)
    assert len(snapshots) == 3
    last = snapshots[-1]["metrics"]
    expected_vwap = (10_000.0 + 20_400.0 + 10_100.0) / 400.0
    assert last["day_vwap"] == pytest.approx(expected_vwap)
    assert last["vwap_deviation_pct"] == pytest.approx((101.0 / expected_vwap - 1.0) * 100.0)
    # t-1m = 09:39; the last bar at or before 09:39 is the 09:35 bar (close 102).
    assert last["ret_1m_pct"] == pytest.approx((101.0 / 102.0 - 1.0) * 100.0)


def test_atr_and_normalised_move_need_fourteen_bars():
    engine = IndicatorEngine([InstrumentSpec(TARGET)], atr_period=14)
    bars = [
        make_bar(
            ts(2, 9, 30) + timedelta(minutes=5 * i),
            100.0,
            open_=100.0,
            high=101.0,
            low=99.0,
            volume=100.0,
            turnover=10_000.0,
        )
        for i in range(14)
    ]
    snapshots = engine.process_bars(bars)
    assert snapshots[12]["metrics"]["atr14"] is None
    assert snapshots[12]["metrics"]["atr_norm_move"] is None
    assert snapshots[13]["metrics"]["atr14"] == pytest.approx(2.0)
    assert snapshots[13]["metrics"]["atr_norm_move"] == pytest.approx(1.0)

    spike = make_bar(
        ts(2, 10, 40),
        103.0,
        open_=100.0,
        high=104.0,
        low=99.0,
        volume=100.0,
        turnover=10_300.0,
    )
    snapshot = engine.update(spike)
    assert snapshot is not None
    expected_atr = (13 * 2.0 + 5.0) / 14.0
    assert snapshot["metrics"]["atr14"] == pytest.approx(expected_atr)
    assert snapshot["metrics"]["atr_norm_move"] == pytest.approx(5.0 / expected_atr)


def test_volume_ratio_uses_same_clock_window_of_prior_days_only():
    bars = []
    for day in (2, 3, 4):
        volume = 100.0 if day in (2, 3) else 300.0
        for i in range(4):
            bars.append(
                make_bar(
                    ts(day, 9, 30) + timedelta(minutes=5 * i),
                    100.0,
                    open_=100.0,
                    high=100.0,
                    low=100.0,
                    volume=volume,
                )
            )
    engine = IndicatorEngine([InstrumentSpec(TARGET)], baseline_days=5)
    snapshots = engine.process_bars(bars)

    def snapshot_at(day: int, minute: int):
        target = ts(day, 9, minute)
        return next(s for s in snapshots if s["timestamp"] == target)["metrics"]

    day2 = snapshot_at(2, 45)
    assert day2["volume_ratio_20m"] is None
    assert day2["baseline_volume_20m"] is None
    assert day2["volume_20m"] == pytest.approx(400.0)

    day4 = snapshot_at(4, 45)
    assert day4["volume_20m"] == pytest.approx(1_200.0)
    assert day4["baseline_volume_20m"] == pytest.approx(400.0)
    assert day4["volume_ratio_20m"] == pytest.approx(3.0)
    assert day4["volume_ratio_5m"] == pytest.approx(3.0)


def test_benchmark_returns_and_spread_are_asof_causal():
    target_closes = [100.0, 102.0, 104.0, 106.0]
    benchmark_closes = [100.0, 101.0, 102.0, 103.0]
    bars = []
    for i, (tc, bc) in enumerate(zip(target_closes, benchmark_closes)):
        timestamp = ts(2, 9, 30) + timedelta(minutes=5 * i)
        bars.append(make_bar(timestamp, tc, open_=tc, high=tc, low=tc))
        bars.append(
            make_bar(
                timestamp,
                bc,
                symbol=BENCH,
                open_=bc,
                high=bc,
                low=bc,
            )
        )
    engine = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    snapshots = engine.process_bars(bars)
    last = snapshots[-1]["metrics"]
    assert last["ret_15m_pct"] == pytest.approx(6.0)
    assert last["benchmark_15m_ret_pct"] == pytest.approx(3.0)
    assert last["spread_vs_expected_2x_pct"] == pytest.approx(0.0)
    assert last["benchmark_stale_seconds"] == pytest.approx(0.0)


def test_vwap_resets_at_day_boundary():
    engine = IndicatorEngine([InstrumentSpec(TARGET)])
    day2 = make_bar(ts(2, 9, 30), 100.0, volume=100.0, turnover=10_000.0)
    day3 = make_bar(ts(3, 9, 30), 200.0, volume=200.0, turnover=40_000.0)
    snapshots = engine.process_bars([day2, day3])
    assert snapshots[0]["metrics"]["day_vwap"] == pytest.approx(100.0)
    assert snapshots[1]["metrics"]["day_vwap"] == pytest.approx(200.0)


def test_returned_metric_keys_match_supported_contract():
    engine = IndicatorEngine([InstrumentSpec(TARGET, BENCH, leverage=2.0)])
    bars = [
        make_bar(ts(2, 9, 30) + timedelta(minutes=5 * i), 100.0 + i)
        for i in range(20)
    ] + [
        make_bar(
            ts(2, 9, 30) + timedelta(minutes=5 * i),
            100.0 + i * 0.5,
            symbol=BENCH,
        )
        for i in range(20)
    ]
    snapshots = engine.process_bars(bars)
    assert set(snapshots[-1]["metrics"].keys()) == set(SUPPORTED_METRICS)
