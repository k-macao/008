"""Static DOS-style dashboard writer for GitHub Pages."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from watcher.models import to_jsonable

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
DISCLAIMER = "仅作盯盘提醒，不构成投资建议；本系统严格只读，无下单/撤单/资金接口。"


class DashboardBuilder:
    def __init__(
        self,
        docs_dir: str | Path,
        *,
        template_dir: str | Path | None = None,
    ) -> None:
        self.docs_dir = Path(docs_dir)
        self.template_dir = Path(template_dir) if template_dir else TEMPLATE_DIR

    def _static_files(self) -> list[str]:
        return [
            "index.html",
            "transmission.html",
            "discussion.html",
            "assets/style.css",
            "assets/app.js",
            "assets/transmission.js",
            "assets/discussion.js",
        ]

    def write(self, payload: dict[str, Any]) -> Path:
        """Copy the static shell and write ``data/latest.json``."""

        data_dir = self.docs_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        for rel in self._static_files():
            src = self.template_dir / rel
            dest = self.docs_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        latest = data_dir / "latest.json"
        text = json.dumps(
            to_jsonable(payload), ensure_ascii=False, indent=2, allow_nan=False
        )
        latest.write_text(text + "\n", encoding="utf-8")
        return latest

    def write_state(self, state: dict[str, Any]) -> Path:
        data_dir = self.docs_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / "state.json"
        text = json.dumps(
            to_jsonable(state), ensure_ascii=False, indent=2, allow_nan=False
        )
        path.write_text(text + "\n", encoding="utf-8")
        return path
