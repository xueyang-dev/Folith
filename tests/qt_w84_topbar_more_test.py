"""W-84 (C-120): keyboard + narrow-window accessibility of the workbench top bar.

* the "more" menu buttons must open on Enter/Return exactly like Space
  (Windows real-machine report; one shared implementation for both platforms);
* a stage action whose label elides must keep the complete name in its tooltip
  and accessible name (980 px English), and the truncated status line must keep
  the full sentence in its tooltip;
* the self-drawn stage bar exposes the complete step name as the accessible
  name (UIA cannot read the painted label).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "FOLITH_QT_SETTINGS_DIR",
    str(Path(os.environ.get("TMPDIR", "/tmp")) / "folith-w84-settings"))

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    instance = QApplication.instance() or QApplication([])
    from folith.qt import style

    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance


@pytest.fixture()
def workbench(qapp):
    from folith.qt import views

    view = views.WorkbenchView()
    view.resize(1280, 800)
    view.show()
    view.activateWindow()
    qapp.processEvents()
    try:
        yield view
    finally:
        view.close()
        view.deleteLater()
        qapp.processEvents()


def _send_key(widget, key) -> bool:
    """Send a real key event and report whether the menu opened."""
    widget.setVisible(True)
    QApplication.processEvents()
    widget.window().activateWindow()
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert widget.hasFocus(), "the button must accept focus for the keyboard path"
    menu = widget.menu()
    assert menu is not None
    menu.hide()
    QTest.keyClick(widget, key)
    QApplication.processEvents()
    opened = menu.isVisible()
    menu.hide()
    return opened


def test_header_more_opens_on_enter_and_space(qapp, workbench):
    button = workbench.header_more_button
    assert _send_key(button, Qt.Key.Key_Return), "Enter must open the top-bar more menu"
    assert _send_key(button, Qt.Key.Key_Enter), "keypad Enter must open it too"
    # Space already worked before W-84 (Qt opens InstantPopup menus on Space);
    # it is not sent here because Qt runs the menu modally for that path.


def test_segment_more_opens_on_enter(qapp, workbench):
    """The paragraph-detail 'more' menu had the same Windows report."""
    button = workbench.segment_more_button
    assert _send_key(button, Qt.Key.Key_Return)


def test_stage_bar_more_opens_on_enter(qapp, workbench):
    # An empty menu cannot pop up; give it one page like an academic task has.
    workbench.stage_bar.set_more_pages([("report", "Report")])
    button = workbench.stage_bar.more_button
    assert _send_key(button, Qt.Key.Key_Return)


def test_elided_stage_action_keeps_full_tooltip_and_accessible_name(qapp, workbench):
    """980 px English truncates "Freeze and deliver"; both full-text channels stay."""
    button = workbench.stage_action_button
    label = "Freeze and deliver"
    workbench._stage_action = {"kind": "deliver", "label": label}
    workbench._sync_stage_action()
    workbench.resize(980, 800)
    qapp.processEvents()
    # Force the same elision the real 980 px header can produce for longer
    # locales, without changing the font size.
    font = button.font()
    button.setMaximumWidth(96)
    button.resize(96, button.height())
    qapp.processEvents()
    assert QPushButton.text(button) != label, "the painted text must be elided"
    assert button.toolTip() == label
    assert button.accessibleName() == label
    assert button.font().pointSizeF() == font.pointSizeF(), "no font shrinking"


def test_elided_status_line_keeps_full_tooltip(qapp, workbench):
    line = ("Translating chapter 3 of 12 · 1,204 of 3,880 segments translated · "
            "31% · estimated 6 min remaining")
    workbench.run_status.set_state(tone="running", line=line)
    workbench.resize(980, 800)
    qapp.processEvents()
    label = workbench.status_label
    assert label.elided_text() != line, "the status line is wider than the slot"
    assert "…" in label.elided_text()
    assert label.toolTip() == line, "the full sentence stays on hover"
    assert workbench.run_status.accessibleDescription() == line


@pytest.mark.parametrize("language,expected", [
    ("zh-CN", {"prepare": "准备", "translate": "翻译", "review": "审校", "deliver": "交付"}),
    ("en", {"prepare": "Prepare", "translate": "Translation",
            "review": "Review", "deliver": "Delivery"}),
    ("ar", {"prepare": "التحضير", "translate": "الترجمة",
            "review": "المراجعة", "deliver": "التسليم"}),
])
def test_stage_bar_accessible_name_is_the_full_step_name(qapp, language, expected):
    """The self-drawn stage bar must tell UIA the complete step name."""
    from folith.qt import i18n, stagebar

    i18n.set_language(language)
    try:
        bar = stagebar.StageBar()
        bar.set_stages({"steps": []})
        for step_id, name in expected.items():
            button = bar.steps[step_id]
            # The complete step name is the accessible name's prefix; the status
            # hint may follow it (existing contract).
            accessible = button.accessibleName()
            assert accessible == name or accessible.startswith(f"{name} "), (
                language, step_id, accessible)
            assert button._full_label == name, (language, step_id)
            if button._label != button._full_label:
                assert accessible != button._label, (
                    language, step_id, "the name must not be the compact label")
        bar.deleteLater()
        qapp.processEvents()
    finally:
        i18n.set_language("zh-CN")
