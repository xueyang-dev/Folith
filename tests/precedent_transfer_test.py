"""#979 C6：翻译判断随项目记忆导入导出。"""
import json

import pytest

import core
from folith import project as project_core
from folith import project_precedents as precedents
from folith.engine import projects


def _entry(target="灯塔", title="/Users/someone/books/book.txt", **extra):
    return {"member_keys": ["beacon"], "preferred_target": target, "status": "confirmed",
            "source_job_id": "job-1", "source_title": title,
            "confirmed_at": "2026-12-25T00:00:00", "source_lang": "en",
            "target_lang": "zh", **extra}


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    record = projects.create_project("Origin")
    record[precedents.KEY] = [_entry()]
    return projects.save_project(record)


def test_round_trip_into_an_empty_project_keeps_every_field(source):
    text = projects.export_project_memory(source["project_id"])
    assert "/Users/" not in text
    saved, report = projects.import_project_memory(text, name="Copy")
    assert saved[precedents.KEY] == precedents.portable(source[precedents.KEY])
    assert report["judgments_added"] == [
        {"source": "beacon", "target": "灯塔", "book": "book.txt"}]
    again, report = projects.import_project_memory(text, name="Copy")
    assert again[precedents.KEY] == saved[precedents.KEY]
    assert (report["judgments_added"], report["judgments_skipped"]) == ([], 1)


def test_different_judgments_sit_side_by_side_and_preview_writes_nothing(source):
    text = projects.export_project_memory(source["project_id"])
    other = projects.create_project("Other")
    other[precedents.KEY] = [_entry("信标", "other.txt")]
    other = projects.save_project(other)
    path = project_core.project_path(core.OUTPUT_DIR, other["project_id"])
    before = path.read_bytes()
    preview, report = projects.import_project_memory(text, name="Other", dry_run=True)
    assert len(report["judgments_added"]) == 1 and path.read_bytes() == before
    saved, _report = projects.import_project_memory(text, name="Other")
    assert [e["preferred_target"] for e in saved[precedents.KEY]] == ["信标", "灯塔"]


def test_files_without_judgments_import_as_before(source):
    empty = projects.create_project("Plain")
    text = projects.export_project_memory(empty["project_id"])
    assert precedents.KEY not in json.loads(text)
    saved, report = projects.import_project_memory(text, name="Plain copy")
    assert precedents.KEY not in saved and "judgments_added" not in report


def test_export_and_import_carry_project_language_direction(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    origin = projects.create_project("Directed", source_lang="en", target_lang="zh")
    text = projects.export_project_memory(origin["project_id"])
    payload = json.loads(text)
    assert payload["project"]["source_lang"] == "en"
    assert payload["project"]["target_lang"] == "zh"

    imported, _report = projects.import_project_memory(text, name="Directed Copy")
    assert (imported["source_lang"], imported["target_lang"]) == ("en", "zh")

    # Legacy export without language direction fields still imports cleanly.
    payload["project"].pop("source_lang", None)
    payload["project"].pop("target_lang", None)
    payload["content_sha256"] = project_core._payload_digest(payload)
    legacy, _report = projects.import_project_memory(
        json.dumps(payload), name="Legacy Copy")
    assert (legacy["source_lang"], legacy["target_lang"]) == ("", "")

    # Importing into an existing project never alters its direction (even if unset).
    projects.create_project("French", source_lang="en", target_lang="fr")
    merged, _report = projects.import_project_memory(text, name="French")
    assert (merged["source_lang"], merged["target_lang"]) == ("en", "fr")

    projects.create_project("Mixed")
    merged_empty, _report = projects.import_project_memory(text, name="Mixed")
    assert (merged_empty["source_lang"], merged_empty["target_lang"]) == ("", "")
