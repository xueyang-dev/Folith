"""C4: preparation page「上次的判断」cards, background matching and batch adoption."""
from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from folith import project_precedents as precedents_mod  # noqa: E402
from folith.application import precedents  # noqa: E402
from folith.engine import projects  # noqa: E402

SOURCE = "The post arrived in the morning. A post came later."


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
    from folith.qt import adapter

    monkeypatch.setattr(core, "OUTPUT_DIR", data, raising=False)
    project_digest.clear()
    return {"core": core, "adapter": adapter, "tmp": tmp_path}


def _entry(word="post", *, split=False, target="邮件", variants=None, note="",
           rejected=None, book="海港来信", job_id="old-book",
           when="2026-12-03T10:00:00", source_lang="English",
           target_lang="简体中文", **extra):
    entry = {
        "member_keys": [word],
        "preferred_target": "" if split else target,
        "keep_variants": bool(split),
        "note": note, "status": "confirmed", "source_job_id": job_id,
        "source_title": book, "confirmed_at": when,
        "source_lang": source_lang, "target_lang": target_lang,
    }
    if variants is not None:
        entry["contextual_variants"] = variants
    if rejected is not None:
        entry["rejected_alternatives"] = rejected
    entry.update(extra)
    return entry


def _variant(target, cues=(), sense="", rationale=""):
    return {"target": target, "context_cues": list(cues), "sense_label": sense,
            "rationale": rationale, "evidence_segments": [1]}


def _task(env, entries=(), *, name="海岸三部曲", source="English",
          target="简体中文", job_id="new-book", pairs=None):
    core = env["core"]
    created = core.create_project(name, source_lang=source, target_lang=target)
    pid = created["project_id"]
    state = core.new_job_state("新书.docx")
    state["project_id"] = pid
    state["source_lang"], state["target_lang"] = source, target
    state["pairs"] = list(pairs or [{"source": SOURCE, "target": ""}])
    core.save_job_state(job_id, state)
    if entries:
        record = core.load_project(pid)
        record[precedents_mod.KEY] = list(entries)
        core.save_project(record)
    return pid, job_id


