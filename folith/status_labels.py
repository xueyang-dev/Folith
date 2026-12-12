"""Task-status label overrides shared by the Qt voice and the read model.

This module is Qt-free on purpose: ``folith.application.read_models`` cannot
import ``folith.qt`` (the application layer is checked for Qt imports), while
the task card and workbench must apply exactly the same snapshot/divergence
override to a canonical status label.
"""
from __future__ import annotations

from typing import Any


def snapshot_status_label(summary_label: str, snapshot_version: Any = None,
                          snapshot_current: bool = False,
                          diverged: bool = False) -> str:
    """Apply the task-list snapshot/divergence override to a status label."""
    if snapshot_version is None or str(snapshot_version).strip() == "":
        return str(summary_label or "")
    version = str(snapshot_version).strip()
    if diverged:
        return f"工作版本已偏离冻结交付 v{version}"
    if snapshot_current:
        return f"已冻结交付 v{version}"
    return str(summary_label or "")
