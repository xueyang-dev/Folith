"""切换主题、阅读字体时，Qt 正在逐个通知控件，这段时间不能做循环垃圾回收。"""
from __future__ import annotations

import gc
import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

from folith.qt import style  # noqa: E402
from folith.qt.gc_pause import gc_paused  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WATCHED = {QEvent.Type.StyleChange, QEvent.Type.FontChange, QEvent.Type.PaletteChange,
           QEvent.Type.ApplicationFontChange, QEvent.Type.ApplicationPaletteChange}


@pytest.fixture()
def app():
    app = QApplication.instance() or QApplication([])
    before, sheet, font, palette = style.current_theme(), app.styleSheet(), app.font(), app.palette()
    yield app
    style.set_current_theme(before)
    with gc_paused():
        app.setStyleSheet(sheet)
        app.setFont(font)
        app.setPalette(palette)


class _Collector(QWidget):
    """Runs a collection whenever Qt lets one happen, as Python itself may."""

    seen: list[bool] = []

    def event(self, event) -> bool:
        if event.type() in WATCHED:
            self.seen.append(gc.isenabled())
            if gc.isenabled():
                gc.collect()
        return super().event(event)


def _garbage(count: int) -> None:
    """Windows that only a cyclic collection can free."""
    for _ in range(count):
        window = _Collector()
        QVBoxLayout(window).addWidget(QWidget())
        window.itself = window
        window.ensurePolished()


def test_a_theme_switch_survives_unreferenced_windows(app):
    style.apply_theme(app, "light")
    _Collector.seen.clear()
    for theme in ("dark", "light", "dark"):
        with gc_paused():
            _garbage(20)
            keep = _Collector()
            keep.ensurePolished()
        style.apply_theme(app, theme)
    style.apply_reading_font(app)
    assert _Collector.seen and not any(_Collector.seen)
    assert gc.isenabled()


def test_every_application_wide_style_change_pauses_the_collector():
    call = re.compile(r"^\s*(?:\w*app|instance|QApplication\.instance\(\))"
                      r"\.set(?:StyleSheet|Font|Palette|Style)\(")
    unguarded = []
    for path in (ROOT / "folith").rglob("*.py"):
        lines = path.read_text(encoding="utf-8").splitlines()
        unguarded += [f"{path.name}:{index + 1}" for index, line in enumerate(lines)
                      if call.match(line) and lines[index - 1].strip() != "with gc_paused():"]
    assert unguarded == []