def _wait(app, predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _wait_cards(app, panel, count=None):
    cards = panel.precedent_cards
    target = (lambda: not cards._loading and cards._loaded
              and (count is None or len(cards.card_widgets) == count))
    assert _wait(app, target), (cards._loading, cards._loaded,
                                len(cards.card_widgets), len(cards.matches()))
    return cards


def _panel(app, env, job_id, *, config=None):
    from folith.qt.setup_panel import TaskSetupPanel

    adapter = env["adapter"]
    config = config or adapter.EngineConfig()
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.resize(1100, 1000)
    panel.load(adapter.task_setup_view(config, job_id))
    panel.show()
    app.processEvents()
    return panel, config


def _fake_window(panel, config, job_id, monkeypatch=None):
    from folith.qt import setup_launch, window as window_module

    state = {"failures": [], "starts": 0, "refreshes": 0, "submitted": []}

    def failure(*args, **_kwargs):
        state["failures"].append(args)

    def refresh_workbench(**_kwargs):
        state["refreshes"] += 1

    fake = window_module.MainWindow.__new__(window_module.MainWindow)
    fake.config = config
    fake.stored_task_defaults = {}
    fake.workbench = SimpleNamespace(
        setup_panel=panel, _state={}, job_id=job_id,
        start_button=QPushButton())
    fake._coach = None
    fake._current_job_id = job_id
    fake._starting_jobs = set()
    fake._failure = failure
    fake._notice = lambda *a, **k: None
    fake.refresh_workbench = refresh_workbench
    fake._choose_vision_connection = lambda _job: True
    fake._persist_pending_setup = lambda target: setup_launch.persist_pending_setup(
        fake, target)
    fake.runner = SimpleNamespace(
        submit=lambda _fn, **kwargs: state["submitted"].append(kwargs.get("label")))
    if monkeypatch is not None:
        monkeypatch.setattr(window_module.adapter, "job_is_alive", lambda _job: False)
        monkeypatch.setattr(window_module.components, "ButtonActivity",
                            lambda *a, **k: SimpleNamespace(close=lambda: None))
    return fake, state


def _texts(widget):
    return [label.text() for label in widget.findChildren(QLabel)]


def test_cards_show_fields_hide_without_matches_and_keep_four_visible(env, app):
    entry = _entry(
        split=True, note="三种意思中文没有同一个词",
        variants=[_variant("邮件", ("morning", "letters"), "信件", "说的是送来的信"),
                  _variant("岗位", ("keeper",), "职守", "指人守着的位置")],
        rejected=[{"target": "哨所", "reason": "太像军事用语"}],
    )
    _pid, job_id = _task(
        env, [entry],
        pairs=[{"source": "The post arrived in the morning.", "target": ""},
               {"source": "Another post came later.", "target": ""}])
    panel, _config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        assert not cards.isHidden()
        assert cards.layout().contentsMargins().top() >= 12
        assert cards.title_label.text() == "上次的判断"
        assert cards.hint_label.text() == "勾选后，这本书照着做；不勾就不用"
        card = cards.card_widgets[0]
        assert card.title_label.text() == "post"
        assert card.mode_label.text() == "分译"
        assert card.count_label.text() == "本书 2 段"
        assert card.checkbox.isChecked() is False
        assert card.checkbox.isEnabled() is True
        assert cards.selected_keys() == []
        footer = panel.footer_bar.precedent_label
        assert footer.text() == "" and footer.isHidden()
        texts = _texts(card)
        assert any("邮件" in item for item in texts)
        assert any("岗位" in item for item in texts)
        assert any("见到 morning、letters" in item for item in texts)
        assert any("送来的信" in item for item in texts)
        assert any("哨所" in item for item in texts)
        assert any("太像军事用语" in item for item in texts)
        assert any("三种意思中文没有同一个词" in item for item in texts)
        assert "译名" not in texts
        assert "不用" in texts and "理由" in texts
        assert "《海港来信》" in card.source_label.fullText()
        assert "12 月 3 日" in card.source_label.fullText()
        assert card.decide_button.text() == "另作决定"
        assert card.decide_button.isHidden() is True
        assert card.decide_button.focusPolicy() == card.decide_button.focusPolicy().StrongFocus
        assert card.checkbox.accessibleName()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()

    # 没有命中：整块不出现。
    none_pid, none_job = _task(
        env, [_entry("post")], name="空项目", job_id="no-match",
        pairs=[{"source": "Nothing matches here.", "target": ""}])
    panel, _config = _panel(app, env, none_job)
    try:
        cards = panel.precedent_cards
        assert _wait(app, lambda: not cards._loading and cards._loaded)
        assert cards.matches() == []
        assert cards.isHidden()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()

    # 默认最多 4 条，其余收在「还有 N 条」里。
    words = ["post", "quay", "rail", "pound", "press", "quarter"]
    many = [_entry(word, target=f"译名{i}") for i, word in enumerate(words)]
    _pid, many_job = _task(
        env, many, name="很多判断", job_id="many-book",
        pairs=[{"source": " ".join(words), "target": ""}])
    panel, _config = _panel(app, env, many_job)
    try:
        cards = _wait_cards(app, panel, 4)
        assert len(cards.matches()) == 6
        assert len(cards.card_widgets) == 4
        assert cards.more_button.isHidden() is False
        assert cards.more_button.text() == "还有 2 条"
        cards.more_button.click()
        app.processEvents()
        assert len(cards.card_widgets) == 6
        assert cards.more_button.text() == "收起"
        cards.more_button.click()
        app.processEvents()
        assert len(cards.card_widgets) == 4
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_selection_writes_nothing_until_start_and_double_start_adopts_once(
        env, app, monkeypatch):
    from folith.qt import window as window_module

    pid, job_id = _task(env, [_entry("post", target="灯塔", note="固定译名")],
                        pairs=[{"source": "The post arrived in the morning.", "target": ""}])
    panel, config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        card = cards.card_widgets[0]
        assert "译名" in _texts(card)
        assert any("灯塔" in item for item in _texts(card))
        assert any("固定译名" in item for item in _texts(card))
        calls = []
        original = precedents.adopt_many

        def spy(job, keys, **kwargs):
            calls.append((job, list(keys), dict(kwargs)))
            return original(job, keys, **kwargs)

        monkeypatch.setattr(precedents, "adopt_many", spy)
        before = env["core"].load_job_state(job_id)
        card.checkbox.click()
        app.processEvents()
        assert cards.selected_keys() == [card.key]
        assert panel.footer_bar.precedent_label.text() == "沿用 1 条判断"
        assert env["core"].load_job_state(job_id) == before
        assert calls == []

        fake, fake_state = _fake_window(panel, config, job_id, monkeypatch)
        payload = panel.payload()
        window_module.MainWindow.start_from_setup(fake, payload)
        window_module.MainWindow.start_from_setup(fake, payload)
        assert len(calls) == 1
        assert calls[0][2]["target_lang"] == "简体中文"
        assert calls[0][2]["source_lang"] == "English"
        assert fake_state["failures"] == []
        assert fake_state["submitted"] == ["start-job"]
        state = env["core"].load_job_state(job_id)
        decisions = state.get("concept_decisions") or {}
        assert len(decisions.get("cards") or {}) == 1
        from folith import terminology

        selected, _counts = terminology.select_glossary_for_segments(
            ["The post arrived in the morning."], [], segment_ids=[0], state=state)
        prompt = terminology.glossary_block(selected, include_ids=False)
        assert "post -> 灯塔" in prompt
        assert precedents.matches_for_task(
            job_id, target_lang="简体中文", source_lang="English") == []
        assert cards.selected_count() == 0
        assert panel.footer_bar.precedent_label.text() == ""
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_adoption_write_failure_blocks_start_and_marks_the_card(env, app, monkeypatch):
    from folith.qt import window as window_module

    _pid, job_id = _task(env, [_entry("post", target="灯塔")],
                         pairs=[{"source": "The post arrived in the morning.", "target": ""}])
    panel, config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        card = cards.card_widgets[0]
        card.checkbox.click()
        app.processEvents()
        real_save = env["core"].save_job_state

        def failing_save(job, state):
            if (state.get("concept_decisions") or {}).get("cards"):
                raise OSError("disk full")
            return real_save(job, state)

        monkeypatch.setattr(env["core"], "save_job_state", failing_save)
        fake, fake_state = _fake_window(panel, config, job_id, monkeypatch)
        window_module.MainWindow.start_from_setup(fake, panel.payload())
        assert fake_state["submitted"] == []
        assert fake_state["failures"]
        assert cards.selected_count() == 1
        assert card.error_label.isHidden() is False
        assert "沿用判断失败" in card.error_label.text()
        assert "disk full" in card.error_label.text()
        saved = env["core"].load_job_state(job_id)
        assert not (saved.get("concept_decisions") or {}).get("cards")
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_same_word_only_one_selected_and_term_conflict_cannot_be_checked(env, app):
    entries = [
        _entry("post", target="邮件", job_id="book-a", book="海港来信"),
        _entry("post", target="邮局", job_id="book-b", book="守灯人"),
        _entry("harbour", target="港务局", job_id="book-c", book="海港来信"),
    ]
    pid, job_id = _task(
        env, entries, name="选择与冲突",
        pairs=[{"source": "The post reached the harbour.", "target": ""}])
    projects.set_project_term(pid, "harbour", "港务所")
    panel, _config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 3)
        by_word = {}
        for card in cards.card_widgets:
            by_word.setdefault(card.entry["member_keys"][0], []).append(card)
        first, second = by_word["post"]
        first.checkbox.click()
        app.processEvents()
        assert first.checkbox.isChecked() and cards.selected_count() == 1
        assert panel.footer_bar.precedent_label.text() == "沿用 1 条判断"
        second.checkbox.click()
        app.processEvents()
        assert first.checkbox.isChecked() is False
        assert second.checkbox.isChecked() is True
        assert cards.selected_keys() == [second.key]
        assert cards.selected_count() == 1
        second.checkbox.click()
        app.processEvents()
        assert cards.selected_count() == 0
        assert panel.footer_bar.precedent_label.text() == ""

        conflict = by_word["harbour"][0]
        assert conflict.conflict_box is not None
        assert conflict.checkbox.isEnabled() is False
        assert conflict.checkbox.isChecked() is False
        assert "港务所" in conflict.conflict_box.label.text()
        assert "先改术语才能沿用" in conflict.conflict_box.label.text()
        assert conflict.conflict_box.action_button.text() == "去改术语"
        assert conflict.conflict_box.action_button.accessibleName() == "去改术语"
        assert conflict.conflict_box.action_button.focusPolicy() == \
            conflict.conflict_box.action_button.focusPolicy().StrongFocus
        seen = []
        cards.termEditRequested.connect(seen.append)
        conflict.conflict_box.action_button.click()
        app.processEvents()
        assert seen == [conflict.key]
        assert cards.selected_keys() == []
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_matching_runs_in_background_uses_current_languages_and_drops_late(env, app, monkeypatch):
    from folith.qt import precedent_cards as cards_module

    pid, job_id = _task(env, [_entry("post", target="邮件")])
    original = cards_module._task_matches
    calls = []

    def spy(job_id, target_lang=None, source_lang=None, project_id=None):
        calls.append({"job_id": job_id, "target_lang": target_lang,
                      "source_lang": source_lang, "project_id": project_id,
                      "thread": threading.get_ident()})
        return original(job_id, target_lang=target_lang, source_lang=source_lang,
                        project_id=project_id)

    monkeypatch.setattr(cards_module, "_task_matches", spy)
    panel, _config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        assert calls and calls[-1]["target_lang"] == "简体中文"
        assert calls[-1]["source_lang"] == "English"
        assert all(c["thread"] != threading.get_ident() for c in calls)
        card = cards.card_widgets[0]
        card.checkbox.click()
        app.processEvents()
        assert cards.selected_keys() == [card.key]

        jp_index = panel.target_box.findText("日本語")
        zh_index = panel.target_box.findText("简体中文")
        assert jp_index >= 0 and zh_index >= 0
        panel.target_box.setCurrentIndex(jp_index)
        app.processEvents()
        cards = _wait_cards(app, panel, 0)
        assert calls[-1]["target_lang"] == "日本語"
        assert cards.selected_keys() == []
        assert cards.isHidden()
        assert panel.footer_bar.precedent_label.text() == ""

        # A slow old-language result must not overwrite the current language.
        gate = threading.Event()
        seen_after = []

        def slow(job_id, target_lang=None, source_lang=None, project_id=None):
            seen_after.append(target_lang)
            if target_lang == "日本語":
                gate.wait(5)
                return []
            return original(job_id, target_lang=target_lang,
                             source_lang=source_lang, project_id=project_id)

        monkeypatch.setattr(cards_module, "_task_matches", slow)
        panel.target_box.setCurrentIndex(zh_index)
        cards = _wait_cards(app, panel, 1)
        assert calls and cards.card_widgets[0].word_label == "post"
        panel.target_box.setCurrentIndex(jp_index)
        app.processEvents()
        assert _wait(app, lambda: cards._loading)
        panel.target_box.setCurrentIndex(zh_index)
        app.processEvents()
        cards = _wait_cards(app, panel, 1)
        assert [c.word_label for c in cards.card_widgets] == ["post"]
        gate.set()
        time.sleep(0.05)
        app.processEvents()
        assert [c.word_label for c in cards.card_widgets] == ["post"]
        assert cards.isHidden() is False
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_switching_project_refinds_with_selected_project_and_clears_old_checks(env, app, monkeypatch):
    from folith.qt import precedent_cards as cards_module

    pid_a, job_id = _task(env, [_entry("post", target="邮件", job_id="old-a")],
                          name="项目甲")
    created = env["core"].create_project("项目乙", source_lang="English",
                                         target_lang="简体中文")
    pid_b = created["project_id"]
    record = env["core"].load_project(pid_b)
    record[precedents_mod.KEY] = [_entry("post", target="邮局", job_id="old-b")]
    env["core"].save_project(record)
    # The task still belongs to project A; preview matching must use the
    # project currently selected in the prep page.
    original = cards_module._task_matches
    calls = []

    def spy(job_id, target_lang=None, source_lang=None, project_id=None):
        calls.append({"target_lang": target_lang, "source_lang": source_lang,
                      "project_id": project_id})
        return original(job_id, target_lang=target_lang, source_lang=source_lang,
                        project_id=project_id)

    monkeypatch.setattr(cards_module, "_task_matches", spy)
    panel, _config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        assert [c.word_label for c in cards.card_widgets] == ["post"]
        assert calls[-1]["project_id"] is None
        card = cards.card_widgets[0]
        card.checkbox.click()
        app.processEvents()
        assert cards.selected_count() == 1

        index_b = panel.project_box.findData(pid_b)
        assert index_b >= 0
        panel.project_box.setCurrentIndex(index_b)
        app.processEvents()
        cards = _wait_cards(app, panel, 1)
        assert calls[-1]["project_id"] == pid_b
        assert calls[-1]["target_lang"] == "简体中文"
        assert calls[-1]["source_lang"] == "English"
        assert [c.word_label for c in cards.card_widgets] == ["post"]
        assert any("邮局" in item for item in _texts(cards.card_widgets[0]))
        assert cards.selected_count() == 0
        assert panel.footer_bar.precedent_label.text() == ""
        _ = pid_a
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_long_names_and_rtl_cards_keep_content_direction_and_accessibility(env, app):
    long_word = "Superintendent of Pilotage and Harbour Authority"
    long_target = "皇家海事与沿岸航行事务管理局港口分署"
    entry = _entry(
        long_word, split=True, book="一九〇三年北海沿岸航行、领港与灯塔事务通信汇编（修订本）",
        variants=[_variant(long_target, ("authority of the Board of Trade",),
                           "机构", "主管港口的政府机构")],
        rejected=[{"target": "皇家港务与沿海航运事务监督管理委员会",
                   "reason": "不是委员会"}],
        note="全名第一次出现时要写全，后面也不缩写。")
    _pid, job_id = _task(
        env, [entry], name="长名字",
        pairs=[{"source": f"The {long_word} replied.", "target": ""}])
    panel, _config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        card = cards.card_widgets[0]
        assert card.title_label.text().casefold() == long_word.casefold()
        assert card.title_label.wordWrap() is True
        assert card.title_label.toolTip().casefold() == long_word.casefold()
        target_labels = [label for label in card.findChildren(QLabel)
                         if label.text() == long_target]
        assert target_labels and target_labels[0].wordWrap() is True
        assert 140 <= target_labels[0].width() <= 150
        assert any("authority of the Board of Trade" in item
                   for item in _texts(card))
        assert "《一九〇三年" in card.source_label.fullText()
        assert card.source_label.toolTip() == card.source_label.fullText()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()

    rtl_entry = _entry(
        "post", split=True, target_lang="العربية", source_lang="English",
        variants=[_variant("بريد", ("morning", "letters"), "信件", "送来的信"),
                  _variant("منصب", ("keeper",), "职守", "位置")],
        rejected=[{"target": "مخفر", "reason": "عسكري"}],
        note="ثلاثة معانٍ")
    rtl_unified = _entry(
        "harbour", split=False, target="ميناء", target_lang="العربية",
        source_lang="English", job_id="book-h",
        rejected=[{"target": "مرسى", "reason": "أصغر"}], note="مكان ترسو فيه السفن")
    _rtl_pid, rtl_job = _task(
        env, [rtl_entry, rtl_unified], name="عربي", source="English",
        target="العربية", job_id="rtl-book",
        pairs=[{"source": "The post reached the harbour.", "target": ""}])
    panel, _config = _panel(app, env, rtl_job)
    try:
        cards = _wait_cards(app, panel, 2)
        app.processEvents()
        card = next(c for c in cards.card_widgets if c.word_label == "post")
        target = next(label for label in card.findChildren(QLabel)
                      if label.text() == "بريد")
        assert target.layoutDirection() == target.layoutDirection().RightToLeft
        assert target.alignment() & target.alignment().AlignLeft
        assert target.alignment() & target.alignment().AlignAbsolute
        assert any("بريد" in item for item in _texts(card))
        assert any("مخفر" in item for item in _texts(card))
        assert any("عسكري" in item for item in _texts(card))
        assert card.checkbox.accessibleName()

        # Unified RTL card: second column sits right next to the label,
        # left aligned, while Arabic keeps RTL base direction.
        unified = next(c for c in cards.card_widgets if c.word_label == "harbour")
        label = next(lab for lab in unified.findChildren(QLabel) if lab.text() == "译名")
        value = next(lab for lab in unified.findChildren(QLabel)
                     if lab.text() == "ميناء")
        assert value.layoutDirection() == value.layoutDirection().RightToLeft
        assert value.alignment() & value.alignment().AlignLeft
        assert value.alignment() & value.alignment().AlignAbsolute
        assert value.geometry().left() - label.geometry().right() <= 30
        assert value.geometry().left() < unified.width() // 2
        assert unified.checkbox.accessibleName()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_c4_copy_is_translated_in_all_seven_locales():
    from folith.qt import i18n

    keys = (
        "上次的判断", "勾选后，这本书照着做；不勾就不用", "本书 {v0} 段",
        "另作决定", "去改术语", "沿用 {v0} 条判断", "沿用「{v0}」的判断",
        "术语表里已锁定为「{v0}」，两边不一样。先改术语才能沿用。",
        "同一个词只能沿用一条判断，请取消其中一条。",
        "这条判断已经不适用，请重新打开。", "沿用判断失败：{v0}",
    )
    for code, _label in i18n.available_languages():
        data = json.loads(i18n.catalog_path("qt", code).read_text(encoding="utf-8"))
        for key in keys:
            assert key in data and str(data[key]).strip(), (code, key)
            if code != "zh-CN":
                assert data[key] != key, (code, key)


