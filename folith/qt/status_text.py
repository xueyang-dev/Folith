"""Small, Qt-free-ish status copy helpers shared by the workbench views."""
from __future__ import annotations

import re

from . import i18n


def stalled_minutes(elapsed: float) -> int:
    """Minutes shown for a stall, stable at the exact minute boundary."""
    return max(2, int(round(max(0.0, elapsed) / 60)))


def start_button_label(state: dict | None) -> str:
    """Localized label for the workbench's start/resume button."""
    return i18n.tr("继续翻译" if (state or {}).get("p1_done") else "开始翻译")


def start_button_short(state: dict | None) -> str:
    """窄窗里的短说法；完整的一句见 :func:`start_button_label`。"""
    return i18n.tr("继续") if (state or {}).get("p1_done") else i18n.tr("开始")


def short_review_label(label: str) -> str:
    """审校投影推荐的动作（中文原文，带数量）→ 窄窗里的短说法；认不出的返回空。"""
    found = re.search(r"\d+", str(label or ""))
    if found is None:
        return ""
    text, number = str(label), found.group()
    if text.startswith("重试失败的"):
        return i18n.tr("重试（{v0}）", v0=number)
    if text.startswith("重新审校"):
        return i18n.tr("重新审校（{v0}）", v0=number)
    if text.startswith("继续处理"):
        return i18n.tr("处理（{v0}）", v0=number)
    if text.startswith("审校尚未完成的"):
        return i18n.tr("审校（{v0}）", v0=number)
    if text.startswith("检查"):
        return i18n.tr("检查（{v0}）", v0=number)
    return ""
