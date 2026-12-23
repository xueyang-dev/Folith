"""#767 · the review page spends its space on the work, not on repetition.

Four separate wastes, all measured through the real panel:

* the right-hand evidence rail took ~25% of the window to print the same segment
  count the item title already carries (0.9.0: one row under the text, with its
  count, and no row at all when there is nothing to show);
* the top area said "not enabled" three times;
* every queue row inside a group started with the group's own name, pushing the
  useful line out to an ellipsis;
* the footer advertised A/O/C/K/E on a 译名冲突 item, where none of them does
  anything (0.9.0: the keycap sits inside its own button, so a button that is
  not there cannot advertise a key).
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

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import i18n, platform_ui, style  # noqa: E402
from folith.qt.review_panel import ReviewPanel  # noqa: E402


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    style.apply_theme(app, "light")
    return app


@pytest.fixture(autouse=True)
def _zh(qt_app):
    i18n.set_language("zh-CN")
    yield
    i18n.set_language("zh-CN")


def _conflict_item(**overrides):
    base = {
        "id": "conflict:1", "kind": "entity_conflict", "filter_group": "suggested",
        "priority": 5, "segment_index": 3, "segment_number": 4, "finding_id": "c1",
        "severity": "actionable", "severity_label": "建议检查",
        "category": "terminology", "identity_detail": "Nora",
        "title": "第 4 段 · 译名不一致：Nora（8 处）",
        "summary": "同一个专名在不同段落的译法不一致。",
        "reason": "译名漂移", "explanation": "同一个专名出现了多种译法。",
        "recommendation": "确认统一译名。", "source": "Nora opened the door.",
        "target": "诺拉推开了门。", "entity_source": "Nora",
        "term_segment_total": 8,
    }
    base.update(overrides)
    return base


def _finding_item(**overrides):
    base = {
        "id": "finding:a", "kind": "finding", "filter_group": "suggested",
        "priority": 4, "segment_index": 3, "segment_number": 4, "finding_id": "a",
        "core_finding": True, "requires_human_confirmation": True, "decidable": True,
        "severity": "actionable", "severity_label": "建议检查", "category": "style",
        "identity_detail": "标题", "title": "第 4 段 · 标题",
        "summary": "这句话可以更自然一些。", "reason": "语气不一致",
        "explanation": "说明", "recommendation": "建议改写。",
        "source": "A source sentence.", "target": "一段译文。",
        "suggested_target": "更自然的译文。", "finding_type": "check",
    }
    base.update(overrides)
    return base


ENTITIES = [{"source": "Nora", "preferred_target": "诺拉",
             "occurrences": [{"index": index, "variants": ["诺拉", "娜拉"]}
                             for index in range(3)],
             "observed_targets": ["诺拉", "娜拉"]}]


def _panel(items, *, entities=None, triage_on=False, width=1280, height=900):
    app = QApplication.instance()
    panel = ReviewPanel()
    panel.resize(width, height)
    panel.apply({
        "queue_items": list(items),
        "entities": list(entities or []),
        "qa_triage_enabled": bool(triage_on),
        # No explicit group_counts: let the panel derive the buckets from the
        # items, exactly as it does for a real projection (the counts decide
        # which groups open on the first paint).
        "filter_counts": {"all": len(items), "suggested": len(items)},
        "readiness": {"label": "", "detail": ""},
    })
    panel.show()
    for _ in range(4):
        app.processEvents()
    return panel


def _select(panel, item):
    for row in range(panel.list.count()):
        entry = panel.list.item(row)
        if entry.data(Qt.ItemDataRole.UserRole) == item.get("id"):
            panel.list.setCurrentRow(row)
            QApplication.processEvents()
            return
    raise AssertionError(f"队列里找不到 {item.get('id')}")


# ------------------------------------------------- 1 · the evidence row -------

def test_an_item_without_evidence_has_no_evidence_row():
    panel = _panel([_finding_item()])
    try:
        assert not panel.evidence_toggle.isVisible()
        assert not panel.evidence_area.isVisible()
    finally:
        panel.close()


def test_recorded_decisions_are_counted_on_the_row():
    panel = _panel([_finding_item(decision_label="确认已解决")])
    try:
        assert panel.evidence_toggle.isVisible()
        assert "1" in panel.evidence_toggle.value()
        panel.evidence_toggle.click()
        assert "确认已解决" in panel.evidence_body.toPlainText()
    finally:
        panel.close()


def test_the_users_choice_survives_switching_items():
    first = _finding_item(decision_label="确认已解决")
    second = _finding_item(id="finding:b", finding_id="b", priority=6, decision_label="保留")
    panel = _panel([first, second])
    try:
        _select(panel, first)
        panel.evidence_toggle.click()          # user opens it explicitly
        assert panel.evidence_area.isVisible()
        _select(panel, second)
        assert panel.evidence_area.isVisible(), "用户手动展开过，就应该记住这个选择"
    finally:
        panel.close()


# ------------------------------------------------- 2 · the auto row -----------

def test_the_auto_row_exists_only_when_the_feature_is_on():
    for triage_on in (False, True):
        panel = _panel([_finding_item()], triage_on=triage_on)
        try:
            assert panel.nav["auto"].isVisible() is triage_on
        finally:
            panel.close()


# ------------------------------------------------- 3 · the queue rows --------

def _second_line(panel, item) -> str:
    for row in range(panel.list.count()):
        entry = panel.list.item(row)
        if entry.data(Qt.ItemDataRole.UserRole) == item.get("id"):
            return entry.text().split("\n", 1)[1] if "\n" in entry.text() else ""
    raise AssertionError("找不到队列项")


def test_a_queue_row_says_what_and_where_without_its_group_name():
    item = _finding_item()
    panel = _panel([item])
    try:
        assert "这句话可以更自然一些" in panel.list.item(0).text().split("\n")[0], "第一行就是问题本身"
        second = _second_line(panel, item)
        assert "第 4 段" in second and "建议" not in second, second
    finally:
        panel.close()


def test_the_queue_focus_ring_stays_off_the_whole_column():
    """#767: an accent-coloured border around the list reads as "the whole column
    is selected"; focus is drawn on the selected row by the delegate instead."""
    sheet = style.build_qss(style.current_theme())
    assert "QListWidget#reviewQueue:focus" in sheet
    focus_rule = sheet.split("QListWidget#reviewQueue:focus", 1)[1].split("}", 1)[0]
    from folith.qt import theme as theme_module
    accent = theme_module.tokens(style.current_theme())["accent"]
    assert accent not in focus_rule, "焦点框不该再用强调色，否则整列都像被选中"