def _prompt(state):
    from folith import terminology

    selected, _counts = terminology.select_glossary_for_segments(
        ["The post arrived in the morning."], [], segment_ids=[0], state=state)
    return terminology.glossary_block(selected, include_ids=False)


@pytest.mark.parametrize("entry", ["panel", "top"])
@pytest.mark.parametrize("dirty", [False, True])
def test_both_start_paths_adopt_checked_judgments_once(env, app, monkeypatch, entry, dirty):
    from folith.qt import window as window_module

    _pid, job_id = _task(
        env, [_entry("post", target="灯塔")],
        pairs=[{"source": "The post arrived in the morning.", "target": ""}])
    panel, config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        card = cards.card_widgets[0]
        card.checkbox.click()
        app.processEvents()
        if dirty:
            panel._dirty.add("strategy")
        calls = []
        original = precedents.adopt_many

        def spy(job, keys, **kwargs):
            calls.append((job, list(keys), dict(kwargs)))
            return original(job, keys, **kwargs)

        monkeypatch.setattr(precedents, "adopt_many", spy)
        fake, fake_state = _fake_window(panel, config, job_id, monkeypatch)
        if entry == "panel":
            window_module.MainWindow.start_from_setup(fake, panel.payload())
        else:
            fake.start_or_resume()
        assert len(calls) == 1
        assert calls[0][2]["target_lang"] == "简体中文"
        assert calls[0][2]["source_lang"] == "English"
        assert fake_state["failures"] == []
        assert fake_state["submitted"] == ["start-job"]
        state = env["core"].load_job_state(job_id)
        decisions = state.get("concept_decisions") or {}
        assert len(decisions.get("cards") or {}) == 1
        assert "post -> 灯塔" in _prompt(state)
        assert cards.selected_count() == 0
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("entry", ["panel", "top"])
@pytest.mark.parametrize("dirty", [False, True])
def test_both_start_paths_block_start_when_adoption_fails(
        env, app, monkeypatch, entry, dirty):
    from folith.qt import window as window_module

    _pid, job_id = _task(
        env, [_entry("post", target="灯塔")],
        pairs=[{"source": "The post arrived in the morning.", "target": ""}])
    panel, config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        card = cards.card_widgets[0]
        card.checkbox.click()
        app.processEvents()
        if dirty:
            panel._dirty.add("strategy")
        real_save = env["core"].save_job_state

        def failing_save(job, state):
            if (state.get("concept_decisions") or {}).get("cards"):
                raise OSError("disk full")
            return real_save(job, state)

        monkeypatch.setattr(env["core"], "save_job_state", failing_save)
        fake, fake_state = _fake_window(panel, config, job_id, monkeypatch)
        if entry == "panel":
            window_module.MainWindow.start_from_setup(fake, panel.payload())
        else:
            fake.start_or_resume()
        assert fake_state["submitted"] == []
        assert fake_state["failures"]
        assert not fake._starting_jobs
        assert cards.selected_count() == 1
        assert card.error_label.isHidden() is False
        assert "disk full" in card.error_label.text()
        state = env["core"].load_job_state(job_id)
        assert not (state.get("concept_decisions") or {}).get("cards")
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_short_card_content_stays_top_aligned_beside_tall_card(env, app):
    tall = _entry(
        "post", split=True, note="三种意思中文没有同一个词",
        variants=[_variant("邮件", ("morning", "letters", "stamp"), "信件",
                           "说的是送来的信"),
                  _variant("岗位", ("keeper", "lighthouse", "on duty"), "职守",
                           "指人守着的位置"),
                  _variant("木桩", ("rope", "tied"), "柱子", "能拴绳子的东西")],
        rejected=[{"target": "哨所", "reason": "太像军事用语"}])
    short = _entry("quay", target="码头", note="同一个地方", job_id="book-q")
    _pid, job_id = _task(
        env, [tall, short], pairs=[{"source": "The post left the quay.", "target": ""}])
    panel, _config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 2)
        app.processEvents()
        short_card = next(c for c in cards.card_widgets if c.word_label == "quay")
        tall_card = next(c for c in cards.card_widgets if c.word_label == "post")
        assert _wait(app, lambda: short_card.height() > 60
                     and short_card.height() == tall_card.height())
        assert short_card.content_layout.count() > 0
        assert short_card.content_layout.itemAt(
            short_card.content_layout.count() - 1).spacerItem() is not None
        footer_y = short_card.source_label.mapTo(short_card, QPoint(0, 0)).y()
        gap = short_card.height() - (
            footer_y + short_card.source_label.height())
        assert gap > 20
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def _add_task_concept_card(env, job_id, word="harbour"):
    state = env["core"].load_job_state(job_id)
    state["concept_decisions"] = {"cards": {"c-other": {
        "member_keys": [word], "preferred_target": "港口",
        "keep_variants": False, "decided_at": "2026-12-25T00:00:00", "note": ""}}}
    env["core"].save_job_state(job_id, state)


