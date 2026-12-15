from datetime import datetime, timedelta

from watcher.core.health_guard import HealthGuard
from watcher.core.session_tagger import HKT


def at(seconds: int) -> datetime:
    return datetime(2024, 1, 2, 9, 30, tzinfo=HKT) + timedelta(seconds=seconds)


def test_stale_quote_pauses_and_fresh_quote_recovers():
    guard = HealthGuard(max_delay_seconds=10, heartbeat_timeout_seconds=60)
    guard.observe(at(0), price=100.0, source="sina", now=at(0))
    status = guard.check(at(5), market_open=True)
    assert status.healthy is True
    assert status.paused is False

    stale = guard.check(at(11), market_open=True)
    assert stale.paused is True
    assert stale.stale is True
    assert stale.healthy is False
    assert any(e.kind == "SYSTEM_HEALTH" for e in stale.events)

    guard.observe(at(12), price=101.0, source="sina", now=at(12))
    recovered = guard.check(at(12), market_open=True)
    assert recovered.paused is False
    assert recovered.healthy is True
    assert any(e.kind == "RECOVERED" for e in recovered.events)


def test_heartbeat_timeout_without_new_observation():
    guard = HealthGuard(max_delay_seconds=1000, heartbeat_timeout_seconds=30)
    guard.observe(at(0), price=100.0, now=at(0))
    assert guard.check(at(31), market_open=True).no_heartbeat is True
    assert guard.check(at(31), market_open=True).paused is True


def test_market_closed_does_not_pause():
    guard = HealthGuard(max_delay_seconds=10, heartbeat_timeout_seconds=30)
    guard.observe(at(0), price=100.0, now=at(0))
    status = guard.check(at(1000), market_open=False)
    assert status.healthy is True
    assert status.paused is False
    assert status.market_open is False


def test_jump_event_is_reported_but_does_not_pause_business_alerts():
    guard = HealthGuard(max_delay_seconds=10, heartbeat_timeout_seconds=60, max_jump_pct=10, jump_window_seconds=60)
    guard.observe(at(0), price=100.0, now=at(0))
    guard.observe(at(10), price=120.0, now=at(10))
    status = guard.check(at(10), market_open=True)
    assert status.jump is True
    assert status.paused is False
    assert status.healthy is False
    assert any("JUMP" in e.message for e in status.events)

    follow = guard.check(at(11), market_open=True)
    assert follow.jump is False
    assert follow.healthy is True


def test_guard_state_snapshot_and_restore():
    guard = HealthGuard(max_delay_seconds=10, heartbeat_timeout_seconds=60)
    guard.observe(at(0), price=100.0, source="sina", now=at(0))
    snap = guard.snapshot()
    restored = HealthGuard(max_delay_seconds=10, heartbeat_timeout_seconds=60)
    restored.restore(snap)
    status = restored.check(at(11), market_open=True)
    assert status.stale is True
    assert status.source == "sina"


def test_never_observed_is_unhealthy_when_market_open():
    guard = HealthGuard(max_delay_seconds=10, heartbeat_timeout_seconds=30)
    status = guard.check(at(0), market_open=True)
    assert status.paused is True
    assert status.no_heartbeat is True
    assert status.delay_seconds is None
