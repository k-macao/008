"""HK trading-session classifier. All comparisons use Hong Kong local time."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

HK_TZ = ZoneInfo("Asia/Hong_Kong")


@dataclass(frozen=True)
class SessionInfo:
    tag: str
    trading_day: bool
    local_timestamp: datetime
    reason: str = ""


class SessionTagger:
    """Classifies regular HK equity sessions, holidays, half-days and explicit VCM.

    Naive datetimes are interpreted as Hong Kong wall-clock time. VCM must be
    explicitly supplied by a trusted exchange/provider status event; price jumps
    must never be used as a proxy.
    """

    def __init__(self, holidays: set[date] | None = None, half_days: set[date] | None = None, sessions: dict | None = None):
        self.holidays = holidays or set()
        self.half_days = half_days or set()
        configured = sessions or {
            "pre_open": ["09:00", "09:30"],
            "continuous_am": ["09:30", "12:00"],
            "lunch": ["12:00", "13:00"],
            "continuous_pm": ["13:00", "16:00"],
            "closing_auction": ["16:00", "16:10"],
        }
        aliases = {
            "pre_open": "PRE_OPEN", "continuous_am": "CONTINUOUS_AM",
            "lunch": "LUNCH", "continuous_pm": "CONTINUOUS_PM",
            "closing_auction": "CAS",
        }
        self.session_windows = []
        for key, tag in aliases.items():
            if key in configured:
                start, end = configured[key]
                self.session_windows.append((time.fromisoformat(start), time.fromisoformat(end), tag))

    @staticmethod
    def to_hk(timestamp: datetime) -> datetime:
        if timestamp.tzinfo is None:
            return timestamp.replace(tzinfo=HK_TZ)
        return timestamp.astimezone(HK_TZ)

    def classify(self, timestamp: datetime, vcm_active: bool = False) -> SessionInfo:
        local = self.to_hk(timestamp)
        day = local.date()
        if day.weekday() >= 5 or day in self.holidays:
            return SessionInfo("CLOSED", False, local, "weekend_or_holiday")
        t = local.time().replace(tzinfo=None)
        if day in self.half_days and t >= time(12, 0):
            return SessionInfo("CLOSED", True, local, "half_day_closed")
        for start, end, tag in self.session_windows:
            if start <= t < end:
                if vcm_active and tag in {"CONTINUOUS_AM", "CONTINUOUS_PM"}:
                    return SessionInfo("VCM", True, local, "explicit_market_status")
                reason = "closing_auction" if tag == "CAS" else ""
                return SessionInfo(tag, True, local, reason)
        return SessionInfo("CLOSED", True, local, "outside_regular_session")
