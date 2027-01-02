"""工作台右栏的本段参考：需要注意、术语、前后文、询问 Agent、从选中文字加入术语库。"""
from __future__ import annotations

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, QTimer, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent, QTextCursor  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402
from folith.qt.layout_direction import set_layout_direction  # noqa: E402

from tests.qt_inline_editor_test import _pump, bench  # noqa: F401,E402  (fixture)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _mark(view, row: int) -> str:
    """段号后面的小图标：批注、草稿、锁定（:data:`workbench_grid.MARK_ROLE`）。"""
    from folith.qt.workbench_grid import MARK_ROLE

    return view._segment_model.index(row, 0).data(MARK_ROLE)


def _wait_note_save(view, app, timeout=5.0):
    deadline = time.time() + timeout
    while view._note_saver.busy and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert not view._note_saver.busy, "background note save did not finish"


def _state():
    return {
        "pairs": [
            {"source": "The Midnight Library opens.", "target": "午夜图书馆开门了。"},
            {"source": "Skipped.", "target": "略。", "excluded": True},
            {"source": "Nora reads in the Midnight Library.",
             "target": "诺拉在子夜图书馆读书。", "glossary_entry_ids": ["g2"]},
            {"source": "The start of art.", "target": "艺术的开端。"},
        ],
        "glossary": [
            {"id": "g1", "source": "Midnight Library", "preferred": "午夜图书馆",
             "status": "locked", "forbidden": ["子夜图书馆"]},
            {"id": "g2", "source": "Nora", "preferred": "诺拉", "status": "locked"},
            {"id": "g3", "source": "art", "preferred": "艺术", "status": "candidate"},
            {"id": "g4", "source": "Library", "preferred": "藏书馆", "status": "rejected"},
        ],
    }


def test_terms_match_the_source_live_and_flag_forbidden_renderings():
    from folith.qt import adapter

    terms = adapter.segment_terms(_state(), 2)
    # 附在段上的排前面；翻译之后新加的术语按原文命中也列出；被否决的不列。
    assert [term["source"] for term in terms] == ["Nora", "Midnight Library"]
    library = terms[1]
    assert library["target"] == "午夜图书馆"
    assert library["forbidden_hits"] == ["子夜图书馆"]
    assert terms[0]["forbidden_hits"] == []
    # 拉丁字母整词匹配："art" 不算进 "start"，但独立的 "art" 算。
    assert [term["source"] for term in adapter.segment_terms(_state(), 3)] == ["art"]
    assert adapter.segment_terms(_state(), 99) == []


def test_context_skips_excluded_neighbours():
    from folith.qt import adapter

    context = adapter.segment_context(_state(), 2)
    assert context["previous"]["index"] == 0
    assert context["next"]["index"] == 3
    assert adapter.segment_context(_state(), 0)["previous"] is None


def test_decision_traces_are_local_and_bounded():
    from folith.qt import adapter

    decisions = adapter.segment_decisions(_state(), 2)
    assert isinstance(decisions, list) and len(decisions) <= 3
    assert adapter.segment_decisions(_state(), 99) == []


def test_ask_agent_answers_without_rewriting(monkeypatch, tmp_path):
    from folith.qt import adapter

    seen = {}

    def fake_llm(provider, api_key, model, system, prompt, **kwargs):
        seen.update(system=system, prompt=prompt)
        return "因为这是专名。"

    from folith.application import workspace as _workspace
    monkeypatch.setattr(_workspace, "load_state", lambda _job: _state())
    monkeypatch.setattr(adapter.core, "call_llm", fake_llm)
    config = adapter.EngineConfig(provider="DeepSeek", model="m", api_key="k")
    answer = adapter.ask_about_segment("job", 2, "为什么这样译？", config)
    assert answer == "因为这是专名。"
    assert "不要生成改写译文" in seen["system"]
    assert "为什么这样译？" in seen["prompt"]
    assert "前后文" in seen["prompt"]
    with pytest.raises(adapter.AdapterError):
        adapter.ask_about_segment("job", 2, "  ", config)


def test_panel_inserts_terms_and_offers_term_add_from_selection(bench):  # noqa: F811
    view, app = bench
    view.select_segment(0)
    _pump(app)
    view._insert_into_target("【术语】")
    assert "【术语】" in view.target_edit.toPlainText()

    requests = []
    view.termAddRequested.connect(lambda source, target: requests.append((source, target)))
    source_view = view.inline_editor.source_view
    assert source_view.isVisible() and source_view.toPlainText().startswith("First")
    cursor = source_view.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.Start)
    cursor.movePosition(QTextCursor.MoveOperation.EndOfWord, QTextCursor.MoveMode.KeepAnchor)
    source_view.setTextCursor(cursor)
    view.term_add_button.click()
    assert requests == [("First", "")]


def test_attention_items_route_to_the_same_decisions_as_the_review_page(bench):  # noqa: F811
    view, app = bench
    resolved, applied = [], []
    view.findingResolveRequested.connect(lambda ids, action, note: resolved.append((ids, action)))
    view.suggestionApplyRequested.connect(lambda item, note: applied.append(item))
    item = {"kind": "finding", "finding_id": "f1", "segment_index": 0,
            "severity": "actionable", "summary": "用了禁用译名", "suggested_target": "新译文"}
    view.attention_list.set_items([item], [], 0)
    keep, accept = [button for button in view.attention_list.findChildren(
        QPushButton) if button.text() in ("保留译文", "采用建议")]
    keep.click()
    accept.click()
    from folith.qt import adapter

    assert resolved == [(["f1"], adapter.RESOLVE_PRESERVED)]
    assert applied and applied[0]["suggested_target"] == "新译文"
    assert "用了禁用译名" in view.attention_list.texts()


def test_context_row_jumps_and_ask_box_resets_per_segment(bench):  # noqa: F811
    view, app = bench
    view.select_segment(1)
    _pump(app)
    asked = []
    view.askAgentRequested.connect(lambda index, question: asked.append((index, question)))
    view.ask_box.input.setText("这里为什么这样译？")
    view.ask_box.button.click()
    assert asked == [(1, "这里为什么这样译？")]
    view.set_agent_answer(1, "回答")
    assert view.ask_box.answer.text() == "回答"
    view.context_view.rows["next"].clicked.emit()
    _pump(app)
    assert view.current_index() == 2
    assert view.ask_box.answer.text() == ""
    QApplication.processEvents()


