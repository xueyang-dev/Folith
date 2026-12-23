"""#524: review shortcuts have one definition (binding + keycap hint)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QKeySequence  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import components, platform_ui  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


REVIEW_ACTIONS = ("review_next", "review_apply", "review_open",
                  "review_confirm", "review_keep", "review_edit")


def test_binding_and_hint_come_from_one_definition(qapp):
    for action in REVIEW_ACTIONS:
        seq = platform_ui.shortcut(action)
        assert not seq.isEmpty(), action
        text = platform_ui.shortcut_text(action)
        assert text == seq.toString(QKeySequence.SequenceFormat.NativeText)
        cap = components.KeyHint(action)
        assert cap.text() == text
        assert cap.objectName() == "keyHint"


def test_review_panel_uses_platform_ui_for_every_shortcut(qapp):
    source = (ROOT / "folith/qt/review_panel.py").read_text(encoding="utf-8")
    assert 'QKeySequence("N")' not in source
    assert 'QShortcut(platform_ui.shortcut(action), self)' in source
    assert "platform_ui.REVIEW_ACTIONS" in source
    assert "REVIEW_ACTIONS" in (ROOT / "folith/qt/platform_ui.py").read_text(encoding="utf-8")
    # no hand-typed shortcut sentence in the hint
    assert "快捷键：N 下一项" not in source


def test_shortcuts_dialog_derives_review_actions():
    source = (ROOT / "folith/qt/settings_pages.py").read_text(encoding="utf-8")
    assert "platform_ui.REVIEW_ACTIONS" in source
    from folith.qt import settings_pages
    labels = dict(settings_pages.LOCAL_SHORTCUTS)
    for action in REVIEW_ACTIONS:
        assert action in labels


def test_keycaps_come_from_the_same_binding(qapp):
    """The visible keycap text is never a literal from the translated sentence."""
    from folith.qt.review_panel import ReviewPanel

    panel = ReviewPanel()
    buttons = {
        "review_previous": panel.previous_button,
        "review_next": panel.next_button,
        "review_apply": panel.apply_button,
        "review_open": panel.open_button,
        "review_confirm": panel.confirm_button,
        "review_keep": panel.preserve_button,
        "review_edit": panel.edit_button,
    }
    assert panel._action_buttons == buttons
    arrows = {"review_previous", "review_next"}
    for action, button in buttons.items():
        caps = button.findChildren(components.KeyHint)
        assert len(caps) == (0 if action in arrows else 1), action
        for cap in caps:
            assert cap.text() == platform_ui.shortcut_text(action)
    # 两个箭头上没有画键帽的地方：写在悬停提示和辅助描述里。
    for action in arrows:
        assert platform_ui.shortcut_text(action) in buttons[action].accessibleDescription()
        assert platform_ui.shortcut_text(action) in buttons[action].toolTip()


def test_keycaps_are_discoverable_to_mouse_and_accessibility(qapp):
    from PySide6.QtCore import Qt
    from folith.qt.review_panel import ReviewPanel
    panel = ReviewPanel()
    labels = dict(platform_ui.REVIEW_ACTIONS)
    for action, button in panel._action_buttons.items():
        for cap in button.findChildren(components.KeyHint):
            assert not cap.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            assert labels[action] in cap.accessibleName()
            assert platform_ui.shortcut_text(action) in cap.accessibleName()
            assert cap.accessibleDescription() == labels[action]
    name = panel.action_bar.accessibleName()
    for label in labels.values():
        assert label in name
    panel.close()


def test_shortcuts_dialog_labels_are_source_text_not_import_time_translations():
    """C-56 #613: LOCAL_SHORTCUTS stays source text; dialog translates later."""
    from folith.qt import settings_pages

    pairs = dict(settings_pages.LOCAL_SHORTCUTS)
    assert pairs["review_next"] == "审校：下一项"
    assert pairs["review_edit"] == "审校：修改译文"


def test_switch_language_updates_shortcut_dialog_and_hint(qapp):
    """C-56 #613: source text in LOCAL_SHORTCUTS, translated at dialog time."""
    from folith.qt import i18n, settings_pages

    i18n.set_language("en")
    en = i18n.tr(dict(settings_pages.LOCAL_SHORTCUTS)["review_next"])
    i18n.set_language("zh-CN")
    zh = i18n.tr(dict(settings_pages.LOCAL_SHORTCUTS)["review_next"])
    assert en != zh and "Next" in en
    i18n.set_language("zh-CN")


def test_handler_binding_is_by_action_id_not_tuple_order(qapp):
    from folith.qt.review_panel import ReviewPanel

    panel = ReviewPanel()
    handlers = panel._shortcut_handlers
    # The mapping is explicit: each binding clicks its own button, whatever
    # order the footer happens to show them in.
    for action, button in panel._action_buttons.items():
        clicked = []
        button.setEnabled(True)
        button.clicked.connect(lambda _checked=False, seen=clicked: seen.append(True))
        panel._live = {action}
        handlers[action.removeprefix("review_")]()
        assert clicked == [True], action
    panel.close()


def test_runtime_definition_change_updates_binding_and_keycap(qapp, monkeypatch):
    """Mutation check: both the QShortcut and the visible keycap follow platform_ui."""
    from folith.qt.review_panel import ReviewPanel

    monkeypatch.setattr(platform_ui, "shortcut", lambda action: QKeySequence("Z"))
    monkeypatch.setattr(platform_ui, "shortcut_text", lambda action: "Z")
    panel = ReviewPanel()
    try:
        assert all(shortcut.key() == QKeySequence("Z")
                   for shortcut in panel._shortcuts.values())
        caps = panel.action_bar.findChildren(components.KeyHint)
        assert caps and all(cap.text() == "Z" for cap in caps)
    finally:
        panel.close()
