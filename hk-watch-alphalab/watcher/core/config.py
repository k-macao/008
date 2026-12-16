"""Small YAML loading helpers shared by watcher components."""
from __future__ import annotations
from pathlib import Path
import yaml


def load_yaml(path: str | Path) -> dict:
    with Path(path).open(encoding="utf-8") as stream:
        data = yaml.safe_load(stream) or {}
    if not isinstance(data, dict):
        raise ValueError(f"expected YAML mapping in {path}")
    return data


def load_rules(path: str | Path) -> list[dict]:
    rules = load_yaml(path).get("rules", [])
    if not isinstance(rules, list):
        raise ValueError("rules must be a list")
    ids = [r.get("id") for r in rules]
    if any(not item for item in ids) or len(ids) != len(set(ids)):
        raise ValueError("every rule must have a unique non-empty id")
    return rules