def test_suggestion_is_generated_but_not_written(monkeypatch, bench):  # noqa: F811
    view, app = bench
    from folith.qt import adapter

    seen = {}

    def fake_batch(segments, prev, nxt, glossary_text, rules, target_lang, *args, **kwargs):
        seen["rules"] = rules
        return ["更口语的译文"]

    monkeypatch.setattr(adapter.core, "translate_batch", fake_batch)
    config = adapter.EngineConfig(provider="DeepSeek", model="m", api_key="k",
                                  target_lang="简体中文")
    before = adapter.load_state(view.job_id)["pairs"][1]["target"]
    candidate = adapter.suggest_translation(view.job_id, 1, "更口语一点", config)
    assert candidate["candidate_target"] == "更口语的译文"
    assert candidate["origin"] == "instructed_retranslate"
    assert candidate["status"] == "pending"
    assert "更口语一点" in seen["rules"]
    assert adapter.load_state(view.job_id)["pairs"][1]["target"] == before, \
        "生成候选不写正文"
    with pytest.raises(adapter.AdapterError):
        adapter.suggest_translation(view.job_id, 1, " ", config)

    view.select_segment(1)
    _pump(app)
    requested = []
    view.suggestRequested.connect(lambda index, text: requested.append((index, text)))
    view.assist_input.setText("更口语一点")
    view.assist_retranslate.click()
    assert requested == [(1, "更口语一点")]
    view.show_candidate(1)
    assert view.candidate_box.isVisibleTo(view)
    assert view.candidate_box.candidate_text() == "更口语的译文"
    assert "更口语的" in view.candidate_box.proposal.text(), "差异预览里能看到新增片段"
    adopted = []
    view.candidateAdoptRequested.connect(adopted.append)
    view.candidate_box.adopt_button.click()
    assert adopted == [candidate["candidate_id"]]
    assert adapter.load_state(view.job_id)["pairs"][1]["target"] == before, \
        "点采用只发出请求；写入由窗口经核心事务完成"


def test_deep_analysis_is_cached_and_verbatim_only(monkeypatch, bench):  # noqa: F811
    view, app = bench
    from folith.qt import adapter

    # 合成的三段短译文会触发确定性交付门禁（「译文疑似遗漏或被截断」），
    # 而「进一步审视」会丢弃与 QA 发现重叠的模型决定。这个用例验证的是分析
    # 解析与缓存，所以清掉门禁发现项，并阻止视图刷新再次把它们写回去。
    def _strip_gate_findings(latest):
        latest["findings"] = []
        latest["delivery_validation"] = {}
        latest["delivery_status"] = "draft"

    adapter.core.mutate_job_state(view.job_id, _strip_gate_findings)
    view._state["findings"] = []
    monkeypatch.setattr(adapter, "delivery_preview", lambda *_a, **_k: {})

    state = adapter.load_state(view.job_id)
    source = state["pairs"][1]["source"]
    target = state["pairs"][1]["target"]
    calls = []

    def fake_llm(provider, api_key, model, system, prompt, **kwargs):
        calls.append(prompt)
        return ('{"decisions":[{"decision_type":"semantic_omission","source_span":"%s",'
                '"target_span":"%s","reason":"省略了修饰语","confidence":0.7},'
                '{"decision_type":"omission","source_span":"不在原文里","target_span":null,'
                '"reason":"捏造的证据"}]}') % (source.split()[1], target)

    monkeypatch.setattr(adapter.core, "call_llm", fake_llm)
    config = adapter.EngineConfig(provider="DeepSeek", model="m", api_key="k")
    decisions = adapter.analyze_segment_decisions(view.job_id, 1, config)
    reasons = [item.get("reason") for item in decisions]
    assert "省略了修饰语" in reasons
    assert "捏造的证据" not in reasons            # 不是逐字摘录的证据被丢弃
    assert adapter.analyze_segment_decisions(view.job_id, 1, config) == decisions
    assert len(calls) == 1                        # 第二次直接用缓存

    view.apply(view.job_id, adapter.load_state(view.job_id),
               adapter.segment_rows(view.job_id), {}, [])
    view.select_segment(1)
    _pump(app)
    assert "省略了修饰语" in " ".join(view.attention_list.texts())
    decision = next(item for item in decisions if item.get("reason") == "省略了修饰语")
    view._locate_decision(decision)
    assert view.inline_editor.source_view.extraSelections()
    assert view.target_edit.extraSelections()
    assert view.target_edit.toPlainText() == target      # 只高亮，不改文字


def test_notes_live_outside_the_task_state(bench):  # noqa: F811
    view, app = bench
    from folith.qt import adapter

    state_before = adapter.load_state(view.job_id)
    uid = view._all_rows[1].segment_uid
    adapter.save_segment_note(view.job_id, uid, "客户要求保留英文书名")
    assert adapter.segment_notes(view.job_id)[uid]["text"] == "客户要求保留英文书名"
    assert adapter.load_state(view.job_id) == state_before     # 批注不进任务状态
    view.apply(view.job_id, state_before, adapter.segment_rows(view.job_id), {}, [])
    view.select_segment(1)
    _pump(app)
    assert view.note_box.edit.toPlainText() == "客户要求保留英文书名"
    assert _mark(view, view._rows.index(view._all_rows[1])) == "message"
    view.filter_actions["notes"].setChecked(True)
    assert view.filtered_indexes() == [1]
    view.filter_actions["notes"].setChecked(False)
    view.note_box.edit.setPlainText("")
    view.note_box.save_button.click()
    _wait_note_save(view, app)
    assert uid not in adapter.segment_notes(view.job_id)


def test_repetitions_and_find_replace(env_job):
    from folith.qt import adapter

    job_id = env_job
    assert adapter.repetitions(job_id, 0) == [2]
    assert adapter.propagate_translation(job_id, 0, [2]) == 1
    pairs = adapter.load_state(job_id)["pairs"]
    assert pairs[2]["target"] == pairs[0]["target"] and pairs[2]["human_edited"]
    assert adapter.repetitions(job_id, 0) == []

    matches = adapter.find_in_targets(adapter.load_state(job_id), "图书馆", "藏书楼")
    assert [item["index"] for item in matches] == [0, 1, 2]
    assert matches[1]["after"] == "藏书楼关门了。"
    result = adapter.replace_in_targets(job_id, "图书馆", "藏书楼", indexes=[1])
    assert result["staged"] == 1 and result["changed"] == 1
    assert adapter.load_state(job_id)["pairs"][1]["target"] == "藏书楼关门了。"
    assert adapter.find_in_targets(adapter.load_state(job_id), "") == []


