"""Rule loading, condition matching and a cooldown / reset de-duplication FSM."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from watcher.core.indicator_engine import SUPPORTED_METRICS
from watcher.core.session_tagger import (
    Session,
    is_continuous_session,
    to_hkt,
)
from watcher.models import Alert

VALID_OPS = {">", ">=", "<", "<=", "==", "!="}
DEFAULT_SESSIONS = ("CONTINUOUS_AM", "CONTINUOUS_PM")


class RuleConfigError(ValueError):
    """Raised when rules.yaml violates the watcher<->AlphaLab contract."""


@dataclass(frozen=True)
class Condition:
    metric: str
    op: str
    value: float


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    enabled: bool
    priority: str
    conditions: tuple[Condition, ...]
    cooldown_seconds: float = 0.0
    reset_metric: str | None = None
    reset_below: float | None = None
    reset_above: float | None = None
    symbols: tuple[str, ...] | None = None
    allowed_sessions: tuple[str, ...] | None = None


@dataclass
class RuleSet:
    version: str
    generated_by: str
    symbols: dict[str, dict[str, Any]]
    rules: list[Rule]
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class RuleState:
    armed: bool = True
    last_trigger_ts: datetime | None = None
    triggers: int = 0
    suppressed: int = 0


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuleConfigError(f"{where} must be a number, got {value!r}")
    return float(value)


def _validate_condition(item: Any, rule_id: str, index: int) -> Condition:
    if not isinstance(item, dict):
        raise RuleConfigError(f"rule {rule_id} condition #{index} must be a mapping")
    metric = str(item.get("metric", "")).strip()
    op = str(item.get("op", "")).strip()
    if metric not in SUPPORTED_METRICS:
        raise RuleConfigError(
            f"rule {rule_id} condition #{index} uses unsupported metric {metric!r}"
        )
    if op not in VALID_OPS:
        raise RuleConfigError(f"rule {rule_id} condition #{index} has invalid op {op!r}")
    if "value" not in item:
        raise RuleConfigError(f"rule {rule_id} condition #{index} is missing value")
    return Condition(metric, op, _number(item["value"], f"rule {rule_id} condition #{index}.value"))


def parse_ruleset(raw: Any) -> RuleSet:
    """Validate a parsed rules mapping and build a :class:`RuleSet`."""

    if not isinstance(raw, dict):
        raise RuleConfigError("rules.yaml must contain a mapping")
    version = str(raw.get("version", ""))
    generated_by = str(raw.get("generated_by", ""))

    symbols: dict[str, dict[str, Any]] = {}
    raw_symbols = raw.get("symbols") or []
    if not isinstance(raw_symbols, list):
        raise RuleConfigError("symbols must be a list")
    for item in raw_symbols:
        if not isinstance(item, dict) or not item.get("code"):
            raise RuleConfigError("each symbol entry needs a code")
        code = str(item["code"]).strip()
        allowed = item.get("allowed_sessions") or list(DEFAULT_SESSIONS)
        for s in allowed:
            try:
                Session(str(s))
            except ValueError as exc:
                raise RuleConfigError(
                    f"symbol {code} has unknown session {s!r}"
                ) from exc
        symbols[code] = dict(item)
        symbols[code]["allowed_sessions"] = [str(s) for s in allowed]

    raw_rules = raw.get("rules") or []
    if not isinstance(raw_rules, list) or not raw_rules:
        raise RuleConfigError("rules must be a non-empty list")
    rules: list[Rule] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_rules):
        if not isinstance(item, dict):
            raise RuleConfigError(f"rule #{index} must be a mapping")
        rule_id = str(item.get("id", "")).strip()
        if not rule_id:
            raise RuleConfigError(f"rule #{index} is missing id")
        if rule_id in seen_ids:
            raise RuleConfigError(f"duplicate rule id {rule_id!r}")
        seen_ids.add(rule_id)
        raw_conditions = item.get("conditions") or []
        if not isinstance(raw_conditions, list) or not raw_conditions:
            raise RuleConfigError(f"rule {rule_id} needs at least one condition")
        conditions = tuple(
            _validate_condition(c, rule_id, i) for i, c in enumerate(raw_conditions)
        )
        anti_spam = item.get("anti_spam") or {}
        if not isinstance(anti_spam, dict):
            raise RuleConfigError(f"rule {rule_id} anti_spam must be a mapping")
        cooldown = _number(
            anti_spam.get("cooldown_seconds", 0) or 0,
            f"rule {rule_id} cooldown_seconds",
        )
        reset_metric = anti_spam.get("reset_metric")
        reset_metric = str(reset_metric) if reset_metric else None
        if reset_metric and reset_metric not in SUPPORTED_METRICS:
            raise RuleConfigError(
                f"rule {rule_id} reset_metric {reset_metric!r} is unsupported by the watcher"
            )
        reset_below = anti_spam.get("reset_below")
        reset_above = anti_spam.get("reset_above")
        if reset_metric and (reset_below is None and reset_above is None):
            raise RuleConfigError(
                f"rule {rule_id} has reset_metric but no reset_below/reset_above"
            )
        if reset_below is not None:
            reset_below = _number(reset_below, f"rule {rule_id} reset_below")
        if reset_above is not None:
            reset_above = _number(reset_above, f"rule {rule_id} reset_above")
        if reset_below is not None and reset_above is not None:
            raise RuleConfigError(
                f"rule {rule_id} may not set both reset_below and reset_above"
            )
        rule_symbols = item.get("symbols")
        if rule_symbols is not None:
            if not isinstance(rule_symbols, list):
                raise RuleConfigError(f"rule {rule_id} symbols must be a list")
            rule_symbols = tuple(str(s) for s in rule_symbols)
        rule_sessions = item.get("allowed_sessions")
        if rule_sessions is not None:
            if not isinstance(rule_sessions, list):
                raise RuleConfigError(f"rule {rule_id} allowed_sessions must be a list")
            for s in rule_sessions:
                try:
                    Session(str(s))
                except ValueError as exc:
                    raise RuleConfigError(
                        f"rule {rule_id} has unknown session {s!r}"
                    ) from exc
            rule_sessions = tuple(str(s) for s in rule_sessions)
        rules.append(
            Rule(
                id=rule_id,
                name=str(item.get("name", rule_id)),
                enabled=bool(item.get("enabled", True)),
                priority=str(item.get("priority", "MEDIUM")).upper(),
                conditions=conditions,
                cooldown_seconds=float(cooldown),
                reset_metric=reset_metric,
                reset_below=reset_below,
                reset_above=reset_above,
                symbols=rule_symbols,
                allowed_sessions=rule_sessions,
            )
        )
    return RuleSet(
        version=version,
        generated_by=generated_by,
        symbols=symbols,
        rules=rules,
        raw=raw,
    )


def load_ruleset(path: str | Path) -> RuleSet:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return parse_ruleset(raw)


def compare(actual: Any, op: str, threshold: float) -> bool:
    if actual is None or isinstance(actual, bool):
        return False
    try:
        value = float(actual)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(value):
        return False
    if op == ">":
        return value > threshold
    if op == ">=":
        return value >= threshold
    if op == "<":
        return value < threshold
    if op == "<=":
        return value <= threshold
    if op == "==":
        return math.isclose(value, threshold, rel_tol=1e-9, abs_tol=1e-12)
    if op == "!=":
        return not math.isclose(value, threshold, rel_tol=1e-9, abs_tol=1e-12)
    return False


def _reset_condition(rule: Rule, metrics: dict[str, Any]) -> bool:
    if not rule.reset_metric:
        return False
    value = metrics.get(rule.reset_metric)
    if rule.reset_below is not None:
        return compare(value, "<", rule.reset_below)
    if rule.reset_above is not None:
        return compare(value, ">", rule.reset_above)
    return False


def _conditions_met(rule: Rule, metrics: dict[str, Any]) -> bool:
    return all(compare(metrics.get(c.metric), c.op, c.value) for c in rule.conditions)


class RuleMatcher:
    """Stateful evaluator with cooldown plus reset-threshold re-arming."""

    def __init__(self, ruleset: RuleSet) -> None:
        self.ruleset = ruleset
        self._states: dict[tuple[str, str], RuleState] = {}

    def state_for(self, symbol: str, rule_id: str) -> RuleState:
        key = (symbol, rule_id)
        state = self._states.get(key)
        if state is None:
            state = RuleState()
            self._states[key] = state
        return state

    def states_for(self, symbol: str) -> dict[str, RuleState]:
        return {
            rule.id: self.state_for(symbol, rule.id)
            for rule in self.ruleset.rules
            if rule.id in {k[1] for k in self._states if k[0] == symbol}
            or (symbol, rule.id) in self._states
        }

    def evaluate(
        self,
        symbol: str,
        metrics: dict[str, Any],
        timestamp: datetime,
        session: Session | str,
        *,
        paused: bool = False,
    ) -> list[Alert]:
        if paused:
            return []
        try:
            session_obj = session if isinstance(session, Session) else Session(str(session))
        except ValueError:
            return []
        if not is_continuous_session(session_obj):
            return []
        ts = to_hkt(timestamp)
        symbol_cfg = self.ruleset.symbols.get(symbol, {})
        allowed_sessions = tuple(
            symbol_cfg.get("allowed_sessions") or DEFAULT_SESSIONS
        )
        if session_obj.value not in allowed_sessions:
            return []

        alerts: list[Alert] = []
        for rule in self.ruleset.rules:
            if not rule.enabled:
                continue
            if rule.symbols is not None and symbol not in rule.symbols:
                continue
            rule_sessions = rule.allowed_sessions or allowed_sessions
            if session_obj.value not in rule_sessions:
                continue

            state = self.state_for(symbol, rule.id)
            elapsed = (
                (ts - state.last_trigger_ts).total_seconds()
                if state.last_trigger_ts is not None
                else None
            )
            if not state.armed:
                if rule.reset_metric:
                    if _reset_condition(rule, metrics):
                        state.armed = True
                elif elapsed is None or elapsed >= rule.cooldown_seconds:
                    state.armed = True

            conditions_met = _conditions_met(rule, metrics)
            if not conditions_met:
                continue
            cooling = elapsed is not None and elapsed < rule.cooldown_seconds
            if cooling:
                state.suppressed += 1
                continue
            if not state.armed:
                continue

            state.armed = False
            state.last_trigger_ts = ts
            state.triggers += 1
            detail = {
                c.metric: metrics.get(c.metric) for c in rule.conditions
            }
            if rule.reset_metric:
                detail[rule.reset_metric] = metrics.get(rule.reset_metric)
            cond_text = ", ".join(
                f"{c.metric}={_fmt(metrics.get(c.metric))} {c.op} {c.value:g}"
                for c in rule.conditions
            )
            alerts.append(
                Alert(
                    kind="RULE",
                    rule_id=rule.id,
                    rule_name=rule.name,
                    symbol=symbol,
                    priority=rule.priority,
                    timestamp=ts,
                    message=f"{symbol} {rule.name} 触发：{cond_text}",
                    metrics=detail,
                )
            )
        return alerts


def _fmt(value: Any) -> str:
    if value is None:
        return "∅"
    try:
        return f"{float(value):.4g}"
    except (TypeError, ValueError):
        return str(value)
