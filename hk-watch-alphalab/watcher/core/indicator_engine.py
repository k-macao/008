"""Streaming, strictly causal indicator calculation.

The engine consumes bars in chronological order.  A snapshot produced for bar
``t`` only uses data that the engine has already received (bars with
start-time <= t).  Future bars appended later can never change an earlier
snapshot.

Feature definitions (matching ``alphalab_task/domain_knowledge.md``):

* ``day_vwap`` / ``vwap_deviation_pct`` — cumulative turnover / volume over
  the current day's *continuous-session* bars only.  Auction bars are ignored.
* ``volume_ratio_{5,20}m`` — volume in the trailing N minutes divided by the
  average volume in the same clock window of the previous ``baseline_days``
  trading days.  The baseline is built only from completed prior days.
* ``atr14`` / ``atr_norm_move`` — simple average of the last 14 true ranges
  (including the current bar) and current true range / ATR14.  Missing until
  14 continuous bars have been observed.
* ``benchmark_15m_ret_pct`` / ``benchmark_5m_ret_pct`` — benchmark close
  as-of ``t`` versus as-of ``t - N minutes``.
* ``spread_vs_expected_2x_pct`` — instrument 15m return minus leverage times
  benchmark 15m return.

All price-derived features only update on CONTINUOUS_AM / CONTINUOUS_PM bars.
"""

from __future__ import annotations

import bisect
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from watcher.core.session_tagger import (
    Session,
    is_continuous_session,
    session_for,
    to_hkt,
)
from watcher.models import Bar

SUPPORTED_METRICS: frozenset[str] = frozenset(
    {
        "close",
        "open",
        "high",
        "low",
        "volume",
        "turnover",
        "day_vwap",
        "vwap_deviation_pct",
        "volume_ratio_5m",
        "volume_ratio_20m",
        "volume_5m",
        "volume_20m",
        "baseline_volume_5m",
        "baseline_volume_20m",
        "atr14",
        "atr_norm_move",
        "ret_1m_pct",
        "ret_5m_pct",
        "ret_15m_pct",
        "ret_30m_pct",
        "session_ret_pct",
        "benchmark_close",
        "benchmark_15m_ret_pct",
        "benchmark_5m_ret_pct",
        "benchmark_stale_seconds",
        "spread_vs_expected_2x_pct",
    }
)


@dataclass(frozen=True)
class InstrumentSpec:
    """What the engine needs to know about a watched instrument."""

    code: str
    benchmark: str | None = None
    leverage: float = 1.0


@dataclass
class _BenchmarkState:
    timestamps: list[datetime] = field(default_factory=list)
    closes: list[float] = field(default_factory=list)

    def add(self, ts: datetime, close: float) -> None:
        if self.timestamps and ts == self.timestamps[-1]:
            self.closes[-1] = close
            return
        if not self.timestamps or ts > self.timestamps[-1]:
            self.timestamps.append(ts)
            self.closes.append(close)
            return
        idx = bisect.bisect_right(self.timestamps, ts)
        self.timestamps.insert(idx, ts)
        self.closes.insert(idx, close)

    def asof(self, ts: datetime) -> tuple[float, datetime] | None:
        idx = bisect.bisect_right(self.timestamps, ts) - 1
        if idx < 0:
            return None
        return self.closes[idx], self.timestamps[idx]


@dataclass
class _TargetState:
    spec: InstrumentSpec
    day: date | None = None
    day_bars: list[Bar] = field(default_factory=list)
    prior_days: deque[list[Bar]] = field(default_factory=deque)
    vwap_turnover: float = 0.0
    vwap_volume: float = 0.0
    trs: deque[float] = field(default_factory=deque)
    prev_close: float | None = None


