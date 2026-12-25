"""Switching projects asks before discarding unsaved edits in judgments/style."""
from __future__ import annotations

import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from folith import project_precedents as precedents_mod  # noqa: E402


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
    return {"core": core, "adapter": __import__("folith.qt.adapter", fromlist=["x"]),
            "tmp": tmp_path}


def _pairs(old, new, *, prefix="请问", suffix="吗？"):
    return [
        {"source": f"Are you coming {x}?", "target": f"{prefix}{new}{x}{suffix}",
         "human_edited": True,
         "_translation_edit_restore": {"target": f"{prefix}{old}{x}{suffix}"}}
        for x in ("来了", "吃了", "看过")
    ]


def _add_job(core, pid, job_id, filename, pairs):
    state = core.new_job_state(filename)
    state["project_id"] = pid
    state["source_lang"], state["target_lang"] = "English", "简体中文"
    state["pairs"] = list(pairs)
    core.save_job_state(job_id, state)


def _precedent_entry(job_id):
    return {
        "member_keys": ["post"], "preferred_target": "", "keep_variants": True,
        "contextual_variants": [
            {"target": "邮件", "context_cues": ["letters"], "sense_label": "信件",
             "rationale": "", "evidence_segments": [1]},
            {"target": "岗位", "context_cues": ["keeper"], "sense_label": "职守",
             "rationale": "", "evidence_segments": [1]},
        ],
        "note": "三种意思", "status": "confirmed", "source_job_id": job_id,
        "source_title": "海港来信", "confirmed_at": "2026-12-03T10:00:00",
        "source_lang": "English", "target_lang": "简体中文",
        "rejected_alternatives": [],
    }


def _projects(env, *, with_style=False, with_precedents=False):
    core = env["core"]
    from folith import project_style_assets as style_assets

    a = core.create_project("项目甲", source_lang="English", target_lang="简体中文")
    b = core.create_project("项目乙", source_lang="English", target_lang="简体中文")
    pid_a, pid_b = a["project_id"], b["project_id"]
    _add_job(core, pid_a, "book-a", "海港来信.docx", _pairs("您", "你"))
    if with_style:
        style_assets.save(pid_a, {"register": "正式", "free_notes": "保存的说明"})
    if with_precedents:
        record = core.load_project(pid_a)
        record[precedents_mod.KEY] = [_precedent_entry("book-a")]
        core.save_project(record)
    return pid_a, pid_b


