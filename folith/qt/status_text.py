"""Small, Qt-free-ish status copy helpers shared by the workbench views."""
from __future__ import annotations

from . import i18n


def stalled_minutes(elapsed: float) -> int:
    """Minutes shown for a stall, stable at the exact minute boundary."""
    return max(2, int(round(max(0.0, elapsed) / 60)))


def start_button_label(state: dict | None) -> str:
    """Localized label for the workbench's start/resume button."""
    return i18n.tr("继续翻译" if (state or {}).get("p1_done") else "开始翻译")
