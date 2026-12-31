"""审校清单有上万项时：只为看得见的几行生成内容，其余功能仍对全部条目有效（W-120）。

不靠计时：直接数生成过多少行。界面多快取决于机器，生成多少行取决于代码。
"""
from __future__ import annotations

import copy
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QStyledItemDelegate  # noqa: E402

from folith import review_queues  # noqa: E402
from folith.qt.gc_pause import gc_paused  # noqa: E402
from folith.qt import i18n, review_panel, style, theme  # noqa: E402

TOTAL = 12_000
MUST = TOTAL // 2
#: 一屏最多露出的行数，加上选中和跳转各自多看的几行，留一倍余量。
SCREENFUL = 60


def _item(index: int) -> dict:
    must = index % 2 == 0
    return {
        "id": f"finding:{index}", "kind": "finding", "finding_id": f"f{index}",
        "list_group": "must" if must else "suggested",
        "filter_group": "pending" if must else "suggested", "priority": 2,
        "review_queue": review_queues.MUST_REVIEW if index % 10 == 0 else review_queues.SPOT_CHECK,
        "segment_index": index, "segment_number": index + 1, "decidable": True,
        "severity": "blocking" if must else "actionable",
        "severity_label": "必须处理" if must else "建议处理",
        "title": f"问题 {index}", "summary": f"摘要 {index}", "finding_type": "check",
    }


def _view(items: list[dict], handled: list[dict] = ()) -> dict:
    counts = {"must": 0, "suggested": 0, "reference": len(handled), "auto": 0}
    for item in items:
        counts[item["list_group"]] += 1
    return {"job_id": "big", "queue_items": list(items), "handled_items": list(handled),
            "group_counts": counts, "readiness": {"label": "待审校"},
            "qa_triage_enabled": False}


@pytest.fixture()
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def made(monkeypatch):
    """生成过内容的条目（可以重复）。"""
    calls: list[str] = []
    real = review_panel.ReviewPanel._card_payload

    def counting(panel, item):
        calls.append(item["id"])
        return real(panel, item)

    monkeypatch.setattr(review_panel.ReviewPanel, "_card_payload", counting)
    return calls


@pytest.fixture()
def panel(app, made):
    code = i18n.language()
    i18n.set_language("zh-CN")
    panel = review_panel.ReviewPanel()
    panel.resize(1200, 800)
    panel.show()
    panel.apply(_view([_item(index) for index in range(TOTAL)]))
    app.processEvents()
    yield panel
    panel.close()
    panel.deleteLater()
    app.processEvents()
    i18n.set_language(code)


def _position(panel) -> str:
    return panel.action_bar.position.text()


def test_opening_a_huge_queue_builds_one_screen_of_rows(panel, made):
    assert panel.list.count() == MUST
    assert 0 < len(set(made)) <= SCREENFUL, "只该生成看得见的行"
    assert len(panel.list.model().built) <= SCREENFUL
    assert panel.count_label.text() == f"共 {MUST} 个问题"
    assert _position(panel) == f"第 1 项，共 {MUST} 项"


def test_rows_never_shown_still_count_for_position_and_navigation(panel, app, made):
    last = f"finding:{TOTAL - 2}"
    assert panel.select_item_id(last)
    app.processEvents()
    assert panel.selected_item()["id"] == last
    assert _position(panel) == f"第 {MUST} 项，共 {MUST} 项"
    assert panel.list.visualRect(panel.list.currentIndex()).intersects(
        panel.list.viewport().rect()), "跳过去的那一项要看得见"
    panel._step(1)
    assert panel.list.currentRow() == MUST - 1, "已经是最后一项"
    panel._step(-1)
    assert _position(panel) == f"第 {MUST - 1} 项，共 {MUST} 项"
    assert panel._next_item_id() == last
    app.processEvents()
    assert len(set(made)) <= 2 * SCREENFUL, "跳到末尾不该把中间的行都生成一遍"


