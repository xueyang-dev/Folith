"""Every drop-down list shows its longest choice in full, however narrow the box is."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QHBoxLayout, QStyleFactory, QWidget)

from folith.qt import adapter, combo_popup, dialogs, i18n, style  # noqa: E402
from folith.qt.library_controls import TextPicker  # noqa: E402
from folith.qt.setting_rows import RowPicker  # noqa: E402
from folith.qt.setup_panel import TaskSetupPanel  # noqa: E402
from folith.qt.workers import TaskRunner  # noqa: E402

#: The check mark column of the macOS list, the widest of the supported styles.
CHECK_COLUMN = 28


@pytest.fixture(autouse=True)
def _isolate_qt_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))


@pytest.fixture(params=["Fusion", "macOS"])
def app(request):
    if request.param not in QStyleFactory.keys():
        pytest.skip(f"{request.param} style is not available here")
    instance = QApplication.instance() or QApplication([])
    before = instance.style().objectName()
    instance.setStyle(request.param)
    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance
    instance.setStyle(before)
    style.apply_theme(instance, "light")


def _problems(app, combo: QComboBox) -> list[str]:
    combo.showPopup()
    app.processEvents()
    view = combo.view()
    viewport = view.viewport()
    longest = max(range(combo.count()), key=lambda row: len(combo.itemText(row).encode()))
    need = view.fontMetrics().horizontalAdvance(combo.itemText(longest)) + CHECK_COLUMN
    found = []
    if viewport.width() < min(need, combo_popup.MAX_WIDTH - CHECK_COLUMN):
        found.append(f"{combo.accessibleName()!r}: {viewport.width()} < {need} "
                     f"for {combo.itemText(longest)!r}")
    shown = min(combo.count(), combo.maxVisibleItems())
    rows = sum(view.sizeHintForIndex(combo.model().index(row, combo.modelColumn())).height()
               for row in range(shown))
    if viewport.height() < min(rows, combo.screen().availableGeometry().height() // 2 - 20):
        found.append(f"{combo.accessibleName()!r}: height {viewport.height()} < {rows}")
    combo.hidePopup()
    app.processEvents()
    return found


@pytest.mark.parametrize("cls", (RowPicker, TextPicker, style.ComboBox))
def test_list_is_wide_enough_for_the_longest_choice(app, cls):
    host = QWidget()
    line = QHBoxLayout(host)
    line.addStretch(1)
    combo = cls()
    combo.addItems(["Workbench", "OK", "A much longer choice than the current one"])
    combo.setCurrentIndex(1)
    combo.setMaximumWidth(60)
    line.addWidget(combo)
    host.resize(700, 120)
    host.show()
    app.processEvents()
    try:
        assert _problems(app, combo) == []
        combo.addItem("An even longer choice that was added after the first opening")
        assert _problems(app, combo) == []
    finally:
        host.close()


def test_right_aligned_picker_opens_inside_its_window(app):
    host = QWidget()
    line = QHBoxLayout(host)
    line.addStretch(1)
    combo = RowPicker()
    combo.addItems(["A long choice that needs room", "OK"])
    combo.setCurrentIndex(1)
    line.addWidget(combo)
    host.resize(600, 120)
    host.show()
    app.processEvents()
    try:
        combo.showPopup()
        app.processEvents()
        popup = combo.view().window()
        assert popup.geometry().right() == combo.mapToGlobal(QPoint(combo.width() - 1, 0)).x()
        combo.hidePopup()
    finally:
        host.close()


@pytest.mark.parametrize("language", ("zh-CN", "en", "de", "ar"))
def test_settings_and_prepare_lists_are_never_cut(app, language):
    before = i18n.language()
    i18n.set_language(language)
    config = adapter.EngineConfig(target_lang="简体中文", provider="OpenAI", model="m", api_key="k")
    dialog, panel = dialogs.EngineDialog(config, TaskRunner()), TaskSetupPanel()
    try:
        panel.set_choices(adapter.setup_choices())
        panel.load({"filename": "book.docx", "is_docx": True})
        panel.resize(1160, 820)
        found, seen = [], 0
        dialog.show()
        for page in ("general", "models", "defaults", "reading", "storage", "about", "vision"):
            dialog.show_page(page)
            app.processEvents()
            for combo in dialog.findChildren(QComboBox):
                if combo.isVisible() and combo.isEnabled() and combo.count():
                    seen += 1
                    found += _problems(app, combo)
        assert seen >= 6, "the settings pages were not laid out"
        panel.show()
        app.processEvents()
        for combo in panel.findChildren(QComboBox):
            if combo.isEnabled() and combo.count():
                seen += 1
                found += _problems(app, combo)
        assert seen >= 14
        assert found == []
    finally:
        panel.close()
        dialog.close()
        i18n.set_language(before)


def test_every_drop_down_uses_the_shared_box():
    """A bare ``QComboBox`` has neither the arrow nor the fitted list."""
    bare = [f"{path.relative_to(ROOT)}:{number}"
            for path in sorted((ROOT / "folith" / "qt").rglob("*.py"))
            for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if re.search(r"(?<![\w.])QComboBox\(", text) and "class ComboBox" not in text]
    assert bare == []


def test_a_box_without_choices_opens_quietly(app):
    combo = style.ComboBox()
    combo_popup.fit(combo)
    assert combo.view().minimumWidth() == 0
    assert combo.layoutDirection() in (Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft)
