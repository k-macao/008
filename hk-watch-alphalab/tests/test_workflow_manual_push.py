"""手动运行 hk-watch.yml 时默认自动推送一次（先更新数据、再推送）。

锁定 `.github/workflows/hk-watch.yml` 的 workflow_dispatch 缺省行为：
- `force_summary` 默认勾选（true)：手动运行即先刷新并落盘数据、再自动推送一次；
- `no_push` 仍保留为只刷页面、不推送的逃生口；
- 定时运行保持不变：盘中每 15 分钟刷新、每天 4 次时段推送。
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT.parent / ".github" / "workflows" / "hk-watch.yml"


def _load_workflow() -> dict:
    doc = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


def _triggers(doc: dict) -> dict:
    # PyYAML (YAML 1.1) parses the bare `on:` key as boolean True.
    on = doc.get("on", doc.get(True))
    assert isinstance(on, dict)
    return on


def test_manual_workflow_run_auto_pushes_once_by_default():
    on = _triggers(_load_workflow())
    inputs = on["workflow_dispatch"]["inputs"]
    assert inputs["force_summary"]["default"] is True
    assert inputs["no_push"]["default"] is False


def test_refresh_step_wires_force_summary_and_keeps_no_push_escape_hatch():
    doc = _load_workflow()
    steps = doc["jobs"]["update"]["steps"]
    refresh = next(
        step for step in steps if str(step.get("name", "")).startswith("Refresh dashboard data")
    )
    assert "inputs.force_summary" in str(refresh["env"]["WATCH_FORCE_PUSH"])
    assert "--no-push" in str(refresh["run"])


def test_scheduled_runs_keep_four_daily_push_slots():
    on = _triggers(_load_workflow())
    crons = [entry["cron"] for entry in on["schedule"]]
    assert "*/15 1-8 * * 1-5" in crons

    settings = yaml.safe_load(
        (ROOT / "watcher" / "config" / "settings.yaml").read_text(encoding="utf-8")
    )
    assert settings["push"]["slot_times_hkt"] == ["10:15", "13:15", "14:30", "15:45"]
