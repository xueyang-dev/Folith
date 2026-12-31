"""F1 (#944 decision 3): per-task approval switch on the prepare page."""
from __future__ import annotations

import io
import threading
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
os.environ["FOLITH_EXIT_FORCE_PROMPT"] = "0"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import core  # noqa: E402
from folith import book_bible_approval_gate as gate  # noqa: E402
from folith import book_bible_approval_state as approval_state  # noqa: E402
from folith import book_bible_proposal_producer as producer  # noqa: E402
from folith import models  # noqa: E402
from folith.application import commands as cmd  # noqa: E402
from folith.application import operations, task_setup  # noqa: E402
from folith.application.settings import SettingsSources  # noqa: E402
from folith.qt import adapter  # noqa: E402
from folith.storage import job_repository  # noqa: E402

TITLE = "开工前先审批全书设定集"
HINT = "抽完术语后先停下，等你批准全书设定集再开始翻译。"


@pytest.fixture()
def data_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    job_repository.invalidate_cache()
    try:
        yield data_dir
    finally:
        job_repository.invalidate_cache()


@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication

    yield QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _restore_i18n():
    from folith.qt import i18n

    previous = i18n.language()
    yield
    i18n.set_language(previous)
    i18n._catalog.cache_clear()


def _docx(texts: list[str]) -> bytes:
    from docx import Document

    buffer = io.BytesIO()
    document = Document()
    for text in texts:
        document.add_paragraph(text)
    document.save(buffer)
    return buffer.getvalue()


def _new_task(data_env: Path, filename: str = "sample.docx",
              text: str = "Chapter One. Opening paragraph.") -> str:
    return cmd.import_document(
        filename, _docx([text]), SettingsSources(explicit={})).job_id


def test_default_off_writes_no_new_keys_and_keeps_existing_behavior(data_env):
    job_id = _new_task(data_env)
    state = core.load_job_state(job_id)
    assert "book_bible_approval_enabled" not in state
    assert state.get("book_bible_approval") is None
    assert producer.enabled(state) is False
    assert approval_state.approval_feature_enabled(state) is False
    assert gate.evaluate_start_gate(state).allowed is True

    # Explicitly saving the switch off must leave the task shape untouched:
    # no top-level key, no pipeline_config key, no approval payload.
    cmd.apply_task_setup(job_id, SettingsSources(explicit={
        "book_bible_approval_enabled": False,
        "target_lang": "English",
    }), target_lang="English")
    after = core.load_job_state(job_id)
    assert "book_bible_approval_enabled" not in after
    assert after.get("book_bible_approval") is None
    assert set(after) == set(state)
    assert "book_bible_approval_enabled" not in (
        after.get("pipeline_config") or {})
    assert producer.enabled(after) is False
    assert adapter.task_setup_view(
        adapter.EngineConfig(), job_id)["book_bible_approval_enabled"] is False
    assert task_setup.approval_switch_enabled(after) is False


def test_switch_on_persists_at_task_top_level_and_survives_reload(data_env):
    job_id = _new_task(data_env)
    cmd.apply_task_setup(job_id, SettingsSources(explicit={
        "book_bible_approval_enabled": True,
        "target_lang": "English",
    }), target_lang="English")
    state = core.load_job_state(job_id)
    assert state["book_bible_approval_enabled"] is True
    assert "book_bible_approval_enabled" not in (
        state.get("pipeline_config") or {})
    assert state.get("book_bible_approval") is None
    assert producer.enabled(state) is True
    assert approval_state.approval_feature_enabled(state) is True
    view = adapter.task_setup_view(adapter.EngineConfig(), job_id)
    assert view["book_bible_approval_enabled"] is True

    # A fresh process/config sees the persisted per-task switch, not a global.
    job_repository.invalidate_cache()
    reopened_state = core.load_job_state(job_id)
    assert reopened_state["book_bible_approval_enabled"] is True
    assert producer.enabled(reopened_state) is True
    assert adapter.task_setup_view(
        adapter.EngineConfig(), job_id)["book_bible_approval_enabled"] is True

    # Turning it back off removes the key and returns to the default path.
    cmd.apply_task_setup(job_id, SettingsSources(explicit={
        "book_bible_approval_enabled": False}), target_lang="English")
    off = core.load_job_state(job_id)
    assert "book_bible_approval_enabled" not in off
    assert producer.enabled(off) is False
    assert adapter.task_setup_view(
        adapter.EngineConfig(), job_id)["book_bible_approval_enabled"] is False


