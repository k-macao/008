"""检查结果数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CheckResult:
    service: str  # sina / pushplus / jin10 / deepseek / ths
    label: str
    ok: bool = False
    skipped: bool = False
    message: str = ""
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "service": self.service,
            "label": self.label,
            "ok": self.ok,
            "skipped": self.skipped,
            "message": self.message,
            "detail": self.detail,
        }
