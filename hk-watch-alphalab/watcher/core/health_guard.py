"""Market-data health checks kept separate from price-signal rules."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from threading import Lock

from watcher.core.indicator_engine import MarketTick
from watcher.core.session_tagger import SessionTagger


@dataclass(frozen=True)
class HealthFinding:
    code: str
    severity: str
    message: str
    symbol: str
    timestamp: datetime


class HealthGuard:
    def __init__(
        self,
        max_delay_seconds: float = 5.0,
        max_gap_seconds: float = 15.0,
        max_jump_pct: float = 15.0,
        session_tagger: SessionTagger | None = None,
    ):
        self.max_delay_seconds = max_delay_seconds
        self.max_gap_seconds = max_gap_seconds
        self.max_jump_pct = max_jump_pct
        self.session_tagger = session_tagger or SessionTagger()
        self._last: dict[str, MarketTick] = {}
        self._stale_reported: set[str] = set()
        self._lock = Lock()

    def _same_live_session(self, previous: datetime, current: datetime) -> bool:
        prev_local = SessionTagger.to_hk(previous)
        current_local = SessionTagger.to_hk(current)
        if prev_local.date() != current_local.date():
            return False
        prev_tag = self.session_tagger.classify(prev_local).tag
        current_tag = self.session_tagger.classify(current_local).tag
        return prev_tag == current_tag and current_tag in {"CONTINUOUS_AM", "CONTINUOUS_PM"}

    def inspect(self, tick: MarketTick, received_at: datetime | None = None, check_freshness: bool = True) -> list[HealthFinding]:
        now = SessionTagger.to_hk(received_at or datetime.now().astimezone())
        ts = SessionTagger.to_hk(tick.timestamp)
        findings: list[HealthFinding] = []
        delay = (now - ts).total_seconds()
        if check_freshness and delay > self.max_delay_seconds:
            findings.append(HealthFinding("feed_delay", "high", f"Feed delay {delay:.1f}s exceeds {self.max_delay_seconds:.1f}s", tick.symbol, now))
        if check_freshness and delay < -1.0:
            findings.append(HealthFinding("future_timestamp", "critical", f"Source timestamp is {-delay:.1f}s ahead of local clock", tick.symbol, now))
        with self._lock:
            previous = self._last.get(tick.symbol)
            if previous:
                prev_ts = SessionTagger.to_hk(previous.timestamp)
                gap = (ts - prev_ts).total_seconds()
                if gap < 0:
                    findings.append(HealthFinding("out_of_order", "critical", "Out-of-order source timestamp", tick.symbol, now))
                elif check_freshness and gap > self.max_gap_seconds and self._same_live_session(prev_ts, ts) and tick.symbol not in self._stale_reported:
                    findings.append(HealthFinding("feed_gap", "high", f"No tick for {gap:.1f}s", tick.symbol, now))
                    self._stale_reported.add(tick.symbol)
                if previous.price > 0:
                    jump = abs((tick.price / previous.price - 1.0) * 100)
                    if jump > self.max_jump_pct:
                        findings.append(HealthFinding("price_jump", "high", f"Price changed {jump:.2f}% since previous tick; verify source/corporate action", tick.symbol, now))
            invalid_clock = any(item.code in {"out_of_order", "future_timestamp"} for item in findings)
            if not invalid_clock and (previous is None or ts >= SessionTagger.to_hk(previous.timestamp)):
                self._last[tick.symbol] = tick
                self._stale_reported.discard(tick.symbol)
        return findings

    def check_stale(self, now: datetime | None = None) -> list[HealthFinding]:
        """Heartbeat for silent stalls, excluding scheduled breaks/closed hours."""
        now_local = SessionTagger.to_hk(now or datetime.now().astimezone())
        current_tag = self.session_tagger.classify(now_local).tag
        if current_tag not in {"CONTINUOUS_AM", "CONTINUOUS_PM"}:
            return []
        findings = []
        with self._lock:
            for symbol, tick in self._last.items():
                last_local = SessionTagger.to_hk(tick.timestamp)
                # A lunch/overnight/VCM/session boundary is not a feed outage.
                if not self._same_live_session(last_local, now_local):
                    continue
                age = (now_local - last_local).total_seconds()
                if age > self.max_gap_seconds and symbol not in self._stale_reported:
                    self._stale_reported.add(symbol)
                    findings.append(HealthFinding("feed_gap", "high", f"No tick for {age:.1f}s (heartbeat)", symbol, now_local))
        return findings