@pytest.fixture()
def env_job(tmp_path, monkeypatch):
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path))
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path, raising=False)
    from folith.qt import adapter
    from tests.qt_inline_editor_test import _docx

    sources = ["The library opens.", "The library closes.", "The  library opens."]
    path = tmp_path / "rep.docx"
    path.write_bytes(_docx(sources))
    job_id = adapter.import_documents([path], adapter.EngineConfig(target_lang="简体中文"))[0].job_id
    state = core.load_job_state(job_id)
    state["paras"] = sources
    state["pairs"] = [{"source": sources[0], "target": "图书馆开门了。", "segment_uid": "s0"},
                      {"source": sources[1], "target": "图书馆关门了。", "segment_uid": "s1"},
                      {"source": sources[2], "target": "图书馆开放了。", "segment_uid": "s2"}]
    state["p1_done"] = state["p2_done"] = True
    core.save_job_state(job_id, state)
    return job_id


# ------------------------------------------------- 术语卡片就地编辑（#125） ------

def _term_chip_release(chip, modifiers=Qt.KeyboardModifier.NoModifier):
    return QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(5.0, 5.0),
                       Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, modifiers)


def test_term_chip_edit_action_is_discoverable_and_keeps_existing_interactions(qapp):
    from folith.qt.segment_assist import TermChip

    edited, inserted, activated = [], [], []
    chip = TermChip({"id": "g2", "source": "Nora", "target": "诺拉",
                     "status": "locked", "forbidden": ["娜拉"]}, 3)
    chip.editRequested.connect(edited.append)
    chip.insertRequested.connect(inserted.append)
    chip.activated.connect(activated.append)
    # 可发现的编辑动作：按钮在卡片里、有提示、有无障碍名、键盘可达。
    assert chip.isAncestorOf(chip.edit_button)
    assert not chip.edit_button.isHidden() and chip.edit_button.toolTip()
    assert chip.edit_button.accessibleName() == "编辑术语"
    assert chip.edit_button.focusPolicy() != Qt.FocusPolicy.NoFocus
    chip.edit_button.click()
    assert edited and edited[0]["id"] == "g2" and edited[0]["source"] == "Nora"
    # 现有交互原样保留：↵ 插入首选译名、点击定位、⌥点击插入。
    chip.insert_button.click()
    assert inserted == ["诺拉"]
    chip.mouseReleaseEvent(_term_chip_release(chip))
    assert activated and activated[0]["source"] == "Nora"
    chip.mouseReleaseEvent(
        _term_chip_release(chip, Qt.KeyboardModifier.AltModifier))
    assert inserted == ["诺拉", "诺拉"]
    # 键盘（回车 / 空格）仍定位，不会误触发编辑。
    from PySide6.QtGui import QKeyEvent

    chip.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                 Qt.KeyboardModifier.NoModifier))
    assert len(activated) == 2


def test_term_list_forwards_edit_and_change_key_guard_skips_untouched_polls(qapp):
    from folith.qt.segment_assist import TermList

    terms = [{"id": "g1", "source": "Midnight Library", "target": "午夜图书馆",
              "status": "locked", "forbidden": ["子夜图书馆"]}]
    listing = TermList()
    listing.set_terms(terms, {"Midnight Library": 3})
    first = listing.buttons[0]
    edited = []
    listing.editRequested.connect(edited.append)
    listing.buttons[0].edit_button.click()
    assert edited and edited[0]["id"] == "g1"
    # 每秒轮询带着同样的术语再来：不重建（不能有轮询重建回归）。
    listing.set_terms(terms, {"Midnight Library": 3})
    assert listing.buttons[0] is first, "内容没变时不能拆掉重建"
    # 术语修订成功之后首选译名变了：key 跟着变，卡片必须刷新。
    corrected = [dict(term, target="薇奥莱特的一生") for term in terms]
    listing.set_terms(corrected, {"Midnight Library": 3})
    assert listing.buttons[0] is first
    assert listing.buttons[0].target_label.text() == "薇奥莱特的一生"
    inserted = []
    listing.insertRequested.connect(inserted.append)
    first.insert_button.click()
    assert inserted == ["薇奥莱特的一生"]


def test_term_chip_edit_is_reachable_by_tab_and_activated_by_space(qapp):
    from PySide6.QtTest import QTest

    from folith.qt.segment_assist import TermChip

    chip = TermChip({"id": "g1", "source": "Nora", "target": "诺拉"}, 1)
    edited, activated, inserted = [], [], []
    chip.editRequested.connect(edited.append)
    chip.activated.connect(activated.append)
    chip.insertRequested.connect(inserted.append)
    try:
        chip.show()
        chip.activateWindow()
        chip.setFocus()
        qapp.processEvents()
        assert chip.hasFocus()
        QTest.keyClick(chip, Qt.Key.Key_Tab)
        assert chip.edit_button.hasFocus()
        QTest.keyClick(chip.edit_button, Qt.Key.Key_Space)
        assert edited == [chip.term]
        assert activated == [] and inserted == []
    finally:
        chip.close()


def test_term_edit_dialog_collects_fields_and_requires_preferred(qapp):
    from PySide6.QtWidgets import QDialog

    from folith.qt.dialogs import TermEditDialog

    dialog = TermEditDialog({"source": "Nora", "preferred": "诺拉", "status": "locked",
                             "forbidden": ["娜拉"], "domain": "文学", "note": "专名"})
    assert dialog.preferred_edit.text() == "诺拉"
    assert dialog.forbidden_edit.text() == "娜拉"
    dialog.preferred_edit.setText("薇奥莱特")
    dialog.forbidden_edit.setText("娜拉, 诺拉")
    dialog.status_box.setCurrentIndex(dialog.status_box.findData("rejected"))
    fields = dialog.values()
    assert fields["preferred"] == "薇奥莱特"
    assert fields["status"] == "rejected"
    assert fields["forbidden"] == ["娜拉", "诺拉"]
    # 空首选译名不能保存：对话框自己挡下来，不发更新请求。
    dialog.preferred_edit.setText("  ")
    dialog.ok_button.click()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert not dialog.ok_button.isEnabled()


