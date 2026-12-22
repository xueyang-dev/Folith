"""OC-353b / #456: ``save_tm`` must never turn a read failure into data loss.

``load_tm`` keeps its tolerant read-only behaviour: missing, unreadable and
corrupt files all yield an empty memory for display/search.  The writer cannot
use that tolerant view as its merge base: a read failure aborts with the file
byte-identical, corrupt content is moved aside to an unused ``.corrupt``
backup before the new memory is written, and a missing file starts empty.
"""
from __future__ import annotations

import errno
import json

import pytest

import core
from folith.engine import tm_snapshot
from folith.storage import atomic_file

LANGS = "简体中文"


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    core.reset_tm_dir_cache()
    yield tmp_path
    core.reset_tm_dir_cache()


def _seed(project_id, count=50):
    tm = {core.tm_scope_key(LANGS, f"Source paragraph {i}."):
          core.tm_record(f"译文 {i}。", LANGS) for i in range(count)}
    core.save_tm(tm, project_id)
    return tm


def _record(source):
    return core.tm_record(source, LANGS)


def _deny_read(monkeypatch):
    def denied(path, *args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied", str(path))
    monkeypatch.setattr(atomic_file, "read_shared_bytes", denied)


def test_read_failure_aborts_save_and_leaves_original_bytes_untouched(
        isolated, monkeypatch):
    project = "read-failure"
    original = _seed(project)
    path = core.tm_path(project)
    before = path.read_bytes()
    before_mtime = path.stat().st_mtime_ns

    tm = core.load_tm(project)
    new_source = "A newly saved sentence."
    core.tm_put(tm, new_source, "新保存的句子。", LANGS)
    original_read = atomic_file.read_shared_bytes
    _deny_read(monkeypatch)

    # Read-only tolerance is unchanged: callers still get an empty memory.
    assert core.load_tm(project) == {}
    with pytest.raises(PermissionError):
        core.save_tm(tm, project)

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == before_mtime
    assert not list(path.parent.glob("*.tmp"))
    assert not list(path.parent.glob("*.corrupt*"))
    monkeypatch.setattr(atomic_file, "read_shared_bytes", original_read)
    loaded = core.load_tm(project)
    assert len(loaded) == 50
    assert loaded == original
    assert core.tm_scope_key(LANGS, new_source) not in loaded


def test_corrupt_content_is_backed_up_without_overwriting_earlier_backup(isolated):
    project = "corrupt-content"
    path = core.tm_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b'{"Source paragraph 0.": {"broken": '
    path.write_bytes(corrupt)
    earlier = path.with_name(path.name + ".corrupt")
    earlier.write_bytes(b"earlier backup bytes")

    key = core.tm_scope_key(LANGS, "Recovered source.")
    core.save_tm({key: _record("恢复的译文。")}, project)

    assert earlier.read_bytes() == b"earlier backup bytes"
    backups = sorted(entry for entry in path.parent.glob(path.name + ".corrupt*")
                     if entry != earlier)
    assert len(backups) == 1
    assert backups[0].read_bytes() == corrupt
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk == {key: _record("恢复的译文。")}


def test_corrupt_file_after_normal_load_saves_all_in_memory_entries(isolated):
    project = "corrupt-after-load"
    original = _seed(project)
    path = core.tm_path(project)
    tm = core.load_tm(project)
    assert len(tm) == 50
    assert not getattr(tm, "read_failed", False)

    corrupt = b'{"Source paragraph 0.": {"broken": '
    path.write_bytes(corrupt)

    new_source = "Added after corruption."
    core.tm_put(tm, new_source, "损坏后新增。", LANGS)
    core.save_tm(tm, project)

    backup = path.with_name(path.name + ".corrupt")
    assert backup.read_bytes() == corrupt
    loaded = core.load_tm(project)
    assert len(loaded) == 51
    for key, value in original.items():
        assert loaded[key] == value
    assert loaded[core.tm_scope_key(LANGS, new_source)] == _record("损坏后新增。")


def test_missing_file_is_created_from_empty_baseline(isolated):
    project = "missing-file"
    path = core.tm_path(project)
    assert not path.exists()
    key = core.tm_scope_key(LANGS, "Brand new source.")
    core.save_tm({key: _record("全新的译文。")}, project)
    assert path.is_file()
    assert core.load_tm(project) == {key: _record("全新的译文。")}


def test_staging_cleanup_failure_neither_masks_errors_nor_fails_success(
        isolated, monkeypatch):
    project = "cleanup-failure"
    key = core.tm_scope_key(LANGS, "Cleanup source.")
    path = core.tm_path(project)

    def cleanup_boom(_target):
        raise OSError(errno.EACCES, "cleanup denied")

    monkeypatch.setattr(atomic_file, "unlink_file", cleanup_boom)
    core.save_tm({key: _record("清理失败仍成功。")}, project)
    assert core.load_tm(project) == {key: _record("清理失败仍成功。")}

    original = path.read_bytes()

    def replace_boom(_source, _destination):
        raise OSError(errno.EACCES, "replace boom")

    monkeypatch.setattr(atomic_file, "replace_file", replace_boom)
    with pytest.raises(OSError, match="replace boom"):
        core.save_tm({key: _record("不应写入。")}, project)
    assert path.read_bytes() == original


def test_snapshot_cache_does_not_cache_an_unreadable_empty_load(
        isolated, monkeypatch):
    project = "snapshot-unreadable"
    source = "Cached source."
    tm = {core.tm_scope_key(LANGS, source): _record("缓存的译文。")}
    core.save_tm(tm, project)
    cache = tm_snapshot.TmSnapshotCache()
    original_read = atomic_file.read_shared_bytes
    _deny_read(monkeypatch)

    assert cache.candidates(project, LANGS, source) == []
    assert cache.stats()["entries"] == 0

    monkeypatch.setattr(atomic_file, "read_shared_bytes", original_read)
    found = cache.candidates(project, LANGS, source)
    assert found and found[0]["target"] == "缓存的译文。"
    assert cache.stats()["entries"] == 1
