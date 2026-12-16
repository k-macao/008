"""Deterministic threshold matcher with per-rule/per-symbol cooldowns."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from watcher.core.indicator_engine import IndicatorSnapshot
from watcher.core.session_tagger import SessionTagger


@dataclass(frozen=True)
class Alert:
    rule_id: str
    symbol: str
    severity: str
    timestamp: datetime
    session_tag: str
    description: str
    indicators: dict[str, Any]

    def as_dict(self) -> dict:
        return {
            "rule_id": self.rule_id, "symbol": self.symbol,
            "severity": self.severity, "timestamp": self.timestamp.isoformat(),
            "session_tag": self.session_tag, "description": self.description,
            "indicators": self.indicators,
        }


class RuleMatcher:
    def __init__(self, rules: list[dict]):
        self.rules = [rule for rule in rules if rule.get("enabled", True)]
        self._last_fired: dict[tuple[str, str], datetime] = {}

    @staticmethod
    def _conditions_met(conditions: dict, snapshot: IndicatorSnapshot) -> bool:
        values = {
            "volume_ratio_gte": snapshot.volume_ratio,
            "vwap_deviation_pct_gte": snapshot.vwap_deviation_pct,
            "linked_deviation_pct_gte": abs(snapshot.linked_deviation_pct) if snapshot.linked_deviation_pct is not None else None,
            "price_change_pct_gte": snapshot.price_change_pct,
            "price_change_pct_lte": snapshot.price_change_pct,
            "spread_pct_gte": snapshot.spread_pct,
        }
        for key, threshold in conditions.items():
            actual = values.get(key)
            if actual is None:
                return False
            if key.endswith("_lte"):
                if actual > threshold:
                    return False
            elif actual < threshold:
                return False
        return True

    def match(self, snapshot: IndicatorSnapshot, eligible: bool = True) -> list[Alert]:
        if not eligible or snapshot.session_tag in {"CLOSED", "LUNCH", "VCM"}:
            return []
        now = SessionTagger.to_hk(snapshot.timestamp)
        alerts = []
        for rule in self.rules:
            if snapshot.session_tag not in rule.get("sessions", []):
                continue
            if not self._conditions_met(rule.get("conditions", {}), snapshot):
                continue
            key = (snapshot.symbol, rule["id"])
            previous = self._last_fired.get(key)
            cooldown = float(rule.get("cooldown_seconds", 0))
            if previous is not None and (now - previous).total_seconds() < cooldown:
                continue
            self._last_fired[key] = now
            alerts.append(Alert(
                rule_id=rule["id"], symbol=snapshot.symbol,
                severity=rule.get("severity", "medium"), timestamp=now,
                session_tag=snapshot.session_tag,
                description=rule.get("description", ""),
                indicators=snapshot.as_dict(),
            ))
        return alerts
