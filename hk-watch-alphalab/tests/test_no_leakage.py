"""Guardrails: time/session labeling and causal feature calculations."""
from datetime import date, datetime

import pandas as pd
import pytest

from watcher.collectors.hk_feed import process_raw_jsonl
from watcher.core.indicator_engine import IndicatorEngine, MarketTick
from watcher.core.session_tagger import HK_TZ, SessionTagger


def test_hk_regular_sessions_and_boundaries():
    tagger = SessionTagger()
    cases = [
        (datetime(2025, 1, 6, 8, 59, tzinfo=HK_TZ), "CLOSED"),
        (datetime(2025, 1, 6, 9, 0, tzinfo=HK_TZ), "PRE_OPEN"),
        (datetime(2025, 1, 6, 9, 30, tzinfo=HK_TZ), "CONTINUOUS_AM"),
        (datetime(2025, 1, 6, 12, 0, tzinfo=HK_TZ), "LUNCH"),
        (datetime(2025, 1, 6, 13, 0, tzinfo=HK_TZ), "CONTINUOUS_PM"),
        (datetime(2025, 1, 6, 16, 0, tzinfo=HK_TZ), "CAS"),
        (datetime(2025, 1, 6, 16, 10, tzinfo=HK_TZ), "CLOSED"),
        (datetime(2025, 1, 5, 10, 0, tzinfo=HK_TZ), "CLOSED"),
    ]
    for timestamp, expected in cases:
        assert tagger.classify(timestamp).tag == expected


def test_vcm_requires_explicit_status_and_holiday_overrides():
    holiday = date(2025, 1, 7)
    tagger = SessionTagger(holidays={holiday}, half_days={date(2025, 1, 8)})
    regular = datetime(2025, 1, 6, 10, 0, tzinfo=HK_TZ)
    assert tagger.classify(regular).tag == "CONTINUOUS_AM"
    assert tagger.classify(regular, vcm_active=True).tag == "VCM"
    assert tagger.classify(datetime(2025, 1, 7, 10, 0, tzinfo=HK_TZ)).tag == "CLOSED"
    assert tagger.classify(datetime(2025, 1, 8, 13, 0, tzinfo=HK_TZ)).tag == "CLOSED"


def test_streaming_volume_ratio_uses_only_prior_ticks_and_resets_by_session():
    engine = IndicatorEngine(volume_window=4)
    ts = datetime(2025, 1, 6, 10, 0, tzinfo=HK_TZ)
    first = engine.update(MarketTick("00001.HK", ts, 100, 10), "CONTINUOUS_AM")
    second = engine.update(MarketTick("00001.HK", ts.replace(minute=1), 101, 20), "CONTINUOUS_AM")
    third = engine.update(MarketTick("00001.HK", ts.replace(minute=2), 102, 30), "CONTINUOUS_AM")
    assert first.volume_ratio is None
    assert second.volume_ratio == pytest.approx(2.0)  # 20 / prior 10
    assert third.volume_ratio == pytest.approx(2.0)  # 30 / mean(prior 10,20)
    pm = engine.update(MarketTick("00001.HK", ts.replace(hour=13), 103, 30), "CONTINUOUS_PM")
    assert pm.volume_ratio is None


def test_vcm_pause_keeps_same_continuous_session_history():
    engine = IndicatorEngine(volume_window=4)
    ts = datetime(2025, 1, 6, 10, 0, tzinfo=HK_TZ)
    engine.update(MarketTick("00001.HK", ts, 100, 10), "CONTINUOUS_AM")
    after_vcm = engine.update(MarketTick("00001.HK", ts.replace(minute=5), 101, 20), "VCM")
    assert after_vcm.volume_ratio == pytest.approx(2.0)
    resumed = engine.update(MarketTick("00001.HK", ts.replace(minute=6), 102, 30), "CONTINUOUS_AM")
    assert resumed.volume_ratio == pytest.approx(2.0)


def test_processed_volume_feature_is_shifted_and_session_scoped(tmp_path):
    raw = tmp_path / "ticks.jsonl"
    output = tmp_path / "processed.parquet"
    rows = [
        '{"symbol":"00001.HK","timestamp":"2025-01-06T10:00:00+08:00","price":100,"volume":10,"source":"test"}',
        '{"symbol":"00001.HK","timestamp":"2025-01-06T10:01:00+08:00","price":101,"volume":20,"source":"test"}',
        # first PM tick gets a fresh session baseline, never morning history
        '{"symbol":"00001.HK","timestamp":"2025-01-06T13:00:00+08:00","price":102,"volume":50,"source":"test"}',
    ]
    raw.write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert process_raw_jsonl(raw, output) == 3
    frame = pd.read_parquet(output)
    assert pd.isna(frame.loc[0, "volume_baseline"])
    assert frame.loc[1, "volume_baseline"] == pytest.approx(10)
    assert frame.loc[1, "volume_ratio"] == pytest.approx(2)
    assert pd.isna(frame.loc[2, "volume_baseline"])
    assert frame.loc[2, "session_tag"] == "CONTINUOUS_PM"


def test_linked_future_or_stale_observations_are_ignored():
    engine = IndicatorEngine(max_link_age_seconds=20)
    ts = datetime(2025, 1, 6, 10, 0, tzinfo=HK_TZ)
    future = (500.0, ts.replace(minute=1))
    snap = engine.update(MarketTick("00001.HK", ts, 100, 1), "CONTINUOUS_AM", {"HSI": future})
    assert snap.linked_deviation_pct is None
    stale = (500.0, ts.replace(minute=0, second=0, hour=9))
    snap = engine.update(MarketTick("00001.HK", ts.replace(minute=1), 101, 1), "CONTINUOUS_AM", {"HSI": stale})
    assert snap.linked_deviation_pct is None


def test_parquet_link_alignment_does_not_backfill_from_future(tmp_path):
    import yaml
    raw = tmp_path / "linked.jsonl"
    out = tmp_path / "linked.parquet"
    watchlist = tmp_path / "watchlist.yaml"
    watchlist.write_text(yaml.safe_dump({"instruments": [{"symbol": "00001.HK", "links": [{"symbol": "HSI", "weight": 1}]}]}), encoding="utf-8")
    rows = [
        {"symbol": "00001.HK", "timestamp": "2025-01-06T10:00:00+08:00", "price": 100, "volume": 1},
        {"symbol": "HSI", "timestamp": "2025-01-06T10:01:00+08:00", "price": 20000, "volume": 1},
        {"symbol": "HSI", "timestamp": "2025-01-06T10:02:00+08:00", "price": 20200, "volume": 1},
        {"symbol": "00001.HK", "timestamp": "2025-01-06T10:02:01+08:00", "price": 102, "volume": 1},
    ]
    raw.write_text("\n".join(__import__("json").dumps(row) for row in rows) + "\n", encoding="utf-8")
    process_raw_jsonl(raw, out, watchlist_path=watchlist)
    frame = pd.read_parquet(out)
    target = frame[frame.symbol == "00001.HK"].sort_values("timestamp")
    assert pd.isna(target.iloc[0].linked_deviation_pct)
    assert target.iloc[1].linked_deviation_pct == pytest.approx(1.0)