def test_started_task_refuses_approval_switch_changes(data_env):
    job_id = _new_task(data_env)
    cmd.apply_task_setup(job_id, SettingsSources(explicit={
        "book_bible_approval_enabled": True}), target_lang="简体中文")
    state = core.load_job_state(job_id)
    state["p1_done"] = True
    core.save_job_state(job_id, state)
    state_file = core.job_state_path(job_id)
    before = state_file.read_bytes()

    with pytest.raises(cmd.CommandRejected):
        cmd.apply_task_setup(job_id, SettingsSources(explicit={
            "book_bible_approval_enabled": False}))
    with pytest.raises(adapter.AdapterError):
        adapter.apply_task_setup(
            adapter.EngineConfig(), job_id,
            {"target_lang": "简体中文",
             "book_bible_approval_enabled": False})
    assert state_file.read_bytes() == before
    assert core.load_job_state(job_id)["book_bible_approval_enabled"] is True


def _producer_state() -> dict:
    paras = [
        "林小姐来到港口。",
        "周衡称她为林小姐，林岚回头。",
        "潮汐记录在桌上。",
    ]
    state = core.new_job_state("approval-book.docx")
    state.update({
        "p1_done": True,
        "p2_done": False,
        "source_cleanup_done": True,
        "segmentation": {"mode": "sentence", "locked": True},
        "profile_done": True,
        "understanding_done": True,
        "understanding_status": "success",
        "document_profile": {"sections": [{
            "section_id": "ch1", "start_segment": 0, "end_segment": 2,
            "chapter": 1,
        }]},
        "paras": paras,
        "pairs": [
            {"segment_uid": "u0", "source": paras[0], "target": ""},
            {"segment_uid": "u1", "source": paras[1], "target": ""},
            {"segment_uid": "u2", "source": paras[2], "target": ""},
        ],
        "section_digests": [{
            "unit_id": "s1", "status": "model",
            "key_entities": ["林岚", "周衡"],
            "key_terms": ["潮汐记录"],
        }],
        "glossary": [],
        "glossary_draft": [],
        "auto_term_entries": [],
        "auto_terms": {},
        "entity_registry": [],
        "warnings": [],
    })
    task_setup.apply_approval_switch(state, True)
    return state


def test_switch_on_stops_after_terms_for_approval_then_continues(
        data_env, monkeypatch):
    job_id = "approval-switch-pipeline"
    state = _producer_state()
    assert state["book_bible_approval_enabled"] is True
    core.save_job_state(job_id, state)

    def fake_extract(paragraphs, target_lang, provider, api_key, model,
                     **kwargs):
        entry = models.normalize_glossary_entry({
            "source": "林小姐", "target": "阿岚", "preferred": "阿岚",
            "status": "candidate", "scope": "chapter:1",
            "usage": "address", "speaker": "周衡", "addressee": "林岚",
        })
        return [entry], []

    translate_calls: list[str] = []

    def fake_translate(st, _job_id, glossary, provider, api_key, model,
                       target_lang, style_rules, enable_review, **kwargs):
        translate_calls.append("translate")
        st["p2_done"] = True
        for pair in st.get("pairs") or []:
            if not str(pair.get("target") or "").strip():
                pair["target"] = "approved translation"
        return st

    monkeypatch.setattr("folith.terminology.extract_auto_terms_v2",
                        fake_extract)
    monkeypatch.setattr(core, "translate_stage", fake_translate)
    monkeypatch.setattr(core, "call_llm", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("approval switch must use existing pipeline hooks")))

    blocked = core.run_job_pipeline(
        job_id, "approval-book.docx", None, provider="mock", api_key="x",
        model="m", target_lang="Chinese", auto_term=True,
        enable_report=False, translation_theory="", enable_understanding=False,
        enable_review=False, enable_annotate=False)
    assert blocked.status == "pending_chief_approval"
    pending = core.load_job_state(job_id)
    # Terms were extracted, the switch flowed into the saved runtime config,
    # and translation has not started.
    assert pending["auto_term_entries"]
    assert pending["auto_terms"].get("林小姐") == "阿岚"
    assert pending["pipeline_config"]["book_bible_approval_enabled"] is True
    assert pending["book_bible_approval_enabled"] is True
    assert pending["book_bible_approval"]["work_order"]["status"] == \
        "pending_approval"
    assert pending["p2_done"] is False
    assert pending.get("glossary_frozen") is None
    assert translate_calls == []

    work_order = pending["book_bible_approval"]["work_order"]
    approved = operations.approve_book_bible_approval(
        job_id, expected_version=int(work_order["version"]),
        proposal_hash=str(work_order.get("proposal_hash") or ""),
        source_signature=str(work_order.get("source_signature") or ""),
        actor="chief_editor", confirmed=True, source=operations.SOURCE_CLI)
    assert approved["changed"] is True
    assert approved["start_allowed"] is True
    assert core.load_job_state(job_id)["book_bible_approval"][
        "work_order"]["status"] == "approved"

    continued = core.run_job_pipeline(
        job_id, "approval-book.docx", None, provider="mock", api_key="x",
        model="m", target_lang="Chinese", auto_term=True,
        enable_report=False, translation_theory="", enable_understanding=False,
        enable_review=False, enable_annotate=False)
    assert translate_calls == ["translate"]
    assert continued["p2_done"] is True
    assert continued["pairs"][0]["target"] == "approved translation"