def test_decide_button_only_shows_for_tasks_with_concept_cards_and_errors_surface(
        env, app, monkeypatch):
    from folith.qt import concept_dialog

    _pid, job_id = _task(env, [_entry("post", target="邮件")])
    panel, _config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        card = cards.card_widgets[0]
        assert card.decide_button.isHidden() is True
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()

    _add_task_concept_card(env, job_id, "harbour")
    panel, _config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        card = cards.card_widgets[0]
        assert card.decide_button.isHidden() is False
        assert card.decide_button.text() == "另作决定"

        def boom(_window):
            raise RuntimeError("boom from concept dialog")

        monkeypatch.setattr(concept_dialog, "open_concept_workflow", boom)
        failures = []
        fake = SimpleNamespace(_current_job_id=job_id,
                               _failure=lambda *args: failures.append(args))
        monkeypatch.setattr(card, "window", lambda: fake)
        card._on_decide(card.key)
        assert failures and "boom from concept dialog" in str(failures[0])
        monkeypatch.setattr(card, "window", lambda: SimpleNamespace(
            _current_job_id=job_id))
        with pytest.raises(RuntimeError, match="boom from concept dialog"):
            card._on_decide(card.key)
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_term_edit_opens_selected_project_terms_tab(env, app, monkeypatch):
    pid_a, job_id = _task(env, [_entry("post", target="邮件")], name="甲")
    created = env["core"].create_project("乙", source_lang="English",
                                         target_lang="简体中文")
    pid_b = created["project_id"]
    record = env["core"].load_project(pid_b)
    record[precedents_mod.KEY] = [_entry("post", target="邮局", job_id="old-b")]
    env["core"].save_project(record)
    projects.set_project_term(pid_b, "post", "港务所")
    panel, _config = _panel(app, env, job_id)
    try:
        _wait_cards(app, panel, 1)
        index_b = panel.project_box.findData(pid_b)
        assert index_b >= 0
        panel.project_box.setCurrentIndex(index_b)
        cards = _wait_cards(app, panel, 1)
        conflict = cards.card_widgets[0]
        assert conflict.conflict_box is not None

        calls = []
        fake = SimpleNamespace(
            manage_projects=lambda: calls.append("manage"),
            projects=SimpleNamespace(
                open_project_terms=lambda key: calls.append(("terms", key))))
        monkeypatch.setattr(conflict, "window", lambda: fake)
        conflict.conflict_box.action_button.click()
        app.processEvents()
        assert calls == ["manage", ("terms", pid_b)]

        # Fallback path for a project view without the helper method.
        fallback_calls = []
        fallback = SimpleNamespace(
            manage_projects=lambda: fallback_calls.append("manage"),
            projects=SimpleNamespace(
                select=lambda key: fallback_calls.append(("select", key)),
                tab_bar=SimpleNamespace(
                    set_value=lambda key: fallback_calls.append(("tab", key))),
                _tab_changed=lambda key: fallback_calls.append(("changed", key))))
        monkeypatch.setattr(conflict, "window", lambda: fallback)
        conflict._on_term_edit(conflict.key)
        assert fallback_calls == [
            "manage", ("select", pid_b), ("tab", "terms"), ("changed", "terms")]
        _ = pid_a
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_projects_view_open_project_terms_waits_for_overview():
    from folith.qt.projects_view import ProjectsView

    view = ProjectsView()
    try:
        view.open_project_terms("p1")
        assert view._pending_project == "p1"
        assert view._selected == "p1"
        assert view._tab == "terms"
        overview = {
            "pending_total": 0,
            "projects": [{
                "project_id": "p1", "name": "甲", "pending": 0,
                "job_count": 1, "archived": False,
                "direction_label": "英 → 中",
            }],
            "unsorted": None,
        }
        view.apply_overview(overview)
        assert view._pending_project == ""
        assert view._selected == "p1"
        assert view._tab == "terms"
        view.apply_detail({
            "project": {"name": "甲", "updated_at": ""},
            "tasks": [], "term_counts": {"all": 0}, "terms": [],
            "tm": [], "precedents": [], "log": [],
        })
        assert view.tab_bar.value() == "terms"
    finally:
        view.close()
        view.deleteLater()