# --- #761: two-row TermChip, no half-cut glyphs, unified action buttons ------

LONG_TERM = {
    "source": "Crown Colophon International Publishing Group",
    "target": "皇冠版权页国际出版集团",
    "status": "confirmed",
}


def _chip(term=None, count=3, width=300):
    from folith.qt.segment_assist import TermChip

    chip = TermChip(dict(term or LONG_TERM), count)
    chip.resize(width, max(48, chip.sizeHint().height()))
    return chip


def test_a_long_term_elides_with_an_ellipsis_instead_of_being_cut_glyph_by_glyph(qapp):
    """#761 acceptance: 30+ chars inside a 300 px inspector must not be cut mid-glyph."""
    chip = _chip()
    chip.show()
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    shown = chip.source_label.text()
    full = chip.source_label.fullText()
    assert full == LONG_TERM["source"], "the full text must survive for tooltip/a11y"
    assert chip.width() <= 310, chip.width()
    if len(shown) < len(full):
        assert shown.endswith("…"), f"expected an ellipsis, got {shown!r}"
        assert chip.source_label.toolTip() == full
    # the accessible name carries the pair, so a screen reader never sees the elided form
    assert LONG_TERM["source"] in chip.accessibleName()
    assert LONG_TERM["target"] in chip.accessibleName()


def test_the_chip_is_one_line_and_hover_moves_nothing(qapp):
    """两列一行：左边原文、末端译名。两个按钮浮在末端，指针来去文字都不动。"""
    chip = _chip()
    chip.show()
    qapp.processEvents()
    labels = (chip.source_label, chip.target_label)
    before = [chip.height(), *(label.geometry() for label in labels)]
    assert labels[0].geometry().center().y() == labels[1].geometry().center().y()
    chip.actions_box.set_lit(False)
    chip.actions_box.set_lit(True)
    qapp.processEvents()
    assert [chip.height(), *(label.geometry() for label in labels)] == before
    assert chip.rect().contains(chip.actions_box.geometry())
    # 平时看不见，但键盘一直走得到；焦点到了就显示。
    chip.actions_box.set_lit(False)
    assert not chip.edit_button.isHidden() and not chip.insert_button.isHidden()
    for button in (chip.edit_button, chip.insert_button):
        assert button.focusPolicy() & Qt.FocusPolicy.TabFocus
    chip.close()


def test_both_action_buttons_share_the_same_look(qapp):
    """#761: 编辑 and 插入 must be the same kind of light icon button."""
    chip = _chip()
    assert chip.edit_button.objectName() == "termEdit"
    assert chip.insert_button.objectName() == "termInsert"
    for button in (chip.edit_button, chip.insert_button):
        assert button.text() in ("✎", "↵")
        assert button.accessibleName(), "each action needs an accessible name"
    # the size/colour/hover live in the shared stylesheet rule (next test)


def test_the_stylesheet_treats_both_buttons_identically(qapp):
    """The rule that made them look different was #termEdit having no rule at all."""
    import pathlib
    import re
    css = pathlib.Path("folith/qt/workbench_style.py").read_text(encoding="utf-8")
    assert re.search(r"QToolButton#termEdit, QToolButton#termInsert \{", css), (
        "the two buttons must share one rule, otherwise #termEdit falls back to the "
        "default QToolButton chrome (the grey chip in the issue)")
    # 平时看不见，指针或键盘焦点到了这一行才着色；两个按钮每个状态都同进同出。
    for state in ("", ":hover", ":focus", ":disabled"):
        assert re.search(rf'#termEdit\[lit="true"\]{state}, QToolButton#termInsert\[lit="true"\]{state}[ ,]',
                         css), state


def test_rtl_puts_the_source_on_the_right_and_the_actions_on_the_left(qapp):
    """#761: in RTL the source starts on the right; the target ends the line on the left."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from folith.qt.segment_assist import TermChip

    app = QApplication.instance()
    previous = app.layoutDirection()
    try:
        set_layout_direction(app, Qt.LayoutDirection.RightToLeft)
        chip = TermChip(dict(LONG_TERM), 3)
        chip.resize(300, 90)
        chip.show()
        app.processEvents()
        assert chip.layoutDirection() == Qt.LayoutDirection.RightToLeft
        assert chip.source_label.geometry().x() > chip.target_label.geometry().x(), (
            "RTL: the source must start on the right, the target on the left")
        # The floating actions sit at the end of the line, over the target.
        assert chip.actions_box.geometry().x() == 0
        chip.close()
    finally:
        set_layout_direction(app, previous)


# --- #765: toolbar / inspector noise -------------------------------------

def test_no_two_structural_buttons_share_a_name():
    """#765: 文档结构 (toolbar) and 段落结构 (inspector) must be distinguishable."""
    from PySide6.QtWidgets import QApplication
    from folith.qt.views import WorkbenchView

    QApplication.instance() or QApplication([])
    view = WorkbenchView(None)
    toolbar_label = view.outline_button.text()
    segment_label = view.structure_button.text()
    assert toolbar_label != segment_label, (
        f"two buttons still read the same: {toolbar_label!r}")
    assert toolbar_label.rstrip("…") not in segment_label.replace("…", "")
    view.close()


def test_the_search_placeholder_fits_the_default_width():
    """#765: `搜索原文或译文，或…` was elided at the default width."""
    from PySide6.QtWidgets import QApplication
    from folith.qt.views import WorkbenchView

    QApplication.instance() or QApplication([])
    view = WorkbenchView(None)
    view.resize(1280, 900)
    view.show()
    QApplication.processEvents()
    placeholder = view.search_edit.placeholderText()
    metrics = view.search_edit.fontMetrics()
    needed = metrics.horizontalAdvance(placeholder)
    available = view.search_edit.width() - 16     # text margins
    assert available >= needed, (
        f"placeholder needs {needed}px but the field offers {available}px: {placeholder!r}")
    view.close()


