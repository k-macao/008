from datetime import datetime, timedelta
from pathlib import Path

import pytest

from watcher.core.indicator_engine import SUPPORTED_METRICS
from watcher.core.rule_matcher import (
    RuleConfigError,
    RuleMatcher,
    load_ruleset,
    parse_ruleset,
)
from watcher.core.session_tagger import HKT

ROOT = Path(__file__).resolve().parents[1]
TARGET = "07709.HK"


def t(seconds: int = 0) -> datetime:
    return datetime(2024, 1, 2, 9, 35, tzinfo=HKT) + timedelta(seconds=seconds)


def metrics(**values):
    base = {
        "volume_ratio_20m": 2.0,
        "vwap_deviation_pct": 1.0,
        "atr_norm_move": 2.0,
        "spread_vs_expected_2x_pct": -1.0,
        "benchmark_15m_ret_pct": 1.5,
    }
    base.update(values)
    return base


def raw_rules(conditions, anti_spam=None, rules=None, allowed=None):
    return {
        "version": "test",
        "generated_by": "test",
        "symbols": [
            {
                "code": TARGET,
                "name": "test",
                "benchmark": "KRX:000660",
                "allowed_sessions": allowed or ["CONTINUOUS_AM", "CONTINUOUS_PM"],
            }
        ],
        "rules": rules
        or [
            {
                "id": "r1",
                "name": "rule one",
                "enabled": True,
                "priority": "HIGH",
                "conditions": conditions,
                "anti_spam": anti_spam or {},
            }
        ],
    }


CONDITION = [{"metric": "volume_ratio_20m", "op": ">", "value": 1.0}]


def test_project_rules_file_loads_and_uses_supported_metrics():
    ruleset = load_ruleset(ROOT / "watcher" / "config" / "rules.yaml")
    assert {rule.id for rule in ruleset.rules} >= {
        "vol_breakout_vwap",
        "underlying_lag_divergence",
    }
    assert TARGET in ruleset.symbols
    for rule in ruleset.rules:
        for condition in rule.conditions:
            assert condition.metric in SUPPORTED_METRICS


def test_trigger_cooldown_and_reset_below():
    ruleset = parse_ruleset(
        raw_rules(
            CONDITION,
            anti_spam={
                "cooldown_seconds": 600,
                "reset_metric": "vwap_deviation_pct",
                "reset_below": 0.5,
            },
        )
    )
    matcher = RuleMatcher(ruleset)
    first = matcher.evaluate(TARGET, metrics(volume_ratio_20m=2.0, vwap_deviation_pct=1.0), t(0), "CONTINUOUS_AM")
    assert len(first) == 1
    assert first[0].rule_id == "r1"

    # Inside cooldown: conditions still true, but must be suppressed.
    assert matcher.evaluate(TARGET, metrics(vwap_deviation_pct=0.7), t(300), "CONTINUOUS_AM") == []
    state = matcher.state_for(TARGET, "r1")
    assert state.triggers == 1
    assert state.suppressed == 1

    # After cooldown but before reset: still disarmed.
    assert matcher.evaluate(TARGET, metrics(vwap_deviation_pct=0.7), t(700), "CONTINUOUS_AM") == []

    # Reset condition arms the rule even though the entry conditions are false.
    assert matcher.evaluate(TARGET, metrics(volume_ratio_20m=0.5, vwap_deviation_pct=0.4), t(800), "CONTINUOUS_AM") == []
    assert state.armed is True

    # Next eligible bar fires.
    second = matcher.evaluate(TARGET, metrics(volume_ratio_20m=2.0, vwap_deviation_pct=1.0), t(900), "CONTINUOUS_AM")
    assert len(second) == 1
    assert state.triggers == 2


def test_cooldown_without_reset_rearms_after_cooldown():
    ruleset = parse_ruleset(raw_rules(CONDITION, anti_spam={"cooldown_seconds": 600}))
    matcher = RuleMatcher(ruleset)
    assert len(matcher.evaluate(TARGET, metrics(), t(0), "CONTINUOUS_AM")) == 1
    assert matcher.evaluate(TARGET, metrics(), t(300), "CONTINUOUS_AM") == []
    assert len(matcher.evaluate(TARGET, metrics(), t(600), "CONTINUOUS_AM")) == 1
    assert matcher.state_for(TARGET, "r1").triggers == 2


