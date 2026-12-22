"""OC-356 / OC-356b: read failures and corrupt files must not overwrite user data.

Each protected store gets a fail-before-fix regression:

* missing file -> empty baseline / create normally;
* read failure -> the call raises and the original file stays byte-identical;
* project/notes/drafts/provider config corrupt content -> moved aside to an
  unused ``.corrupt[.N]`` backup first, then the new value is written;
* ``state.json`` corrupt content -> the task fails/refuses to start, the file
  stays byte-identical (not renamed, not rewritten), and no model is called.
"""
from __future__ import annotations

import errno
import json
from contextlib import contextmanager

import pytest

import core
from folith import project as project_module
from folith.application import commands, note_store, workspace
from folith.engine import segments
from folith.storage import atomic_file
from folith.storage import job_repository as repo


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


@contextmanager
def _read_failure(monkeypatch, *targets):
    """Make every read implementation in *targets* fail like a locked file."""
    with monkeypatch.context() as m:
        for target, attribute in targets:
            def denied(*args, _attribute=attribute, **kwargs):
                raise PermissionError(errno.EACCES, "simulated read denial")
            m.setattr(target, attribute, denied)
        yield


def _values(**overrides):
    values = {
        "provider": "OpenAI", "model": "gpt-5.1", "api_key": "sk",
        "translator_base_url": "https://api.openai.com/v1",
        "target_lang": "English", "enable_report": False,
    }
    values.update(overrides)
    return values


def _backups(path):
    return sorted(path.parent.glob(path.name + ".corrupt*"))


# ---------------------------------------------------------------------------
# system project (project.json)
# ---------------------------------------------------------------------------

def test_ensure_system_project_read_failure_keeps_project_file(isolated, monkeypatch):
    project = project_module.empty_system_project()
    project["description"] = "keep this description"
    project["glossary"] = [{"source": "canopy closure", "target": "林冠郁闭",
                            "status": "locked"}]
    project_module.save_project(isolated, project)
    path = project_module.project_path(isolated, project_module.SYSTEM_PROJECT_ID)
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    with _read_failure(monkeypatch, (project_module.Path, "read_text"),
                       (atomic_file, "read_shared_bytes")):
        with pytest.raises(PermissionError):
            project_module.ensure_system_project(isolated)

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert _backups(path) == []
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert [entry["source"] for entry in on_disk["glossary"]] == ["canopy closure"]
    assert on_disk["description"] == "keep this description"


@pytest.mark.parametrize("corrupt", [
    b'{"glossary": [',
    b"[]",
])
def test_ensure_system_project_corrupt_content_is_backed_up(isolated, corrupt):
    path = project_module.project_path(isolated, project_module.SYSTEM_PROJECT_ID)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(corrupt)
    earlier = path.with_name(path.name + ".corrupt")
    earlier.write_bytes(b"earlier backup bytes")

    project = project_module.ensure_system_project(isolated)

    assert project["project_id"] == project_module.SYSTEM_PROJECT_ID
    assert project["is_system"] is True
    assert earlier.read_bytes() == b"earlier backup bytes"
    new_backups = [entry for entry in _backups(path) if entry != earlier]
    assert len(new_backups) == 1
    assert new_backups[0].read_bytes() == corrupt
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["project_id"] == project_module.SYSTEM_PROJECT_ID


# ---------------------------------------------------------------------------
# segment notes (segment_notes.json)
# ---------------------------------------------------------------------------

def test_write_note_read_failure_preserves_all_notes(isolated, monkeypatch):
    job_id = "notes-read-failure"
    note_store.notes_path(job_id).parent.mkdir(parents=True, exist_ok=True)
    note_store.write_note(job_id, "u1", "第一条批注")
    note_store.write_note(job_id, "u2", "第二条批注")
    path = note_store.notes_path(job_id)
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    with _read_failure(monkeypatch, (project_module.Path, "read_text"),
                       (atomic_file, "read_shared_bytes")):
        with pytest.raises(PermissionError):
            note_store.write_note(job_id, "u3", "第三条批注")

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert not list(path.parent.glob("*.tmp"))
    assert set(note_store.read_notes(job_id)) == {"u1", "u2"}