def test_the_save_note_button_hides_when_there_is_nothing_to_save():
    """#765: a disabled 保存批注 was nearly unreadable; hide it instead."""
    from PySide6.QtWidgets import QApplication
    from folith.qt.segment_assist import NoteBox

    QApplication.instance() or QApplication([])
    box = NoteBox()
    box.set_note(None)
    assert box.save_button.isHidden(), "no note, no edit -> nothing to save"
    box.edit.setPlainText("一句批注")
    assert not box.save_button.isHidden()
    assert box.save_button.isEnabled()
    box.edit.setPlainText("")
    assert box.save_button.isHidden(), "back to clean hides it again"
    box.close()


@pytest.mark.parametrize("lang", ["zh-CN", "en", "de", "es", "fr", "ru", "ar"])
def test_placeholders_fit_at_1280_in_every_language(lang):
    """#765 / CX-92 blocker 3: no placeholder may be elided at 1280 px."""
    from PySide6.QtWidgets import QApplication
    from folith.qt import i18n
    from folith.qt.views import WorkbenchView
    from folith.qt import adapter
    from folith.workbench_rows import WorkbenchRow

    QApplication.instance() or QApplication([])
    # set_language returns the NEW code, not the previous one
    previous = i18n._state["code"]   # noqa: SLF001 - tests may read it
    i18n.set_language(lang)
    try:
        view = WorkbenchView(None)
        view.resize(1280, 900)
        state = {"job_id": "j", "target_lang": "简体中文",
                 "pairs": [{"index": 1, "source": "a", "target": "b"}]}
        rows = [WorkbenchRow(index=0, segment_uid="u0", source="a", target="b",
                             status="reviewed", reviewed=True, human_edited=False,
                             excluded=False)]
        config = adapter.EngineConfig(target_lang="简体中文")
        view.load("j", config, state, rows, [])
        view.apply("j", state, rows, {}, [])
        view.show()
        QApplication.processEvents()
        for name, widget in (("search", view.search_edit),
                             ("assist", view.assist_input)):
            text = widget.placeholderText()
            needed = widget.fontMetrics().horizontalAdvance(text)
            available = widget.width() - 16
            assert available >= needed, (
                f"{lang}/{name}: {needed}px needed, {available}px available: {text!r}")
        view.close()
    finally:
        i18n.set_language(previous)


@pytest.mark.parametrize("lang", ["zh-CN", "en", "de", "es", "fr", "ru", "ar"])
def test_placeholders_fit_with_a_font_twice_as_wide(lang, monkeypatch):
    """Windows 和 Linux 的字体更宽：放不下整句时换短的，不写半句。"""
    from PySide6.QtGui import QFontMetrics

    real = QFontMetrics.horizontalAdvance
    monkeypatch.setattr(QFontMetrics, "horizontalAdvance",
                        lambda self, *args: real(self, *args) * 2)
    test_placeholders_fit_at_1280_in_every_language(lang)


def _wide_enough(view, app) -> None:
    """表格宽到放得下整句，字体多宽都一样。"""
    view.resize(900 + 2 * view.search_edit.sizeHint().width(), 800)
    _pump(app)


def test_the_search_prompt_is_whole_when_there_is_room_and_short_when_not(bench):  # noqa: F811
    view, app = bench
    field = view.search_edit
    whole, short = "搜索原文、译文或段号", "搜索"
    _wide_enough(view, app)
    assert field.placeholderText() == whole
    assert field.hint.isVisibleTo(field)
    # 不经布局，直接给一个刚好放得下短句的宽度：键帽让位，短句写全。
    field.setMinimumWidth(0)
    field.setMaximumWidth(field.fontMetrics().horizontalAdvance(short) + 32 + 16)
    _pump(app)
    assert field.placeholderText() == short
    assert not field.hint.isVisibleTo(field)
    # 不管写的是哪一句，读屏名称和悬停提示都是完整的。
    assert field.accessibleName() == whole and "段号" in field.toolTip()


def test_resizing_back_and_forth_settles_on_one_prompt_per_width(bench):  # noqa: F811
    """换一句提示不改变搜索框想要的宽度；同一个宽度永远得到同一句、同样宽。"""
    view, app = bench
    field = view.search_edit
    _wide_enough(view, app)
    wide, wanted = view.width(), field.sizeHint()
    seen: dict[int, set] = {}
    for width in (wide, 760, wide, 760, 900, wide, 900, 760):
        view.resize(width, 800)
        _pump(app)
        settled = (field.placeholderText(), field.width())
        for _ in range(5):
            app.processEvents()
            assert (field.placeholderText(), field.width()) == settled, "停下来以后不再变"
        assert field.sizeHint() == wanted
        seen.setdefault(width, set()).add(settled)
    assert all(len(results) == 1 for results in seen.values()), seen


# --- B-135 / #764: row status, header alignment, offscreen hint, W-80 a11y --

def _loaded_bench(rows=None, *, lang="zh-CN", width=1280):
    from PySide6.QtWidgets import QApplication
    from folith.qt import adapter, i18n
    from folith.qt.views import WorkbenchView
    from folith.workbench_rows import WorkbenchRow

    app = QApplication.instance() or QApplication([])
    previous = i18n._state["code"]            # noqa: SLF001
    i18n.set_language(lang)
    rows = rows or [
        WorkbenchRow(index=i, segment_uid=f"u{i}", source=f"source {i}",
                     target=f"target {i}", status="待审校", reviewed=False,
                     human_edited=False, excluded=False)
        for i in range(40)
    ]
    state = {"job_id": "j", "target_lang": "简体中文",
             "pairs": [{"index": r.index + 1, "source": r.source,
                        "target": r.target} for r in rows]}
    view = WorkbenchView(None)
    view.resize(width, 800)
    view.load("j", adapter.EngineConfig(target_lang="简体中文"), state, rows, [])
    view.apply("j", state, rows, {}, [])
    view.show()
    app.processEvents()
    return view, previous


def test_the_grid_announces_its_segment_count():
    """W-80: entering the table used to say only 「表格」."""
    view, previous = _loaded_bench()
    try:
        name = view.segment_list.accessibleName()
        assert "40" in name and "段" in name, name
    finally:
        view.close()
        from folith.qt import i18n
        i18n.set_language(previous)


