#!/usr/bin/env python
"""Prepare an isolated AlphaLab workspace for the HK watch rule-mining task.

The workspace gets a task-specific adapter (including ``domain_knowledge.md``),
copies of ``objective.md`` / ``domain_knowledge.md``, and a ``config.json``
whose ``data_path`` points at the processed parquet dataset.  AlphaLab's
Phase 0 will load the workspace adapter as-is; the campaign can then begin.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TASK_DIR = Path(__file__).resolve().parent


def _relative_data_path(dataset: Path, workspace: Path) -> str:
    base = workspace.resolve().parent
    try:
        return Path(os.path.relpath(dataset.resolve(), base)).as_posix()
    except ValueError:
        return dataset.resolve().as_posix()


def build_config(
    data_path: str,
    *,
    provider: str = "openai",
    model: str = "gpt-5.2",
    max_experiments: int = 15,
) -> dict[str, Any]:
    return {
        "data_path": data_path,
        "description": (
            "Hong Kong cash-market 5-minute bars for 07709.HK (CSOP SK Hynix Daily 2x "
            "Leveraged Product) with KRX:000660 benchmark-linked causal features. "
            "Read objective.md and domain_knowledge.md in the workspace. This is a "
            "read-only watch/alert rule-mining task; there is no order execution module."
        ),
        "target": (
            "Mine interpretable, low-false-positive, out-of-sample robust alert rules. "
            "Primary metric: mean precision over K=15/30/60 minutes (MFE>1.5% and net>0). "
            "Hard constraints: 1-4 triggers per symbol-day on validation, continuous-session "
            "triggers only, no lookahead, mandatory cooldown/reset simulation. Use test only "
            "for final reporting. Write the final watch-compatible best_rules.yaml at the "
            "workspace root."
        ),
        "provider": provider,
        "model": model,
        "reasoning_effort": "medium",
        "domain": "time_series",
        "pipeline": {
            "phases": ["phase1", "phase2", "phase3"],
            "max_fix_iterations": 3,
            "phase3": {
                "executor": "local",
                "max_experiments": max_experiments,
                "strategist_interval": 300,
                "worker_count": 1,
                "report_interval": 5,
                "gpu_ids": [],
                "max_per_gpu": 1,
                "cpu_enabled": True,
                "cpu_max_parallel": 4,
                "cpu_time_limit_seconds": 1800,
                "time_limit_seconds": 1800,
                "convergence_threshold": 10,
                "python_executable": "",
            },
        },
    }


def prepare_workspace(
    workspace: str | Path,
    *,
    dataset: str | Path,
    force: bool = False,
    provider: str = "openai",
    model: str = "gpt-5.2",
    max_experiments: int = 15,
) -> Path:
    workspace_path = Path(workspace).resolve()
    dataset_path = Path(dataset).resolve()
    if not dataset_path.is_file():
        raise FileNotFoundError(
            f"dataset not found: {dataset_path}; build it first with "
            "`python scripts/build_dataset.py`"
        )
    if (workspace_path / "adapter").exists() or (workspace_path / "config.json").exists():
        if not force:
            raise FileExistsError(
                f"workspace {workspace_path} already contains an AlphaLab adapter/config; "
                "choose a new workspace or pass --force to overwrite task files"
            )
    adapter_src = TASK_DIR / "adapter"
    if not (adapter_src / "manifest.json").is_file():
        raise FileNotFoundError(f"adapter not found: {adapter_src}")
    workspace_path.mkdir(parents=True, exist_ok=True)
    adapter_dst = workspace_path / "adapter"
    shutil.copytree(adapter_src, adapter_dst, dirs_exist_ok=True)
    shutil.copy2(TASK_DIR / "objective.md", workspace_path / "objective.md")
    shutil.copy2(TASK_DIR / "domain_knowledge.md", workspace_path / "domain_knowledge.md")
    # Keep the adapter's injected knowledge perfectly in sync with the canonical file.
    shutil.copy2(
        TASK_DIR / "domain_knowledge.md", adapter_dst / "domain_knowledge.md"
    )
    data_path = _relative_data_path(dataset_path, workspace_path)
    config = build_config(
        data_path,
        provider=provider,
        model=model,
        max_experiments=max_experiments,
    )
    config_path = workspace_path / "config.json"
    config_path.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return config_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare an isolated AlphaLab workspace")
    parser.add_argument("--workspace", default="runs/campaign-01")
    parser.add_argument(
        "--dataset",
        default=str(PROJECT_ROOT / "data" / "processed" / "hk_watch_dataset.parquet"),
    )
    parser.add_argument("--provider", default="openai")
    parser.add_argument("--model", default="gpt-5.2")
    parser.add_argument("--max-experiments", type=int, default=15)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    try:
        config_path = prepare_workspace(
            args.workspace,
            dataset=args.dataset,
            force=args.force,
            provider=args.provider,
            model=args.model,
            max_experiments=args.max_experiments,
        )
    except (OSError, ValueError) as exc:
        print(f"prepare failed: {exc}", file=sys.stderr)
        return 2
    workspace = config_path.parent
    alpha_dir = PROJECT_ROOT / "external" / "MSML" / "projects" / "alpha-lab"
    print(f"workspace prepared: {workspace}")
    print(f"config: {config_path}")
    print("Next (after installing AlphaLab's requirements and setting provider API key):")
    print(f'  cd "{alpha_dir}"')
    print(f'  python run.py --config "{config_path}" --workspace "{workspace}"')
    print(
        "After the campaign, export the rules with:\n"
        f'  python "{TASK_DIR / "export_rules.py"}" --workspace "{workspace}"'
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
