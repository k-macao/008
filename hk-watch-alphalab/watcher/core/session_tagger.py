"""Hong Kong trading-session tagging.

The schedule follows the contract used by the watcher (all times HKT):

* PRE_OPEN_CAS   09:00:00 - 09:30:00  (pre-opening / CAS)
* CONTINUOUS_AM  09:30:00 - 12:00:00
* LUNCH_BREAK    12:00:00 - 13:00:00
* CONTINUOUS_PM  13:00:00 - 16:00:00
* CLOSING_UCM    16:00:00 - 16:10:00  (closing auction)
* CLOSED         16:10:00 - next 09:00:00 and weekends / configured holidays

Boundaries are left-closed and right-open: 09:30 belongs to CONTINUOUS_AM,
12:00 to LUNCH_BREAK, 16:00 to CLOSING_UCM and 16:10 to CLOSED.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, time
from enum import Enum
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

HKT = ZoneInfo("Asia/Hong_Kong")

T = TypeVar("T")


class Session(str, Enum):
    PRE_OPEN_CAS = "PRE_OPEN_CAS"
    CONTINUOUS_AM = "CONTINUOUS_AM"
    LUNCH_BREAK = "LUNCH_BREAK"
    CONTINUOUS_PM = "CONTINUOUS_PM"
    CLOSING_UCM = "CLOSING_UCM"
    CLOSED = "CLOSED"


SESSION_LABELS: dict[Session, str] = {
    Session.PRE_OPEN_CAS: "开市前时段 CAS",
    Session.CONTINUOUS_AM: "早盘连续交易",
    Session.LUNCH_BREAK: "午休",
    Session.CONTINUOUS_PM: "午盘连续交易",
    Session.CLOSING_UCM: "收市竞价 UCM",
    Session.CLOSED: "休市",
}

CONTINUOUS_SESSIONS: frozenset[Session] = frozenset(
    {Session.CONTINUOUS_AM, Session.CONTINUOUS_PM}
)

PRE_OPEN_START = time(9, 0)
CONTINUOUS_AM_START = time(9, 30)
LUNCH_START = time(12, 0)
CONTINUOUS_PM_START = time(13, 0)
CLOSING_START = time(16, 0)
CLOSING_END = time(16, 10)


def to_hkt(ts: datetime) -> datetime:
    """Return an Asia/Hong_Kong aware datetime.

    Naive datetimes are interpreted as Hong Kong local time (the watcher's
    canonical timezone).
    """

    if not isinstance(ts, datetime):
        raise TypeError(f"expected datetime, got {type(ts).__name__}")
    if ts.tzinfo is None:
        return ts.replace(tzinfo=HKT)
    return ts.astimezone(HKT)


def is_trading_day(ts: datetime | date, *, holidays: set[date] | None = None) -> bool:
    d = ts.date() if isinstance(ts, datetime) else ts
    if d.weekday() >= 5:
        return False
    if holidays and d in holidays:
        return False
    return True


def session_for(
    ts: datetime,
    *,
    weekends_closed: bool = True,
    holidays: set[date] | None = None,
) -> Session:
    """Tag a timestamp with its Hong Kong session."""

    local = to_hkt(ts)
    if weekends_closed and not is_trading_day(local, holidays=holidays):
        return Session.CLOSED

    t = local.time()
    if PRE_OPEN_START <= t < CONTINUOUS_AM_START:
        return Session.PRE_OPEN_CAS
    if CONTINUOUS_AM_START <= t < LUNCH_START:
        return Session.CONTINUOUS_AM
    if LUNCH_START <= t < CONTINUOUS_PM_START:
        return Session.LUNCH_BREAK
    if CONTINUOUS_PM_START <= t < CLOSING_START:
        return Session.CONTINUOUS_PM
    if CLOSING_START <= t < CLOSING_END:
        return Session.CLOSING_UCM
    return Session.CLOSED


def session_label(session: Session | str) -> str:
    try:
        return SESSION_LABELS[Session(session)]
    except ValueError:
        return str(session)


def is_continuous_session(session: Session | str) -> bool:
    try:
        return Session(session) in CONTINUOUS_SESSIONS
    except ValueError:
        return False


def is_continuous(ts: datetime) -> bool:
    return session_for(ts) in CONTINUOUS_SESSIONS


def _ts_of(item: Any) -> datetime:
    if isinstance(item, datetime):
        return item
    return item.timestamp if hasattr(item, "timestamp") else item


def filter_continuous(bars: Iterable[T]) -> list[T]:
    """Keep only items whose timestamp falls in CONTINUOUS_AM/PM."""

    return [bar for bar in bars if is_continuous(_ts_of(bar))]