def test_shortcuts_reach_rows_that_were_never_built(panel, app):
    panel.list.setCurrentRow(MUST // 2)
    panel.list.setFocus()
    app.processEvents()
    QTest.keyClick(panel.list, Qt.Key.Key_End)
    assert panel.list.currentRow() == MUST - 1
    assert panel.selected_item()["id"] == f"finding:{TOTAL - 2}"
    QTest.keyClick(panel.list, Qt.Key.Key_Home)
    assert panel.selected_item()["id"] == "finding:0"
    handlers = panel.shortcut_handlers()
    handlers["next"]()
    assert panel.selected_item()["id"] == "finding:2"
    handlers["previous"]()
    assert panel.selected_item()["id"] == "finding:0"


def test_groups_and_risk_filter_cover_every_item(panel, app, made):
    panel.show_group("suggested")
    assert panel.list.count() == TOTAL - MUST
    panel.show_group("must")
    panel.risk_filter.choose(review_queues.MUST_REVIEW)
    app.processEvents()
    assert panel.list.count() == TOTAL // 10
    assert _position(panel) == f"第 1 项，共 {TOTAL // 10} 项"
    # 被筛选挡住的一项：换过去再选中。
    assert panel.select_item_id(f"finding:{TOTAL - 1}")
    app.processEvents()
    assert panel.selected_item()["segment_index"] == TOTAL - 1
    assert _position(panel) == f"第 {TOTAL - MUST} 项，共 {TOTAL - MUST} 项"
    assert len(set(made)) <= 5 * SCREENFUL


def test_batch_actions_see_every_entity_not_only_the_built_rows(app, made, monkeypatch):
    from folith.qt import batch_unify_dialog

    monkeypatch.setattr(batch_unify_dialog, "should_default_check", lambda _entity: (True, ""))
    panel = review_panel.ReviewPanel()
    batches = []
    monkeypatch.setattr(panel.tools, "set_batch", batches.append)
    view = _view([_item(index) for index in range(TOTAL)])
    view["entities"] = [{"entity_id": str(index)} for index in range(700)]
    panel.apply(view)
    assert batches == [700]
    panel.deleteLater()


def test_an_item_leaving_the_list_moves_neither_the_scroll_nor_the_selection(panel, app, made):
    """后台处理掉一项（不是正在看的这一项）：只移走那一行，其余原地不动。"""
    target = MUST // 2
    panel.list.setCurrentRow(target)
    app.processEvents()
    top = panel.list.verticalScrollBar().value()
    selected, gone = panel.selected_item()["id"], panel.list.item(target + 2).data(
        Qt.ItemDataRole.UserRole)
    removed: list[tuple[int, int]] = []
    resets: list[bool] = []
    panel.list.model().rowsRemoved.connect(lambda _p, first, last: removed.append((first, last)))
    panel.list.model().modelReset.connect(lambda: resets.append(True))
    made.clear()
    view = copy.deepcopy(panel.view())
    view["queue_items"] = [item for item in view["queue_items"] if item["id"] != gone]
    view["group_counts"]["must"] -= 1
    panel.apply(view)
    app.processEvents()
    assert removed == [(target + 2, target + 2)] and not resets
    assert panel.list.count() == MUST - 1
    assert panel.list.verticalScrollBar().value() == top
    assert panel.selected_item()["id"] == selected and panel.list.currentRow() == target
    assert len(set(made)) <= SCREENFUL


def test_changed_text_of_a_visible_row_is_shown_after_a_refresh(panel, app):
    assert "摘要 0" in panel.list.item(0).text()
    view = copy.deepcopy(panel.view())
    view["queue_items"][0]["summary"] = "换了说法"
    panel.apply(view)
    assert "换了说法" in panel.list.item(0).text()
    assert "换了说法" in panel.list.item(0).data(Qt.ItemDataRole.AccessibleTextRole)
    assert panel.list.item(0).toolTip() == panel.list.item(0).text()


def test_rows_are_painted_not_widgets(panel):
    assert isinstance(panel.list.itemDelegate(), QStyledItemDelegate)
    assert all(panel.list.indexWidget(panel.list.model().index(row)) is None for row in range(50))


def test_the_list_lies_flat_on_the_grey_column(app):
    """换了控件类型，样式表也要认得它：没有白底，也没有外框。"""
    before, sheet = style.current_theme(), app.styleSheet()
    style.apply_theme(app, "light")
    panel = review_panel.ReviewPanel()
    try:
        panel.resize(1200, 800)
        panel.show()
        panel.apply(_view([_item(0)]))
        app.processEvents()
        image = panel.grab(panel.list.geometry().translated(
            panel.list.parentWidget().mapTo(panel, panel.list.pos()) - panel.list.pos())).toImage()
        shell = theme.tokens("light")["bg-shell"].lower()
        for x, y in ((0, image.height() - 1), (image.width() // 2, image.height() - 1),
                     (image.width() // 2, image.height() // 2)):
            assert image.pixelColor(x, y).name() == shell
    finally:
        panel.close()
        panel.deleteLater()
        style.set_current_theme(before)
        with gc_paused():
            app.setStyleSheet(sheet)


def test_the_focus_ring_appears_only_for_the_keyboard(panel, app):
    """打开审校页时焦点自动落到清单上：选中的一条是白底淡边，按了方向键才画焦点框。"""
    panel.show()
    panel.activateWindow()
    queue, accent = panel.list, theme.qcolor(theme.tokens(style.current_theme())["accent"]).name()

    def ringed() -> bool:
        app.processEvents()
        rect = queue.visualRect(queue.currentIndex())
        image = queue.viewport().grab(rect).toImage()
        middle = image.width() // 2
        return accent in {image.pixelColor(middle, y).name() for y in range(3)}

    queue.setCurrentRow(1)
    queue.setFocus(Qt.FocusReason.OtherFocusReason)
    assert queue.hasFocus() and not ringed()
    QTest.keyClick(queue, Qt.Key.Key_Down)
    assert ringed()
    QTest.mouseClick(queue.viewport(), Qt.MouseButton.LeftButton,
                     pos=queue.visualRect(queue.currentIndex()).center())
    assert not ringed()
    queue.clearFocus()
    queue.setFocus(Qt.FocusReason.TabFocusReason)
    assert ringed()


def test_same_segment_blocker_and_pending_review_group_and_differentiate(app):
    """UI-06: 同段阻断与待审按问题类型分组，重复待审项用段号和原文摘录区分，导航计数一致。"""
    code = i18n.language()
    i18n.set_language("zh-CN")
    panel = review_panel.ReviewPanel()
    try:
        items = [
            {
                "id": "finding:block5", "kind": "finding", "finding_id": "b5",
                "list_group": "must", "filter_group": "pending", "priority": 2,
                "segment_index": 4, "segment_number": 5, "decidable": True,
                "severity": "blocking", "severity_label": "必须处理",
                "summary": "脚注编号不匹配", "source": "Numbered footnotes must match anchors.",
            },
            {
                "id": "missing:segment:0", "kind": "missing", "finding_id": "",
                "list_group": "must", "filter_group": "pending", "priority": 3,
                "segment_index": 0, "segment_number": 1, "decidable": False,
                "identity_detail": "尚未审校", "summary": "当前译文尚未完成独立审校",
                "source": "First paragraph about archival craft.",
            },
            {
                "id": "missing:segment:4", "kind": "missing", "finding_id": "",
                "list_group": "must", "filter_group": "pending", "priority": 3,
                "segment_index": 4, "segment_number": 5, "decidable": False,
                "identity_detail": "尚未审校", "summary": "当前译文尚未完成独立审校",
                "source": "Numbered footnotes must match anchors.",
            },
        ]
        panel.apply(_view(items))
        app.processEvents()
        assert panel.list.count() == 3
        sections = panel.list.model().sections()
        assert [(row, label, count) for row, label, count, _tone in sections] == [
            (0, "交付阻断", 1),
            (1, "待审校", 2),
        ]
        # 同段的阻断与待审分别独立可选；两条待审项用段号与原文区分。
        row1 = panel.list.item(1).text()
        row2 = panel.list.item(2).text()
        assert row1.startswith("第 1 段 · 尚未审校\n")
        assert "First paragraph about archival craft." in row1
        assert row2.startswith("第 5 段 · 尚未审校\n")
        assert "Numbered footnotes must match anchors." in row2
        assert row1 != row2
        # 导航和位置计数与总条目数严格一致。
        assert panel.selected_item()["id"] == "finding:block5"
        assert panel.action_bar.position.text() == "第 1 项，共 3 项"
        panel._step(1)
        assert panel.selected_item()["id"] == "missing:segment:0"
        assert panel.action_bar.position.text() == "第 2 项，共 3 项"
        panel._step(1)
        assert panel.selected_item()["id"] == "missing:segment:4"
        assert panel.action_bar.position.text() == "第 3 项，共 3 项"
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
        i18n.set_language(code)
