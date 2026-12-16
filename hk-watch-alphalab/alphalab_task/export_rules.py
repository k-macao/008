#!/usr/bin/env python3
"""Validate AlphaLab JSON rule candidates and export reviewed candidates to rules.yaml.

Usage:
  python alphalab_task/export_rules.py candidate_rules.json watcher/config/rules.yaml

Expected input is either {"rules": [...]} or a bare list. This exporter validates
schema only; it does not claim statistical validity. Review and out-of-time validate
candidate rules before enabling them.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import yaml

ALLOWED_SEVERITIES = {"low", "medium", "high", "critical"}
ALLOWED_SESSIONS = {"PRE_OPEN", "CONTINUOUS_AM", "LUNCH", "CONTINUOUS_PM", "CAS", "CLOSED", "VCM"}
ALLOWED_CONDITIONS = {
    "volume_ratio_gte", "vwap_deviation_pct_gte", "linked_deviation_pct_gte",
    "price_change_pct_gte", "price_change_pct_lte", "spread_pct_gte",
}


def validate_rules(candidates: list[dict]) -> list[dict]:
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("candidate rules must be a non-empty list")
    seen: set[str] = set()
    checked = []
    for item in candidates:
        if not isinstance(item, dict):
            raise ValueError("each rule must be an object")
        rule_id = str(item.get("id", "")).strip()
        if not rule_id or rule_id in seen:
            raise ValueError(f"rule id missing or duplicated: {rule_id!r}")
        seen.add(rule_id)
        conditions = item.get("conditions")
        if not isinstance(conditions, dict) or not conditions:
            raise ValueError(f"{rule_id}: conditions must be a non-empty mapping")
        unknown = set(conditions) - ALLOWED_CONDITIONS
        if unknown:
            raise ValueError(f"{rule_id}: unsupported conditions: {sorted(unknown)}")
        for key, value in conditions.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{rule_id}: {key} must be a finite number")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError(f"{rule_id}: enabled must be boolean")
        severity = str(item.get("severity", "medium")).lower()
        if severity not in ALLOWED_SEVERITIES:
            raise ValueError(f"{rule_id}: invalid severity {severity!r}")
        sessions = item.get("sessions", ["CONTINUOUS_AM", "CONTINUOUS_PM"])
        if not isinstance(sessions, list) or not sessions or set(sessions) - ALLOWED_SESSIONS:
            raise ValueError(f"{rule_id}: invalid sessions")
        cooldown = item.get("cooldown_seconds", 900)
        if isinstance(cooldown, bool) or not isinstance(cooldown, (int, float)) or cooldown < 0:
            raise ValueError(f"{rule_id}: cooldown_seconds must be non-negative")
        checked.append({
            "id": rule_id,
            "description": str(item.get("description", "")),
            "enabled": enabled,
            "severity": severity,
            "sessions": sessions,
            "cooldown_seconds": int(cooldown),
            "conditions": conditions,
        })
    return checked


def main(argv: list[str] | None = None) -> int:
    args = argv or sys.argv[1:]
    if len(args) != 2:
        print(__doc__.split("Usage:", 1)[1].split("Expected", 1)[0].strip(), file=sys.stderr)
        return 2
    source, destination = map(Path, args)
    payload = json.loads(source.read_text(encoding="utf-8"))
    candidates = payload.get("rules") if isinstance(payload, dict) else payload
    rules = validate_rules(candidates)
    target = {"version": 1, "rules": rules}
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(yaml.safe_dump(target, allow_unicode=True, sort_keys=False), encoding="utf-8")
    print(f"Validated {len(rules)} candidate rule(s); wrote {destination}")
    print("Reminder: schema validation is not out-of-time performance validation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