def test_a_row_is_named_by_its_number_and_described_by_its_state():
    """W-80: Name 「第 N 段」, description carries the state words."""
    from PySide6.QtCore import Qt
    from folith.workbench_rows import WorkbenchRow

    rows = [
        WorkbenchRow(index=0, segment_uid="u0", source="a", target="b",
                     status="已审校", reviewed=True, human_edited=False,
                     excluded=False),
        WorkbenchRow(index=1, segment_uid="u1", source="c", target="d",
                     status="待审校", reviewed=False, human_edited=False,
                     excluded=False, stale_draft=True),
    ]
    view, previous = _loaded_bench(rows)
    try:
        model = view.segment_list.model()
        first = model.index(0, 0)
        assert model.data(first, Qt.ItemDataRole.AccessibleTextRole) == "第 1 段"
        assert "已审校" in model.data(first, Qt.ItemDataRole.AccessibleDescriptionRole)
        second = model.index(1, 0)
        # an outdated draft is its own state, never dressed up as a QA warning
        assert "草稿已过期" in model.data(second, Qt.ItemDataRole.AccessibleDescriptionRole)
        # the source/target cells carry their full text for a screen reader
        assert model.data(model.index(0, 1), Qt.ItemDataRole.AccessibleTextRole) == "a"
    finally:
        view.close()
        from folith.qt import i18n
        i18n.set_language(previous)


def test_headers_follow_the_reading_edge():
    """#764: LTR headers align left, RTL headers align right."""
    from PySide6.QtCore import Qt
    from folith.qt import i18n

    view, previous = _loaded_bench(lang="zh-CN")
    try:
        align = view.segment_list.horizontalHeader().defaultAlignment()
        assert align & Qt.AlignmentFlag.AlignLeft
        view.close()
    finally:
        i18n.set_language(previous)

    view, previous = _loaded_bench(lang="ar")
    try:
        view.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        view._apply_header_alignment()
        align = view.segment_list.horizontalHeader().defaultAlignment()
        assert align & Qt.AlignmentFlag.AlignRight
    finally:
        view.close()
        i18n.set_language(previous)


def test_the_offscreen_hint_appears_and_scrolls_back():
    """#764: scrolling the selected segment away shows one hint, and it returns."""
    view, previous = _loaded_bench()
    try:
        view.segment_list.selectRow(0)
        view._update_offscreen_hint()
        assert view.offscreen_hint.isHidden(), "a visible selection needs no hint"

        view.segment_list.scrollToBottom()
        view._update_offscreen_hint()
        assert not view.offscreen_hint.isHidden(), "the selection scrolled away"
        assert "第 1 段" in view.offscreen_hint.text()

        view._scroll_to_current_segment()
        view._update_offscreen_hint()
        assert view.offscreen_hint.isHidden(), "back in view -> hide again"
    finally:
        view.close()
        from folith.qt import i18n
        i18n.set_language(previous)


def test_the_row_header_speaks_the_segment_and_its_state():
    """CX-96 item 4: Qt's row header used to say only the bare number."""
    from PySide6.QtCore import Qt
    from folith.workbench_rows import WorkbenchRow

    from folith.qt.segment_table import SegmentTableModel

    rows = [WorkbenchRow(index=4, segment_uid="u4", source="a", target="b",
                         status="已审校", reviewed=True, human_edited=False,
                         excluded=False)]
    model = SegmentTableModel(("段", "原文", "译文"))
    model.replace_rows("j", rows, {}, {})
    name = model.headerData(0, Qt.Orientation.Vertical,
                            Qt.ItemDataRole.AccessibleTextRole)
    desc = model.headerData(0, Qt.Orientation.Vertical,
                            Qt.ItemDataRole.AccessibleDescriptionRole)
    assert name == "第 5 段", name
    assert "已审校" in desc, desc


def test_the_hint_is_anchored_inside_the_grid_and_hides_off_the_translate_page():
    """CX-96 blocker 2: it was parented to the workbench and overlapped the bar."""
    view, previous = _loaded_bench()
    try:
        hint = view.offscreen_hint
        assert hint.parent() is view.segment_list.viewport(), (
            "the hint must live inside the table viewport")
        view.segment_list.selectRow(0)
        view.segment_list.scrollToBottom()
        view._update_offscreen_hint()
        assert not hint.isHidden()
        # inside the viewport's own rectangle
        assert 0 <= hint.y() and hint.y() + hint.height() <= view.segment_list.viewport().height()
        # hiding it off the translate page
        view.offscreen_hint.setVisible(False)
        view.show_page("review") if hasattr(view, "show_page") else None
        view._sync_stage_page()
        assert hint.isHidden(), "the review page must not inherit the hint"
    finally:
        view.close()
        from folith.qt import i18n
        i18n.set_language(previous)




def test_the_row_header_description_matches_the_cell_on_load_and_after_a_delta():
    """CX-99 item 2: the header description must follow the rows, not lag behind."""
    from PySide6.QtCore import Qt
    from folith.qt.segment_table import SegmentTableModel
    from folith.workbench_rows import WorkbenchRow

    def row(index, uid, reviewed=False, stale=False):
        return WorkbenchRow(index=index, segment_uid=uid, source="a", target="b",
                            status="已审校" if reviewed else "待审校",
                            reviewed=reviewed, human_edited=False, excluded=False,
                            stale_draft=stale)

    model = SegmentTableModel(("段", "原文", "译文"))
    model.replace_rows("j", [row(0, "u0", reviewed=True), row(1, "u1", stale=True)],
                       {}, {})
    for position in (0, 1):
        header = model.headerData(position, Qt.Orientation.Vertical,
                                  Qt.ItemDataRole.AccessibleDescriptionRole)
        cell = model.data(model.index(position, 0),
                          Qt.ItemDataRole.AccessibleDescriptionRole)
        assert header == cell, (position, header, cell)

    # an incremental update must refresh the header for the touched row only
    updated = [row(0, "u0", reviewed=True), row(1, "u1", reviewed=True)]
    model.update_rows(updated, [1])
    header = model.headerData(1, Qt.Orientation.Vertical,
                              Qt.ItemDataRole.AccessibleDescriptionRole)
    cell = model.data(model.index(1, 0), Qt.ItemDataRole.AccessibleDescriptionRole)
    assert header == cell, (header, cell)
    assert "已审校" in header, header


def _slow_note(monkeypatch, *, delay=0.0, fail_first=False):
    """Patch the controller's writer and return (started, release, written)."""
    from folith.qt import note_save

    started = threading.Event()
    release = threading.Event()
    written = []
    state = {"calls": 0}
    real = note_save.write_note

    def slow(job_id, uid, text):
        state["calls"] += 1
        written.append((uid, str(text or "").strip()))
        started.set()
        assert release.wait(5), "test never released the note writer"
        if fail_first and state["calls"] == 1:
            raise OSError("disk full")
        if delay:
            time.sleep(delay)
        return real(job_id, uid, text)

    monkeypatch.setattr(note_save, "write_note", slow)
    return started, release, written


