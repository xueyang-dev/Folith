"""导入项目记忆时，别处同时写项目或翻译记忆不能互相盖掉。"""
import json
import threading

import pytest

import core
from folith import project as project_core
from folith.engine import projects, tm_persistence


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    tm_persistence_dirs = core._TM_DIR_READY
    tm_persistence_dirs.clear()
    source = projects.create_project("Origin")
    tm = {}
    core.tm_put(tm, "The bell rang.", "钟响了。", "zh")
    core.save_tm(tm, source["project_id"])
    text = projects.export_project_memory(source["project_id"])
    target = projects.create_project("Target")
    local = {}
    core.tm_put(local, "The bell rang.", "铃响了。", "zh")
    core.save_tm(local, target["project_id"])
    return text, target["project_id"]


def _during(monkeypatch, module, name, action):
    """在 ``module.name`` 执行前启动另一处写入，给它半秒插队的机会。"""
    real = getattr(module, name)
    other = threading.Thread(target=action)

    def hooked(*args, **kwargs):
        monkeypatch.setattr(module, name, real)
        other.start()
        other.join(0.5)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, hooked)
    return other


def test_a_term_added_during_import_survives(setup, monkeypatch):
    text, pid = setup
    other = _during(monkeypatch, project_core, "record_tm_conflicts",
                    lambda: projects.set_project_term(pid, "bell", "钟"))
    saved, report = projects.import_project_memory(text, name="Target")
    other.join(10)
    stored = projects.load_project(pid)
    assert [e["source"] for e in stored["glossary"]] == ["bell"]
    assert report["tm_conflicts_count"] == 1
    assert len(project_core.pending_conflicts(stored)) == 1


def test_memory_written_during_import_is_kept(setup, monkeypatch):
    text, pid = setup

    def write():
        tm = core.load_tm(pid)
        core.tm_put(tm, "It was noon.", "正午了。", "zh")
        core.save_tm(tm, pid)

    payload = json.loads(text)
    payload["translation_memory"] = {
        "A new line.": {"target": "新的一行。", "reviewed": True}}
    payload["content_sha256"] = project_core._payload_digest(payload)
    other = _during(monkeypatch, tm_persistence, "_write_merged_mapping", write)
    projects.import_project_memory(json.dumps(payload), name="Target")
    other.join(10)
    targets = {record["target"] for record in core.load_tm(pid).values()}
    assert targets == {"铃响了。", "正午了。", "新的一行。"}


def test_unreadable_memory_is_not_overwritten(setup, monkeypatch):
    text, pid = setup
    before = core.tm_path(pid).read_bytes()

    def fail(path):
        raise OSError("unreadable")

    monkeypatch.setattr(tm_persistence, "_read_existing", fail)
    with pytest.raises(OSError):
        projects.import_project_memory(text, name="Target")
    assert core.tm_path(pid).read_bytes() == before
