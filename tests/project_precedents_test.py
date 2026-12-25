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


def _decisions(target="灯塔", **card):
    return {"cards": {"c": {"member_keys": ["beacon"], "preferred_target": target,
                            "decided_at": "2026-12-25T01:00:00", **card}}}


def _promote(record, decisions, job="job-1"):
    return projects.merge_confirmed_knowledge(
        record, concept_decisions=decisions, source_job_id=job,
        source_job_name=job)


def _judgments(record):
    return [(e["source_job_id"], e["preferred_target"])
            for e in record.get(precedents.KEY, [])]


def test_promoting_twice_changes_nothing_and_a_correction_replaces():
    once = _promote(projects.empty_project(PID, "Demo"), _decisions())
    twice = _promote(once, _decisions())
    assert twice[precedents.KEY] == once[precedents.KEY]
    assert twice["promotion_log"] == once["promotion_log"]
    fixed = _promote(twice, _decisions("信标", decided_at="2026-12-26T01:00:00"))
    assert _judgments(fixed) == [("job-1", "信标")]


def test_judgments_from_two_books_are_kept_side_by_side():
    record = _promote(projects.empty_project(PID, "Demo"), _decisions())
    record = _promote(record, _decisions("信号灯"), job="job-2")
    assert _judgments(record) == [("job-1", "灯塔"), ("job-2", "信号灯")]
    assert record["pending_conflicts"] == []


@pytest.mark.parametrize("decisions", [
    _decisions(status="suggested"),
    _decisions(decided_at=""),
    _decisions(""),
    {**_decisions(), "disabled": True},
    None,
])
def test_only_human_confirmed_judgments_enter_the_project(decisions):
    record = _promote(projects.empty_project(PID, "Demo"), decisions)
    assert precedents.KEY not in record


def test_system_workspace_takes_no_judgments():
    assert precedents.KEY not in _promote(projects.empty_system_project(), _decisions())


def test_promoting_a_task_carries_its_judgments(tmp_path, monkeypatch):
    import core
    from folith.engine import projects as engine

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    created = engine.create_project("Demo")
    state = {"project_id": created["project_id"], "filename": "book.txt",
             "concept_decisions": _decisions()}
    engine.promote_job_to_project("job-9", state=state)
    saved = engine.load_project(created["project_id"])
    assert _judgments(saved) == [("job-9", "灯塔")]
    assert saved[precedents.KEY][0]["source_title"] == "book.txt"


def test_changing_one_of_two_overlapping_cards_keeps_the_other():
    def cards(first, when="2026-12-25T01:00:00"):
        return {"cards": {
            "a": {"member_keys": ["beacon", "light"], "preferred_target": first,
                  "decided_at": when},
            "b": {"member_keys": ["light"], "preferred_target": "光",
                  "decided_at": "2026-12-25T01:00:00"}}}

    record = _promote(projects.empty_project(PID, "Demo"), cards("灯塔"))
    changed = _promote(record, cards("信标", "2026-12-26T01:00:00"))
    assert sorted(t for _job, t in _judgments(changed)) == sorted(["光", "信标"])
    again = _promote(changed, cards("信标", "2026-12-26T01:00:00"))
    assert again[precedents.KEY] == changed[precedents.KEY]
    assert again["promotion_log"] == changed["promotion_log"]