# ------------------------------------------------- 4 · the shortcut legend ----

def _visible_actions(panel) -> list[str]:
    """有键帽看得见的操作，再加上收在「···」里、但按键有反应的那些。"""
    live = panel.live_actions()
    for action, button in panel._action_buttons.items():
        cap = getattr(button, "key_hint", None)
        if cap is not None and button.isVisible():
            assert cap.isVisible() == (action in live), action
    return live


def test_a_conflict_item_advertises_only_what_works_on_it():
    item = _conflict_item()
    panel = _panel([item, _finding_item(priority=6)], entities=ENTITIES)
    try:
        _select(panel, item)
        assert _visible_actions(panel) == ["review_next"], \
            "译名冲突项上 A/O/C/K/E 都不生效，不该写出来"
    finally:
        panel.close()


def test_a_single_finding_has_no_previous_or_next():
    item = _finding_item()
    panel = _panel([item])
    try:
        _select(panel, item)
        assert _visible_actions(panel) == [
            action for action, _label in platform_ui.REVIEW_ACTIONS
            if action not in ("review_previous", "review_next")]
    finally:
        panel.close()


def test_keycaps_come_from_the_single_binding_definition():
    """Keys and wording come from ``platform_ui``; only visibility is local."""
    panel = _panel([_finding_item()])
    try:
        assert set(panel._action_buttons) == {action for action, _label in platform_ui.REVIEW_ACTIONS}
        for action, button in panel._action_buttons.items():
            cap = getattr(button, "key_hint", None)
            if cap is not None:
                assert cap.text() == platform_ui.shortcut_text(action)
        for button, action in ((panel.previous_button, "review_previous"),
                               (panel.next_button, "review_next")):
            assert platform_ui.shortcut_text(action) in button.accessibleDescription()
    finally:
        panel.close()


def test_an_empty_queue_has_no_action_bar():
    panel = _panel([])
    try:
        assert panel.action_bar.isVisible() is False
        assert panel.live_actions() == []
    finally:
        panel.close()


def test_the_action_bar_follows_an_automatic_selection_move():
    """CX-84: switching the group moves the selection without a click on a row.

    `_rebuild_list` blocks the list's signals while it restores the selection, so
    `_current_changed` never ran and the footer kept describing the previous item.
    """
    conflict = _conflict_item()                      # 建议 group
    finding = _finding_item(filter_group="pending")  # 必须处理 group
    panel = _panel([conflict, _finding_item(id="finding:b", priority=6), finding],
                   entities=ENTITIES)
    try:
        panel.show_group("suggested")
        _select(panel, conflict)
        assert _visible_actions(panel) == ["review_next"]
        panel.show_group("must")
        QApplication.processEvents()
        assert panel.selected_item().get("id") == finding.get("id")
        assert "review_apply" in _visible_actions(panel), "自动换项后底栏必须跟着换"
        assert "review_next" not in _visible_actions(panel)
    finally:
        panel.close()


def test_the_action_bar_goes_away_when_nothing_is_selected():
    panel = _panel([_conflict_item(), _finding_item(priority=6)], entities=ENTITIES)
    try:
        assert panel.action_bar.isVisible()
        panel.show_group("reference")
        QApplication.processEvents()
        assert panel.selected_item() == {}
        assert not panel.action_bar.isVisible(), "没有选中的项，还挂着上一项的操作"
        assert panel.live_actions() == []
    finally:
        panel.close()
