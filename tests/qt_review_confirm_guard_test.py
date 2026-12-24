"""#897: 「确认已解决」 needs a deliberate second click.

Confirming a finding records a human decision without changing the translation.
The review page made that a single primary-button click, so a stray click could
end a blocking item.  These tests pin the inline two-step guard (button and the
``C`` shortcut) and its reset on timeout / selection change.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import i18n  # noqa: E402
from folith.qt import review_panel as review_panel_module  # noqa: E402
from folith.qt.review_panel import ReviewPanel  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _view(*items):
    return {"queue_items": list(items),
            "filter_counts": {"all": len(items), "pending": len(items)},
            "readiness": {"label": "待审校", "detail": "有未处理项"}}


def _item(item_id="finding:a", finding_id="a", **overrides):
    base = {"id": item_id, "kind": "finding", "filter_group": "pending",
            "priority": 2, "segment_index": 0, "finding_id": finding_id,
            "core_finding": False, "requires_human_confirmation": False,
            "decidable": True, "severity": "blocking", "severity_label": "必须处理",
            "title": "第 1 段 · x", "summary": "问题", "suggested_target": "",
            "finding_type": "check"}
    base.update(overrides)
    return base


def _resolve_calls(panel):
    calls = []
    panel.resolveRequested.connect(
        lambda ids, action, note: calls.append((list(ids), action, note)))
    return calls


def test_the_button_needs_a_second_click(app):
    panel = ReviewPanel()
    panel.apply(_view(_item()))
    calls = _resolve_calls(panel)
    try:
        original = panel.confirm_button.text()
        panel.confirm_button.click()
        assert calls == [], "one click must not record the decision"
        assert panel.confirm_button.text() == i18n.tr("再次确认已解决")
        assert "不修改译文" in panel.hint.text()
        panel.confirm_button.click()
        assert calls == [(["a"], "human_fixed", "")]
        assert panel.confirm_button.text() == original
    finally:
        panel.deleteLater()
        app.processEvents()


def test_the_confirm_shortcut_uses_the_same_guard(app):
    panel = ReviewPanel()
    panel.apply(_view(_item()))
    calls = _resolve_calls(panel)
    try:
        handlers = panel.shortcut_handlers()
        handlers["confirm"]()
        assert calls == []
        handlers["confirm"]()
        assert calls == [(["a"], "human_fixed", "")]
    finally:
        panel.deleteLater()
        app.processEvents()


def test_the_arm_expires_and_does_not_leak_to_the_next_click(app):
    panel = ReviewPanel()
    panel.apply(_view(_item()))
    calls = _resolve_calls(panel)
    try:
        panel.confirm_button.click()
        panel._confirm_timer.stop()
        panel._reset_confirm_arm()
        assert panel.confirm_button.text() == i18n.tr("确认已解决")
        panel.confirm_button.click()
        assert calls == [], "the previous first click must not count after expiry"
    finally:
        panel.deleteLater()
        app.processEvents()


def test_moving_to_another_item_resets_the_arm(app):
    panel = ReviewPanel()
    panel.apply(_view(_item(), _item(item_id="finding:b", finding_id="b",
                                     segment_index=1)))
    calls = _resolve_calls(panel)
    try:
        panel.select_item_id("finding:a")
        panel.confirm_button.click()
        panel.select_item_id("finding:b")
        assert panel.confirm_button.text() == i18n.tr("确认已解决")
        panel.confirm_button.click()
        assert calls == [], "the second item only arms"
        panel.confirm_button.click()
        assert calls == [(["b"], "human_fixed", "")]
    finally:
        panel.deleteLater()
        app.processEvents()


def test_confirm_exists_remains_a_single_deliberate_click(app):
    panel = ReviewPanel()
    panel.apply(_view(_item(requires_human_confirmation=True)))
    calls = _resolve_calls(panel)
    try:
        panel.open_button.click()
        assert calls == [(["a"], "confirmed_open", "")]
    finally:
        panel.deleteLater()
        app.processEvents()


def test_the_guard_updates_accessible_copy_and_announces(app, monkeypatch):
    panel = ReviewPanel()
    panel.apply(_view(_item()))
    calls = _resolve_calls(panel)
    announcements = []
    monkeypatch.setattr(panel, "_announce_confirm", announcements.append)
    try:
        panel.confirm_button.click()
        assert calls == []
        assert "再点一次" in panel.confirm_button.accessibleDescription()
        assert "再点一次" in panel.hint.accessibleName()
        assert "再点一次" in panel.hint.accessibleDescription()
        assert announcements and "再点一次" in announcements[-1]
        panel._reset_confirm_arm()
        assert "再点一次" not in panel.confirm_button.accessibleDescription()
        assert panel.hint.accessibleName() == ""
        assert panel.hint.accessibleDescription() == ""
    finally:
        panel.deleteLater()
        app.processEvents()


def test_the_announcement_falls_back_when_qt_has_no_event(app, monkeypatch):
    panel = ReviewPanel()
    panel.apply(_view(_item()))
    calls = _resolve_calls(panel)
    monkeypatch.setattr(review_panel_module, "QAccessible", None)
    monkeypatch.setattr(review_panel_module, "QAccessibleAnnouncementEvent", None)
    try:
        panel.confirm_button.click()
        assert calls == []
        assert "再点一次" in panel.confirm_button.accessibleDescription()
        panel.confirm_button.click()
        assert calls == [(["a"], "human_fixed", "")]
    finally:
        panel.deleteLater()
        app.processEvents()


def test_the_real_timer_expires_and_does_not_leak(app):
    panel = ReviewPanel()
    panel.apply(_view(_item()))
    calls = _resolve_calls(panel)
    try:
        panel._confirm_timer.setInterval(20)
        panel.confirm_button.click()
        assert panel._confirm_armed_id == "finding:a"
        assert panel._confirm_timer.isActive()
        deadline = time.monotonic() + 2.0
        while panel._confirm_armed_id is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        assert panel._confirm_armed_id is None
        assert panel.confirm_button.text() == i18n.tr("确认已解决")
        panel.confirm_button.click()
        assert calls == [], "the first click must not count after the timer fired"
    finally:
        panel.deleteLater()
        app.processEvents()


def test_a_refresh_disarms_and_requires_two_new_clicks(app):
    panel = ReviewPanel()
    panel.apply(_view(_item()))
    calls = _resolve_calls(panel)
    try:
        panel.confirm_button.click()
        assert panel._confirm_armed_id is not None
        panel.apply(_view(_item()))
        assert panel._confirm_armed_id is None
        assert panel.confirm_button.text() == i18n.tr("确认已解决")
        panel.confirm_button.click()
        assert calls == [], "refresh must not leave the old first click armed"
        panel.confirm_button.click()
        assert calls == [(["a"], "human_fixed", "")]
    finally:
        panel.deleteLater()
        app.processEvents()


def test_another_action_disarms_the_confirm(app):
    panel = ReviewPanel()
    panel.apply(_view(_item()))
    calls = _resolve_calls(panel)
    try:
        panel.confirm_button.click()
        panel._emit_apply()
        assert panel._confirm_armed_id is None
        panel.confirm_button.click()
        assert calls == [], "apply/edit/review must not leave the confirm armed"
    finally:
        panel.deleteLater()
        app.processEvents()


def test_an_item_without_an_id_never_arms_or_records(app):
    panel = ReviewPanel()
    panel.apply(_view(_item(id="")))
    calls = _resolve_calls(panel)
    try:
        panel.confirm_button.click()
        panel.confirm_button.click()
        assert calls == []
    finally:
        panel.deleteLater()
        app.processEvents()


def test_term_card_second_confirm_warns_using_all_pending_segments(app):
    item = _item(
        id="finding:term-card", finding_id="stale-0", segment_index=0,
        term_card=True, term_source="Lycidas", term_target="利西达斯",
        term_previous_target="吕西达斯", term_segment_total=120,
        term_not_using_target_total=120,
        term_segments=[{"index": 0, "number": 1, "source": "Lycidas.",
                        "target": "吕西达斯。", "uses_frozen": False}],
        finding_ids=[f"stale-{index}" for index in range(3)],
    )
    panel = ReviewPanel()
    panel.apply(_view(item))
    calls = _resolve_calls(panel)
    try:
        panel.confirm_button.click()
        assert calls == []
        expected = i18n.tr(
            "还有 {v0} 段没有使用新译名，确认后不会修改译文", v0=120)
        assert panel.hint.text() == expected
        panel.confirm_button.click()
        assert calls == [
            ([f"stale-{index}" for index in range(3)], "human_fixed", "")]
    finally:
        panel.deleteLater()
        app.processEvents()