class IndicatorEngine:
    def __init__(
        self,
        specs: Iterable[InstrumentSpec],
        *,
        atr_period: int = 14,
        baseline_days: int = 5,
        volume_windows: tuple[int, ...] = (5, 20),
    ) -> None:
        if atr_period < 1:
            raise ValueError("atr_period must be >= 1")
        if baseline_days < 1:
            raise ValueError("baseline_days must be >= 1")
        self.atr_period = atr_period
        self.baseline_days = baseline_days
        self.volume_windows = tuple(volume_windows)
        self._specs: dict[str, InstrumentSpec] = {s.code: s for s in specs}
        self._targets: dict[str, _TargetState] = {
            code: _TargetState(spec=spec) for code, spec in self._specs.items()
        }
        benchmark_codes = {s.benchmark for s in self._specs.values() if s.benchmark}
        self._benchmarks: dict[str, _BenchmarkState] = {
            code: _BenchmarkState() for code in benchmark_codes if code
        }

    # ------------------------------------------------------------------ API
    def update(self, bar: Bar) -> dict[str, Any] | None:
        """Feed one bar; return a target snapshot when a target bar is accepted."""

        ts = to_hkt(bar.timestamp)
        bar = replace(bar, timestamp=ts)

        # Benchmarks are tracked regardless of the HK cash-session clock: the
        # underlying (e.g. KRX) has a different trading day.
        if bar.symbol in self._benchmarks:
            self._benchmarks[bar.symbol].add(ts, float(bar.close))

        state = self._targets.get(bar.symbol)
        if state is None:
            return None

        session = session_for(ts)
        if not is_continuous_session(session):
            return None

        self._roll_day(state, ts.date())
        state.day_bars.append(bar)
        turnover = float(bar.turnover) if bar.turnover and bar.turnover > 0 else float(bar.close) * float(bar.volume)
        state.vwap_turnover += turnover
        state.vwap_volume += float(bar.volume)

        tr = self._true_range(state, bar)
        state.trs.append(tr)
        while len(state.trs) > self.atr_period:
            state.trs.popleft()
        state.prev_close = float(bar.close)

        metrics = self._compute_metrics(state, bar, ts, session)
        return {
            "symbol": bar.symbol,
            "timestamp": ts,
            "session": session.value,
            "metrics": metrics,
        }

    def process_bars(self, bars: Iterable[Bar]) -> list[dict[str, Any]]:
        """Replay bars in chronological order and return target snapshots."""

        def sort_key(item: Bar) -> tuple[datetime, int]:
            ts = to_hkt(item.timestamp)
            # A benchmark bar at the same timestamp is consumed before the
            # target bar so the target can use an as-of value <= t.
            priority = 0 if item.symbol in self._benchmarks else 1
            return ts, priority

        snapshots: list[dict[str, Any]] = []
        for bar in sorted(bars, key=sort_key):
            snapshot = self.update(bar)
            if snapshot is not None:
                snapshots.append(snapshot)
        return snapshots

    # ------------------------------------------------------------- internals
    def _roll_day(self, state: _TargetState, day: date) -> None:
        if state.day is None:
            state.day = day
            return
        if day == state.day:
            return
        if state.day_bars:
            state.prior_days.append(state.day_bars)
            while len(state.prior_days) > self.baseline_days:
                state.prior_days.popleft()
        state.day = day
        state.day_bars = []
        state.vwap_turnover = 0.0
        state.vwap_volume = 0.0

    @staticmethod
    def _true_range(state: _TargetState, bar: Bar) -> float:
        high = float(bar.high)
        low = float(bar.low)
        prev = state.prev_close
        if prev is None:
            return max(high - low, 0.0)
        return max(high - low, abs(high - prev), abs(low - prev))

    @staticmethod
    def _window_sum(bars: list[Bar], end_ts: datetime, minutes: int) -> float:
        start = end_ts - timedelta(minutes=minutes)
        return sum(float(b.volume) for b in bars if start < b.timestamp <= end_ts)

    @staticmethod
    def _clock_window_sum(bars: list[Bar], end_ts: datetime, minutes: int) -> float:
        """Volume in the same clock window [end-minutes, end] on another day."""

        anchor = end_ts.replace(second=0, microsecond=0)
        start_clock = (anchor - timedelta(minutes=minutes)).time()
        end_clock = anchor.time()
        total = 0.0
        for b in bars:
            t = b.timestamp.time()
            if start_clock <= end_clock:
                if start_clock < t <= end_clock:
                    total += float(b.volume)
            elif t > start_clock or t <= end_clock:  # window wrapping midnight
                total += float(b.volume)
        return total

    def _volume_metrics(
        self, state: _TargetState, bar: Bar, ts: datetime
    ) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for minutes in self.volume_windows:
            current = self._window_sum(state.day_bars, ts, minutes)
            baseline_values: list[float] = []
            for prior_bars in state.prior_days:
                value = self._clock_window_sum(prior_bars, ts, minutes)
                if value > 0:
                    baseline_values.append(value)
            baseline = (
                sum(baseline_values) / len(baseline_values)
                if baseline_values
                else None
            )
            ratio = current / baseline if baseline and baseline > 0 else None
            out[f"volume_{minutes}m"] = current
            out[f"baseline_volume_{minutes}m"] = baseline
            out[f"volume_ratio_{minutes}m"] = ratio
        return out

    @staticmethod
    def _ret_pct(bars: list[Bar], ts: datetime, minutes: int) -> float | None:
        cutoff = ts - timedelta(minutes=minutes)
        base_bars = [b for b in bars if b.timestamp <= cutoff]
        if not base_bars:
            return None
        base = float(base_bars[-1].close)
        current = float(bars[-1].close)
        if base == 0:
            return None
        return (current / base - 1.0) * 100.0

    def _benchmark_returns(
        self, spec: InstrumentSpec, ts: datetime
    ) -> dict[str, float | None]:
        result: dict[str, float | None] = {
            "benchmark_close": None,
            "benchmark_15m_ret_pct": None,
            "benchmark_5m_ret_pct": None,
            "benchmark_stale_seconds": None,
        }
        if not spec.benchmark:
            return result
        state = self._benchmarks.get(spec.benchmark)
        if state is None:
            return result
        current = state.asof(ts)
        if current is None:
            return result
        current_close, current_ts = current
        result["benchmark_close"] = current_close
        result["benchmark_stale_seconds"] = max(
            0.0, (ts - current_ts).total_seconds()
        )
        for minutes in (5, 15):
            then_close = state.asof(ts - timedelta(minutes=minutes))
            if then_close is not None and then_close[0] > 0:
                result[f"benchmark_{minutes}m_ret_pct"] = (
                    current_close / then_close[0] - 1.0
                ) * 100.0
        return result

    def _compute_metrics(
        self, state: _TargetState, bar: Bar, ts: datetime, session: Session
    ) -> dict[str, Any]:
        close = float(bar.close)
        vwap = (
            state.vwap_turnover / state.vwap_volume if state.vwap_volume > 0 else None
        )
        atr = (
            sum(state.trs) / len(state.trs)
            if len(state.trs) >= self.atr_period
            else None
        )
        current_tr = state.trs[-1] if state.trs else None
        rets = {
            "ret_1m_pct": self._ret_pct(state.day_bars, ts, 1),
            "ret_5m_pct": self._ret_pct(state.day_bars, ts, 5),
            "ret_15m_pct": self._ret_pct(state.day_bars, ts, 15),
            "ret_30m_pct": self._ret_pct(state.day_bars, ts, 30),
        }
        first_close = float(state.day_bars[0].close) if state.day_bars else None
        session_ret = (
            (close / first_close - 1.0) * 100.0
            if first_close and first_close != 0
            else None
        )

        metrics: dict[str, Any] = {
            "close": close,
            "open": float(bar.open),
            "high": float(bar.high),
            "low": float(bar.low),
            "volume": float(bar.volume),
            "turnover": float(bar.turnover),
            "day_vwap": vwap,
            "vwap_deviation_pct": (
                (close / vwap - 1.0) * 100.0 if vwap and vwap > 0 else None
            ),
            "atr14": atr,
            "atr_norm_move": (
                current_tr / atr
                if atr is not None and atr > 0 and current_tr is not None
                else None
            ),
            **rets,
            "session_ret_pct": session_ret,
        }
        metrics.update(self._volume_metrics(state, bar, ts))
        bench = self._benchmark_returns(state.spec, ts)
        metrics.update(bench)
        benchmark_15m = bench["benchmark_15m_ret_pct"]
        spread = None
        if rets["ret_15m_pct"] is not None and benchmark_15m is not None:
            spread = rets["ret_15m_pct"] - state.spec.leverage * benchmark_15m
        metrics["spread_vs_expected_2x_pct"] = spread
        return metrics