def test_reset_above_variant():
    ruleset = parse_ruleset(
        raw_rules(
            CONDITION,
            anti_spam={
                "cooldown_seconds": 600,
                "reset_metric": "spread_vs_expected_2x_pct",
                "reset_above": -0.2,
            },
        )
    )
    matcher = RuleMatcher(ruleset)
    assert len(matcher.evaluate(TARGET, metrics(spread_vs_expected_2x_pct=-1.0), t(0), "CONTINUOUS_AM")) == 1
    assert matcher.evaluate(TARGET, metrics(spread_vs_expected_2x_pct=-0.5), t(700), "CONTINUOUS_AM") == []
    assert matcher.evaluate(
        TARGET,
        metrics(volume_ratio_20m=0.5, spread_vs_expected_2x_pct=-0.1),
        t(800),
        "CONTINUOUS_AM",
    ) == []
    assert len(matcher.evaluate(TARGET, metrics(spread_vs_expected_2x_pct=-1.0), t(900), "CONTINUOUS_AM")) == 1
    assert matcher.state_for(TARGET, "r1").triggers == 2


def test_paused_and_auction_sessions_cannot_trigger():
    ruleset = parse_ruleset(raw_rules(CONDITION, anti_spam={"cooldown_seconds": 60}))
    matcher = RuleMatcher(ruleset)
    assert matcher.evaluate(TARGET, metrics(), t(0), "CONTINUOUS_AM", paused=True) == []
    assert matcher.state_for(TARGET, "r1").triggers == 0
    auction = datetime(2024, 1, 2, 9, 15, tzinfo=HKT)
    assert matcher.evaluate(TARGET, metrics(), auction, "PRE_OPEN_CAS") == []
    closing = datetime(2024, 1, 2, 16, 5, tzinfo=HKT)
    assert matcher.evaluate(TARGET, metrics(), closing, "CLOSING_UCM") == []
    assert len(matcher.evaluate(TARGET, metrics(), t(0), "CONTINUOUS_AM")) == 1


def test_missing_or_nan_metrics_fail_closed():
    ruleset = parse_ruleset(raw_rules(CONDITION))
    matcher = RuleMatcher(ruleset)
    assert matcher.evaluate(TARGET, {"volume_ratio_20m": None}, t(0), "CONTINUOUS_AM") == []
    assert matcher.evaluate(TARGET, {"volume_ratio_20m": float("nan")}, t(0), "CONTINUOUS_AM") == []
    assert matcher.evaluate(TARGET, {}, t(0), "CONTINUOUS_AM") == []
    assert matcher.state_for(TARGET, "r1").triggers == 0


@pytest.mark.parametrize(
    "raw",
    [
        raw_rules([{"metric": "not_supported", "op": ">", "value": 1}]),
        raw_rules([{"metric": "close", "op": "~", "value": 1}]),
        raw_rules([{"metric": "close", "op": ">", "value": 1}], rules=[
            {"id": "x", "name": "x", "conditions": [{"metric": "close", "op": ">", "value": 1}]},
            {"id": "x", "name": "y", "conditions": [{"metric": "close", "op": ">", "value": 1}]},
        ]),
        raw_rules([], rules=[{"id": "x", "name": "x", "conditions": []}]),
        raw_rules(CONDITION, anti_spam={
            "cooldown_seconds": 60,
            "reset_metric": "vwap_deviation_pct",
            "reset_below": 0.5,
            "reset_above": 0.6,
        }),
        raw_rules(CONDITION, anti_spam={
            "cooldown_seconds": 60,
            "reset_metric": "not_supported",
            "reset_below": 0.5,
        }),
        raw_rules(CONDITION, allowed=["NOT_A_SESSION"]),
    ],
)
def test_invalid_rules_are_rejected(raw):
    with pytest.raises(RuleConfigError):
        parse_ruleset(raw)
