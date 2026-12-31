"""切换整个应用的界面方向（阿拉伯语从右到左）；为什么要暂停回收见 :mod:`folith.qt.gc_pause`。"""
from __future__ import annotations

from PySide6.QtCore import Qt

from .gc_pause import gc_paused


def set_layout_direction(app, direction: Qt.LayoutDirection) -> None:
    with gc_paused():
        app.setLayoutDirection(direction)


def apply_language_direction(app, rtl: bool) -> None:
    set_layout_direction(app, Qt.LayoutDirection.RightToLeft if rtl
                         else Qt.LayoutDirection.LeftToRight)