def test_write_note_corrupt_content_is_backed_up(isolated):
    job_id = "notes-corrupt"
    path = note_store.notes_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"u1": {"text": '
    path.write_bytes(corrupt)
    earlier = path.with_name(path.name + ".corrupt")
    earlier.write_bytes(b"earlier backup bytes")

    note_store.write_note(job_id, "u2", "新批注")

    assert earlier.read_bytes() == b"earlier backup bytes"
    new_backups = [entry for entry in _backups(path) if entry != earlier]
    assert len(new_backups) == 1
    assert new_backups[0].read_bytes() == corrupt
    assert note_store.read_notes(job_id)["u2"]["text"] == "新批注"


# ---------------------------------------------------------------------------
# translation drafts (translation_drafts.json)
# ---------------------------------------------------------------------------

def _draft_job(job_id):
    state = core.new_job_state("draft.docx")
    state.update(
        paras=["Source one."],
        pairs=[{"source": "Source one.", "target": "旧译文。",
                "segment_uid": "s1"}],
        p1_done=True)
    core.save_job_state(job_id, state)
    return core.load_job_state(job_id)


def test_save_draft_read_failure_preserves_other_drafts(isolated, monkeypatch):
    job_id = "draft-read-failure"
    state = _draft_job(job_id)
    core.save_translation_drafts(job_id, {
        "s1": {"text": "已写草稿", "baseline": "旧译文。"},
    })
    path = core.translation_drafts_path(job_id)
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    with _read_failure(monkeypatch, (segments, "read_shared_text"),
                       (atomic_file, "read_shared_bytes")):
        with pytest.raises(PermissionError):
            workspace.save_draft(job_id, "s2", "新草稿", "旧译文。", state=state)

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert not list(path.parent.glob("*.tmp"))
    assert core.load_translation_drafts(job_id)["s1"]["text"] == "已写草稿"


def test_save_draft_corrupt_content_is_backed_up(isolated):
    job_id = "draft-corrupt"
    state = _draft_job(job_id)
    path = core.translation_drafts_path(job_id)
    corrupt = b'{"version": 1, "drafts": ['
    path.write_bytes(corrupt)
    earlier = path.with_name(path.name + ".corrupt")
    earlier.write_bytes(b"earlier backup bytes")

    workspace.save_draft(job_id, "s2", "新草稿", "旧译文。", state=state)

    assert earlier.read_bytes() == b"earlier backup bytes"
    new_backups = [entry for entry in _backups(path) if entry != earlier]
    assert len(new_backups) == 1
    assert new_backups[0].read_bytes() == corrupt
    assert core.load_translation_drafts(job_id)["s2"]["text"] == "新草稿"


# ---------------------------------------------------------------------------
# task state (state.json)
# ---------------------------------------------------------------------------

def _state_job(job_id, filename="book.docx"):
    state = core.new_job_state(filename)
    state.update(
        paras=["The meeting starts tomorrow."],
        pairs=[{"source": "The meeting starts tomorrow.",
                "target": "会议明天开始。", "segment_uid": "u0"}],
        p1_done=True, target_lang="English")
    core.save_job_state(job_id, state)
    return state


def _start_job_kwargs(monkeypatch, started):
    monkeypatch.setenv("FOLITH_ENGINE_PROCESS", "0")
    monkeypatch.setattr(core, "start_job_worker",
                        lambda *args, **kwargs: started.append(1) or True)


def test_start_job_read_failure_keeps_state_untouched(isolated, monkeypatch):
    job_id = "start-read-failure"
    _state_job(job_id)
    path = core.job_state_path(job_id)
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns
    started = []
    _start_job_kwargs(monkeypatch, started)

    with _read_failure(monkeypatch, (repo, "read_shared_bytes"),
                       (atomic_file, "read_shared_bytes")):
        with pytest.raises(PermissionError):
            commands.start_job(job_id, _values(), filename="book.docx",
                               file_bytes=b"docx-bytes")

    assert started == []
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert not _backups(path)


def test_start_job_corrupt_state_reports_and_keeps_file(isolated, monkeypatch):
    job_id = "start-corrupt-state"
    path = core.job_state_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"snapshot_revision": 2, "pairs": ['
    path.write_bytes(corrupt)
    before_mtime = path.stat().st_mtime_ns
    earlier = path.with_name(path.name + ".corrupt")
    earlier.write_bytes(b"earlier backup bytes")
    started = []
    _start_job_kwargs(monkeypatch, started)

    with pytest.raises(commands.CommandRejected) as excinfo:
        commands.start_job(job_id, _values(), filename="book.docx",
                           file_bytes=b"docx-bytes")

    assert "任务状态文件已损坏，任务没有启动，原文件已保留" in str(excinfo.value)
    assert started == []
    assert path.read_bytes() == corrupt
    assert path.stat().st_mtime_ns == before_mtime
    assert earlier.read_bytes() == b"earlier backup bytes"
    assert [entry for entry in _backups(path) if entry != earlier] == []


def test_start_job_worker_read_failure_aborts_before_launch(isolated, monkeypatch):
    job_id = "worker-start-read-failure"
    _state_job(job_id)
    path = core.job_state_path(job_id)
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns
    monkeypatch.setattr(core, "_run_job_worker", lambda *args, **kwargs: None)
    try:
        with _read_failure(monkeypatch, (repo, "read_shared_bytes"),
                           (atomic_file, "read_shared_bytes")):
            with pytest.raises(PermissionError):
                core.start_job_worker(job_id, "book.docx", None,
                                      {"enable_report": False})
    finally:
        core._RUNTIME_WORKERS.pop(job_id, None)

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert not _backups(path)


def test_resume_job_read_failure_aborts_before_start(isolated, monkeypatch):
    job_id = "resume-read-failure"
    _state_job(job_id)
    path = core.job_state_path(job_id)
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns
    starts = []
    monkeypatch.setattr(core, "start_job_worker",
                        lambda *args, **kwargs: starts.append((args, kwargs)) or True)
    try:
        with _read_failure(monkeypatch, (repo, "read_shared_bytes"),
                           (atomic_file, "read_shared_bytes")):
            with pytest.raises(PermissionError):
                core.resume_job(job_id, "book.docx", {"enable_report": False})
    finally:
        core._RUNTIME_WORKERS.pop(job_id, None)

    assert starts == []
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert not _backups(path)


def test_resume_job_corrupt_state_reports_and_keeps_file(isolated, monkeypatch):
    job_id = "resume-corrupt-state"
    path = core.job_state_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"snapshot_revision": 2, "pairs": ['
    path.write_bytes(corrupt)
    before_mtime = path.stat().st_mtime_ns
    starts = []
    monkeypatch.setattr(core, "start_job_worker",
                        lambda *args, **kwargs: starts.append((args, kwargs)) or True)
    try:
        with pytest.raises(ValueError) as excinfo:
            core.resume_job(job_id, "book.docx", {"enable_report": False})
    finally:
        core._RUNTIME_WORKERS.pop(job_id, None)

    assert "任务状态文件已损坏，任务没有启动，原文件已保留" in str(excinfo.value)
    assert starts == []
    assert path.read_bytes() == corrupt
    assert path.stat().st_mtime_ns == before_mtime
    assert _backups(path) == []


def test_start_job_worker_corrupt_state_reports_and_keeps_file(isolated, monkeypatch):
    job_id = "worker-start-corrupt-state"
    path = core.job_state_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"snapshot_revision": 2, "pairs": ['
    path.write_bytes(corrupt)
    before_mtime = path.stat().st_mtime_ns
    launched = []
    monkeypatch.setattr(core, "_run_job_worker",
                        lambda *args, **kwargs: launched.append((args, kwargs)))
    try:
        with pytest.raises(ValueError) as excinfo:
            core.start_job_worker(job_id, "book.docx", None,
                                  {"enable_report": False})
    finally:
        core._RUNTIME_WORKERS.pop(job_id, None)

    assert "任务状态文件已损坏，任务没有启动，原文件已保留" in str(excinfo.value)
    assert launched == []
    assert path.read_bytes() == corrupt
    assert path.stat().st_mtime_ns == before_mtime
    assert _backups(path) == []


def test_worker_loop_read_failure_does_not_save_over_state(isolated, monkeypatch):
    job_id = "worker-loop-read-failure"
    _state_job(job_id)
    path = core.job_state_path(job_id)
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    monkeypatch.setattr(core, "_runtime_heartbeat_loop", lambda *args, **kwargs: None)
    monkeypatch.setattr(core, "_append_runtime_technical_log", lambda *args, **kwargs: None)
    pipeline_calls = []

    def pipeline(job, filename, file_bytes, **kwargs):
        pipeline_calls.append(job)
        fresh = core.new_job_state(filename)
        core.save_job_state(job, fresh)
        return fresh

    monkeypatch.setattr(core, "run_job_pipeline", pipeline)
    try:
        with _read_failure(monkeypatch, (repo, "read_shared_bytes"),
                           (atomic_file, "read_shared_bytes")):
            core._run_job_worker(job_id, "book.docx", None,
                                 {"enable_report": False})
    finally:
        core._RUNTIME_WORKERS.pop(job_id, None)

    assert pipeline_calls == []
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert not _backups(path)


def test_worker_loop_corrupt_state_reports_failure_and_keeps_file(
        isolated, monkeypatch):
    job_id = "worker-loop-corrupt-state"
    path = core.job_state_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"snapshot_revision": 2, "pairs": ['
    path.write_bytes(corrupt)
    before_mtime = path.stat().st_mtime_ns

    monkeypatch.setattr(core, "_runtime_heartbeat_loop", lambda *args, **kwargs: None)
    monkeypatch.setattr(core, "_append_runtime_technical_log", lambda *args, **kwargs: None)
    pipeline_calls = []
    monkeypatch.setattr(core, "run_job_pipeline",
                        lambda *args, **kwargs: pipeline_calls.append(args))
    try:
        core._run_job_worker(job_id, "book.docx", None,
                             {"enable_report": False})
    finally:
        core._RUNTIME_WORKERS.pop(job_id, None)

    runtime = core.load_runtime_state(job_id)
    assert runtime["status"] == "failed"
    assert "任务状态文件已损坏，任务没有启动，原文件已保留" in (
        runtime.get("error") or {}).get("message", "")
    assert pipeline_calls == []
    assert path.read_bytes() == corrupt
    assert path.stat().st_mtime_ns == before_mtime
    assert _backups(path) == []


def test_continue_job_corrupt_state_reports_and_keeps_file(isolated, monkeypatch):
    job_id = "continue-corrupt-state"
    path = core.job_state_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"snapshot_revision": 2, "pairs": ['
    path.write_bytes(corrupt)
    before_mtime = path.stat().st_mtime_ns
    continued = []
    monkeypatch.setattr(core, "continue_job",
                        lambda *args, **kwargs: continued.append((args, kwargs)) or True)

    with pytest.raises(commands.CommandRejected) as excinfo:
        commands.continue_job(job_id, _values())

    assert "任务状态文件已损坏，任务没有启动，原文件已保留" in str(excinfo.value)
    assert continued == []
    assert path.read_bytes() == corrupt
    assert path.stat().st_mtime_ns == before_mtime
    assert _backups(path) == []


def test_run_job_pipeline_corrupt_state_reports_before_model_calls(
        isolated, monkeypatch):
    job_id = "pipeline-corrupt-state"
    path = core.job_state_path(job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"snapshot_revision": 2, "pairs": ['
    path.write_bytes(corrupt)
    before_mtime = path.stat().st_mtime_ns
    model_calls = []

    def no_model(*args, **kwargs):
        model_calls.append(args)
        raise AssertionError("pipeline must not call a model for a corrupt state")

    monkeypatch.setattr(core, "call_llm", no_model)
    with pytest.raises(ValueError) as excinfo:
        core.run_job_pipeline(
            job_id, "book.docx", b"docx-bytes",
            provider="OpenAI", api_key="sk", model="gpt-5.1",
            target_lang="English", auto_term=False, enable_report=False,
            translation_theory="")

    assert "任务状态文件已损坏，任务没有启动，原文件已保留" in str(excinfo.value)
    assert model_calls == []
    assert path.read_bytes() == corrupt
    assert path.stat().st_mtime_ns == before_mtime
    assert _backups(path) == []


# ---------------------------------------------------------------------------
# provider config (provider_config.json)
# ---------------------------------------------------------------------------

def test_save_provider_config_read_failure_keeps_saved_connections(isolated, monkeypatch):
    connections = [
        {"id": "c1", "name": "Fake A", "provider": "OpenAI",
         "model": "gpt-5.1", "api_key": "fake-key-a", "base_url": ""},
        {"id": "c2", "name": "Fake B", "provider": "DeepSeek",
         "model": "deepseek-chat", "api_key": "fake-key-b", "base_url": ""},
    ]
    core.save_provider_config(
        "OpenAI", "gpt-5.1", "fake-key-a",
        connections=connections,
        connection_roles={"translation": "c1", "reviewer": "c2"},
        connection_models={"translation": "gpt-5.1", "reviewer": "deepseek-chat"},
        connection_levels={"translation": "high", "reviewer": "low"})
    path = core.provider_config_path()
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    with _read_failure(monkeypatch, (project_module.Path, "read_text"),
                       (atomic_file, "read_shared_bytes")):
        with pytest.raises(PermissionError):
            core.save_provider_config("OpenAI", "gpt-5.1", "fake-key-new")

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert not list(path.parent.glob("*.tmp"))
    assert not _backups(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert [item["id"] for item in saved["connections"]] == ["c1", "c2"]
    assert saved["connection_roles"] == {"translation": "c1", "reviewer": "c2"}


def test_save_provider_config_single_read_keeps_connections_when_later_read_fails(
        isolated, monkeypatch):
    connections = [
        {"id": "c1", "name": "Fake A", "provider": "OpenAI",
         "model": "gpt-5.1", "api_key": "fake-key-a", "base_url": ""},
        {"id": "c2", "name": "Fake B", "provider": "DeepSeek",
         "model": "deepseek-chat", "api_key": "fake-key-b", "base_url": ""},
    ]
    roles = {"translation": "c1", "reviewer": "c2"}
    models = {"translation": "gpt-5.1", "reviewer": "deepseek-chat"}
    levels = {"translation": "high", "reviewer": "low"}
    core.save_provider_config(
        "OpenAI", "gpt-5.1", "fake-key-a",
        connections=connections, connection_roles=roles,
        connection_models=models, connection_levels=levels)

    # The first (strict) read succeeds; any conventional second read fails.
    real_read = atomic_file.read_shared_bytes
    reads = []

    def counting_read(path):
        reads.append(path)
        return real_read(path)

    monkeypatch.setattr(atomic_file, "read_shared_bytes", counting_read)
    with _read_failure(monkeypatch, (project_module.Path, "read_text")):
        core.save_provider_config("OpenAI", "gpt-5.1", "fake-key-new")

    assert len(reads) == 1
    saved = json.loads(core.provider_config_path().read_text(encoding="utf-8"))
    assert saved["connections"] == connections
    assert saved["connection_roles"] == roles
    assert saved["connection_models"] == models
    assert saved["connection_levels"] == levels


def test_save_provider_config_corrupt_content_is_backed_up(isolated):
    path = core.provider_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"provider": "OpenAI", "connections": ['
    path.write_bytes(corrupt)
    earlier = path.with_name(path.name + ".corrupt")
    earlier.write_bytes(b"earlier backup bytes")

    core.save_provider_config("OpenAI", "gpt-5.1", "fake-key")

    assert earlier.read_bytes() == b"earlier backup bytes"
    new_backups = [entry for entry in _backups(path) if entry != earlier]
    assert len(new_backups) == 1
    assert new_backups[0].read_bytes() == corrupt
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["provider"] == "OpenAI"
    assert saved["model"] == "gpt-5.1"