def test_note_save_runs_off_the_gui_and_updates_one_row(bench, monkeypatch):  # noqa: F811
    from folith.qt import adapter

    view, app = bench
    uid = view._all_rows[0].segment_uid
    started, release, _written = _slow_note(monkeypatch)
    renders = []
    original_render = view._render_segments
    monkeypatch.setattr(view, "_render_segments",
                        lambda: renders.append(1) or original_render())
    view.select_segment(0)
    view.note_box.edit.setPlainText("客户要求保留英文书名")
    began = time.monotonic()
    view.note_box.save_button.click()
    elapsed = time.monotonic() - began
    assert elapsed < 0.5, f"note save blocked the GUI slot for {elapsed:.2f}s"
    assert started.wait(2), "the writer must run on the worker task"
    assert view._note_saver.busy
    ticks = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    _pump(app, 0.2)
    timer.stop()
    assert len(ticks) >= 5, (
        f"GUI timer ticked only {len(ticks)} times while the note writer was blocked")
    release.set()
    _wait_note_save(view, app)
    assert adapter.segment_notes(view.job_id)[uid]["text"] == "客户要求保留英文书名"
    assert view._notes[uid]["text"] == "客户要求保留英文书名"
    row_position = view._rows.index(view._all_rows[0])
    assert _mark(view, row_position) == "message"
    assert renders == [], "saving a note must not rebuild the whole table"


def test_note_saves_are_serial_and_the_last_value_wins(bench, monkeypatch):  # noqa: F811
    from folith.qt import adapter

    view, app = bench
    uid = view._all_rows[0].segment_uid
    started, release, written = _slow_note(monkeypatch, delay=0.03)
    view.select_segment(0)
    for text in ("第一版", "第二版", "最终版"):
        view.note_box.edit.setPlainText(text)
        view.note_box.save_button.click()
        app.processEvents()
    assert started.wait(2)
    release.set()
    _wait_note_save(view, app)
    assert adapter.segment_notes(view.job_id)[uid]["text"] == "最终版"
    assert written[-1] == (uid, "最终版")
    assert all(value != "第二版" for _uid, value in written), (
        "a queued superseded value must not be written")


def test_failed_note_save_keeps_the_editor_text_and_can_retry(bench, monkeypatch):  # noqa: F811
    from folith.qt import adapter

    view, app = bench
    uid = view._all_rows[0].segment_uid
    started, release, written = _slow_note(monkeypatch, fail_first=True)
    view.select_segment(0)
    view.note_box.edit.setPlainText("失败也要保留")
    view.note_box.save_button.click()
    assert started.wait(2)
    release.set()
    _wait_note_save(view, app)
    assert view.note_box.edit.toPlainText() == "失败也要保留"
    assert view.note_box.save_button.isEnabled()
    assert "批注保存失败" in view.segment_status.text()
    assert uid not in adapter.segment_notes(view.job_id)

    # Retry: the next attempt writes the still-present editor text.
    release.clear()
    view.note_box.save_button.click()
    assert started.wait(2)
    release.set()
    _wait_note_save(view, app)
    assert adapter.segment_notes(view.job_id)[uid]["text"] == "失败也要保留"
    assert len(written) == 2


def test_switching_segment_does_not_clobber_the_new_editor(bench, monkeypatch):  # noqa: F811
    from folith.qt import adapter

    view, app = bench
    first_uid = view._all_rows[0].segment_uid
    started, release, _written = _slow_note(monkeypatch)
    view.select_segment(0)
    view.note_box.edit.setPlainText("第一段的批注")
    view.note_box.save_button.click()
    assert started.wait(2)
    view.select_segment(1)
    app.processEvents()
    release.set()
    _wait_note_save(view, app)
    assert adapter.segment_notes(view.job_id)[first_uid]["text"] == "第一段的批注"
    assert view._loaded_uid == view._all_rows[1].segment_uid
    assert view.note_box.edit.toPlainText() == ""
    assert _mark(view, view._rows.index(view._all_rows[0])) == "message"


def test_notes_filter_follows_a_background_save_and_delete(bench, monkeypatch):  # noqa: F811
    from folith.qt import adapter

    view, app = bench
    uid = view._all_rows[0].segment_uid
    started, release, _written = _slow_note(monkeypatch)
    view.filter_actions["notes"].setChecked(True)
    app.processEvents()
    view._note_saver.save(view.job_id, uid, "筛选要看到")
    assert started.wait(2)
    release.set()
    _wait_note_save(view, app)
    assert view.filtered_indexes() == [0]
    assert [row.index for row in view._rows] == [0]

    release.clear()
    view._note_saver.save(view.job_id, uid, "")
    assert started.wait(2)
    release.set()
    _wait_note_save(view, app)
    assert uid not in adapter.segment_notes(view.job_id)
    assert view.filtered_indexes() == []
    assert view._rows == []


def test_reopening_the_task_shows_the_saved_note(bench, monkeypatch):  # noqa: F811
    from folith.qt import adapter

    view, app = bench
    uid = view._all_rows[0].segment_uid
    started, release, _written = _slow_note(monkeypatch)
    view.select_segment(0)
    view.note_box.edit.setPlainText("重开后仍应在")
    view.note_box.save_button.click()
    assert started.wait(2)
    release.set()
    _wait_note_save(view, app)

    state = adapter.load_state(view.job_id)
    view.load(view.job_id, adapter.EngineConfig(target_lang="简体中文"),
              state, adapter.segment_rows(view.job_id, state), [])
    view.select_segment(0)
    app.processEvents()
    assert view.note_box.edit.toPlainText() == "重开后仍应在"
    assert uid in view._notes


def test_flush_waits_for_the_queued_note_and_writes_the_last_value(bench, monkeypatch):  # noqa: F811
    from folith.qt import adapter

    view, app = bench
    uid = view._all_rows[0].segment_uid
    started, release, written = _slow_note(monkeypatch)
    view._note_saver.save(view.job_id, uid, "第一条")
    assert started.wait(2)
    view._note_saver.save(view.job_id, uid, "最后一条")
    assert view._note_saver.busy
    QTimer.singleShot(50, release.set)
    assert view._note_saver.flush(3000) is True
    assert adapter.segment_notes(view.job_id)[uid]["text"] == "最后一条"
    assert written[-1] == (uid, "最后一条")


