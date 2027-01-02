"""#478：项目页风格指南上方的「已确认的规则」与「候选」两组。"""
from __future__ import annotations

import html
import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_QT_NONINTERACTIVE", "1")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from folith import project as project_core  # noqa: E402
from folith.application import style_rule_ops as ops  # noqa: E402
from folith.qt import prompts  # noqa: E402


@pytest.fixture(scope="module")
def app():
    from folith.qt import style

    instance = QApplication.instance() or QApplication([])
    style.apply_theme(instance, "light")
    return instance


@pytest.fixture()
def env(tmp_path, monkeypatch):
    data = tmp_path / "out"
    data.mkdir()
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    import core
    from folith import project_digest

    monkeypatch.setattr(core, "OUTPUT_DIR", data, raising=False)
    project_digest.clear()
    project = core.create_project("海岸三部曲", source_lang="English",
                                  target_lang="简体中文")
    return {"core": core, "tmp": tmp_path, "project": project,
            "pid": project["project_id"]}


def _pairs(before: str, after: str, *, prefix: str = "请问", suffix: str = "吗？",
           source: str = "Are you coming?"):
    return [
        {"source": f"{source} {x}", "target": f"{prefix}{after}{x}{suffix}",
         "human_edited": True,
         "_translation_edit_restore": {"target": f"{prefix}{before}{x}{suffix}"}}
        for x in ("来了", "吃了", "看过")
    ]


def _add_job(core, pid, job_id, filename, pairs, *, source="English",
             target="简体中文"):
    state = core.new_job_state(filename)
    state["project_id"] = pid
    state["source_lang"], state["target_lang"] = source, target
    state["pairs"] = list(pairs)
    core.save_job_state(job_id, state)
    return state


def _detail(env, updated_at=None, *, pid=None):
    from folith.qt import adapter

    detail = adapter.project_detail(pid or env["pid"])
    for task in detail.get("tasks") or []:
        if updated_at and task["job_id"] in updated_at:
            task["updated_at"] = updated_at[task["job_id"]]
    return detail


