"""Shared data models for the watcher engine."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime
from enum import Enum
from typing import Any


@dataclass
class Bar:
    """A completed (or currently forming) OHLCV bar.

    ``timestamp`` is the bar *start* time, normalised to Asia/Hong_Kong by
    collectors and the indicator engine.
    """

    symbol: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    turnover: float = 0.0
    source: str = ""
    session: str | None = None


@dataclass
class Quote:
    """A point-in-time market snapshot from one provider."""

    symbol: str
    price: float
    timestamp: datetime
    source: str
    name: str = ""
    open: float | None = None
    high: float | None = None
    low: float | None = None
    prev_close: float | None = None
    volume: float = 0.0
    turnover: float = 0.0
    change: float | None = None
    change_pct: float | None = None
    currency: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class Alert:
    """A rule hit or a system-health event."""

    kind: str
    rule_id: str
    rule_name: str
    symbol: str
    priority: str
    timestamp: datetime
    message: str
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def is_system(self) -> bool:
        return self.kind == "SYSTEM_HEALTH"


def to_jsonable(value: Any) -> Any:
    """Recursively convert dataclasses/enums/datetimes/NaN to JSON-safe values."""

    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return to_jsonable(asdict(value))
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    return value