def test_flush_reports_a_timeout_instead_of_claiming_success(bench, monkeypatch):  # noqa: F811
    from folith.qt import adapter

    view, app = bench
    uid = view._all_rows[0].segment_uid
    started, release, _written = _slow_note(monkeypatch)
    view._note_saver.save(view.job_id, uid, "第一条")
    assert started.wait(2)
    view._note_saver.save(view.job_id, uid, "第二条")
    assert view._note_saver.flush(50) is False
    release.set()
    _wait_note_save(view, app)
    assert adapter.segment_notes(view.job_id)[uid]["text"] == "第二条"


def test_switching_tasks_flushes_the_previous_note_queue(bench, monkeypatch):  # noqa: F811
    import core
    from folith.qt import adapter

    view, app = bench
    old_job = view.job_id
    uid = view._all_rows[0].segment_uid
    other = core.new_job_state("other.docx")
    other.update({
        "paras": ["Other source."], "pairs": [
            {"source": "Other source.", "target": "另一段。", "segment_uid": "o0"}],
        "p1_done": True, "p2_done": True, "target_lang": "简体中文"})
    core.save_job_state("note-switch-other", other)
    started, release, _written = _slow_note(monkeypatch)
    view._note_saver.save(view.job_id, uid, "切任务前第一条")
    assert started.wait(2)
    view._note_saver.save(view.job_id, uid, "切任务前最后一条")
    QTimer.singleShot(50, release.set)
    view.load("note-switch-other", adapter.EngineConfig(target_lang="简体中文"),
              other, adapter.segment_rows("note-switch-other", other), [])
    app.processEvents()
    assert view.job_id == "note-switch-other"
    # The old task's file is the one the queue was writing.
    from folith.qt import note_store
    assert note_store.read_notes(old_job)[uid]["text"] == "切任务前最后一条"
    assert note_store.read_notes(view.job_id) == {}


def test_exit_flush_timeout_is_reported_not_silently_ignored():
    from folith.qt import note_save

    class Saver:
        def flush(self, _timeout):
            return False

    class View:
        _note_saver = Saver()

    class Window:
        workbench = View()
        _exit_in_progress = True
        _pending_update = True

        def __init__(self):
            self.logs, self.notices, self.criticals = [], [], []

        def _log(self, text):
            self.logs.append(text)

        def _notice(self, text, **_kwargs):
            self.notices.append(text)

        def _critical(self, title, text):
            self.criticals.append((title, text))

    window = Window()
    assert note_save.drain_before_exit(window, 10) is False
    assert window.criticals and "批注" in window.criticals[0][0]
    assert window._exit_in_progress is False
    assert note_save.drain_before_exit(window, 10, forced=True) is True
    assert window.notices


def test_closing_the_view_flushes_the_queued_note(bench, monkeypatch):  # noqa: F811
    from folith.qt import note_store

    view, app = bench
    job_id = view.job_id
    uid = view._all_rows[0].segment_uid
    started, release, _written = _slow_note(monkeypatch)
    view._note_saver.save(job_id, uid, "视图关闭前第一条")
    assert started.wait(2)
    view._note_saver.save(job_id, uid, "视图关闭前最后一条")
    QTimer.singleShot(50, release.set)
    view.close()
    app.processEvents()
    assert note_store.read_notes(job_id)[uid]["text"] == "视图关闭前最后一条"


def test_flush_reports_a_failed_write_as_not_saved(bench, monkeypatch):  # noqa: F811
    view, app = bench
    uid = view._all_rows[0].segment_uid
    started, release, _written = _slow_note(monkeypatch, fail_first=True)
    view._note_saver.save(view.job_id, uid, "写失败")
    assert started.wait(2)
    QTimer.singleShot(50, release.set)
    assert view._note_saver.flush(3000) is False
    assert "批注保存失败" in view.segment_status.text()


def test_note_store_writes_through_a_unique_temporary_name(bench, monkeypatch):  # noqa: F811
    import os
    from pathlib import Path

    from folith.qt import note_store

    view, _app = bench
    seen = []
    real_replace = note_store.os.replace

    def capture(source, target):
        seen.append(Path(source))
        return real_replace(source, target)

    monkeypatch.setattr(note_store.os, "replace", capture)
    note_store.write_note(view.job_id, view._all_rows[0].segment_uid, "临时名")
    assert len(seen) == 1
    assert seen[0].name.startswith(".") and seen[0].name.endswith(".tmp")
    assert str(os.getpid()) in seen[0].name
    assert not seen[0].exists()


def test_candidate_diff_uses_soft_theme_tokens_and_refreshes_on_theme_change(qapp):
    from folith.qt import segment_assist, style, theme

    style.apply_theme(qapp, "light")
    box = segment_assist.CandidateBox()
    item = {
        "candidate_id": "c1", "status": "pending", "candidate_target": "共有 13 个",
        "current_target": "共有 12 个",
        "diff": {"chunks": [
            {"tag": "equal", "text": "共有 "},
            {"tag": "delete", "text": "12"},
            {"tag": "insert", "text": "13"},
            {"tag": "equal", "text": " 个"},
        ]},
    }
    try:
        for name in ("light", "dark"):
            style.apply_theme(qapp, name)
            box.setVisible(True)
            box._key = None
            box.set_candidates([item])
            html = box.proposal.text()
            tokens = theme.tokens(name)
            assert tokens["success-soft"] in html and tokens["success"] in html
            assert tokens["danger-soft"] in html and tokens["danger"] in html
            assert "#1f7a4d" not in html and "#7a1f1f" not in html and "#e8b4b4" not in html
            # A palette change while the card is open repaints from the current theme.
            style.apply_theme(qapp, "dark" if name == "light" else "light")
            box.changeEvent(QEvent(QEvent.Type.PaletteChange))
            other = theme.tokens("dark" if name == "light" else "light")
            assert other["success-soft"] in box.proposal.text()
            assert other["danger-soft"] in box.proposal.text()
    finally:
        style.apply_theme(qapp, "light")
        box.close()