def _wait(app, predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _view(app, env, pid):
    from folith.qt.projects_view import ProjectsView

    view = ProjectsView()
    view.resize(1280, 820)
    view.apply_overview(env["adapter"].projects_overview())
    view._selected = pid
    view.apply_detail(env["adapter"].project_detail(pid))
    view.show()
    app.processEvents()
    return view


def _mock_confirm(monkeypatch, answers):
    from folith.qt import bootstrap, prompts

    asked = []

    def fake(_parent, title, message, **kwargs):
        asked.append((title, message, kwargs))
        return answers.pop(0) if answers else False

    monkeypatch.setattr(bootstrap, "automation", lambda: False)
    monkeypatch.setattr(prompts.ConfirmDialog, "ask", staticmethod(fake))
    return asked


def _select_precedent_word(panel, word):
    for row in range(panel.model.rowCount()):
        if word in panel.model.entry(row).get("member_keys", []):
            panel.list_view.setCurrentIndex(panel.model.index(row, 0))
            return
    raise AssertionError(f"precedent not found: {word}")


def test_style_guide_unsaved_fields_and_candidate_wording_prompt_on_switch(
        env, app, monkeypatch):
    pid_a, pid_b = _projects(env, with_style=True)
    view = _view(app, env, pid_a)
    try:
        panel = view.page_style
        view.tab_bar.button("style").click()
        assert _wait(app, lambda: panel.rules_panel._candidates_loaded
                     and panel.rules_panel.candidate_cards)
        card = next(iter(panel.rules_panel.candidate_cards.values()))
        default_rule = card.text()
        assert not view.has_unsaved_changes()

        # 改回自动生成的措辞不算未保存。
        card.edit.setPlainText("临时措辞")
        app.processEvents()
        assert view.has_unsaved_changes()
        card.edit.setPlainText(default_rule)
        app.processEvents()
        assert not view.has_unsaved_changes()

        panel.register_edit.setText("我改的语域")
        card.edit.setPlainText("我改过的候选措辞")
        app.processEvents()
        assert view.has_unsaved_changes()

        asked = _mock_confirm(monkeypatch, [False, True])
        row_b = next(row for row in view._nav_group.buttons() if row.key == pid_b)
        row_b.click()
        app.processEvents()
        assert len(asked) == 1
        title, message, kwargs = asked[0]
        assert title == "有尚未保存的修改"
        assert message == "切换项目会丢弃还没保存的修改。确定放弃吗？"
        assert kwargs["yes"] == "放弃修改"
        assert kwargs["no"] == "继续编辑"
        assert kwargs["tone"] == "danger"
        assert view.selected_key() == pid_a
        assert view._nav_group.checkedButton().key == pid_a
        assert panel.register_edit.text() == "我改的语域"
        assert panel.rules_panel.candidate_cards[card.key].text() == "我改过的候选措辞"

        # 切换页签不丢内容、不问。
        view.tab_bar.button("overview").click()
        app.processEvents()
        view.tab_bar.button("style").click()
        app.processEvents()
        assert len(asked) == 1
        assert panel.register_edit.text() == "我改的语域"
        assert panel.rules_panel.candidate_cards[card.key].text() == "我改过的候选措辞"

        view.select(pid_b)
        assert len(asked) == 2
        assert view.selected_key() == pid_b
        assert not view.has_unsaved_changes()
        assert panel.register_edit.text() == "正式"
        assert panel.rules_panel.candidate_cards[card.key].text() == default_rule
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


def test_translation_judgment_edit_prompts_on_switch_and_cancel_keeps_draft(
        env, app, monkeypatch):
    pid_a, pid_b = _projects(env, with_precedents=True)
    view = _view(app, env, pid_a)
    try:
        panel = view.page_precedents
        view.tab_bar.button("precedents").click()
        app.processEvents()
        _select_precedent_word(panel, "post")
        panel.edit_button.click()
        app.processEvents()
        assert not panel.has_unsaved_changes()
        panel.variant_rows[0].target_edit.setText("改过的译名")
        app.processEvents()
        assert panel.has_unsaved_changes()
        assert view.has_unsaved_changes()

        asked = _mock_confirm(monkeypatch, [False, True])
        view.select(pid_b)
        assert len(asked) == 1
        assert asked[0][0] == "有尚未保存的修改"
        assert view.selected_key() == pid_a
        assert view._nav_group.checkedButton().key == pid_a
        assert panel.save_button is not None
        assert panel.variant_rows[0].target_edit.text() == "改过的译名"

        # 切换页签回到翻译判断，草稿仍在且不追加询问。
        view.tab_bar.button("overview").click()
        app.processEvents()
        view.tab_bar.button("precedents").click()
        app.processEvents()
        assert len(asked) == 1
        assert panel.save_button is not None
        assert panel.variant_rows[0].target_edit.text() == "改过的译名"

        view.select(pid_b)
        assert len(asked) == 2
        assert view.selected_key() == pid_b
        assert not view.has_unsaved_changes()
        assert panel.save_button is None
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


def test_switching_project_without_changes_does_not_prompt(env, app, monkeypatch):
    pid_a, pid_b = _projects(env, with_style=True, with_precedents=True)
    view = _view(app, env, pid_a)
    try:
        view.tab_bar.button("precedents").click()
        app.processEvents()
        panel = view.page_precedents
        _select_precedent_word(panel, "post")
        panel.edit_button.click()
        app.processEvents()
        assert not panel.has_unsaved_changes()
        view.tab_bar.button("style").click()
        app.processEvents()
        assert not view.page_style.has_unsaved_changes()

        asked = _mock_confirm(monkeypatch, [])
        view.select(pid_b)
        assert asked == []
        assert view.selected_key() == pid_b
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


def test_switch_project_copy_is_translated_in_all_seven_locales():
    from folith.qt import i18n

    keys = ("有尚未保存的修改", "切换项目会丢弃还没保存的修改。确定放弃吗？")
    for code, _label in i18n.available_languages():
        data = json.loads(i18n.catalog_path("qt", code).read_text(encoding="utf-8"))
        for key in keys:
            assert key in data and str(data[key]).strip()
            if code != "zh-CN":
                assert data[key] != key


def test_saved_banned_words_typed_with_commas_do_not_prompt(env, app, monkeypatch):
    pid_a, pid_b = _projects(env, with_style=True)
    view = _view(app, env, pid_a)
    try:
        panel = view.page_style
        panel.banned_edit.setPlainText("赋能，抓手")
        panel.notes_edit.setPlainText("说明文字\n")
        assert view.has_unsaved_changes()
        panel.set_style_guide(panel.guide())  # 保存成功后页面走的就是这一步
        assert not view.has_unsaved_changes()

        asked = _mock_confirm(monkeypatch, [])
        view.select(pid_b)
        assert not asked
        assert view.selected_key() == pid_b
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


def test_jump_to_another_projects_terms_stays_when_the_user_keeps_editing(
        env, app, monkeypatch):
    pid_a, pid_b = _projects(env, with_style=True)
    view = _view(app, env, pid_a)
    try:
        view.tab_bar.button("style").click()
        view.page_style.register_edit.setText("我改的语域")
        _mock_confirm(monkeypatch, [False, True])
        view.open_project_terms(pid_b)
        assert (view.selected_key(), view._tab) == (pid_a, "style")
        view.open_project_terms(pid_b)
        assert (view.selected_key(), view._tab) == (pid_b, "terms")
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()