def test_switch_off_keeps_pipeline_on_existing_path(data_env, monkeypatch):
    job_id = "approval-switch-off-pipeline"
    state = _producer_state()
    task_setup.apply_approval_switch(state, False)
    assert "book_bible_approval_enabled" not in state
    core.save_job_state(job_id, state)

    def fake_extract(paragraphs, target_lang, provider, api_key, model,
                     **kwargs):
        entry = models.normalize_glossary_entry({
            "source": "林小姐", "target": "阿岚", "preferred": "阿岚",
            "status": "candidate", "scope": "chapter:1",
            "usage": "address", "speaker": "周衡", "addressee": "林岚",
        })
        return [entry], []

    translated: list[str] = []

    def fake_translate(st, _job_id, glossary, provider, api_key, model,
                       target_lang, style_rules, enable_review, **kwargs):
        translated.append("translate")
        st["p2_done"] = True
        for pair in st.get("pairs") or []:
            if not str(pair.get("target") or "").strip():
                pair["target"] = "ordinary translation"
        return st

    monkeypatch.setattr("folith.terminology.extract_auto_terms_v2",
                        fake_extract)
    monkeypatch.setattr(core, "translate_stage", fake_translate)
    result = core.run_job_pipeline(
        job_id, "approval-book.docx", None, provider="mock", api_key="x",
        model="m", target_lang="Chinese", auto_term=True,
        enable_report=False, translation_theory="", enable_understanding=False,
        enable_review=False, enable_annotate=False)
    assert translated == ["translate"]
    assert result["p2_done"] is True
    loaded = core.load_job_state(job_id)
    assert loaded.get("book_bible_approval") is None
    assert "book_bible_approval_enabled" not in (
        loaded.get("pipeline_config") or {})
    assert "book_bible_approval_enabled" not in loaded


def test_setup_panel_has_default_off_approval_switch_and_round_trips(
        data_env, qt_app):
    from folith.qt import i18n
    from folith.qt.setup_panel import TaskSetupPanel, ToggleRow

    job_id = _new_task(data_env)
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))
    try:
        assert isinstance(panel.approval_row, ToggleRow)
        assert panel.approval_box.isChecked() is False
        assert panel.approval_box.accessibleName() == i18n.tr(TITLE)
        assert panel.payload()["book_bible_approval_enabled"] is False
        assert "approval" not in panel._dirty

        # User toggles it on: dirty + payload; background reload must not wipe
        # the pending edit on the same task.
        panel.approval_box.setChecked(True)
        qt_app.processEvents()
        assert "approval" in panel._dirty
        assert panel.payload()["book_bible_approval_enabled"] is True
        panel.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))
        assert panel.approval_box.isChecked() is True

        adapter.apply_task_setup(
            adapter.EngineConfig(), job_id, panel.payload())
        state = core.load_job_state(job_id)
        assert state["book_bible_approval_enabled"] is True
        assert "book_bible_approval_enabled" not in (
            state.get("pipeline_config") or {})

        reopened = TaskSetupPanel()
        reopened.set_choices(adapter.setup_choices())
        reopened.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))
        try:
            assert reopened.approval_box.isChecked() is True
            assert reopened.payload()["book_bible_approval_enabled"] is True
            reopened.approval_box.setChecked(False)
            qt_app.processEvents()
            adapter.apply_task_setup(
                adapter.EngineConfig(), job_id, reopened.payload())
            assert "book_bible_approval_enabled" not in core.load_job_state(
                job_id)
        finally:
            reopened.close()
    finally:
        panel.close()


