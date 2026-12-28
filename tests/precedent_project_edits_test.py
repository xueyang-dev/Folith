"""项目里改过或删掉的翻译判断，原书再次存入时不覆盖、不带回。"""
from __future__ import annotations

import copy
import re
import json
import threading
import time
from pathlib import Path

import pytest

import core
from folith import project as project_core
from folith import project_precedents as precedents
from folith.application.precedents import (
    delete_precedent, edit_precedent, precedent_key,
)
from folith.engine import projects


def _decisions(target="灯塔", keys=("beacon",)):
    return {"cards": {"c": {"member_keys": list(keys),
                            "preferred_target": target,
                            "decided_at": "2026-12-25T01:00:00"}}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    created = projects.create_project("Demo", source_lang="en", target_lang="zh")
    states = {}
    monkeypatch.setattr(core, "load_job_state", lambda j: copy.deepcopy(states.get(j)))
    monkeypatch.setattr(core, "save_job_state",
                        lambda j, s: states.__setitem__(j, copy.deepcopy(s)))
    monkeypatch.setattr(core, "_job_execution_alive", lambda j: False)

    def book(job, *, target="灯塔", keys=("beacon",), save=True):
        states[job] = {"project_id": created["project_id"], "filename": job,
                       "source_lang": "en", "target_lang": "zh",
                       "pairs": [{"source": "The beacon was lit.", "target": ""}],
                       "concept_decisions": _decisions(target, keys)}
        if save:
            projects.promote_job_to_project(job, state=states[job])
        return states[job]

    return created["project_id"], states, book


def _project(project_id):
    return projects.load_project(project_id)


def _key(entry):
    return precedent_key(entry)


def test_edit_survives_original_book_saving_again(world):
    project_id, states, book = world
    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    edit_precedent(project_id, entry,
                   {"preferred_target": "信标", "note": "项目里改过"})
    saved = _project(project_id)
    edited = saved[precedents.KEY][0]
    assert edited["preferred_target"] == "信标"
    assert edited["note"] == "项目里改过"
    assert edited["project_edited"] is True
    assert edited["project_edited_at"]
    assert edited["source_job_id"] == "book-1"
    assert edited["source_title"] == "book-1"
    before = copy.deepcopy(saved[precedents.KEY])

    report = {}
    project = projects.promote_job_to_project(
        "book-1", state=states["book-1"], report=report)
    assert project[precedents.KEY] == before
    assert report["judgments_skipped"] == 1


def test_deleted_judgment_stays_deleted_and_keeps_a_minimal_record(world):
    project_id, states, book = world
    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    delete_precedent(project_id, entry)
    saved = _project(project_id)
    assert saved[precedents.KEY] == []
    records = saved[precedents.DELETIONS_KEY]
    assert len(records) == 1
    assert records[0]["source_job_id"] == "book-1"
    assert records[0]["member_keys"] == ["beacon"]
    assert (records[0]["source_lang"], records[0]["target_lang"]) == ("en", "zh")
    assert records[0]["deleted_at"]
    assert set(records[0]) == {
        "source_job_id", "member_keys", "source_lang", "target_lang", "deleted_at"}

    report = {}
    project = projects.promote_job_to_project(
        "book-1", state=states["book-1"], report=report)
    assert project[precedents.KEY] == []
    assert report["judgments_skipped"] == 1


def test_original_book_changing_its_judgment_is_skipped_and_counted(world):
    project_id, states, book = world
    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    edit_precedent(project_id, entry, {"preferred_target": "信标"})
    before = copy.deepcopy(_project(project_id)[precedents.KEY])

    book("book-1", target="烽火", save=False)
    report = {}
    project = projects.promote_job_to_project(
        "book-1", state=states["book-1"], report=report)
    assert project[precedents.KEY] == before
    assert report["judgments_skipped"] == 1


def test_deleted_judgment_is_not_brought_back_by_a_later_judgment_from_the_book(world):
    project_id, states, book = world
    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    delete_precedent(project_id, entry)
    book("book-1", target="烽火", save=False)
    report = {}
    project = projects.promote_job_to_project(
        "book-1", state=states["book-1"], report=report)
    assert project[precedents.KEY] == []
    assert report["judgments_skipped"] == 1


def test_another_books_same_word_judgment_still_enters(world):
    project_id, states, book = world
    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    delete_precedent(project_id, entry)
    book("book-2", target="信号灯")
    saved = _project(project_id)
    assert [(e["source_job_id"], e["preferred_target"])
            for e in saved[precedents.KEY]] == [("book-2", "信号灯")]

    # Also with an edited entry: the other book sits beside it untouched.
    book("book-3", target="灯塔")
    third = next(e for e in _project(project_id)[precedents.KEY]
                 if e["source_job_id"] == "book-3")
    edit_precedent(project_id, third, {"preferred_target": "灯火"})
    book("book-4", target="火光")
    saved = _project(project_id)
    assert {(e["source_job_id"], e["preferred_target"])
            for e in saved[precedents.KEY]} == {
                ("book-2", "信号灯"), ("book-3", "灯火"), ("book-4", "火光")}


def test_old_version_round_trip_keeps_edits_and_deletions(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    created = projects.create_project("Demo", source_lang="en", target_lang="zh")
    project_id = created["project_id"]
    record = _project(project_id)
    record[precedents.KEY] = [
        {"member_keys": ["beacon"], "preferred_target": "灯塔", "status": "confirmed",
         "source_job_id": "book-1", "source_title": "book-1",
         "confirmed_at": "2026-12-25T00:00:00", "source_lang": "en", "target_lang": "zh"},
        {"member_keys": ["light"], "preferred_target": "光", "status": "confirmed",
         "source_job_id": "book-2", "source_title": "book-2",
         "confirmed_at": "2026-12-25T00:00:00", "source_lang": "en", "target_lang": "zh"},
    ]
    projects.save_project(record)
    saved = _project(project_id)
    first = next(e for e in saved[precedents.KEY] if e["source_job_id"] == "book-1")
    second = next(e for e in saved[precedents.KEY] if e["source_job_id"] == "book-2")
    edit_precedent(project_id, first, {"preferred_target": "信标"})
    delete_precedent(project_id, second)
    edited = _project(project_id)

    # A 0.9.1 save drops the keys it does not know (both the judgments and the
    # new deletion records); the recovery copy must bring both back.
    path = project_core.project_path(tmp_path, project_id)
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw[precedents.KEY]
    del raw[precedents.DELETIONS_KEY]
    path.write_text(json.dumps(raw), encoding="utf-8")

    restored = _project(project_id)
    assert restored[precedents.KEY] == edited[precedents.KEY]
    assert restored[precedents.DELETIONS_KEY] == edited[precedents.DELETIONS_KEY]
    assert restored[precedents.KEY][0]["project_edited"] is True


def test_legacy_list_backup_is_still_readable(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    created = projects.create_project("Demo")
    project_id = created["project_id"]
    record = _project(project_id)
    record[precedents.KEY] = [{
        "member_keys": ["beacon"], "preferred_target": "灯塔", "status": "confirmed",
        "source_job_id": "book-1", "source_title": "book-1",
        "confirmed_at": "2026-12-25T00:00:00", "source_lang": "en", "target_lang": "zh"}]
    projects.save_project(record)
    saved = _project(project_id)[precedents.KEY]
    backup = project_core.project_dir(tmp_path, project_id) / precedents.BACKUP_FILE
    backup.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    path = project_core.project_path(tmp_path, project_id)
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw[precedents.KEY]
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert _project(project_id)[precedents.KEY] == saved


def test_write_failure_keeps_the_old_project_and_backup_intact(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    created = projects.create_project("Demo")
    project_id = created["project_id"]
    record = _project(project_id)
    record[precedents.KEY] = [{
        "member_keys": ["beacon"], "preferred_target": "灯塔", "status": "confirmed",
        "source_job_id": "book-1", "source_title": "book-1",
        "confirmed_at": "2026-12-25T00:00:00", "source_lang": "en", "target_lang": "zh"}]
    projects.save_project(record)
    entry = _project(project_id)[precedents.KEY][0]
    path = project_core.project_path(tmp_path, project_id)
    backup = project_core.project_dir(tmp_path, project_id) / precedents.BACKUP_FILE
    before_path, before_backup = path.read_bytes(), backup.read_bytes()

    real_replace = Path.replace

    def fail_project(self, target):
        if Path(target).name == project_core.PROJECT_FILE:
            raise OSError("disk full")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_project)
    with pytest.raises(OSError):
        edit_precedent(project_id, entry, {"preferred_target": "信标"})
    assert path.read_bytes() == before_path
    assert backup.read_bytes() == before_backup
    with pytest.raises(OSError):
        delete_precedent(project_id, entry)
    assert path.read_bytes() == before_path
    assert backup.read_bytes() == before_backup
    assert not list(path.parent.glob("*.tmp"))


def test_stale_or_missing_entry_is_refused_without_writing(world):
    project_id, _states, book = world
    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    edit_precedent(project_id, entry, {"preferred_target": "信标"})
    path = project_core.project_path(core.OUTPUT_DIR, project_id)
    backup = project_core.project_dir(core.OUTPUT_DIR, project_id) / precedents.BACKUP_FILE
    before_path, before_backup = path.read_bytes(), backup.read_bytes()

    with pytest.raises(ValueError):
        edit_precedent(project_id, entry, {"preferred_target": "第三"})
    with pytest.raises(ValueError):
        delete_precedent(project_id, entry)
    missing = {**entry, "source_job_id": "missing-book"}
    with pytest.raises(ValueError):
        edit_precedent(project_id, missing, {"preferred_target": "第三"})
    with pytest.raises(ValueError):
        delete_precedent(project_id, missing)
    assert path.read_bytes() == before_path
    assert backup.read_bytes() == before_backup


def test_concurrent_edit_and_promotion_keep_both_sides(world, monkeypatch):
    project_id, states, book = world
    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    book("book-2", target="信号灯", save=False)
    real_save = projects.save_project

    def slow_save(project):
        time.sleep(0.05)
        return real_save(project)

    monkeypatch.setattr(projects, "save_project", slow_save)
    barrier = threading.Barrier(2)
    errors = []

    def do_edit():
        try:
            barrier.wait(timeout=5)
            edit_precedent(project_id, entry,
                           {"preferred_target": "信标"})
        except Exception as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    def do_promote():
        try:
            barrier.wait(timeout=5)
            projects.promote_job_to_project("book-2", state=states["book-2"])
        except Exception as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    first = threading.Thread(target=do_edit)
    second = threading.Thread(target=do_promote)
    first.start()
    second.start()
    first.join(10)
    second.join(10)
    assert not errors
    saved = _project(project_id)
    by_job = {e["source_job_id"]: e["preferred_target"]
              for e in saved[precedents.KEY]}
    assert by_job == {"book-1": "信标", "book-2": "信号灯"}


def test_import_is_not_blocked_by_deletions_and_deletions_are_not_exported(world):
    project_id, _states, book = world
    book("book-1")
    exported = projects.export_project_memory(project_id)
    entry = _project(project_id)[precedents.KEY][0]
    delete_precedent(project_id, entry)

    after_delete = projects.export_project_memory(project_id)
    payload = json.loads(after_delete)
    assert precedents.DELETIONS_KEY not in payload
    assert "deleted_at" not in after_delete

    saved, report = projects.import_project_memory(exported, name="Demo")
    assert len(report["judgments_added"]) == 1
    assert [e["source_job_id"] for e in saved[precedents.KEY]] == ["book-1"]
    assert saved[precedents.DELETIONS_KEY]  # import adds the judgment; no deletion leak


def test_result_message_reports_skipped_judgments(world):
    project_id, states, book = world
    from folith.application.workspace import promote_task_memory

    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    edit_precedent(project_id, entry, {"preferred_target": "信标"})
    message = promote_task_memory("book-1")
    assert "1 条在项目里改过或删掉，没有更新" in message

    book("book-2", target="信号灯")
    message = promote_task_memory("book-2")
    assert "在项目里改过或删掉" not in message


def test_edit_and_delete_require_the_entry_snapshot(world):
    project_id, _states, book = world
    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    path = project_core.project_path(core.OUTPUT_DIR, project_id)
    backup = project_core.project_dir(core.OUTPUT_DIR, project_id) / precedents.BACKUP_FILE
    before_path, before_backup = path.read_bytes(), backup.read_bytes()

    with pytest.raises(TypeError):
        edit_precedent(project_id, {"preferred_target": "信标"})
    with pytest.raises(TypeError):
        delete_precedent(project_id)
    with pytest.raises(ValueError):
        edit_precedent(project_id, _key(entry), {"preferred_target": "信标"})
    with pytest.raises(ValueError):
        delete_precedent(project_id, _key(entry))
    assert path.read_bytes() == before_path
    assert backup.read_bytes() == before_backup
    assert _project(project_id)[precedents.KEY] == [entry]


def test_member_keys_cannot_be_edited(world):
    project_id, states, book = world
    book("book-1")
    entry = _project(project_id)[precedents.KEY][0]
    path = project_core.project_path(core.OUTPUT_DIR, project_id)
    backup = project_core.project_dir(core.OUTPUT_DIR, project_id) / precedents.BACKUP_FILE
    before_path, before_backup = path.read_bytes(), backup.read_bytes()

    with pytest.raises(ValueError):
        edit_precedent(project_id, entry, {
            "member_keys": ["beacon", "lighthouse"],
            "preferred_target": "信标",
        })
    assert path.read_bytes() == before_path
    assert backup.read_bytes() == before_backup
    assert _project(project_id)[precedents.KEY] == [entry]

    # Re-saving the original book must not duplicate the judgment either.
    report = {}
    project = projects.promote_job_to_project(
        "book-1", state=states["book-1"], report=report)
    assert project[precedents.KEY] == [entry]
    assert report["judgments_skipped"] == 0

    # A full updated entry whose forms are unchanged is still accepted.
    edit_precedent(project_id, entry, {**entry, "preferred_target": "信标"})
    saved = _project(project_id)[precedents.KEY][0]
    assert saved["member_keys"] == ["beacon"]
    assert saved["preferred_target"] == "信标"


def test_merge_reports_skipped_count_directly():
    existing = [{
        "member_keys": ["beacon"], "preferred_target": "灯塔", "status": "confirmed",
        "source_job_id": "book-1", "source_title": "book-1",
        "confirmed_at": "2026-12-25T00:00:00", "source_lang": "en", "target_lang": "zh",
        "project_edited": True, "project_edited_at": "2026-12-26T00:00:00"}]
    incoming = [{
        "member_keys": ["beacon"], "preferred_target": "烽火", "status": "confirmed",
        "source_job_id": "book-1", "source_title": "book-1",
        "confirmed_at": "2026-12-25T00:00:00", "source_lang": "en", "target_lang": "zh"}]
    merged, changed, skipped = precedents.merge(existing, incoming)
    assert merged == precedents.normalize_precedents(existing)
    assert changed == 0 and skipped == 1


def test_edits_and_deletions_only_hold_within_a_language_direction():
    def entry(target_lang, target, **extra):
        return precedents.normalize_precedents([{
            "status": "confirmed", "member_keys": ["beacon"], "preferred_target": target,
            "source_job_id": "book-1", "source_title": "book-1", "confirmed_at": "t",
            "source_lang": "en", "target_lang": target_lang, **extra}])[0]

    edited = entry("zh", "信标", project_edited=True, project_edited_at="t2")
    gone = precedents.deletion_record(entry("zh", "灯塔"), "t2")
    japanese = entry("ja", "灯台")

    result, changed, skipped = precedents.merge([edited], [japanese])
    assert result == [edited, japanese] and (changed, skipped) == (1, 0)
    result, changed, skipped = precedents.merge([], [japanese], deletions=[gone])
    assert result == [japanese] and (changed, skipped) == (1, 0)
    # 旧记录没有写方向时仍然挡住，不让删掉的判断悄悄回来。
    result, changed, skipped = precedents.merge(
        [], [japanese], deletions=[{**gone, "source_lang": "", "target_lang": ""}])
    assert result == [] and (changed, skipped) == (0, 1)


@pytest.mark.parametrize("language", ["en", "de", "fr", "es", "ru", "ar"])
def test_result_message_is_translated(language):
    from folith import i18n

    before = i18n.language()
    try:
        i18n.set_language(language)
        for message in ("已提升到项目「Harbour」",
                        "已提升到项目「Harbour」；3 条在项目里改过或删掉，没有更新"):
            shown = i18n.tr_dynamic(message)
            assert "Harbour" in shown
            assert ("3" in shown) == ("3" in message)
            assert not re.search(r"[\u4e00-\u9fff]", shown), shown
    finally:
        i18n.set_language(before)
