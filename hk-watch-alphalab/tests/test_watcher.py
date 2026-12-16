from datetime import datetime, timedelta

import pytest

from watcher.core.health_guard import HealthGuard
from watcher.core.indicator_engine import IndicatorSnapshot, MarketTick
from watcher.core.rule_matcher import RuleMatcher
from watcher.core.session_tagger import HK_TZ


def snapshot(timestamp, session="CONTINUOUS_AM", volume_ratio=3.0, vwap_dev=1.2):
    return IndicatorSnapshot("00001.HK", timestamp, session, 101, 100, vwap_dev, volume_ratio, None, 1, 0.1, 20)


def test_cooldown_dedupes_then_allows_after_interval():
    matcher = RuleMatcher([{
        "id": "vol", "enabled": True, "severity": "high", "sessions": ["CONTINUOUS_AM"],
        "cooldown_seconds": 60, "conditions": {"volume_ratio_gte": 2},
    }])
    start = datetime(2025, 1, 6, 10, 0, tzinfo=HK_TZ)
    assert len(matcher.match(snapshot(start))) == 1
    assert matcher.match(snapshot(start + timedelta(seconds=30))) == []
    assert len(matcher.match(snapshot(start + timedelta(seconds=60)))) == 1


def test_suppresses_lunch_and_ineligible_signals():
    matcher = RuleMatcher([{"id": "x", "sessions": ["LUNCH", "CONTINUOUS_AM"], "conditions": {"volume_ratio_gte": 1}}])
    now = datetime(2025, 1, 6, 12, 15, tzinfo=HK_TZ)
    assert matcher.match(snapshot(now, "LUNCH")) == []
    assert matcher.match(snapshot(now, "CONTINUOUS_AM"), eligible=False) == []


def test_health_guard_detects_jump_out_of_order_and_silent_stall():
    guard = HealthGuard(max_delay_seconds=99999, max_gap_seconds=10, max_jump_pct=5)
    start = datetime(2025, 1, 6, 10, 0, tzinfo=HK_TZ)
    guard.inspect(MarketTick("00001.HK", start, 100, 1), start)
    findings = guard.inspect(MarketTick("00001.HK", start + timedelta(seconds=1), 110, 1), start + timedelta(seconds=1))
    assert any(f.code == "price_jump" for f in findings)
    assert guard.check_stale(start + timedelta(seconds=20))[0].code == "feed_gap"
    assert guard.check_stale(start + timedelta(seconds=21)) == []
    out = guard.inspect(MarketTick("00001.HK", start - timedelta(seconds=1), 99, 1), start)
    assert any(f.code == "out_of_order" for f in out)


def test_health_guard_does_not_call_lunch_break_a_feed_outage():
    guard = HealthGuard(max_delay_seconds=99999, max_gap_seconds=10)
    morning = datetime(2025, 1, 6, 11, 59, 50, tzinfo=HK_TZ)
    guard.inspect(MarketTick("00001.HK", morning, 100, 1), morning)
    lunch = datetime(2025, 1, 6, 12, 30, tzinfo=HK_TZ)
    afternoon = datetime(2025, 1, 6, 13, 1, tzinfo=HK_TZ)
    assert guard.check_stale(lunch) == []
    assert guard.check_stale(afternoon) == []
    resumed = guard.inspect(MarketTick("00001.HK", afternoon, 101, 1), afternoon)
    assert not any(f.code == "feed_gap" for f in resumed)


def test_dashboard_serves_snapshot_and_page():
    from fastapi.testclient import TestClient
    from watcher.core.indicator_engine import IndicatorEngine
    from watcher.outputs.dashboard import DashboardState, create_app

    state = DashboardState()
    timestamp = datetime(2025, 1, 6, 10, 0, tzinfo=HK_TZ)
    quote = IndicatorEngine().update(MarketTick("00001.HK", timestamp, 100, 1), "CONTINUOUS_AM")
    state.update_quote(quote)
    client = TestClient(create_app(state))
    assert client.get("/health").json()["ok"] is True
    assert client.get("/snapshot").json()["quotes"][0]["symbol"] == "00001.HK"
    assert "HK Watch" in client.get("/").text