def test_only_approval_toggle_persists_from_top_start(data_env, qt_app):
    from folith.qt import window as window_module
    from folith.qt.setup_panel import TaskSetupPanel

    job_id = _new_task(data_env)
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))
    try:
        panel.approval_box.setChecked(True)
        qt_app.processEvents()
        fake = window_module.MainWindow.__new__(window_module.MainWindow)
        fake.config = adapter.EngineConfig()
        fake.workbench = SimpleNamespace(setup_panel=panel, job_id=job_id)
        assert fake._persist_pending_setup(job_id) is True
        assert core.load_job_state(job_id)["book_bible_approval_enabled"] is True
    finally:
        panel.close()


def test_approval_switch_text_is_translated_in_all_seven_languages():
    from folith.qt import i18n

    languages = [code for code, _label in i18n.available_languages()]
    assert len(languages) == 7
    for code in languages:
        data = json.loads(
            i18n.catalog_path("qt", code).read_text(encoding="utf-8"))
        assert TITLE in data, code
        assert HINT in data, code
        assert data[TITLE] and data[HINT], code
        if code != "zh-CN":
            assert data[TITLE] != TITLE and data[HINT] != HINT, code
            assert "审批" not in data[TITLE], code
            assert not any("\u4e00" <= ch <= "\u9fff"
                           for ch in data[TITLE] + data[HINT]), code
        i18n.set_language(code)
        assert i18n.tr(TITLE) == data[TITLE]
        assert i18n.tr(HINT) == data[HINT]


def test_setup_without_the_key_leaves_an_enabled_switch_alone(data_env):
    """Other callers of the panel save must not turn the switch off."""
    job_id = _new_task(data_env)
    config = adapter.EngineConfig()
    adapter.apply_task_setup(
        config, job_id, {"book_bible_approval_enabled": True,
                         "target_lang": "English"})
    adapter.apply_task_setup(config, job_id, {"target_lang": "English"})
    assert core.load_job_state(job_id)["book_bible_approval_enabled"] is True


def _run(job_id, monkeypatch, *, auto_term, extracted):
    def fake_extract(paragraphs, target_lang, provider, api_key, model, **kwargs):
        return list(extracted), []

    def fake_translate(st, *args, **kwargs):
        st["p2_done"] = True
        return st

    monkeypatch.setattr("folith.terminology.extract_auto_terms_v2", fake_extract)
    monkeypatch.setattr(core, "translate_stage", fake_translate)
    return core.run_job_pipeline(
        job_id, "approval-book.docx", None, provider="mock", api_key="x",
        model="m", target_lang="Chinese", auto_term=auto_term,
        enable_report=False, translation_theory="", enable_understanding=False,
        enable_review=False, enable_annotate=False)


@pytest.mark.parametrize("auto_term", [False, True])
@pytest.mark.parametrize("has_digests", [False, True])
def test_switch_on_without_extracted_terms_never_wedges_the_task(
        data_env, monkeypatch, auto_term, has_digests):
    """Either the task runs through, or it waits on a work order one can approve."""
    job_id = "approval-empty"
    state = _producer_state()
    if not has_digests:
        state["section_digests"] = []
    core.save_job_state(job_id, state)

    result = _run(job_id, monkeypatch, auto_term=auto_term, extracted=[])
    if getattr(result, "status", "") == "pending_chief_approval":
        order = core.load_job_state(job_id)["book_bible_approval"]["work_order"]
        assert order["status"] == "pending_approval"
        approved = operations.approve_book_bible_approval(
            job_id, expected_version=int(order["version"]),
            proposal_hash=str(order.get("proposal_hash") or ""),
            source_signature=str(order.get("source_signature") or ""),
            actor="chief_editor", confirmed=True, source=operations.SOURCE_CLI)
        assert approved["start_allowed"] is True
        result = _run(job_id, monkeypatch, auto_term=auto_term, extracted=[])
    assert result["p2_done"] is True


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "ru", "ar", "fr", "de"])
def test_approval_option_is_never_clipped(data_env, qt_app, _restore_i18n, code):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLabel

    from folith.qt import i18n, style
    from folith.qt.layout_direction import set_layout_direction
    from folith.qt.setup_panel import TaskSetupPanel

    i18n.set_language(code)
    i18n._catalog.cache_clear()
    direction = qt_app.layoutDirection()
    set_layout_direction(
        qt_app, Qt.RightToLeft if code == "ar" else Qt.LeftToRight)
    style.apply_theme(qt_app, "light")
    job_id = _new_task(data_env)
    panel = TaskSetupPanel()
    try:
        panel.set_choices(adapter.setup_choices())
        panel.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))
        panel.resize(1440, 900)
        panel.show()
        panel.advanced_toggle.setChecked(True)
        panel.approval_box.setChecked(True)
        name = panel.approval_row.findChild(QLabel, "rowTitle")
        # The explanation is on hover and in the screen-reader text.
        assert panel.approval_row.toolTip()
        assert panel.approval_box.accessibleDescription() == panel.approval_row.toolTip()
        for width in (1440, 720, 1440):
            panel.resize(width, 900)
            # The scroll area settles wrapped heights in a later pass.
            QTest.qWait(100)
            assert name.isVisible(), width
            assert name.height() >= name.heightForWidth(name.width()), width
    finally:
        panel.close()
        set_layout_direction(qt_app, direction)