@pytest.mark.parametrize("language", ["en", "ar"])
def test_cue_and_rejected_separators_and_labels_follow_interface_language(
        env, app, language):
    from folith.qt import i18n

    entry = _entry(
        "post", split=True, note="三种意思中文没有同一个词",
        variants=[_variant("邮件", ("morning", "letters"), "信件", "送来的信")],
        rejected=[{"target": "哨所", "reason": "太像军事用语"}])
    _pid, job_id = _task(env, [entry],
                         pairs=[{"source": "The post arrived in the morning.", "target": ""}])
    previous = i18n.language()
    i18n.set_language(language)
    panel, _config = _panel(app, env, job_id)
    try:
        cards = _wait_cards(app, panel, 1)
        card = cards.card_widgets[0]
        texts = _texts(card)
        joined = "\n".join(texts)
        assert "、" not in joined
        assert "　" not in joined
        if language == "en":
            assert any("morning, letters" in item for item in texts)
            assert any("哨所 — 太像军事用语" in item for item in texts)
            assert "Split" in texts and "Translation" not in texts
            assert "Don't use" in texts and "Rationale" in texts
        else:
            assert any("morning، letters" in item for item in texts)
            assert any("哨所، 太像军事用语" in item for item in texts)
            assert "تقسيم" in texts
            assert "لا تستخدم" in texts and "السبب" in texts
        assert card.mode_label.text() == i18n.tr("分译")
    finally:
        i18n.set_language(previous)
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_c4_five_core_labels_are_translated_in_all_seven_locales():
    from folith.qt import i18n

    keys = ("译名", "不用", "理由", "分译", "统一")
    for code, _label in i18n.available_languages():
        catalog = json.loads(i18n.catalog_path("qt", code).read_text(encoding="utf-8"))
        for key in keys:
            value = str(catalog.get(key) or "").strip()
            assert value, (code, key)
            if code != "zh-CN":
                assert value != key, (code, key)
                assert not any("\u4e00" <= ch <= "\u9fff" for ch in value), (code, key, value)
