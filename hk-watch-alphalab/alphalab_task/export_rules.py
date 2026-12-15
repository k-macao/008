#!/usr/bin/env python
"""Export the best AlphaLab rule set into the watcher's ``rules.yaml``.

Usage::

    python alphalab_task/export_rules.py \\
      --workspace runs/campaign-01 \\
      --out watcher/config/rules.yaml

The exporter looks for ``best_rules.yaml`` (also ``.yml`` / ``.json``) in the
AlphaLab workspace root first, then in ``output/``, ``experiments/*/`` and
``experiments/*/results/``.  It validates the file against the same contract
that ``watcher/core/rule_matcher.py`` enforces and only supports metrics the
streaming indicator engine actually produces.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from watcher.core.rule_matcher import RuleConfigError, RuleSet, parse_ruleset  # noqa: E402
from watcher.core.session_tagger import HKT  # noqa: E402

CONTINUOUS_SESSIONS = {"CONTINUOUS_AM", "CONTINUOUS_PM"}
CANDIDATE_NAMES = ("best_rules.yaml", "best_rules.yml", "best_rules.json")


def _load_mapping(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        raw = json.loads(text)
    else:
        raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a mapping")
    return raw


def _watchlist_symbols(path: Path) -> list[dict[str, Any]]:
    raw = _load_mapping(path)
    symbols: list[dict[str, Any]] = []
    for item in raw.get("symbols") or []:
        if not isinstance(item, dict) or not item.get("code"):
            continue
        session_values = item.get("allowed_sessions") or ["CONTINUOUS_AM", "CONTINUOUS_PM"]
        symbols.append(
            {
                "code": str(item["code"]),
                "name": str(item.get("name") or item["code"]),
                "benchmark": item.get("benchmark"),
                "allowed_sessions": [str(s) for s in session_values],
            }
        )
    if not symbols:
        raise ValueError(f"{path} has no symbols")
    return symbols


def _validate_contract(raw: dict[str, Any], watchlist_path: Path | None) -> RuleSet:
    if watchlist_path is not None and not raw.get("symbols"):
        raw["symbols"] = _watchlist_symbols(watchlist_path)
    if not raw.get("version"):
        raw["version"] = datetime.now(HKT).strftime("%Y.%m.%d-v1")
    if not raw.get("generated_by"):
        raw["generated_by"] = "alphalab"
    ruleset = parse_ruleset(raw)
    if not ruleset.symbols:
        raise RuleConfigError("rules must include at least one symbol")
    for code, cfg in ruleset.symbols.items():
        sessions = set(cfg.get("allowed_sessions") or [])
        if sessions - CONTINUOUS_SESSIONS:
            raise RuleConfigError(
                f"symbol {code} allows non-continuous sessions: "
                f"{sorted(sessions - CONTINUOUS_SESSIONS)}"
            )
    for rule in ruleset.rules:
        if rule.allowed_sessions:
            bad = set(rule.allowed_sessions) - CONTINUOUS_SESSIONS
            if bad:
                raise RuleConfigError(
                    f"rule {rule.id} allows non-continuous sessions: {sorted(bad)}"
                )
    if not any(rule.enabled for rule in ruleset.rules):
        raise RuleConfigError("best rules file has no enabled rules")
    return ruleset


def find_candidates(workspace: Path) -> list[Path]:
    ordered: list[Path] = []
    for name in CANDIDATE_NAMES:
        p = workspace / name
        if p.is_file():
            ordered.append(p)
    output_dir = workspace / "output"
    for name in CANDIDATE_NAMES:
        p = output_dir / name
        if p.is_file():
            ordered.append(p)
    for pattern in ("experiments/*/best_rules.*", "experiments/*/results/best_rules.*"):
        for p in sorted(workspace.glob(pattern)):
            if p.is_file() and p.suffix.lower() in {".yaml", ".yml", ".json"}:
                ordered.append(p)
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in ordered:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


def _score_candidate(path: Path) -> tuple[int, float, float]:
    """Prefer candidates with a valid validation/test precision and sane frequency."""

    metrics: dict[str, Any] = {}
    for candidate in (
        path.parent / "results" / "metrics.json",
        path.parent / "metrics.json",
        path.parent.parent / "results" / "metrics.json",
    ):
        if candidate.is_file():
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    metrics = loaded
                break
            except (OSError, ValueError):
                continue
    precision: float | None = None
    # Selection is validation-only.  test_precision is reporting-only and must
    # never decide which experiment gets exported.
    for key in ("precision", "val_precision"):
        value = metrics.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            precision = float(value)
            break
    frequency = metrics.get("avg_triggers_per_day")
    frequency_ok = 0
    if (
        isinstance(frequency, (int, float))
        and not isinstance(frequency, bool)
        and 1 <= float(frequency) <= 4
    ):
        frequency_ok = 1
    return (frequency_ok, precision if precision is not None else -1.0, path.stat().st_mtime)


def choose_candidate(
    workspace: Path,
    input_path: Path | None,
    watchlist_path: Path | None,
) -> tuple[Path, dict[str, Any]]:
    if input_path is not None:
        path = input_path
        raw = _load_mapping(path)
        _validate_contract(raw, watchlist_path)
        return path, raw

    candidates = find_candidates(workspace)
    if not candidates:
        raise FileNotFoundError(
            f"no best_rules.yaml / .yml / .json found under {workspace}"
        )

    # The root deliverable is authoritative when present and valid.
    direct_root = workspace / "best_rules.yaml"
    if direct_root.is_file():
        raw = _load_mapping(direct_root)
        _validate_contract(raw, watchlist_path)
        return direct_root, raw

    valid: list[tuple[tuple[int, float, float], Path, dict[str, Any]]] = []
    errors: list[str] = []
    for path in candidates:
        try:
            raw = _load_mapping(path)
            _validate_contract(raw, watchlist_path)
            valid.append((_score_candidate(path), path, raw))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{path}: {exc}")
    if not valid:
        raise ValueError(
            "no valid rules candidate found; "
            + (" | ".join(errors) if errors else "unknown error")
        )
    valid.sort(key=lambda item: item[0], reverse=True)
    _, path, raw = valid[0]
    return path, raw


def export_rules(
    *,
    workspace: str | Path | None,
    input_path: str | Path | None,
    out: str | Path,
    watchlist: str | Path | None,
    check: bool = False,
) -> dict[str, Any]:
    watchlist_path = Path(watchlist) if watchlist else None
    explicit_input = Path(input_path) if input_path else None
    if explicit_input is None and workspace is None:
        raise ValueError("either --workspace or --input is required")
    if explicit_input is not None:
        source = explicit_input
        raw = _load_mapping(source)
        _validate_contract(raw, watchlist_path)
    else:
        assert workspace is not None
        source, raw = choose_candidate(Path(workspace), None, watchlist_path)

    ruleset = _validate_contract(raw, watchlist_path)
    if not check:
        out_path = Path(out)
        header = (
            "# Generated by alphalab_task/export_rules.py\n"
            f"# source: {source}\n"
            f"# exported_at: {datetime.now(HKT).isoformat()}\n"
        )
        text = header + yaml.safe_dump(
            raw, allow_unicode=True, sort_keys=False, default_flow_style=False
        )
        # Validate the serialized document before replacing the watcher config.
        parse_ruleset(yaml.safe_load(text))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        print(
            f"exported {len(ruleset.rules)} rule(s) from {source} -> {out_path} "
            f"(version={ruleset.version}, generated_by={ruleset.generated_by})"
        )
    else:
        print(
            f"validated {len(ruleset.rules)} rule(s) from {source} "
            f"(version={ruleset.version}, generated_by={ruleset.generated_by})"
        )
    return raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate and export AlphaLab best_rules.yaml to watcher/config/rules.yaml"
    )
    parser.add_argument("--workspace", help="AlphaLab workspace directory")
    parser.add_argument("--input", help="explicit best_rules.yaml/.json path")
    parser.add_argument(
        "--out",
        default=str(PROJECT_ROOT / "watcher" / "config" / "rules.yaml"),
        help="watcher rules output path",
    )
    parser.add_argument(
        "--watchlist",
        default=str(PROJECT_ROOT / "watcher" / "config" / "watchlist.yaml"),
        help="watchlist used to fill symbols if the rules file omits them",
    )
    parser.add_argument("--check", action="store_true", help="validate only")
    args = parser.parse_args(argv)
    try:
        export_rules(
            workspace=args.workspace,
            input_path=args.input,
            out=args.out,
            watchlist=args.watchlist,
            check=args.check,
        )
    except (RuleConfigError, ValueError, OSError, yaml.YAMLError, json.JSONDecodeError) as exc:
        print(f"export failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
