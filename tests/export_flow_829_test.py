"""#829: export planning is build-free; the worker builds once and is guarded."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.qt import adapter  # noqa: E402
from folith import export_flow  # noqa: E402


@pytest.fixture
def job(tmp_path, monkeypatch):
    old_output = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path / "outputs"
    try:
        job_id = "export-829"
        state = core.new_job_state("book.docx")
        state.update(
            p1_done=True, p2_done=True, target_lang="简体中文",
            paras=["Source sentence."] * 3,
            pairs=[{"source": "Source sentence.", "target": "译句。"} for _ in range(3)],
            delivery_config=core.normalize_delivery_config({
                "deliver_plain_docx": True,
                "deliver_bilingual_docx": True,
            }),
        )
        core.save_job_state(job_id, state)
        yield job_id, state, tmp_path
    finally:
        core.OUTPUT_DIR = old_output


def _fake_build(monkeypatch, bundle=None, counter=None):
    data = bundle if bundle is not None else {
        "translation.docx": b"translated",
        "docx_export_report.json": b"report",
        "bilingual.docx": b"bilingual",
        "terms.xlsx": b"terms",
        "segment_evidence.jsonl": b"evidence",
        "delivery_manifest.json": b"manifest",
    }

    def build(job_id, **kwargs):
        if counter is not None:
            counter.append(1)
        return dict(data)

    monkeypatch.setattr(core, "build_delivery_assets", build)


def test_plan_is_build_free_and_reports_names_revision_and_conflicts(job, monkeypatch):
    job_id, state, tmp = job
    counter = []
    _fake_build(monkeypatch, counter=counter)
    dest = tmp / "dest"
    dest.mkdir()
    plan = adapter.export_plan(job_id, dest, None)
    assert counter == [], "export planning must not build delivery assets"
    assert plan["missing"] == []
    assert plan["names"]
    assert plan["revision"] == int(state.get("snapshot_revision") or 0)
    assert plan["conflicts"] == []

    conflict = dest / plan["names"][0]
    conflict.write_text("user file", encoding="utf-8")
    plan = adapter.export_plan(job_id, dest, None)
    assert plan["conflicts"] == [conflict.name]


def test_worker_builds_once_and_writes_planned_files(job, monkeypatch):
    job_id, _state, tmp = job
    counter = []
    _fake_build(monkeypatch, counter=counter)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    written = adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert counter == [1], "one successful export must build exactly once"
    assert {path.name for path in written} == {
        "book_translation.docx", "book_docx_export_report.json",
        "book_bilingual.docx", "book_terms.xlsx",
        "book_segment_evidence.jsonl", "book_delivery_manifest.json"}
    assert not [path for path in dest.iterdir() if path.suffix == ".part"]


def test_revision_change_between_plan_and_write_is_rejected(job, monkeypatch):
    job_id, state, tmp = job
    counter = []
    _fake_build(monkeypatch, counter=counter)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    state["pairs"][0]["target"] = "改过的译句。"
    core.save_job_state(job_id, state)  # advances snapshot_revision
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert "已更新" in str(error.value)
    assert counter == [], "a stale plan must be rejected before building"
    assert not dest.exists() or not any(dest.iterdir())


def test_new_unconfirmed_conflict_is_rejected_and_original_preserved(job, monkeypatch):
    job_id, _state, tmp = job
    counter = []
    _fake_build(monkeypatch, counter=counter)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    target = dest / "book_translation.docx"
    dest.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"original")
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, overwrite=True, plan=plan)
    assert "新的同名文件" in str(error.value)
    assert target.read_bytes() == b"original"
    assert [path.name for path in dest.iterdir()] == [target.name]


def test_unexpected_file_list_is_rejected(job, monkeypatch):
    job_id, _state, tmp = job
    counter = []
    _fake_build(monkeypatch, bundle={
        "translation.docx": b"x", "docx_export_report.json": b"r",
        "bilingual.docx": b"b", "terms.xlsx": b"t",
        "segment_evidence.jsonl": b"e", "delivery_manifest.json": b"m",
        "surprise.bin": b"y",
    }, counter=counter)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert "列表" in str(error.value)
    assert not dest.exists() or not any(dest.iterdir())


def test_missing_asset_refuses_before_writing(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch, bundle={
        "translation.docx": b"x", "delivery_manifest.json": None,
    })
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert "没有生成" in str(error.value)
    assert not dest.exists() or not any(dest.iterdir())


def test_conflict_without_overwrite_preserves_original(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    dest.mkdir()
    target = dest / "book_translation.docx"
    target.write_bytes(b"original")
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert "同名文件" in str(error.value)
    assert target.read_bytes() == b"original"


def test_export_does_not_freeze_a_snapshot(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert core.list_delivery_snapshots(job_id) == []
    assert core.load_job_state(job_id).get("delivery_status") != "final"


def test_legacy_job_plan_is_also_build_free(job, monkeypatch):
    job_id, state, tmp = job
    state.pop("delivery_config", None)
    core.save_job_state(job_id, state)
    counter = []
    _fake_build(monkeypatch, counter=counter)
    plan = adapter.export_plan(job_id, tmp / "legacy", None)
    assert counter == []
    assert "book_stage2_bilingual.docx" in plan["names"]

def test_planned_required_asset_missing_refuses(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch, bundle={
        "translation.docx": b"x", "docx_export_report.json": b"r",
        "terms.xlsx": b"t", "segment_evidence.jsonl": b"e",
        "delivery_manifest.json": b"m",
    })
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert "计划内" in str(error.value)
    assert not dest.exists() or not any(dest.iterdir())


def test_replace_failure_rolls_back_every_original(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    dest.mkdir()
    originals = {
        "book_translation.docx": b"orig-translation",
        "book_docx_export_report.json": b"orig-report",
        "book_bilingual.docx": b"orig-bilingual",
        "book_terms.xlsx": b"orig-terms",
        "book_segment_evidence.jsonl": b"orig-evidence",
        "book_delivery_manifest.json": b"orig-manifest",
    }
    for name, data in originals.items():
        (dest / name).write_bytes(data)
    plan = adapter.export_plan(job_id, dest, None)
    real_replace = os.replace

    def fail_second(source, target):
        if (Path(target).name == "book_bilingual.docx"
                and str(source).endswith(".part")):
            raise OSError("target is locked")
        return real_replace(source, target)

    monkeypatch.setattr(export_flow.os, "replace", fail_second)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(
            job_id, dest, None, overwrite=True, plan=plan)
    assert "无法写入" in str(error.value)
    for name, data in originals.items():
        assert (dest / name).read_bytes() == data, name
    assert sorted(path.name for path in dest.iterdir()) == sorted(originals)


def test_revision_change_during_build_is_rejected(job, monkeypatch):
    job_id, state, tmp = job

    def changing_build(job, **kwargs):
        core.mutate_job_state(
            job, lambda current: current["pairs"][0].update(target="构建期间改译。"))
        return {"translation.docx": b"x", "docx_export_report.json": b"r",
                "bilingual.docx": b"b", "terms.xlsx": b"t",
                "segment_evidence.jsonl": b"e", "delivery_manifest.json": b"m"}

    monkeypatch.setattr(core, "build_delivery_assets", changing_build)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert "已更新" in str(error.value)
    assert not dest.exists() or not any(dest.iterdir())


def test_cancel_before_replace_writes_nothing(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(
            job_id, dest, None, plan=plan, cancel_check=lambda: True)
    assert "已取消" in str(error.value)
    assert not dest.exists() or not any(dest.iterdir())


def test_cancel_after_build_writes_nothing(job, monkeypatch):
    job_id, _state, tmp = job
    cancelled = {"value": False}

    def build(job, **kwargs):
        cancelled["value"] = True
        return {"translation.docx": b"x", "docx_export_report.json": b"r",
                "bilingual.docx": b"b", "terms.xlsx": b"t",
                "segment_evidence.jsonl": b"e", "delivery_manifest.json": b"m"}

    monkeypatch.setattr(core, "build_delivery_assets", build)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(
            job_id, dest, None, plan=plan,
            cancel_check=lambda: cancelled["value"])
    assert "已取消" in str(error.value)
    assert not dest.exists() or not any(dest.iterdir())

def test_selected_epub_missing_is_rejected(job, monkeypatch):
    job_id, state, tmp = job
    config = dict(state.get("delivery_config") or {})
    config["deliver_epub"] = True
    state["delivery_config"] = core.normalize_delivery_config(config)
    core.save_job_state(job_id, state)
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    assert "book_translation.epub" in plan["names"]
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert "计划内" in str(error.value)
    assert not dest.exists() or not any(dest.iterdir())


def test_plan_missing_reports_selected_inapplicable_format(job, monkeypatch):
    job_id, state, tmp = job
    state["filename"] = "book.txt"
    config = dict(state.get("delivery_config") or {})
    config["deliver_original_docx"] = True
    state["delivery_config"] = core.normalize_delivery_config(config)
    core.save_job_state(job_id, state)
    plan = adapter.export_plan(job_id, tmp / "dest", None)
    assert "book_original_format.docx" in plan["missing"]


def test_build_owned_revision_write_is_allowed(job, monkeypatch):
    job_id, _state, tmp = job
    bundle = {
        "translation.docx": b"x", "docx_export_report.json": b"r",
        "bilingual.docx": b"b", "terms.xlsx": b"t",
        "segment_evidence.jsonl": b"e", "delivery_manifest.json": b"m",
    }

    def build(job, state=None, **kwargs):
        # Simulate report rendering saving its own metadata on the build state.
        core.save_job_state(job, state)
        return dict(bundle)

    monkeypatch.setattr(core, "build_delivery_assets", build)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    written = adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert len(written) == len(bundle)


def test_findings_only_change_during_build_is_rejected(job, monkeypatch):
    job_id, _state, tmp = job

    def build(job, **kwargs):
        core.mutate_job_state(
            job, lambda current: current.setdefault("findings", []).append({
                "type": "check", "severity": "actionable",
                "segment_index": 0, "reason": "build-time finding"}))
        return {"translation.docx": b"x", "docx_export_report.json": b"r",
                "bilingual.docx": b"b", "terms.xlsx": b"t",
                "segment_evidence.jsonl": b"e", "delivery_manifest.json": b"m"}

    monkeypatch.setattr(core, "build_delivery_assets", build)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert "构建期间" in str(error.value)
    assert not dest.exists() or not any(dest.iterdir())


def test_recovery_failure_reports_backup_path_and_keeps_it(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    dest.mkdir()
    originals = {
        "book_translation.docx": b"orig-translation",
        "book_docx_export_report.json": b"orig-report",
        "book_bilingual.docx": b"orig-bilingual",
        "book_terms.xlsx": b"orig-terms",
        "book_segment_evidence.jsonl": b"orig-evidence",
        "book_delivery_manifest.json": b"orig-manifest",
    }
    for name, data in originals.items():
        (dest / name).write_bytes(data)
    plan = adapter.export_plan(job_id, dest, None)
    real_replace = os.replace

    def fail_replace(source, target):
        source_name = Path(source).name
        target_name = Path(target).name
        if target_name == "book_bilingual.docx" and (
                source_name.endswith(".part") or source_name.endswith(".bak")):
            raise OSError("target is locked")
        return real_replace(source, target)

    monkeypatch.setattr(export_flow.os, "replace", fail_replace)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, overwrite=True, plan=plan)
    message = str(error.value)
    assert "手动恢复" in message and ".bak" in message
    assert (dest / "book_translation.docx").read_bytes() == originals["book_translation.docx"]
    backups = [path for path in dest.iterdir() if path.suffix == ".bak"]
    assert len(backups) == 1
    assert backups[0].read_bytes() == originals["book_bilingual.docx"]
    assert not [path for path in dest.iterdir() if path.suffix == ".part"]


def test_backup_creation_failure_leaves_no_temp_files(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    dest.mkdir()
    target = dest / "book_translation.docx"
    target.write_bytes(b"original")
    real_mkstemp = tempfile.mkstemp

    def failing_mkstemp(*args, **kwargs):
        if str(kwargs.get("suffix") or "") == ".bak":
            raise OSError("cannot create backup")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(export_flow.tempfile, "mkstemp", failing_mkstemp)
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError):
        adapter.export_current_assets(job_id, dest, None, overwrite=True, plan=plan)
    assert target.read_bytes() == b"original"
    assert sorted(path.name for path in dest.iterdir()) == [target.name]

def test_part_write_failure_cleans_temp_files(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"

    class BadHandle:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def write(self, _data):
            raise OSError("disk full")

    monkeypatch.setattr(export_flow.os, "fdopen", lambda *_a, **_k: BadHandle())
    plan = adapter.export_plan(job_id, dest, None)
    with pytest.raises(adapter.AdapterError):
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    assert not dest.exists() or not any(dest.iterdir())

def test_part_cleanup_failure_is_reported(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    plan = adapter.export_plan(job_id, dest, None)
    real_replace = os.replace

    def fail_second(source, target):
        if (Path(target).name == "book_bilingual.docx"
                and str(source).endswith(".part")):
            raise OSError("target is locked")
        return real_replace(source, target)

    real_unlink = Path.unlink

    def fail_part_unlink(self, *args, **kwargs):
        if self.suffix == ".part":
            raise OSError("part locked")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(export_flow.os, "replace", fail_second)
    monkeypatch.setattr(Path, "unlink", fail_part_unlink)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, plan=plan)
    message = str(error.value)
    assert ".part" in message and "手动删除" in message


def test_backup_temp_cleanup_failure_is_reported(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    dest.mkdir()
    target = dest / "book_translation.docx"
    target.write_bytes(b"original")
    plan = adapter.export_plan(job_id, dest, None)
    real_replace = os.replace

    def fail_backup_move(source, target):
        if Path(target).suffix == ".bak":
            raise OSError("backup locked")
        return real_replace(source, target)

    real_unlink = Path.unlink

    def fail_bak_unlink(self, *args, **kwargs):
        if self.suffix == ".bak":
            raise OSError("bak locked")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(export_flow.os, "replace", fail_backup_move)
    monkeypatch.setattr(Path, "unlink", fail_bak_unlink)
    with pytest.raises(adapter.AdapterError) as error:
        adapter.export_current_assets(job_id, dest, None, overwrite=True, plan=plan)
    message = str(error.value)
    assert ".bak" in message and "手动删除" in message


def test_success_with_bak_cleanup_failure_returns_warning(job, monkeypatch):
    job_id, _state, tmp = job
    _fake_build(monkeypatch)
    dest = tmp / "dest"
    dest.mkdir()
    (dest / "book_translation.docx").write_bytes(b"original")
    plan = adapter.export_plan(job_id, dest, None)
    real_unlink = Path.unlink

    def fail_bak_unlink(self, *args, **kwargs):
        if self.suffix == ".bak":
            raise OSError("bak locked")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_bak_unlink)
    written = adapter.export_current_assets(
        job_id, dest, None, overwrite=True, plan=plan)
    assert written
    assert written.leftovers
    assert all(path.endswith(".bak") for path in written.leftovers)

def test_cleanup_warning_is_translated_in_all_seven_locales():
    key = "导出完成，但临时文件未能清理：{v0}。请手动删除这些文件。"
    for code in ("ar", "de", "en", "es", "fr", "ru", "zh-CN"):
        path = ROOT / "folith" / "resources" / "locales" / f"qt-{code}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert key in data and data[key], code
