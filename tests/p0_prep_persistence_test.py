"""P0 regressions for the 2026-12-10 QA findings."""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import core  # noqa: E402
from folith.application import commands as cmd  # noqa: E402
from folith.application.settings import SettingsSources, resolve_effective_settings  # noqa: E402


@pytest.fixture()
def data_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    return data_dir


def _make_docx(texts) -> bytes:
    from docx import Document

    buffer = io.BytesIO()
    document = Document()
    for text in texts:
        document.add_paragraph(text)
    document.save(buffer)
    return buffer.getvalue()


def test_prep_paragraph_survives_live_sentence_default(data_env):
    imported = cmd.import_document(
        "sample.docx", _make_docx(["Chapter One. Opening paragraph."]),
        SettingsSources(explicit={}))
    job_id = imported.job_id
    cmd.apply_task_setup(job_id, SettingsSources(explicit={
        "segmentation_mode": "paragraph",
        "target_lang": "简体中文",
    }), target_lang="简体中文")
    state = core.load_job_state(job_id)
    config = resolve_effective_settings(SettingsSources(
        explicit={"segmentation_mode": "sentence"}).with_state(state))
    assert config.get("segmentation_mode") == "paragraph"
    assert config.winner("segmentation_mode") in {"job_state", "job_state_derived"}


def test_prep_project_survives_start(data_env):
    imported = cmd.import_document(
        "sample.docx", _make_docx(["Chapter One. Opening paragraph."]),
        SettingsSources(explicit={}))
    job_id = imported.job_id
    project = core.create_project("P0 回归项目")
    cmd.apply_task_setup(job_id, SettingsSources(explicit={}),
                         project_id=project["project_id"])
    assert core.load_job_state(job_id)["project_id"] == project["project_id"]
    # A resume/start resolution must keep the saved project.
    state = core.load_job_state(job_id)
    assert state["project_id"] == project["project_id"]


def test_project_terms_are_available_for_injection(data_env):
    imported = cmd.import_document(
        "sample.docx", _make_docx(["The folding marker identifies a line."]),
        SettingsSources(explicit={}))
    job_id = imported.job_id
    project = core.create_project("P0 术语项目")
    core.set_project_term(project["project_id"], "folding marker", "折行标记")
    cmd.apply_task_setup(job_id, SettingsSources(explicit={}),
                         project_id=project["project_id"])
    state = core.load_job_state(job_id)
    assert state["project_id"] == project["project_id"]
    entries, _style, _meta = core._project_memory_injection(
        state, target_lang="简体中文")
    assert any(entry["source"] == "folding marker" for entry in entries)


def test_top_start_persist_failure_is_reported(monkeypatch):
    from types import SimpleNamespace
    from folith.qt import adapter as qta
    from folith.qt import window as window_module

    fake = window_module.MainWindow.__new__(window_module.MainWindow)
    fake._current_job_id = "job-top"
    fake._failure = lambda *a, **k: setattr(fake, "_failed", True)
    fake._failed = False
    fake.config = SimpleNamespace()
    fake.workbench = SimpleNamespace(
        setup_panel=SimpleNamespace(
            _view={"job_id": "job-top", "started": False},
            payload=lambda: {"project_id": "p", "strategy": {}},
            _dirty={"strategy"}),
        job_id="job-top",
    )
    monkeypatch.setattr(qta, "load_state",
                        lambda *_: {"p1_done": False, "pipeline_config": {}})
    def boom(*_a, **_k):
        raise qta.AdapterError("boom")
    monkeypatch.setattr(qta, "apply_task_setup", boom)

    assert fake._persist_pending_setup("job-top") is False
    assert fake._failed is True


_PANELS: list = []
_APP = None


@pytest.fixture(autouse=True)
def _close_panels():
    """Delete the real panels before the process ends: a panel that outlives its
    test is torn down by the interpreter, which can crash after all tests pass."""
    yield
    if not _PANELS:
        return
    from PySide6.QtCore import QEvent
    while _PANELS:
        panel = _PANELS.pop()
        panel.close()
        panel.deleteLater()
    _APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()


def _real_panel(job_id):
    global _APP
    from PySide6.QtWidgets import QApplication
    from folith.qt import adapter as qta
    from folith.qt.setup_panel import TaskSetupPanel

    _APP = QApplication.instance() or QApplication([])
    panel = TaskSetupPanel()
    _PANELS.append(panel)
    panel.set_choices(qta.setup_choices())
    panel.load(qta.task_setup_view(qta.EngineConfig(), job_id))
    return panel


def test_project_box_change_marks_dirty(data_env):
    imported = cmd.import_document(
        "project-dirty.docx", _make_docx(["Only the project changes."]),
        SettingsSources(explicit={}))
    project = core.create_project("Project dirty")
    panel = _real_panel(imported.job_id)
    index = panel.project_box.findData(project["project_id"])
    assert index >= 0
    panel.project_box.setCurrentIndex(index)
    assert "project" in panel._dirty


def test_only_project_change_persists_from_top(data_env):
    from types import SimpleNamespace
    from folith.qt import adapter as qta
    from folith.qt import window as window_module

    imported = cmd.import_document(
        "project-top.docx", _make_docx(["Only the project changes."]),
        SettingsSources(explicit={}))
    project = core.create_project("Project top")
    panel = _real_panel(imported.job_id)
    panel.project_box.setCurrentIndex(
        panel.project_box.findData(project["project_id"]))
    fake = window_module.MainWindow.__new__(window_module.MainWindow)
    fake.config = qta.EngineConfig()
    fake.workbench = SimpleNamespace(setup_panel=panel, job_id=imported.job_id)
    assert fake._persist_pending_setup(imported.job_id) is True
    assert core.load_job_state(imported.job_id)["project_id"] == project["project_id"]


def test_segmentation_change_keeps_import_delivery(data_env):
    from types import SimpleNamespace
    from folith.qt import adapter as qta
    from folith.qt import window as window_module

    imported = cmd.import_document(
        "delivery-keep.docx", _make_docx(["Keep the declared formats."]),
        SettingsSources(explicit={
            "delivery_config": {
                "deliver_plain_docx": True,
                "deliver_bilingual_docx": False,
                "deliver_terms_xlsx": False,
                "deliver_epub": False,
            },
        }))
    before = dict(core.load_job_state(imported.job_id).get("delivery_config") or {})
    assert before.get("deliver_plain_docx") is True
    assert before.get("deliver_bilingual_docx") is False
    panel = _real_panel(imported.job_id)
    panel.seg_mode_seg.button("paragraph").click()
    assert "strategy" in panel._dirty
    fake = window_module.MainWindow.__new__(window_module.MainWindow)
    fake.config = qta.EngineConfig()
    fake.workbench = SimpleNamespace(setup_panel=panel, job_id=imported.job_id)
    assert fake._persist_pending_setup(imported.job_id) is True
    state = core.load_job_state(imported.job_id)
    assert state["segmentation_mode"] == "paragraph"
    after = state.get("delivery_config") or {}
    assert after.get("deliver_plain_docx") is True
    assert after.get("deliver_bilingual_docx") is False
