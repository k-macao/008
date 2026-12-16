from datetime import datetime

import pytest

from alphalab_task.export_rules import validate_rules
from watcher.collectors.hk_feed import FailoverFeed
from watcher.core.indicator_engine import IndicatorEngine, MarketTick
from watcher.core.session_tagger import HK_TZ


class BrokenFeed:
    name = "broken"
    def __iter__(self):
        yield MarketTick("00001.HK", datetime(2025, 1, 6, 10, 0, tzinfo=HK_TZ), 10)
        raise RuntimeError("primary disconnected")


class BackupFeed:
    name = "backup"
    def __iter__(self):
        yield MarketTick("00001.HK", datetime(2025, 1, 6, 10, 0, 1, tzinfo=HK_TZ), 11)


def test_failover_switches_to_backup_after_primary_error():
    feed = FailoverFeed(BrokenFeed(), BackupFeed())
    events = list(feed)
    assert [event.price for event in events] == [10, 11]
    assert feed.active_source == "backup"
    assert feed.switch_events[0]["from"] == "broken"


def test_exporter_rejects_unsupported_or_duplicate_rules():
    good = {"id": "a", "conditions": {"volume_ratio_gte": 2}, "sessions": ["CONTINUOUS_AM"]}
    assert validate_rules([good])[0]["id"] == "a"
    with pytest.raises(ValueError, match="unsupported"):
        validate_rules([{**good, "conditions": {"future_return_gte": 1}}])
    with pytest.raises(ValueError, match="duplicated"):
        validate_rules([good, good])


def test_session_windows_come_from_yaml_configuration():
    from watcher.core.session_tagger import SessionTagger
    custom = SessionTagger(sessions={"continuous_am": ["10:00", "11:00"]})
    assert custom.classify(datetime(2025, 1, 6, 10, 30, tzinfo=HK_TZ)).tag == "CONTINUOUS_AM"
    assert custom.classify(datetime(2025, 1, 6, 9, 45, tzinfo=HK_TZ)).tag == "CLOSED"


def test_linked_deviation_respects_weights():
    engine = IndicatorEngine()
    ts = datetime(2025, 1, 6, 10, 0, tzinfo=HK_TZ)
    engine.update(MarketTick("TARGET", ts, 100, 1), "CONTINUOUS_AM", {
        "A": (100, ts, 1), "B": (100, ts, 3),
    })
    snap = engine.update(MarketTick("TARGET", ts.replace(minute=1), 102, 1), "CONTINUOUS_AM", {
        "A": (110, ts.replace(minute=1), 1), "B": (100, ts.replace(minute=1), 3),
    })
    benchmark_return = (10.0 * 1 + 0.0 * 3) / 4
    assert snap.linked_deviation_pct == pytest.approx(2.0 - benchmark_return)
