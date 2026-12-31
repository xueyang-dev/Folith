"""Qt 正在逐个通知控件时，暂停 Python 的循环垃圾回收。

切换界面方向、样式表、字体和调色板时，Qt 先记下当时所有的控件，再逐个发通知。通知会进到
Python 代码；如果这时恰好触发循环回收，名单里已经没人引用的控件会被释放，Qt 接着就访问到
野指针，整个进程崩溃。所以这一小段时间里不做循环回收。先取一遍控件列表留住引用不行：
建那份 Python 列表时同样可能触发回收。
"""
from __future__ import annotations

import gc
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def gc_paused() -> Iterator[None]:
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()
