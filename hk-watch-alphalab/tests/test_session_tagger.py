from datetime import date, datetime, timezone

import pytest

from watcher.core.session_tagger import (
    HKT,
    Session,
    filter_continuous,
    is_continuous,
    session_for,
    session_label,
)


def hkt(hour: int, minute: int, second: int = 0, day: int = 2) -> datetime:
    return datetime(2024, 1, day, hour, minute, second, tzinfo=HKT)


@pytest.mark.parametrize(
    ("ts", "expected"),
    [
        (hkt(8, 59, 59), Session.CLOSED),
        (hkt(9, 0, 0), Session.PRE_OPEN_CAS),
        (hkt(9, 29, 59), Session.PRE_OPEN_CAS),
        (hkt(9, 30, 0), Session.CONTINUOUS_AM),
        (hkt(11, 59, 59), Session.CONTINUOUS_AM),
        (hkt(12, 0, 0), Session.LUNCH_BREAK),
        (hkt(12, 59, 59), Session.LUNCH_BREAK),
        (hkt(13, 0, 0), Session.CONTINUOUS_PM),
        (hkt(15, 59, 59), Session.CONTINUOUS_PM),
        (hkt(16, 0, 0), Session.CLOSING_UCM),
        (hkt(16, 9, 59), Session.CLOSING_UCM),
        (hkt(16, 10, 0), Session.CLOSED),
        (hkt(23, 59, 59), Session.CLOSED),
    ],
)
def test_session_boundaries(ts, expected):
    assert session_for(ts) is expected
    assert is_continuous(ts) is (expected in {Session.CONTINUOUS_AM, Session.CONTINUOUS_PM})


def test_naive_timestamp_is_interpreted_as_hkt():
    assert session_for(datetime(2024, 1, 2, 10, 0)) is Session.CONTINUOUS_AM


def test_utc_timestamp_is_converted_to_hkt():
    utc_0930 = datetime(2024, 1, 2, 1, 30, tzinfo=timezone.utc)
    assert session_for(utc_0930) is Session.CONTINUOUS_AM


def test_weekend_and_holiday_are_closed():
    saturday = datetime(2024, 1, 6, 10, 0, tzinfo=HKT)
    assert session_for(saturday) is Session.CLOSED
    holiday = datetime(2024, 1, 2, 10, 0, tzinfo=HKT)
    assert session_for(holiday, holidays={date(2024, 1, 2)}) is Session.CLOSED


def test_auction_periods_are_not_continuous():
    assert not is_continuous(hkt(9, 15))
    assert not is_continuous(hkt(16, 5))
    assert is_continuous(hkt(9, 30))
    assert is_continuous(hkt(15, 59))


def test_filter_continuous_accepts_timestamps_and_bar_like_objects():
    class BarLike:
        def __init__(self, timestamp):
            self.timestamp = timestamp

    items = [
        hkt(9, 15),
        hkt(9, 30),
        hkt(12, 0),
        hkt(13, 0),
        hkt(16, 5),
    ]
    filtered = filter_continuous(items)
    assert filtered == [hkt(9, 30), hkt(13, 0)]
    bars = [BarLike(item) for item in items]
    assert [b.timestamp for b in filter_continuous(bars)] == [hkt(9, 30), hkt(13, 0)]


def test_session_label():
    assert "连续" in session_label(Session.CONTINUOUS_AM)
    assert session_label("LUNCH_BREAK") == "午休"