def _order(job_id):
    return core.load_job_state(job_id)["book_bible_approval"]["work_order"]


def _decide(operation, job_id):
    order = _order(job_id)
    return operation(
        job_id, expected_version=int(order["version"]),
        proposal_hash=str(order.get("proposal_hash") or ""),
        source_signature=str(order.get("source_signature") or ""),
        actor="chief_editor", confirmed=True, source=operations.SOURCE_CLI)


def test_rejected_order_is_sent_again_only_when_the_user_continues(
        data_env, monkeypatch):
    job_id = "approval-rejected"
    core.save_job_state(job_id, _producer_state())
    _run(job_id, monkeypatch, auto_term=False, extracted=[])
    _decide(operations.reject_book_bible_approval, job_id)
    first = _order(job_id)

    # A background run, a restart or a recovery reaches the pipeline directly.
    again = _run(job_id, monkeypatch, auto_term=False, extracted=[])
    assert again.status == "work_order_rejected"
    assert _order(job_id)["version"] == first["version"]
    assert core.load_job_state(job_id)["p2_done"] is False

    # Two clicks on Continue at once make exactly one new order.
    results = []
    clicks = [threading.Thread(
        target=lambda: results.append(producer.resubmit_rejected(job_id)))
        for _ in range(2)]
    for click in clicks:
        click.start()
    for click in clicks:
        click.join(30)
    assert sorted(results) == [False, True]
    state = core.load_job_state(job_id)
    assert _order(job_id)["status"] == "pending_approval"
    assert _order(job_id)["version"] == first["version"] + 1
    assert [row["version"] for row in state["book_bible_rejections"]] == [
        first["version"]]
    assert state["book_bible_rejections"][0]["status"] == "rejected"
    # Not approved yet: still no translation.
    waiting = _run(job_id, monkeypatch, auto_term=False, extracted=[])
    assert waiting.status == "pending_chief_approval"

    _decide(operations.approve_book_bible_approval, job_id)
    assert _run(job_id, monkeypatch, auto_term=False, extracted=[])["p2_done"]


def test_the_start_command_resubmits_a_rejected_order(data_env, monkeypatch):
    job_id = "approval-rejected-command"
    core.save_job_state(job_id, _producer_state())
    _run(job_id, monkeypatch, auto_term=False, extracted=[])
    _decide(operations.reject_book_bible_approval, job_id)
    launched = []
    monkeypatch.setattr(core, "resume_job",
                        lambda *a, **kw: launched.append(a) or True)
    monkeypatch.setattr(core, "load_source", lambda _job: b"x")
    cmd.resume_job(job_id, SettingsSources(explicit={}))
    assert _order(job_id)["status"] == "pending_approval"
    assert _order(job_id)["version"] == 2


def test_retry_after_a_failed_resubmit_records_the_rejection_once(
        data_env, monkeypatch):
    job_id = "approval-rejected-retry"
    core.save_job_state(job_id, _producer_state())
    _run(job_id, monkeypatch, auto_term=False, extracted=[])
    _decide(operations.reject_book_bible_approval, job_id)
    first = _order(job_id)
    submit = operations.submit_book_bible_approval

    def _boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(operations, "submit_book_bible_approval", _boom)
    with pytest.raises(OSError):
        producer.resubmit_rejected(job_id)
    monkeypatch.setattr(operations, "submit_book_bible_approval", submit)
    assert producer.resubmit_rejected(job_id) is True

    state = core.load_job_state(job_id)
    assert [row["version"] for row in state["book_bible_rejections"]] == [
        first["version"]]
    assert _order(job_id)["version"] == first["version"] + 1
    assert _order(job_id)["status"] == "pending_approval"