def _wait(app, predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _panel(app, env, *, updated_at=None):
    from folith.qt.style_rules_panel import StyleRulesPanel

    panel = StyleRulesPanel()
    panel.set_project_state(env["pid"], _detail(env, updated_at))
    return panel


def _project(env):
    return env["core"].load_project(env["pid"])


def _assert_old_new_markup(markup, old_word, new_word, secondary, primary):
    assert f"color: {secondary}; text-decoration: line-through;" in markup
    assert f"<s>{html.escape(old_word)}</s>" in markup
    assert f"<b><span style=\"color: {primary};\">{html.escape(new_word)}</span></b>" in markup


def _seed_rule(env, job_id, text="称呼读者用「你」。"):
    candidate = ops.candidate_rows(job_id)[0]["candidate"]
    ops.confirm_candidate(job_id, candidate, text, "user", actor_type="human")
    return ops.candidate_key(candidate)


def test_confirmed_rules_show_source_budget_and_delete_with_confirmation(
        env, app, monkeypatch):
    core = env["core"]
    _add_job(core, env["pid"], "rule-src", "守灯人.docx", _pairs("您", "你"))
    _seed_rule(env, "rule-src", "称呼读者用「你」，不用「您」。")
    panel = _panel(app, env)
    assert len(panel.rule_rows) == 1
    row = panel.rule_rows[0]
    assert row.rule_label.text() == "称呼读者用「你」，不用「您」。"
    assert row.source_label.text() == "修改中确认"
    assert "守灯人.docx" in row.source_label.toolTip() and "3 段" in row.source_label.toolTip()
    assert row.delete_button.toolTip() == "删除"
    assert row.delete_button.accessibleName() == "删除"
    assert row.source_button.toolTip() == "看出处"
    assert row.source_button.accessibleName() == "看出处"
    assert "1,200" in panel.budget_label.text()
    assert panel.budget_bar.accessibleName() == panel.budget_label.text()

    # 「看出处」跳到来源段落。
    seen: list[tuple[str, int]] = []
    panel.sourceRequested.connect(lambda job, index: seen.append((job, index)))
    row.source_button.click()
    assert seen == [("rule-src", 0)]

    asked: list[tuple[str, str, dict]] = []

    def refuse(*args, **kwargs):
        asked.append((args[1], args[2], kwargs))
        return False

    monkeypatch.setattr(prompts.ConfirmDialog, "ask", refuse)
    row.delete_button.click()
    assert len(asked) == 1
    assert asked[0][0] == "删除规则"
    assert "删除这条规则" in asked[0][1]
    assert asked[0][2]["yes"] == "删除" and asked[0][2]["no"] == "取消"
    assert len(_project(env)["style_rules"]) == 1

    monkeypatch.setattr(prompts.ConfirmDialog, "ask", lambda *a, **k: True)
    row.delete_button.click()
    assert _wait(app, lambda: not panel._write_busy and not panel.rule_rows)
    assert _project(env)["style_rules"] == []


def test_rules_are_written_edited_and_switched_off_in_the_list(env, app):
    panel = _panel(app, env)
    notes = []
    panel.changed.connect(notes.append)
    panel.start_new_rule()
    assert not panel.editor.save_button.isEnabled() and not panel.has_unsaved_changes()
    panel.editor.edit.setPlainText("长辈称“您”")
    assert panel.has_unsaved_changes()
    panel.set_project_state(env["pid"], _detail(env))          # 后台刷新不吃掉正在写的字
    assert panel.editor.edit.text() == "长辈称“您”"
    panel.start_new_rule()                                      # 没保存就不换到另一条
    assert not panel.editor.error_label.isHidden()
    panel.editor.save_button.click()
    assert _wait(app, lambda: panel.editor is None and len(panel.rule_rows) == 1)
    assert panel.rule_rows[0].source_label.text() == "手写" and not panel.has_unsaved_changes()

    panel.rule_rows[0].edit_button.click()
    panel.editor.edit.setPlainText("长辈称“您”，平辈称“你”")
    panel.editor.save_button.click()
    assert _wait(app, lambda: panel.editor is None and not panel._write_busy)
    assert [rule["rule"] for rule in _project(env)["style_rules"]] == ["长辈称“您”，平辈称“你”"]

    panel.rule_rows[0].check.click()
    assert _wait(app, lambda: panel.rule_rows[0].source_label.text() == "已停用")
    assert _project(env)["style_rules"][0]["disabled"] is True
    panel.rule_rows[0].check.click()
    assert _wait(app, lambda: panel.rule_rows[0].source_label.text() == "手写")
    assert not _project(env)["style_rules"][0].get("disabled")
    assert "规则已保存。" in notes


def test_a_failed_switch_goes_back_and_says_why(env, app, monkeypatch):
    ops.add_rule(env["pid"], "章节标题不加句号")
    panel = _panel(app, env)
    notes = []
    panel.changed.connect(notes.append)

    def broken(*_args, **_kwargs):
        raise ValueError("磁盘已满")
    monkeypatch.setattr(ops, "set_rule_enabled", broken)
    panel.rule_rows[0].check.click()
    assert _wait(app, lambda: notes)
    assert "磁盘已满" in notes[0] and panel.rule_rows[0].check.isChecked()


def test_guide_fields_are_rows_and_search_narrows_the_list(env, app):
    from folith import project_style_assets

    ops.add_rule(env["pid"], "章节标题不加句号")
    project_style_assets.save(env["pid"], {"punctuation": "书名用《》", "banned_words": ["综上所述", "总而言之"]})
    panel = _panel(app, env)
    assert [row.rule_label.text() for row in panel.rule_rows] == [
        "章节标题不加句号", "标点：书名用《》", "禁用词：综上所述、总而言之"]
    guide = panel.rule_rows[1]
    assert guide.source_label.text() == "风格指南" and guide.delete_button.isHidden()
    asked = []
    panel.guideFieldRequested.connect(asked.append)
    guide.edit_button.click()
    assert asked == ["punctuation"]
    guide.check.click()
    assert _wait(app, lambda: panel.rule_rows[1].source_label.text() == "已停用")
    assert _project(env)["style_guide_disabled"] == ["punctuation"]
    panel.set_filter("综上")
    assert [row.rule_label.text() for row in panel.rule_rows] == ["禁用词：综上所述、总而言之"]
    panel.set_filter("没有这条")
    assert panel.rule_rows == []


def test_candidates_only_from_selected_book_and_default_is_most_recent(
        env, app, monkeypatch):
    core = env["core"]
    _add_job(core, env["pid"], "book-old", "旧书.docx", _pairs("您", "你"))
    _add_job(core, env["pid"], "book-new", "新书.docx",
             _pairs("旅馆", "客栈", prefix="他们住", suffix="。"))
    thread_ids: list[int] = []
    original = ops.candidate_rows

    def spy(job_id):
        thread_ids.append(threading.get_ident())
        return original(job_id)

    from folith.qt import style_rules_panel as module

    monkeypatch.setattr(module, "_scan_task", spy)
    panel = _panel(app, env, updated_at={
        "book-old": "2026-12-01T10:00:00+00:00",
        "book-new": "2026-12-05T10:00:00+00:00",
    })
    assert panel.selected_job_id() == "book-new"
    assert panel.book_combo.currentText() == "新书.docx"
    assert panel.book_combo.accessibleName() == "选择书"
    assert _wait(app, lambda: panel._candidates_loaded and panel.candidate_cards)
    assert [card.candidate.after for card in panel.candidate_cards.values()] == ["客栈"]
    assert all(thread_id != threading.get_ident() for thread_id in thread_ids)
    assert "从你改过的译文里找到 1 条" in panel.candidates_summary.text()

    # 换书后旧书的候选立即清掉；慢的旧请求晚到也不能覆盖新书。
    gate = threading.Event()
    old_index = panel.book_combo.findData("book-old")
    new_index = panel.book_combo.findData("book-new")

    def slow_old(job_id):
        if job_id == "book-old":
            gate.wait(5)
        return spy(job_id)

    monkeypatch.setattr(module, "_scan_task", slow_old)
    panel.book_combo.setCurrentIndex(old_index)
    assert panel.selected_job_id() == "book-old"
    assert panel.candidate_cards == {} and panel._candidates == []
    assert panel._scanning and not panel._candidates_loaded
    panel.book_combo.setCurrentIndex(new_index)
    assert _wait(app, lambda: panel._candidates_loaded and bool(panel.candidate_cards))
    assert [card.candidate.after for card in panel.candidate_cards.values()] == ["客栈"]
    gate.set()
    time.sleep(0.05)
    app.processEvents()
    assert [card.candidate.after for card in panel.candidate_cards.values()] == ["客栈"]
    assert all(entry["candidate"].after != "你" for entry in panel._candidates)


def test_candidate_fit_blocks_confirm_and_reports_shortfall(env, app):
    core = env["core"]
    _add_job(core, env["pid"], "fit-book", "海港来信.docx", _pairs("您", "你"))
    from folith import project_style_assets

    project_style_assets.save(env["pid"], {"free_notes": "规" * 1000})
    panel = _panel(app, env)
    assert _wait(app, lambda: panel._candidates_loaded and panel.candidate_cards)
    card = next(iter(panel.candidate_cards.values()))
    long_text = "长" * 250
    card.edit.setPlainText(long_text)
    app.processEvents()
    assert not card.confirm_button.isEnabled()
    assert "放不下" in card.error_label.text()
    assert "250 个字符" in card.error_label.text()
    assert "只剩" in card.error_label.text()
    with pytest.raises(ValueError, match="1,200"):
        ops.confirm_candidate("fit-book", card.candidate, long_text, "user",
                              actor_type="human")
    assert _project(env)["style_rules"] == []

    # 改短到放得下后确认可用，并真正写进项目。
    card.edit.setPlainText("称呼用你。")
    app.processEvents()
    assert card.confirm_button.isEnabled(), card.error_label.text()
    card.confirm_button.click()
    assert _wait(app, lambda: not panel._write_busy and not panel.candidate_cards)
    assert [rule["rule"] for rule in _project(env)["style_rules"]] == ["称呼用你。"]
    assert "1,200" in panel.budget_label.text()


def test_candidate_fit_matches_confirm_when_rule_count_is_full(env, app):
    core = env["core"]
    _add_job(core, env["pid"], "limit-book", "写满了.docx", _pairs("您", "你"))
    project = _project(env)
    project["style_rules"] = [
        {"rule_id": f"s-{i:02d}", "rule": f"规则{i:02d}", "status": "confirmed"}
        for i in range(project_core.DEFAULT_STYLE_RULE_LIMIT)
    ]
    project["style_guide"] = {}
    core.save_project(project)
    panel = _panel(app, env)
    assert _wait(app, lambda: panel._candidates_loaded and panel.candidate_cards)
    card = next(iter(panel.candidate_cards.values()))
    assert not card.confirm_button.isEnabled()
    assert "40 条" in card.error_label.text()
    assert "字符" not in card.error_label.text()
    with pytest.raises(ValueError, match="40 条"):
        ops.confirm_candidate("limit-book", card.candidate, card.text(), "user",
                              actor_type="human")


def test_ignore_persists_and_candidate_does_not_return(env, app):
    core = env["core"]
    _add_job(core, env["pid"], "ignore-book", "忽略.docx", _pairs("您", "你"))
    panel = _panel(app, env)
    assert _wait(app, lambda: panel._candidates_loaded and panel.candidate_cards)
    key = next(iter(panel.candidate_cards))
    state_before = core.load_job_state("ignore-book")
    assert state_before is not None
    panel.candidate_cards[key].ignore_button.click()
    assert _wait(app, lambda: not panel._write_busy and not panel.candidate_cards)
    assert key in (_project(env).get(project_core.DISMISSED_STYLE_KEY) or [])
    again = _panel(app, env)
    assert _wait(app, lambda: again._candidates_loaded)
    assert again.candidate_cards == {}


def test_delete_without_confirmation_keeps_rule(env, app, monkeypatch):
    core = env["core"]
    _add_job(core, env["pid"], "keep-book", "保留.docx", _pairs("您", "你"))
    _seed_rule(env, "keep-book")
    panel = _panel(app, env)
    monkeypatch.setattr(prompts.ConfirmDialog, "ask", lambda *a, **k: False)
    panel.rule_rows[0].delete_button.click()
    app.processEvents()
    assert len(_project(env)["style_rules"]) == 1
    assert len(panel.rule_rows) == 1


def test_long_rule_long_book_and_rtl_candidate_are_accessible(env, app):
    core = env["core"]
    long_book = "一九〇三年北海沿岸航行、领港与灯塔事务通信汇编（修订本）.docx"
    _add_job(core, env["pid"], "long-book", long_book, _pairs("您", "你"))
    long_rule = "机构第一次出现时写全名「皇家海事与沿岸航行事务管理局港口分署」，同一章里再出现时可以写「分署」，跨章要重新写全名。"
    _seed_rule(env, "long-book", long_rule)
    arabic_pairs = []
    for x in ("الصمت", "الليل", "المطر"):
        arabic_pairs.append({
            "source": f"Source {x}",
            "target": f"انطفأ المصباح، وساد {x}.",
            "human_edited": True,
            "_translation_edit_restore": {"target": f"انطفأ المصباح, وساد {x}."},
        })
    _add_job(core, env["pid"], "rtl-book", "عربي.docx", arabic_pairs,
             source="English", target="العربية")
    panel = _panel(app, env, updated_at={
        "long-book": "2026-12-01T10:00:00+00:00",
        "rtl-book": "2026-12-06T10:00:00+00:00",
    })
    assert panel.selected_job_id() == "rtl-book"
    assert _wait(app, lambda: panel._candidates_loaded and panel.candidate_cards)
    assert len(panel.rule_rows) == 1
    row = panel.rule_rows[0]
    assert row.rule_label.wordWrap() and row.rule_label.text() == long_rule
    assert row.source_label.toolTip().endswith("· 3 段")
    assert long_book in row.source_label.toolTip()
    assert panel.book_combo.maximumWidth() <= 240
    card = next(iter(panel.candidate_cards.values()))
    assert card.rtl is True
    assert card.heading.layoutDirection() == card.heading.layoutDirection().RightToLeft
    assert card.edit.layoutDirection() == card.edit.layoutDirection().RightToLeft
    assert card.example_labels
    assert all(label.layoutDirection() == label.layoutDirection().RightToLeft
               for label in card.example_labels)
    assert "،" in card.edit.text()
    assert card.edit.height() <= card.edit.MAX_HEIGHT
    assert card.edit.accessibleName() == "规则措辞"
    assert card.confirm_button.accessibleName() == "确认"
    assert card.ignore_button.accessibleName() == "忽略"
    from folith.qt import style

    light_secondary = style.html_color("text-secondary", over="bg-page")
    light_primary = style.html_color("text-primary", over="bg-page")
    _assert_old_new_markup(card.heading.text(), ",", "،", light_secondary,
                           light_primary)
    assert card.example_labels
    first_example = card.example_labels[0]
    _assert_old_new_markup(first_example.text(), ",", "،", light_secondary,
                           light_primary)
    assert first_example.accessibleName() == first_example.toolTip()
    assert "改前：" in first_example.toolTip()
    assert "改后：" in first_example.toolTip()
    assert "," in first_example.toolTip() and "،" in first_example.toolTip()
    for button in (row.source_button, row.delete_button, card.confirm_button,
                   card.ignore_button):
        assert button.focusPolicy() == button.focusPolicy().StrongFocus
        assert button.accessibleName()


def test_ui_copy_has_english_and_six_other_locales(env, app):
    from folith.qt import i18n

    previous = i18n.language()
    try:
        i18n.set_language("en")
        panel = _panel(app, env)
        assert panel.priority_label.text().startswith("Meaning and locked terms come first")
        assert panel.candidates_title.text() == "Candidate"
        assert panel.book_label.text() == "From"
        i18n.set_language("ar")
        panel_ar = _panel(app, env)
        assert panel_ar.candidates_title.text() == "مرشّح"
    finally:
        i18n.set_language(previous)


def test_project_page_wires_style_rules_to_project_view(env, app):
    core = env["core"]
    _add_job(core, env["pid"], "view-book", "海港来信.docx", _pairs("您", "你"))
    from folith.qt import adapter
    from folith.qt.projects_view import ProjectsView

    view = ProjectsView()
    view.apply_overview(adapter.projects_overview())
    view._selected = env["pid"]
    view.apply_detail(_detail(env))
    view.tab_bar.button("style").click()
    panel = view.page_style.rules_panel
    assert panel.selected_job_id() == "view-book"
    assert _wait(app, lambda: panel._candidates_loaded and bool(panel.candidate_cards))
    reloaded: list[bool] = []
    view.reloadRequested.connect(lambda: reloaded.append(True))
    card = next(iter(panel.candidate_cards.values()))
    card.confirm_button.click()
    assert _wait(app, lambda: not panel._write_busy and not panel.candidate_cards)
    assert reloaded == [True]
    assert "项目风格规则已由你确认保存。" in view.status.text()
    # 新规则在面板里出现，并可通过「看出处」跳到该任务最早的来源段落。
    assert len(panel.rule_rows) == 1
    opened: list[tuple[str, int]] = []
    view.openJobRequested.connect(lambda job, index: opened.append((job, index)))
    panel.rule_rows[0].source_button.click()
    assert opened == [("view-book", 0)]


def test_long_rule_input_wraps_and_stays_bounded(app):
    from folith.qt.style_rules_panel import _RuleTextEdit

    edit = _RuleTextEdit("写一条规则。")
    edit.resize(180, 30)
    edit.show()
    edit.setPlainText("很长的一条风格规则，需要在窄栏里换行显示，不能只挤出第一行。" * 3)
    app.processEvents()
    assert edit.height() > edit.MIN_HEIGHT
    assert edit.height() <= edit.MAX_HEIGHT
    edit.close()
    app.processEvents()


def test_old_word_uses_secondary_color_and_strikethrough_follows_theme(env, app):
    core = env["core"]
    _add_job(core, env["pid"], "theme-book", "主题.docx", _pairs("您", "你"))
    panel = _panel(app, env)
    assert _wait(app, lambda: panel._candidates_loaded and panel.candidate_cards)
    card = next(iter(panel.candidate_cards.values()))
    example = card.example_labels[0]
    from folith.qt import style

    try:
        style.apply_theme(app, "light")
        app.processEvents()
        light_secondary = style.html_color("text-secondary", over="bg-page")
        light_primary = style.html_color("text-primary", over="bg-page")
        assert light_secondary != light_primary
        _assert_old_new_markup(card.heading.text(), "您", "你",
                               light_secondary, light_primary)
        _assert_old_new_markup(example.text(), "您", "你",
                               light_secondary, light_primary)
        assert card.heading.accessibleName() == card.heading.toolTip()
        assert "改前：" in card.heading.toolTip() and "改后：" in card.heading.toolTip()
        assert "您" in card.heading.toolTip() and "你" in card.heading.toolTip()
        assert example.accessibleName() == example.toolTip()
        assert "改前：" in example.toolTip() and "改后：" in example.toolTip()
        assert "请问您来了吗？" in example.toolTip()
        assert "请问你来了吗？" in example.toolTip()

        style.apply_theme(app, "dark")
        app.processEvents()
        dark_secondary = style.html_color("text-secondary", over="bg-page")
        dark_primary = style.html_color("text-primary", over="bg-page")
        assert dark_secondary != light_secondary
        assert dark_primary != light_primary
        _assert_old_new_markup(card.heading.text(), "您", "你",
                               dark_secondary, dark_primary)
        _assert_old_new_markup(example.text(), "您", "你",
                               dark_secondary, dark_primary)
        assert light_secondary not in card.heading.text()
        assert light_primary not in card.heading.text()
        assert light_secondary not in example.text()
        assert light_primary not in example.text()
    finally:
        style.apply_theme(app, "light")
        app.processEvents()


def test_same_project_reload_keeps_unsaved_guide_edits(env, app):
    core = env["core"]
    _add_job(core, env["pid"], "guide-book", "指南.docx", [])
    from folith import project_style_assets as style_assets
    from folith.qt.style_guide_panel import StyleGuidePanel

    style_assets.save(env["pid"], {
        "register": "正式", "person": "第三人称", "punctuation": "全角",
        "banned_words": ["竟然"], "free_notes": "旧说明",
    })
    panel = StyleGuidePanel()
    panel.apply_project(env["pid"], _detail(env))
    assert panel.register_edit.text() == "正式"
    assert panel.notes_edit.toPlainText() == "旧说明"

    panel.register_edit.setText("我改的语域")
    panel.notes_edit.setPlainText("我改的说明")
    style_assets.save(env["pid"], {
        "register": "正式、克制", "person": "第一人称", "punctuation": "半角",
        "banned_words": ["不禁", "竟然"], "free_notes": "新说明",
    })
    panel.apply_project(env["pid"], _detail(env))
    assert panel.register_edit.text() == "我改的语域"
    assert panel.notes_edit.toPlainText() == "我改的说明"
    assert panel.person_edit.text() == "第一人称"
    assert panel.punctuation_edit.text() == "半角"
    assert panel.banned_edit.toPlainText() == "不禁\n竟然"

    # 保存后不再算改过：同项目再载入应接受新的已保存值。
    saved = panel.guide()
    style_assets.save(env["pid"], saved)
    panel.set_style_guide(saved)
    style_assets.save(env["pid"], {**saved, "register": "保存后外部改动",
                                   "free_notes": "保存后外部说明"})
    panel.apply_project(env["pid"], _detail(env))
    assert panel.register_edit.text() == "保存后外部改动"
    assert panel.notes_edit.toPlainText() == "保存后外部说明"

    # 导入仍是整张覆盖。
    panel.register_edit.setText("未保存")
    panel.load({"register": "导入内容", "person": "导入人称"})
    assert panel.register_edit.text() == "导入内容"
    assert panel.person_edit.text() == "导入人称"

    # 切换项目照常整张载入。
    other = core.create_project("另一个项目", source_lang="English",
                                target_lang="简体中文")
    style_assets.save(other["project_id"], {"register": "另一个项目语域"})
    panel.apply_project(other["project_id"], _detail(env, pid=other["project_id"]))
    assert panel.register_edit.text() == "另一个项目语域"
    assert panel.person_edit.text() == ""
    assert panel.notes_edit.toPlainText() == ""


def test_edited_candidate_wording_survives_other_candidate_actions(env, app):
    core = env["core"]
    pairs = []
    pairs += _pairs("您", "你")
    pairs += _pairs("旅馆", "客栈", prefix="他们住", suffix="。")
    pairs += _pairs("小船", "舟船", prefix="一条", suffix="靠了岸。")
    _add_job(core, env["pid"], "draft-book", "措辞.docx", pairs)
    panel = _panel(app, env)
    assert _wait(app, lambda: panel._candidates_loaded
                 and len(panel.candidate_cards) == 3)
    keys = list(panel.candidate_cards)
    first_key, second_key, third_key = keys
    custom = "我改过的候选措辞，不能丢"
    first = panel.candidate_cards[first_key]
    first.edit.setPlainText(custom)
    app.processEvents()
    assert first.text() == custom

    second = panel.candidate_cards[second_key]
    second.confirm_button.click()
    assert _wait(app, lambda: not panel._write_busy
                 and second_key not in panel.candidate_cards)
    assert first_key in panel.candidate_cards
    assert panel.candidate_cards[first_key].text() == custom

    third = panel.candidate_cards[third_key]
    third.ignore_button.click()
    assert _wait(app, lambda: not panel._write_busy
                 and third_key not in panel.candidate_cards)
    assert first_key in panel.candidate_cards
    assert panel.candidate_cards[first_key].text() == custom
