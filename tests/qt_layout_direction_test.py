"""切换界面方向时，Qt 正在逐个通知顶层窗口，这段时间不能做循环垃圾回收。"""
from __future__ import annotations

import gc
import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from folith.qt.layout_direction import (  # noqa: E402
    apply_language_direction, set_layout_direction)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def app():
    app = QApplication.instance() or QApplication([])
    before = app.layoutDirection()
    yield app
    set_layout_direction(app, before)


class _Witness(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[bool] = []

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ApplicationLayoutDirectionChange:
            self.seen.append(gc.isenabled())
        return super().event(event)


def test_nothing_is_collected_while_qt_walks_the_windows(app):
    set_layout_direction(app, Qt.LayoutDirection.LeftToRight)
    witness = _Witness()
    apply_language_direction(app, True)
    assert app.layoutDirection() == Qt.LayoutDirection.RightToLeft
    apply_language_direction(app, False)
    assert app.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert witness.seen == [False, False]
    assert gc.isenabled()


def test_a_collector_that_was_already_off_stays_off(app):
    gc.disable()
    try:
        apply_language_direction(app, True)
        assert not gc.isenabled()
    finally:
        gc.enable()


def test_the_collector_comes_back_after_an_error():
    class Broken:
        def setLayoutDirection(self, _direction) -> None:  # noqa: N802 - Qt naming
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        set_layout_direction(Broken(), Qt.LayoutDirection.LeftToRight)
    assert gc.isenabled()


def test_the_application_direction_is_only_set_through_the_helper():
    call = re.compile(r"\b(\w*app|instance|QApplication\.instance\(\))\.setLayoutDirection\(")
    files = [*(ROOT / "folith").rglob("*.py"), *(ROOT / "tests").glob("*.py")]
    direct = [path.name for path in files if call.search(path.read_text(encoding="utf-8"))]
    assert direct == ["layout_direction.py"]
