"""#767 · the review page spends its space on the work, not on repetition.

Four separate wastes, all measured through the real panel:

* the right-hand evidence rail took ~25% of the window to print the same segment
  count the item title already carries;
* the top area said "not enabled" three times;
* every queue row inside a group started with the group's own name, pushing the
  useful line out to an ellipsis;
* the footer advertised A/O/C/K/E on a 译名冲突 item, where none of them does
  anything.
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

from folith.qt import components, i18n, platform_ui, style  # noqa: E402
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


# ------------------------------------------------- 1 · the evidence rail ------

def test_a_rail_holding_only_the_title_count_starts_folded():
    panel = _panel([_conflict_item()], entities=ENTITIES)
    try:
        panel._selected_id = "conflict:1"
        _select(panel, _conflict_item())
        assert not panel.evidence_area.isVisible(), \
            "只剩与标题重复的段数时，证据栏不该占着 25% 的宽度"
        assert panel.evidence_toggle.isChecked() is False
        # …and the switch still brings it back.
        panel.evidence_toggle.click()
        assert panel.evidence_area.isVisible()
    finally:
        panel.close()


def test_a_rail_with_real_evidence_stays_open():
    panel = _panel([_finding_item(decision_label="确认已解决")])
    try:
        _select(panel, _finding_item(decision_label="确认已解决"))
        assert panel.evidence_area.isVisible(), "有已记录的决定时证据栏应保持展开"
    finally:
        panel.close()


def test_the_users_choice_survives_switching_items():
    folded = _conflict_item()
    plain = _finding_item()
    panel = _panel([folded, plain], entities=ENTITIES)
    try:
        _select(panel, plain)
        panel.evidence_toggle.click()          # user opens it explicitly
        assert panel.evidence_area.isVisible()
        _select(panel, folded)                 # an item with no real evidence
        assert panel.evidence_area.isVisible(), \
            "用户手动展开过，就应该记住这个选择"
    finally:
        panel.close()


# ------------------------------------------------- 2 · the top bar ------------

def test_the_disabled_auto_cell_folds_away_instead_of_repeating_not_enabled():
    panel = _panel([_finding_item()], triage_on=False)
    try:
        assert panel.overview.cell("auto").isVisible() is False
        assert panel.overview.value("auto") != "未启用"
    finally:
        panel.close()


def test_the_auto_cell_is_back_when_the_feature_is_on():
    panel = _panel([_finding_item()], triage_on=True)
    try:
        assert panel.overview.cell("auto").isVisible() is True
        assert panel.overview.value("auto") == "0"
    finally:
        panel.close()


# ------------------------------------------------- 3 · the queue rows --------

def _second_line(panel, item) -> str:
    for row in range(panel.list.count()):
        entry = panel.list.item(row)
        if entry.data(Qt.ItemDataRole.UserRole) == item.get("id"):
            return entry.text().split("\n", 1)[1] if "\n" in entry.text() else ""
    raise AssertionError("找不到队列项")


def test_a_queue_row_does_not_repeat_its_group_name():
    item = _finding_item()
    panel = _panel([item])
    try:
        second = _second_line(panel, item)
        assert not second.startswith("建议"), second
        assert "这句话可以更自然一些" in second, "真正的说明必须留在这一行里"
    finally:
        panel.close()


def test_the_queue_focus_ring_is_softer_than_the_accent_border():
    """#767: a full accent-coloured border reads as "the whole column is selected"."""
    sheet = style.build_qss(style.current_theme())
    assert "QListWidget#reviewQueue:focus" in sheet
    focus_rule = sheet.split("QListWidget#reviewQueue:focus", 1)[1].split("}", 1)[0]
    from folith.qt import theme as theme_module
    accent = theme_module.tokens(style.current_theme())["accent"]
    assert accent not in focus_rule, "焦点框不该再用强调色，否则整列都像被选中"
    # The row highlight is still the strong signal.
    assert "QListWidget#reviewQueue::item:selected" in sheet


# ------------------------------------------------- 4 · the shortcut legend ----

def _visible_actions(panel) -> list[str]:
    return [action for action, cell in panel._hint_cells.items() if cell.isVisible()]


def test_the_legend_shows_only_what_works_on_a_conflict_item():
    item = _conflict_item()
    panel = _panel([item, _finding_item(priority=6)], entities=ENTITIES)
    try:
        _select(panel, item)
        assert _visible_actions(panel) == ["review_next"], \
            "译名冲突项上 A/O/C/K/E 都不生效，不该常驻两行"
    finally:
        panel.close()


def test_the_legend_omits_next_on_the_last_finding():
    item = _finding_item()
    panel = _panel([item])
    try:
        _select(panel, item)
        assert _visible_actions(panel) == [action for action, _label
                                           in platform_ui.REVIEW_ACTIONS if action != "review_next"]
    finally:
        panel.close()


def test_the_legend_comes_from_the_single_binding_definition():
    """Keys and wording come from ``platform_ui``; only visibility is local."""
    item = _finding_item()
    panel = _panel([item])
    try:
        caps = panel.shortcut_hint.findChildren(components.KeyHint)
        assert len(caps) == len(platform_ui.REVIEW_ACTIONS)
        for action, _label in platform_ui.REVIEW_ACTIONS:
            assert panel._hint_cells[action].text() == platform_ui.shortcut_text(action)
    finally:
        panel.close()


def test_an_empty_queue_hides_the_legend():
    panel = _panel([])
    try:
        assert panel.shortcut_hint.isVisible() is False
    finally:
        panel.close()


def test_the_legend_follows_an_automatic_selection_move():
    """CX-84: collapsing a group can move the selection without user input.

    `_rebuild_list` blocks the list's signals while it restores the selection, so
    `_current_changed` never ran and the legend kept describing the previous
    item: pick the conflict entry (only `N`), collapse 建议, land on a finding —
    the footer still showed just `N`.
    """
    conflict = _conflict_item()                     # 建议 group
    finding = _finding_item(filter_group="pending")  # 必须处理 group
    panel = _panel([conflict, _finding_item(id="finding:b", priority=6), finding], entities=ENTITIES)
    try:
        # Both groups visible: expand the one the conflict lives in.
        if not panel._expanded.get("suggested"):
            panel._toggle_group("suggested")
            QApplication.processEvents()
        _select(panel, conflict)
        assert _visible_actions(panel) == ["review_next"]

        # Collapse that group: the panel falls back to the other group's item.
        panel._toggle_group(panel._group_of(conflict))
        QApplication.processEvents()

        assert panel.selected_item().get("id") == finding.get("id"), \
            "折叠后选中项应自动换成别的分组里的条目"
        assert _visible_actions(panel) == [action for action, _label
                                           in platform_ui.REVIEW_ACTIONS if action != "review_next"], \
            "自动换项后图例必须跟着换，不能停在上一项"
    finally:
        panel.close()


def test_the_legend_empties_out_when_the_collapse_leaves_nothing_selected():
    """The mirror case: no selection left means no legend to describe it."""
    conflict = _conflict_item()
    panel = _panel([conflict, _finding_item(priority=6)], entities=ENTITIES)
    try:
        _select(panel, conflict)
        assert panel.shortcut_hint.isVisible()
        panel._toggle_group("suggested")
        QApplication.processEvents()
        assert panel.selected_item() == {}
        assert not panel.shortcut_hint.isVisible(), "队列空了还挂着上一项的图例"
    finally:
        panel.close()
