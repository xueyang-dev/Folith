"""#524 remainder: app-wide shortcut keycaps use one shared definition."""
from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QAction, QKeySequence  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMenuBar  # noqa: E402

from folith.qt import components, onboarding, platform_ui, style  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    style.apply_theme(app, "light")
    return app


def test_core_keycap_api_and_inline_html(qapp):
    cap = components.KeyHint("search")
    assert cap.objectName() == "keyHint"
    assert cap.text() == platform_ui.shortcut_text("search")
    assert components.key_hint_text("search") == platform_ui.shortcut_text("search")
    seq_cap = components.KeyHint(QKeySequence("Ctrl+Return"), "保存并下一段")
    assert seq_cap.text() == QKeySequence("Ctrl+Return").toString(
        QKeySequence.SequenceFormat.NativeText)
    html = components.KeyHint.html("search")
    assert platform_ui.shortcut_text("search") in html and "<span" in html
    marker = components.KEYCAP_MARKER
    rich = components.keycap_text(f"按 {marker} 搜索", "search")
    assert platform_ui.shortcut_text("search") in rich and "<span" in rich


def test_keycap_button_keeps_click_target_and_inline_position(qapp):
    button = components.KeyHintButton("保存", "save")
    assert isinstance(button.key_hint, components.KeyHint)
    assert button.key_hint.text() == platform_ui.shortcut_text("save")
    assert button.sizeHint().width() > style.ElideButton("保存").sizeHint().width()
    clicked: list[bool] = []
    button.clicked.connect(lambda: clicked.append(True))
    button.resize(button.sizeHint())
    button.show()
    qapp.processEvents()
    try:
        assert button.rect().contains(button.key_hint.geometry())
        QTest.mouseClick(button.key_hint, Qt.MouseButton.LeftButton,
                         pos=QPoint(1, 1))
        qapp.processEvents()
        assert clicked == [True], "keycap inside the button stays clickable"
    finally:
        button.close()
        button.deleteLater()
        qapp.processEvents()


def test_workbench_save_buttons_and_tooltips_use_keycaps(qapp):
    from folith.qt import views

    view = views.WorkbenchView()
    try:
        assert isinstance(view.save_next_button.key_hint, components.KeyHint)
        assert isinstance(view.submit_button.key_hint, components.KeyHint)
        assert view.save_next_button.key_hint.text() == platform_ui.shortcut_text("save_next")
        assert view.submit_button.key_hint.text() == platform_ui.shortcut_text("save")
        for tooltip, action in (
                (view.save_next_button.toolTip(), "save_next"),
                (view.submit_button.toolTip(), "save"),
                (view.concordance_button.toolTip(), "concordance"),
                (view.outline_button.toolTip(), "outline")):
            assert "<span" in tooltip
            assert platform_ui.shortcut_text(action) in tooltip
        assert view.inline_editor.hint_label.isHidden(), \
            "the old literal shortcut sentence must not stay visible next to keycaps"
    finally:
        view.close()
        view.deleteLater()
        qapp.processEvents()


def test_shortcuts_dialog_renders_key_column_with_keycaps(qapp):
    from folith.qt.settings_pages import ShortcutsDialog, menu_shortcuts

    bar = QMenuBar()
    menu = bar.addMenu("文件")
    action = QAction("设置…", bar)
    sequence = QKeySequence("Ctrl+,")
    action.setShortcut(sequence)
    menu.addAction(action)
    dialog = ShortcutsDialog(bar)
    try:
        keys = [dialog.table.cellWidget(row, 2)
                for row in range(dialog.table.rowCount())]
        assert keys and all(isinstance(cap, components.KeyHint) for cap in keys)
        assert keys[0].text() == sequence.toString(QKeySequence.SequenceFormat.NativeText)
        local_actions = [action for action, _text in
                         __import__("folith.qt.settings_pages", fromlist=["LOCAL_SHORTCUTS"]).LOCAL_SHORTCUTS]
        local_texts = {cap.text() for cap in keys[1:]}
        for item in local_actions:
            assert components.key_hint_text(item) in local_texts
        assert len(dialog.rows) == len(menu_shortcuts(bar)) + len(local_actions)
    finally:
        dialog.deleteLater()
        qapp.processEvents()


def test_onboarding_text_renders_inline_keycap_and_follows_platform_ui(
        qapp, monkeypatch):
    dialog = onboarding.WhatsNewDialog("1.0")
    try:
        bodies = [label for label in dialog.findChildren(QLabel)
                  if label.textFormat() == Qt.TextFormat.RichText]
        assert any(components.KeyHint.html("source") in label.text()
                   for label in bodies), "the What's New shortcut must be a keycap"
        assert any(platform_ui.shortcut_text("source") in label.text()
                   for label in bodies)
    finally:
        dialog.deleteLater()
        qapp.processEvents()

    monkeypatch.setattr(platform_ui, "shortcut_text", lambda action: "Z")
    mutated = onboarding.WhatsNewDialog("1.0")
    try:
        bodies = [label for label in mutated.findChildren(QLabel)
                  if label.textFormat() == Qt.TextFormat.RichText]
        assert any("<span" in label.text() and "Z" in label.text()
                   for label in bodies)
    finally:
        mutated.deleteLater()
        qapp.processEvents()


def test_ui_files_do_not_build_shortcut_hints_from_shortcut_text_directly():
    """Every hint goes through components.KeyHint/key_hint_text/KeyHint.html."""
    allowed = {"platform_ui.py", "components.py"}
    offenders = []
    for path in sorted((ROOT / "folith" / "qt").rglob("*.py")):
        if path.name in allowed:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == "shortcut_text":
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not offenders, (
        "UI code must render shortcut hints through components.KeyHint/KeyHint.html "
        "instead of calling platform_ui.shortcut_text directly:\n  " + "\n  ".join(offenders))
