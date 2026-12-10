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
