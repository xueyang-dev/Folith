"""#897: 「确认已解决」 needs a deliberate second click.

Confirming a finding records a human decision without changing the translation.
The review page made that a single primary-button click, so a stray click could
end a blocking item.  These tests pin the inline two-step guard (button and the
``C`` shortcut) and its reset on timeout / selection change.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import i18n  # noqa: E402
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
