"""Causal streaming indicators; no centered or future-looking windows."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Deque

from watcher.core.session_tagger import SessionTagger


@dataclass(frozen=True)
class MarketTick:
    symbol: str
    timestamp: datetime
    price: float
    volume: float = 0.0  # incremental trade volume, not cumulative day volume
    bid: float | None = None
    ask: float | None = None
    source: str = "unknown"
    vcm_active: bool = False


@dataclass(frozen=True)
class IndicatorSnapshot:
    symbol: str
    timestamp: datetime
    session_tag: str
    price: float
    vwap: float | None
    vwap_deviation_pct: float | None
    volume_ratio: float | None
    linked_deviation_pct: float | None
    price_change_pct: float | None
    spread_pct: float | None
    volume: float

    def as_dict(self) -> dict:
        return {key: getattr(self, key) for key in self.__dataclass_fields__}


class IndicatorEngine:
    """Maintains per-symbol, per-session state and computes snapshot indicators.

    `volume_ratio` compares the current incremental volume to the mean of only
    preceding ticks in the same session. Linked observations are (price, timestamp)
    or (price, timestamp, weight) tuples and are ignored if future-dated or stale.
    """

    def __init__(self, volume_window: int = 20, max_link_age_seconds: float = 30.0):
        if volume_window < 1:
            raise ValueError("volume_window must be >= 1")
        self.volume_window = volume_window
        self.max_link_age_seconds = max_link_age_seconds
        self._state: dict[str, dict] = {}
        self._linked_bases: dict[tuple[str, str], float] = {}
        self._symbol_bases: dict[tuple[str, str], float] = {}

    def update(
        self,
        tick: MarketTick,
        session_tag: str,
        linked_observations: dict[str, tuple] | None = None,
    ) -> IndicatorSnapshot:
        if tick.price <= 0:
            raise ValueError("tick price must be positive")
        if tick.volume < 0:
            raise ValueError("tick volume cannot be negative")
        ts = SessionTagger.to_hk(tick.timestamp)
        state = self._state.get(tick.symbol)
        # A VCM is a pause inside a continuous session, not a new VWAP/volume
        # session. Preserve the underlying morning/afternoon state across VCM.
        state_session = session_tag
        if session_tag == "VCM":
            state_session = "CONTINUOUS_AM" if ts.time().replace(tzinfo=None).hour < 12 else "CONTINUOUS_PM"
        session_key = f"{ts.date().isoformat()}:{state_session}"
        if state is None or state["session_key"] != session_key:
            state = {"session_key": session_key, "volumes": deque(maxlen=self.volume_window), "sum_pv": 0.0, "sum_v": 0.0, "last_ts": None}
            self._state[tick.symbol] = state
        if state["last_ts"] is not None and ts < state["last_ts"]:
            raise ValueError(f"out-of-order tick for {tick.symbol}: {ts.isoformat()} < {state['last_ts'].isoformat()}")
        state["last_ts"] = ts

        prior_volumes: Deque[float] = state["volumes"]
        volume_ratio = None
        if prior_volumes:
            baseline = sum(prior_volumes) / len(prior_volumes)
            if baseline > 0:
                volume_ratio = tick.volume / baseline
        # Use current observation for VWAP after computing rolling baseline.
        if tick.volume > 0:
            state["sum_pv"] += tick.price * tick.volume
            state["sum_v"] += tick.volume
            prior_volumes.append(tick.volume)
        vwap = state["sum_pv"] / state["sum_v"] if state["sum_v"] else None
        vwap_dev = ((tick.price / vwap) - 1.0) * 100 if vwap else None

        base_key = (tick.symbol, session_key)
        symbol_base = self._symbol_bases.setdefault(base_key, tick.price)
        price_change = (tick.price / symbol_base - 1.0) * 100 if symbol_base else None
        linked_returns: list[tuple[float, float]] = []
        for link_symbol, observation in (linked_observations or {}).items():
            link_price, link_ts = observation[:2]
            weight = float(observation[2]) if len(observation) > 2 else 1.0
            link_local = SessionTagger.to_hk(link_ts)
            age = (ts - link_local).total_seconds()
            if age < 0 or age > self.max_link_age_seconds or link_price <= 0 or weight <= 0:
                continue
            link_key = (link_symbol, session_key)
            link_base = self._linked_bases.setdefault(link_key, link_price)
            linked_returns.append(((link_price / link_base - 1.0) * 100, weight))
        weight_total = sum(weight for _, weight in linked_returns)
        linked_return = sum(value * weight for value, weight in linked_returns) / weight_total if weight_total else None
        linked_deviation = price_change - linked_return if linked_return is not None else None

        spread_pct = None
        if tick.bid is not None and tick.ask is not None and tick.bid > 0 and tick.ask >= tick.bid:
            mid = (tick.bid + tick.ask) / 2
            spread_pct = ((tick.ask - tick.bid) / mid) * 100 if mid else None
        return IndicatorSnapshot(
            symbol=tick.symbol,
            timestamp=ts,
            session_tag=session_tag,
            price=tick.price,
            vwap=vwap,
            vwap_deviation_pct=vwap_dev,
            volume_ratio=volume_ratio,
            linked_deviation_pct=linked_deviation,
            price_change_pct=price_change,
            spread_pct=spread_pct,
            volume=tick.volume,
        )
