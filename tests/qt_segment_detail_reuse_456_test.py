"""#456「选中段落到详情」超预算：右栏控件必须复用，不能每次选段重建。

2026-12-12 的实测（S5 万段）里 ``select_segment`` 的 p95 是 150–217 ms，预算
100 ms，92% 落在 ``views._render_segment_detail``。归因是每次选段都重建：

* ``segment_assist.ContextView.set_context`` 的「上一段/下一段」两行；
* ``segment_assist.AttentionList.set_items`` → ``_add_finding`` 的检查项卡片。

修法是固定控件池、原地更新。这些用例钉住「连续换内容不新建控件」，同时守住
显示内容（RTL、空前后文、检查项数变化）。旧写法会在第一、三、五条用例上变红。
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget  # noqa: E402

from folith.qt import segment_assist  # noqa: E402
from tests.qt_inline_editor_test import bench  # noqa: F401,E402  (fixture)
from folith.qt.layout_direction import set_layout_direction  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _visible_cards(widget: QWidget) -> list[QWidget]:
    """当前真正显示的检查项卡片（控件池里的其余行是显式隐藏的）。"""
    return [item for item in widget.findChildren(QWidget, "attentionItem")
            if not item.isHidden()]


def _button(card: QWidget, text: str) -> QPushButton:
    return next(button for button in card.findChildren(QPushButton)
                if button.text() == text)


def _set_items(widget, findings, decisions, resolved_count: int = 0, **kwargs):
    """set_items + 跑一轮事件：旧实现把新控件排到队尾才显示。"""
    widget.set_items(findings, decisions, resolved_count, **kwargs)
    QApplication.processEvents()


def _decision_text(widget: QWidget) -> QLabel:
    return widget.findChild(QLabel, "decisionText")


def _context_content(row: QWidget) -> tuple[str, str, str]:
    """(标题, 原文, 译文)；用控件树取，不依赖具体的私有字段。"""
    heading = row.findChild(QLabel, "hint")
    source = row.findChild(QLabel, "contextSource")
    target = row.findChild(QLabel, "contextTarget")
    return heading.text(), source.fullText(), target.fullText()


def _visible_label(widget: QWidget, text: str) -> QLabel | None:
    """当前显示的、文字恰好是 ``text`` 的标签（用来找空态/已解决提示）。"""
    return next((label for label in widget.findChildren(QLabel)
                 if label.text() == text and not label.isHidden()), None)


# ---- 前后文：固定两行，原地换字 ---------------------------------------------
def test_consecutive_contexts_reuse_the_same_rows(app):
    view = segment_assist.ContextView()
    view.show()
    app.processEvents()

    first = {"previous": {"index": 0, "source": "a", "target": "甲"},
             "next": {"index": 2, "source": "c", "target": "丙"}}
    view.set_context(first)
    previous = view.rows["previous"]
    following = view.rows["next"]
    assert previous.text() == "上一段 #1\na\n甲"

    second = {"previous": {"index": 3, "source": "b", "target": "乙"},
              "next": {"index": 5, "source": "d", "target": "丁"}}
    view.set_context(second)
    # 回退即红：旧实现每次 set_context 都新建 _ContextRow。
    assert view.rows["previous"] is previous
    assert view.rows["next"] is following
    assert previous.text() == "上一段 #4\nb\n乙"
    assert following.text() == "下一段 #6\nd\n丁"
    assert _context_content(previous) == ("上一段 #4", "b", "乙")

    # 点一下仍然跳到当前邻居，而不是第一次绑定的那个索引。
    jumped = []
    view.jumpRequested.connect(jumped.append)
    previous.clicked.emit()
    following.clicked.emit()
    assert jumped == [3, 5]
    view.close()


def test_context_handles_rtl_and_empty_neighbours_without_new_rows(app):
    host = QWidget()
    set_layout_direction(host, Qt.LayoutDirection.RightToLeft)
    view = segment_assist.ContextView(host)
    host.show()
    app.processEvents()

    rtl_source = "הַסֵּפֶר נִפְתָּח בְּשָׁעָה מְאֻחֶרֶת"
    rtl_target = "הספר נפתח בשעה מאוחרת"
    view.set_context({"previous": {"index": 6, "source": rtl_source,
                                   "target": rtl_target},
                      "next": {"index": 8, "source": "المقطع التالي",
                               "target": "المقطع التالي"}})
    previous = view.rows["previous"]
    following = view.rows["next"]
    assert _context_content(previous) == ("上一段 #7", rtl_source, rtl_target)
    assert host.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert previous.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert _visible_label(view, "没有相邻段落。") is None

    # 只有上一段：下一段隐藏，行实例不换。
    view.set_context({"previous": {"index": 6, "source": rtl_source,
                                   "target": rtl_target}})
    assert view.rows["previous"] is previous
    assert "next" not in view.rows
    assert not previous.isHidden() and following.isHidden()

    # 空前后文：两行都隐藏，提示行出现，行实例不变。
    view.set_context({})
    assert view.rows == {}
    assert previous.isHidden() and following.isHidden()
    assert _visible_label(view, "没有相邻段落。") is not None

    # 再回来仍然复用同一对行；空译文显示占位符。
    view.set_context({"previous": {"index": 0, "source": "s", "target": ""},
                      "next": {"index": 2, "source": "t", "target": "target"}})
    assert view.rows["previous"] is previous
    assert view.rows["next"] is following
    assert _context_content(previous)[2] == "—"
    assert _context_content(following)[2] == "target"
    assert _visible_label(view, "没有相邻段落。") is None
    host.close()


def test_consecutive_workbench_selections_reuse_context_rows(bench):  # noqa: F811
    """真实选段路径（view.select_segment）也不再新建前后文行。"""
    view, app = bench
    from tests.qt_inline_editor_test import _pump

    view.select_segment(0)
    _pump(app, 0.1)
    following = view.context_view.rows["next"]
    view.select_segment(1)
    _pump(app, 0.1)
    assert view.context_view.rows["next"] is following
    assert _context_content(following)[1] == "Third one."  # 原地换成新的下一段


# ---- 检查项：按需增删，已有行原地更新 ---------------------------------------
def test_consecutive_findings_reuse_cards_and_action_buttons(app):
    attention = segment_assist.AttentionList()
    attention.show()
    app.processEvents()

    first = {"finding_id": "f1", "severity": "actionable",
             "summary": "用了禁用译名", "suggested_target": "新译文"}
    _set_items(attention, [first], [])
    [card] = _visible_cards(attention)
    keep = _button(card, "保留译文")
    accept = _button(card, "采用建议")

    second = {"finding_id": "f2", "severity": "blocking",
              "summary": "译文仍是 JSON/Markdown transport wrapper",
              "suggested_target": ""}
    _set_items(attention, [second], [])
    [updated] = _visible_cards(attention)
    # 回退即红：旧实现每次 set_items 都新建卡片与按钮。
    assert updated is card
    assert _button(card, "保留译文") is keep
    assert _button(card, "采用建议") is accept
    assert card.findChild(QLabel, "attentionText").text() == second["summary"]
    assert accept.isHidden()  # 没有建议译文时不显示「采用建议」
    assert not keep.isHidden()

    received = []
    attention.preserveRequested.connect(received.append)
    keep.click()
    assert received == [second]  # 发的是当前条目，不是第一次的 item
    attention.close()


def test_finding_count_changes_and_hints_show_exact_content(app):
    attention = segment_assist.AttentionList()
    attention.show()
    app.processEvents()

    _set_items(attention, [], [])
    assert attention.texts() == ["没有需要注意的地方。"]
    assert _visible_label(attention, "没有需要注意的地方。") is not None

    two = [{"finding_id": "f1", "severity": "actionable", "summary": "第一条"},
           {"finding_id": "f2", "severity": "informational", "summary": "第二条",
            "suggested_target": "建议文案"}]
    _set_items(attention, two, [], 2)
    assert attention.texts() == ["第一条", "第二条", "本段另有 2 项已解决。"]
    cards = _visible_cards(attention)
    assert len(cards) == 2
    assert _visible_label(attention, "没有需要注意的地方。") is None
    assert _visible_label(attention, "本段另有 2 项已解决。") is not None

    # 条目变少：第一条的卡片原地换成当前这条，多出来的卡片隐藏（不删）。
    _set_items(attention, [two[1]], [], 0)
    assert attention.texts() == ["第二条"]
    assert _visible_cards(attention) == [cards[0]]
    assert _visible_label(attention, "本段另有 2 项已解决。") is None

    # 再变多：仍然复用原来的两张卡片。
    _set_items(attention, two, [], 1)
    assert _visible_cards(attention) == cards
    assert attention.texts() == ["第一条", "第二条", "本段另有 1 项已解决。"]

    # 全部消失：空态提示回来，卡片全部隐藏。
    _set_items(attention, [], [], 0)
    assert attention.texts() == ["没有需要注意的地方。"]
    assert _visible_cards(attention) == []
    assert _visible_label(attention, "没有需要注意的地方。") is not None
    attention.close()


def test_decisions_and_analyze_row_reuse_their_widgets(app):
    attention = segment_assist.AttentionList()
    attention.show()
    app.processEvents()

    first = {"label": "术语取舍", "reason": "保留品牌译名",
             "source_span": "Library", "target_span": "图书馆"}
    _set_items(attention, [], [first])
    text = _decision_text(attention)
    locate = text.parent().findChild(QPushButton, None)
    # 决策行 + 「标出 …」按钮；行内文字是当前条目。
    assert text.text() == "术语取舍：保留品牌译名"
    assert "标出" in locate.text()
    assert not locate.isHidden()

    second = {"label": "语气调整", "reason": "让对话更口语"}
    _set_items(attention, [], [second])
    assert _decision_text(attention) is text
    assert text.text() == "语气调整：让对话更口语"
    assert locate.isHidden()  # 没有证据片段就不显示定位按钮

    # 分析按钮第一次出现后复用；can_analyze 关闭只隐藏，不销毁。
    _set_items(attention, [], [], 0, can_analyze=True, analyzing=False)
    analyze = attention.analyze_button
    assert analyze is not None and not analyze.isHidden()
    _set_items(attention, [], [], 0, can_analyze=True, analyzing=True)
    assert attention.analyze_button is analyze
    assert analyze.text() == "正在审视…" and not analyze.isEnabled()
    _set_items(attention, [], [], 0, can_analyze=False)
    assert attention.analyze_button is None
    assert analyze.isHidden()
    attention.close()
