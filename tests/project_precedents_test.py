"""#979 C1：项目里的翻译判断存储与旧版本保存后的恢复。"""
import json
from pathlib import Path

import pytest

from folith import project as projects
from folith import project_precedents as precedents

PID = "11111111-1111-4111-8111-111111111111"


def _entry(target="灯塔", book="Book A", **extra):
    return {"member_keys": ["Beacon"], "preferred_target": target, "status": "confirmed",
            "exceptions": [{"scope": "segment:1", "target": "信标"}],
            "source_job_id": "job-1", "source_title": book,
            "confirmed_at": "2026-12-25T00:00:00", **extra}


def _save(tmp_path, entries):
    record = projects.empty_project(PID, "Demo")
    record[precedents.KEY] = entries
    return projects.save_project(tmp_path, record)


def _old_version_save(tmp_path):
    path = projects.project_path(tmp_path, PID)
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw[precedents.KEY]
    path.write_text(json.dumps(raw), encoding="utf-8")


def test_only_confirmed_decisions_and_no_book_local_exceptions(tmp_path):
    saved = _save(tmp_path, [_entry(), _entry(status="suggested"),
                             _entry("信号灯", "Book B")])[precedents.KEY]
    assert [(e["preferred_target"], e["source_title"]) for e in saved] == [
        ("灯塔", "Book A"), ("信号灯", "Book B")]
    assert "exceptions" not in saved[0]
    assert projects.load_project(tmp_path, PID)[precedents.KEY] == saved


def test_old_version_save_is_recovered_without_writing(tmp_path):
    saved = _save(tmp_path, [_entry()])[precedents.KEY]
    _old_version_save(tmp_path)
    before = projects.project_path(tmp_path, PID).read_bytes()
    assert projects.load_project(tmp_path, PID)[precedents.KEY] == saved
    assert projects.project_path(tmp_path, PID).read_bytes() == before


def test_cleared_list_stays_cleared(tmp_path):
    _save(tmp_path, [_entry()])
    _save(tmp_path, [])
    assert projects.load_project(tmp_path, PID)[precedents.KEY] == []
    _old_version_save(tmp_path)
    assert projects.load_project(tmp_path, PID)[precedents.KEY] == []


def test_broken_backup_and_old_projects_are_harmless(tmp_path):
    saved = _save(tmp_path, [_entry()])[precedents.KEY]
    backup = projects.project_dir(tmp_path, PID) / precedents.BACKUP_FILE
    backup.write_text("{broken", encoding="utf-8")
    assert projects.load_project(tmp_path, PID)[precedents.KEY] == saved
    _old_version_save(tmp_path)
    loaded = projects.load_project(tmp_path, PID)
    assert precedents.KEY not in loaded
    projects.save_project(tmp_path, loaded)
    assert backup.read_text(encoding="utf-8") == "{broken"


@pytest.mark.parametrize("damaged", [None, {}, "x", 3])
def test_damaged_value_is_recovered_and_survives_a_save(tmp_path, damaged):
    saved = _save(tmp_path, [_entry()])[precedents.KEY]
    path = projects.project_path(tmp_path, PID)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw[precedents.KEY] = damaged
    path.write_text(json.dumps(raw), encoding="utf-8")
    projects.save_project(tmp_path, projects.load_project(tmp_path, PID))
    assert projects.load_project(tmp_path, PID)[precedents.KEY] == saved
    assert precedents.read_backup(path.parent) == saved


def test_damaged_value_without_backup_stays_absent(tmp_path):
    record = projects.empty_project(PID, "Demo")
    record[precedents.KEY] = None
    assert precedents.KEY not in projects.save_project(tmp_path, record)
    assert not (projects.project_dir(tmp_path, PID) / precedents.BACKUP_FILE).exists()


def test_backup_failure_does_not_fail_the_save(tmp_path, monkeypatch, caplog):
    first = _save(tmp_path, [_entry()])[precedents.KEY]
    real = Path.replace

    def replace(self, target):
        if Path(target).name == precedents.BACKUP_FILE:
            raise OSError("disk full at /secret")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    second = _save(tmp_path, [_entry("信号灯")])[precedents.KEY]
    assert projects.load_project(tmp_path, PID)[precedents.KEY] == second
    directory = projects.project_dir(tmp_path, PID)
    assert precedents.read_backup(directory) == first
    assert not list(directory.glob("*.tmp"))
    assert "secret" not in caplog.text and "灯塔" not in caplog.text


def test_save_without_the_key_is_recovered_from_the_backup(tmp_path):
    saved = _save(tmp_path, [_entry()])[precedents.KEY]
    projects.save_project(tmp_path, projects.empty_project(PID, "Demo"))
    assert projects.load_project(tmp_path, PID)[precedents.KEY] == saved
