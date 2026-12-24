"""切换整个应用的界面方向（阿拉伯语从右到左）。

Qt 切换方向时先记下当时所有的顶层窗口，再逐个发通知。通知会进到 Python 代码；如果这时
恰好触发循环垃圾回收，名单里已经没人引用的窗口会被释放，Qt 接着就访问到野指针，整个进程
崩溃。所以这一小段时间里不做循环回收。先取一遍 ``topLevelWidgets()`` 留住引用不行：
建那份 Python 列表时同样可能触发回收。
"""
from __future__ import annotations

import gc

from PySide6.QtCore import Qt


def set_layout_direction(app, direction: Qt.LayoutDirection) -> None:
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        app.setLayoutDirection(direction)
    finally:
        if was_enabled:
            gc.enable()


def apply_language_direction(app, rtl: bool) -> None:
    set_layout_direction(app, Qt.LayoutDirection.RightToLeft if rtl
                         else Qt.LayoutDirection.LeftToRight)
