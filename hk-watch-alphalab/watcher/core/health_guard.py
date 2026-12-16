"""Data-feed health guard: stale quotes, missing heartbeats and price jumps."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from watcher.core.session_tagger import HKT, to_hkt


@dataclass
class HealthEvent:
    kind: str  # SYSTEM_HEALTH / RECOVERED
    timestamp: datetime
    message: str
    paused: bool = False


@dataclass
class HealthStatus:
    healthy: bool
    paused: bool
    stale: bool
    no_heartbeat: bool
    jump: bool
    delay_seconds: float | None
    heartbeat_age_seconds: float | None
    reason: str
    source: str | None = None
    market_open: bool = True
    events: list[HealthEvent] = field(default_factory=list)


class HealthGuard:
    def __init__(
        self,
        *,
        max_delay_seconds: float = 10.0,
        heartbeat_timeout_seconds: float = 30.0,
        max_jump_pct: float | None = None,
        jump_window_seconds: float = 120.0,
    ) -> None:
        if max_delay_seconds <= 0:
            raise ValueError("max_delay_seconds must be positive")
        if heartbeat_timeout_seconds <= 0:
            raise ValueError("heartbeat_timeout_seconds must be positive")
        self.max_delay_seconds = float(max_delay_seconds)
        self.heartbeat_timeout_seconds = float(heartbeat_timeout_seconds)
        self.max_jump_pct = float(max_jump_pct) if max_jump_pct is not None else None
        self.jump_window_seconds = float(jump_window_seconds)
        self._last_data_ts: datetime | None = None
        self._last_observation_wall: datetime | None = None
        self._last_price: float | None = None
        self._last_price_ts: datetime | None = None
        self._pending_jump: tuple[datetime, str, float] | None = None
        self._was_paused = False
        self.source: str | None = None

    def observe(
        self,
        timestamp: datetime,
        price: float | None = None,
        *,
        source: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Record a received quote/bar.

        ``timestamp`` is the exchange/data timestamp; ``now`` is the local wall
        clock at receipt.  The guard uses the wall clock for heartbeat/jump
        windows and the exchange timestamp for staleness.
        """

        now_hkt = to_hkt(now or datetime.now(HKT))
        ts_hkt = to_hkt(timestamp)
        if self._last_data_ts is None or ts_hkt > self._last_data_ts:
            self._last_data_ts = ts_hkt
        self._last_observation_wall = now_hkt
        if source is not None:
            self.source = source
        if price is not None:
            price = float(price)
            if (
                self.max_jump_pct is not None
                and self._last_price is not None
                and self._last_price_ts is not None
                and self._last_price > 0
            ):
                elapsed = (now_hkt - self._last_price_ts).total_seconds()
                if 0 <= elapsed <= self.jump_window_seconds:
                    pct = abs(price / self._last_price - 1.0) * 100.0
                    if pct >= self.max_jump_pct:
                        msg = (
                            f"价格跳变 {pct:.2f}% ≥ {self.max_jump_pct:.2f}% "
                            f"（{elapsed:.0f}s 内）"
                        )
                        self._pending_jump = (now_hkt, msg, pct)
            self._last_price = price
            self._last_price_ts = now_hkt

    def snapshot(self) -> dict[str, object]:
        """Persistable guard state used between scheduled watcher cycles."""

        return {
            "last_data_ts": (
                self._last_data_ts.isoformat() if self._last_data_ts else None
            ),
            "last_observation_wall": (
                self._last_observation_wall.isoformat()
                if self._last_observation_wall
                else None
            ),
            "last_price": self._last_price,
            "last_price_ts": (
                self._last_price_ts.isoformat() if self._last_price_ts else None
            ),
            "was_paused": self._was_paused,
            "source": self.source,
        }

    def restore(self, data: dict[str, object] | None) -> None:
        """Restore a snapshot produced by :meth:`snapshot`."""

        if not data:
            return

        def parse(key: str) -> datetime | None:
            value = data.get(key)
            if not value:
                return None
            try:
                return to_hkt(datetime.fromisoformat(str(value)))
            except ValueError:
                return None

        self._last_data_ts = parse("last_data_ts")
        self._last_observation_wall = parse("last_observation_wall")
        last_price = data.get("last_price")
        self._last_price = float(last_price) if last_price is not None else None
        self._last_price_ts = parse("last_price_ts")
        self._was_paused = bool(data.get("was_paused", False))
        source = data.get("source")
        self.source = str(source) if source else None
        self._pending_jump = None

    def check(
        self,
        now: datetime | None = None,
        *,
        market_open: bool = True,
    ) -> HealthStatus:
        now_hkt = to_hkt(now or datetime.now(HKT))
        if not market_open:
            return HealthStatus(
                healthy=True,
                paused=False,
                stale=False,
                no_heartbeat=False,
                jump=False,
                delay_seconds=(
                    (now_hkt - self._last_data_ts).total_seconds()
                    if self._last_data_ts is not None
                    else None
                ),
                heartbeat_age_seconds=(
                    (now_hkt - self._last_observation_wall).total_seconds()
                    if self._last_observation_wall is not None
                    else None
                ),
                reason="非交易时段，不判定行情延迟",
                source=self.source,
                market_open=False,
                events=[],
            )

        delay = (
            (now_hkt - self._last_data_ts).total_seconds()
            if self._last_data_ts is not None
            else None
        )
        heartbeat_age = (
            (now_hkt - self._last_observation_wall).total_seconds()
            if self._last_observation_wall is not None
            else None
        )
        stale = delay is not None and delay > self.max_delay_seconds
        no_heartbeat = (
            heartbeat_age is None
            or heartbeat_age > self.heartbeat_timeout_seconds
        )

        events: list[HealthEvent] = []
        jump = False
        if self._pending_jump is not None:
            jump_ts, msg, _ = self._pending_jump
            if (now_hkt - jump_ts).total_seconds() <= self.jump_window_seconds:
                jump = True
                events.append(
                    HealthEvent(
                        kind="SYSTEM_HEALTH",
                        timestamp=now_hkt,
                        message=f"JUMP: {msg}",
                        paused=False,
                    )
                )
            self._pending_jump = None

        paused = stale or no_heartbeat
        reasons: list[str] = []
        if stale:
            reasons.append(
                f"行情时间戳延迟 {delay:.1f}s > {self.max_delay_seconds:.0f}s"
            )
        if no_heartbeat:
            reasons.append(
                "无行情心跳"
                if heartbeat_age is None
                else f"连续 {heartbeat_age:.1f}s 无心跳 > "
                f"{self.heartbeat_timeout_seconds:.0f}s"
            )
        if paused and not self._was_paused:
            events.append(
                HealthEvent(
                    kind="SYSTEM_HEALTH",
                    timestamp=now_hkt,
                    message="SYSTEM_HEALTH: " + "；".join(reasons) + "；业务告警已暂停",
                    paused=True,
                )
            )
        elif not paused and self._was_paused:
            events.append(
                HealthEvent(
                    kind="RECOVERED",
                    timestamp=now_hkt,
                    message="SYSTEM_HEALTH: 行情恢复，业务告警已恢复",
                    paused=False,
                )
            )
        self._was_paused = paused
        healthy = not (paused or jump)
        reason = "；".join(reasons) if reasons else (
            "价格跳变" if jump else "行情正常"
        )
        return HealthStatus(
            healthy=healthy,
            paused=paused,
            stale=stale,
            no_heartbeat=no_heartbeat,
            jump=jump,
            delay_seconds=delay,
            heartbeat_age_seconds=heartbeat_age,
            reason=reason,
            source=self.source,
            market_open=True,
            events=events,
        )
