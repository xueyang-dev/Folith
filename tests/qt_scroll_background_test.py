"""滚动区的底色来自 Folith 的主题，不来自系统外观。

``QScrollArea`` 的视口默认自己填底色，取的是建窗口那一刻的平台调色板：系统深色、界面浅色时，
「风格指南」整页发黑、字看不清（0.9.2）。这里把平台调色板换成一种主题里没有的颜色，
再看整个主窗口里还有没有谁用它填底。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_QT_NONINTERACTIVE", "1")

pytest.importorskip("PySide6")

def _path(widget) -> str:
    names = []
    while widget is not None and len(names) < 6:
        names.append(f"{type(widget).__name__}#{widget.objectName()}")
        widget = widget.parentWidget()
    return " < ".join(names)


def _foreign_fills(root, platform_color: str) -> list:
    """还在用平台底色填自己的滚动区视口和内容。"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QScrollArea

    found = []
    for area in root.findChildren(QScrollArea):
        for widget in (area.viewport(), area.widget()):
            if widget is None or not widget.autoFillBackground():
                continue
            if widget.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent):
                continue        # 自己把整块底色画满
            color = widget.palette().color(widget.backgroundRole())
            if color.alpha() == 255 and color.name() == platform_color:
                found.append(_path(widget))
    return found


@pytest.fixture()
def window(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    for name in ("FOLITH_OUTPUT_DIR", "FOLITH_DESKTOP_DATA_DIR", "FOLITH_DESKTOP_LOG_DIR",
                 "FOLITH_QT_SETTINGS_DIR"):
        folder = tmp_path / name.lower()
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    monkeypatch.setenv("FOLITH_SKIP_ONBOARDING", "1")
    app = QApplication.instance() or QApplication([])
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "folith_output_dir", raising=False)
    from folith.desktop import paths
    from folith.qt import adapter
    from folith.qt.window import MainWindow

    window = MainWindow(adapter.EngineConfig(), paths.resolve_paths(), None)
    window.show()
    app.processEvents()
    yield window
    window.close()
    app.processEvents()


def test_scroll_areas_do_not_paint_the_system_background(window):
    from PySide6.QtWidgets import QApplication

    platform = QApplication.style().standardPalette().window().color().name()
    assert platform != QApplication.palette().window().color().name()
    assert _foreign_fills(window, platform) == []


def test_style_guide_viewport_leaves_the_background_to_the_page(window):
    from PySide6.QtWidgets import QScrollArea

    area = window.projects.page_style.findChild(QScrollArea)
    assert not area.viewport().autoFillBackground()
