"""Safe application/widget layout-direction switching (OC-400 item 14).

Qt iterates a snapshot of top-level windows while delivering
``ApplicationLayoutDirectionChange``.  If a Python-triggered cyclic garbage
collection runs during that dispatch, an unreferenced leftover top-level
window can be destroyed and Qt continues with a dangling pointer (segfault).
Keeping the Python top-level wrappers alive for the duration of the call
prevents that use-after-free on both macOS and Windows.
"""
from __future__ import annotations


def set_layout_direction(target, direction):
    """Set ``direction`` on an app/widget while pinning top-level widgets."""
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    app = QApplication.instance()
    keep = list(app.topLevelWidgets()) if app is not None else []
    try:
        return target.setLayoutDirection(direction)
    finally:
        # Release only after Qt has finished notifying every top-level window.
        del keep
