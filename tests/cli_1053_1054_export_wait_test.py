"""#1053 + #1054: working-export asset plans and business-goal wait targets."""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
for entry in (str(ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import core  # noqa: E402
from cli_contract_test import _assert_matches_schema  # noqa: E402
from cli_run_export_test import _run_cli, _json, _tree_hash  # noqa: E402
from cli_wait_doctor_test import (  # noqa: E402
    _seed_job as _seed_wait_job, _write_runtime,
)
from folith.cli.schema import COMMANDS  # noqa: E402
from folith.storage import job_repository  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old


def _tree_without_locks(root: Path) -> dict[str, str]:
    return {key: value for key, value in _tree_hash(root).items()
            if not key.startswith(".locks")}


def _assert_schema(command: str, payload: dict) -> None:
    _assert_matches_schema(payload, COMMANDS[command]["result_schema"],
                           path=f"$.{command}")


def _seed_working(data_dir: Path, job_id: str, *, filename: str = "book.txt",
                  source: bytes = b"Hello world.\n", config: dict | None = None,
                  cleanup: bool = True, **state_overrides) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(filename)
    state.update({
        "target_lang": "English", "report_enabled": False,
        "p1_done": True, "p2_done": True, "delivery_status": "draft",
        "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
    })
    if cleanup:
        state["source_cleanup_done"] = True
        state["source_cleanup"] = {"done": True, "engine": "test"}
    cfg = {key: False for key in core.DELIVERY_CONFIG_DEFAULTS}
    cfg.update(config or {
        "deliver_plain_docx": True, "deliver_bilingual_docx": True,
        "deliver_pdf": True, "deliver_terms_xlsx": True,
        "deliver_evidence": True,
    })
    state["delivery_config"] = core.normalize_delivery_config(
        cfg, enable_report=bool(state.get("report_enabled", False)),
        enable_annotate=False)
    state.update(state_overrides)
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    core.save_source(job_id, source)


def test_working_export_default_txt_dry_run_and_actual_have_same_files(tmp_path):
    data_dir = tmp_path / "data"
    _seed_working(data_dir, "job-txt")
    data_before = _tree_without_locks(data_dir)
    out = tmp_path / "dry"
    dry = _run_cli(["export", "job-txt", "--working", "--dry-run", "--json",
                    "--output", str(out), "--data-dir", str(data_dir)],
                   data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    payload = _json(dry)
    _assert_schema("export", payload)
    assert payload["dry_run"] is True and payload["exportable"] is True
    assert not out.exists()
    assert _tree_without_locks(data_dir) == data_before
    names = {item["name"] for item in payload["files"]}
    assert names == {
        "book_translation.docx", "book_docx_export_report.json",
        "book_bilingual.docx", "book_translation.pdf", "book_terms.xlsx",
        "book_segment_evidence.jsonl", "book_source_cleanup.json",
        "book_delivery_manifest.json",
    }, names
    assert all(item["size"] is None and item["sha256"] == ""
               for item in payload["files"])
    assert all(item["status"] == "definite" for item in payload["files"])
    assert payload["impossible_files"] == []
    # Human dry-run carries the planned names plus a clear preview marker.
    human = _run_cli(["export", "job-txt", "--working", "--dry-run",
                      "--output", str(out), "--data-dir", str(data_dir)],
                     data_dir=data_dir)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "（预演，未生成）" in human.stdout
    assert "book_docx_export_report.json" in human.stdout
    assert "book_source_cleanup.json" in human.stdout
    assert "0 bytes" not in human.stdout
    assert not out.exists()

    actual = _run_cli(["export", "job-txt", "--working", "--json",
                       "--output", str(out), "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert actual.returncode == 0, (actual.stdout, actual.stderr)
    actual_payload = _json(actual)
    _assert_schema("export", actual_payload)
    written = {path.name for path in out.iterdir()}
    assert written == names
    assert {item["name"] for item in actual_payload["files"]} == written
    assert all(Path(item["path"]).is_file() for item in actual_payload["files"])
    manifest = json.loads((out / "book_delivery_manifest.json").read_text(
        encoding="utf-8"))
    assert manifest["delivery_status"] == "draft"
    assert manifest["export_kind"] == "working"


def test_working_export_extra_artifact_conflict_warns_then_blocks_actual(tmp_path):
    data_dir = tmp_path / "data"
    _seed_working(data_dir, "job-conflict")
    out = tmp_path / "out"
    out.mkdir()
    extras = {
        "book_docx_export_report.json": b"keep report",
        "book_source_cleanup.json": b"keep cleanup",
    }
    for name, data in extras.items():
        (out / name).write_bytes(data)
    before = _tree_hash(out)
    dry = _run_cli(["export", "job-conflict", "--working", "--dry-run", "--json",
                    "--output", str(out), "--data-dir", str(data_dir)],
                   data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    payload = _json(dry)
    _assert_schema("export", payload)
    assert sorted(payload["conflicts"]) == sorted(extras)
    human = _run_cli(["export", "job-conflict", "--working", "--dry-run",
                      "--output", str(out), "--data-dir", str(data_dir)],
                     data_dir=data_dir)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "冲突（预演，未写入）" in human.stdout
    for name in extras:
        assert name in human.stdout
    assert _tree_hash(out) == before

    actual = _run_cli(["export", "job-conflict", "--working", "--json",
                       "--output", str(out), "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert actual.returncode == 5, (actual.stdout, actual.stderr)
    error = _json(actual)["error"]
    assert error["code"] == "export_not_ready"
    assert sorted(error["details"]["conflicts"]) == sorted(extras)
    assert _tree_hash(out) == before, "conflict must not partially write anything"


def test_export_plan_separates_definite_conditional_and_impossible(tmp_path):
    data_dir = tmp_path / "data"
    from docx import Document

    document = Document()
    document.add_paragraph("Hello world.")
    docx_buf = io.BytesIO()
    document.save(docx_buf)
    _seed_working(
        data_dir, "job-docx", filename="doc.docx", source=docx_buf.getvalue(),
        config={"deliver_plain_docx": True, "deliver_original_docx": True,
                "deliver_original_pdf": True, "deliver_epub": True})
    dry = _run_cli(["export", "job-docx", "--working", "--dry-run", "--json",
                    "--output", str(tmp_path / "docx-out"),
                    "--data-dir", str(data_dir)], data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    payload = _json(dry)
    _assert_schema("export", payload)
    by_name = {item["name"]: item for item in payload["files"]}
    assert by_name["doc_original_format.docx"]["status"] == "definite"
    assert by_name["doc_original_format_report.json"]["status"] == "definite"
    assert by_name["doc_translation.epub"]["status"] == "conditional"
    assert "readable source" in by_name["doc_translation.epub"]["reason"]
    assert by_name["doc_original_layout.pdf"]["status"] == "impossible"
    assert "PDF source" in by_name["doc_original_layout.pdf"]["reason"]
    assert "doc_original_layout.pdf" in payload["impossible_files"]
    assert "doc_original_layout.pdf" in payload["impossible_reasons"]
    assert "doc_translation.epub" in payload["conditional_files"]
    assert "doc_translation.epub" in payload["conditional_reasons"]
    human = _run_cli(["export", "job-docx", "--working", "--dry-run",
                      "--output", str(tmp_path / "docx-human"),
                      "--data-dir", str(data_dir)], data_dir=data_dir)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "不可生成" in human.stdout and "PDF source" in human.stdout
    assert "条件" in human.stdout and "doc_translation.epub" in human.stdout

    actual_out = tmp_path / "docx-actual"
    actual = _run_cli(["export", "job-docx", "--working", "--json",
                       "--output", str(actual_out), "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert actual.returncode == 0, (actual.stdout, actual.stderr)
    actual_payload = _json(actual)
    _assert_schema("export", actual_payload)
    written = {path.name for path in actual_out.iterdir()}
    assert written == {item["name"] for item in actual_payload["files"]}
    assert set(payload["definite_files"]) <= written
    assert "doc_original_layout.pdf" not in written
    by_actual = {item["name"]: item for item in actual_payload["files"]}
    assert by_actual["doc_translation.epub"]["status"] == "conditional"
    assert actual_payload["impossible_files"] == ["doc_original_layout.pdf"]

    import pymupdf
    pdf = pymupdf.open()
    page = pdf.new_page(width=300, height=300)
    page.insert_text((40, 80), "Hello world.")
    pdf_bytes = pdf.tobytes()
    pdf.close()
    _seed_working(
        data_dir, "job-pdf", filename="scan.pdf", source=pdf_bytes,
        config={"deliver_plain_docx": True, "deliver_original_pdf": True,
                "deliver_original_docx": True})
    pdf_dry = _run_cli(["export", "job-pdf", "--working", "--dry-run", "--json",
                        "--output", str(tmp_path / "pdf-out"),
                        "--data-dir", str(data_dir)], data_dir=data_dir)
    assert pdf_dry.returncode == 0, (pdf_dry.stdout, pdf_dry.stderr)
    pdf_payload = _json(pdf_dry)
    _assert_schema("export", pdf_payload)
    pdf_by_name = {item["name"]: item for item in pdf_payload["files"]}
    assert pdf_by_name["scan_original_layout.pdf"]["status"] == "conditional"
    assert "page geometry" in pdf_by_name["scan_original_layout.pdf"]["reason"]
    assert pdf_by_name["scan_original_format.docx"]["status"] == "impossible"
    assert "DOCX source" in pdf_by_name["scan_original_format.docx"]["reason"]
    assert "scan_original_layout.pdf" in pdf_payload["conditional_files"]
    assert "scan_original_format.docx" in pdf_payload["impossible_files"]


def test_blocked_working_export_dry_run_and_real_refuse_without_mutation(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state("book.txt")
    state.update({
        "target_lang": "English", "report_enabled": False,
        "p1_done": True, "p2_done": True, "delivery_status": "draft",
        "paras": ["Hello world.", "Second paragraph."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        "findings": [],
    })
    job_repository.save_job_state_atomic("job-blocked", state, output_dir=data_dir)
    core.save_source("job-blocked", b"Hello world.\nSecond paragraph.\n")
    before = _tree_without_locks(data_dir)
    out = tmp_path / "blocked"
    dry = _run_cli(["export", "job-blocked", "--working", "--dry-run", "--json",
                    "--output", str(out), "--data-dir", str(data_dir)],
                   data_dir=data_dir)
    assert dry.returncode == 5, (dry.stdout, dry.stderr)
    payload = _json(dry)
    assert payload["error"]["code"] == "export_not_ready"
    assert "pair_count_mismatch" in payload["reason_codes"]
    assert payload["blockers"] and payload["exportable"] is False
    assert "不一致" in payload["error"]["message"]
    assert payload["error"]["details"]["blockers"] == payload["blockers"]
    assert not out.exists()
    assert _tree_without_locks(data_dir) == before
    human = _run_cli(["export", "job-blocked", "--working", "--dry-run",
                      "--output", str(out), "--data-dir", str(data_dir)],
                     data_dir=data_dir)
    assert human.returncode == 5
    assert "导出条件未满足" in human.stderr and "不一致" in human.stderr
    assert not out.exists() and _tree_without_locks(data_dir) == before


# ---------------------------------------------------------------------------
# #1054 business-goal waits
# ---------------------------------------------------------------------------

def test_wait_business_targets_pass_on_a_clean_completed_task(tmp_path):
    data_dir = tmp_path / "data"
    _seed_wait_job(data_dir, "wait-ok")
    before = _tree_without_locks(data_dir)
    for until in ("translated", "reviewed", "deliverable"):
        result = _run_cli(["wait", "wait-ok", "--until", until, "--json",
                           "--data-dir", str(data_dir)], data_dir=data_dir)
        assert result.returncode == 0, (until, result.stdout, result.stderr)
        payload = _json(result)
        _assert_schema("wait", payload)
        assert payload["until"] == until and payload["reached"] == until
        assert payload["translated"] is True
        assert payload["reviewed"] is True
        assert payload["deliverable"] is True
        assert payload["working_exportable"] is True
        assert payload["can_freeze"] is True
        assert payload["execution"]["terminal"] is True
        assert payload["review_status"] == "not_required"
        assert payload["next_action"] == "gui:wait-ok/delivery"
    validated = _run_cli(["validate", "wait-ok", "--json",
                          "--data-dir", str(data_dir)], data_dir=data_dir)
    assert validated.returncode == 0, (validated.stdout, validated.stderr)
    vp = _json(validated)
    assert vp["status"] == "pass" and vp["can_deliver"] is True
    assert vp["next_action"] == payload["next_action"]
    assert _tree_without_locks(data_dir) == before


def test_wait_deliverable_reports_human_reasons_for_review_and_hard_blockers(tmp_path):
    blocked_dir = tmp_path / "blocked"
    _seed_wait_job(blocked_dir, "job-blocked", findings=[{
        "type": "check", "severity": "blocking", "segment_index": 0,
        "summary": "需要人工确认", "resolved": False,
    }])
    before = _tree_hash(blocked_dir)
    blocked = _run_cli(["wait", "job-blocked", "--until", "deliverable", "--json",
                        "--data-dir", str(blocked_dir)], data_dir=blocked_dir)
    assert blocked.returncode == 3, (blocked.stdout, blocked.stderr)
    payload = _json(blocked)
    _assert_schema("wait", payload)
    assert payload["reached"] == "human"
    assert payload["deliverable"] is False
    assert "unresolved_blocking_findings" in payload["reason_codes"]
    assert payload["deliverable_status"]["reason_codes"]
    assert payload["next_action"] == "gui:job-blocked/review"
    status = _run_cli(["status", "job-blocked", "--json",
                       "--data-dir", str(blocked_dir)], data_dir=blocked_dir)
    assert status.returncode == 0
    assert _json(status)["deliverable"] is False
    assert _tree_hash(blocked_dir) == before

    review_dir = tmp_path / "review"
    _seed_wait_job(review_dir, "job-review")
    core.OUTPUT_DIR = review_dir
    st = core.load_job_state("job-review")
    st["translation_core_review_required"] = True
    job_repository.save_job_state_atomic("job-review", st, output_dir=review_dir)
    reviewed = _run_cli(["wait", "job-review", "--until", "reviewed", "--json",
                         "--data-dir", str(review_dir)], data_dir=review_dir)
    assert reviewed.returncode == 3, (reviewed.stdout, reviewed.stderr)
    reviewed_payload = _json(reviewed)
    _assert_schema("wait", reviewed_payload)
    assert reviewed_payload["reached"] == "human"
    assert reviewed_payload["translated"] is True
    assert reviewed_payload["reviewed"] is False
    assert reviewed_payload["review_required"] is True
    assert reviewed_payload["deliverable"] is False
    assert reviewed_payload["next_action"] == "gui:job-review/review"

    mismatch_dir = tmp_path / "mismatch"
    mismatch_dir.mkdir()
    core.OUTPUT_DIR = mismatch_dir
    st = core.new_job_state("book.txt")
    st.update({"target_lang": "English", "p1_done": True, "p2_done": True,
               "paras": ["Hello world.", "Second paragraph."],
               "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
               "findings": []})
    job_repository.save_job_state_atomic("job-mismatch", st, output_dir=mismatch_dir)
    core.save_source("job-mismatch", b"Hello world.\nSecond paragraph.\n")
    done = _run_cli(["wait", "job-mismatch", "--until", "done", "--json",
                     "--data-dir", str(mismatch_dir)], data_dir=mismatch_dir)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert _json(done)["reached"] == "done"
    deliverable = _run_cli(["wait", "job-mismatch", "--until", "deliverable",
                            "--json", "--data-dir", str(mismatch_dir)],
                           data_dir=mismatch_dir)
    assert deliverable.returncode == 3, (deliverable.stdout, deliverable.stderr)
    dp = _json(deliverable)
    _assert_schema("wait", dp)
    assert dp["reached"] == "human"
    assert dp["deliverable"] is False and dp["working_exportable"] is False
    assert {"pair_count_mismatch", "validation_blocked"} <= set(dp["reason_codes"])
    assert dp["working_export"]["blockers"]
    assert dp["next_action"].startswith("gui:job-mismatch/")
    mismatch_validate = _run_cli(["validate", "job-mismatch", "--json",
                                  "--data-dir", str(mismatch_dir)],
                                 data_dir=mismatch_dir)
    assert mismatch_validate.returncode == 0
    mv = _json(mismatch_validate)
    assert mv["can_deliver"] is False
    assert dp["can_freeze"] == mv["can_deliver"]
    assert "pair_count_mismatch" in mv["delivery"]["reason_codes"]


def test_wait_deliverable_snapshot_states_and_failed_tasks(tmp_path):
    data_dir = tmp_path / "data"
    _seed_wait_job(data_dir, "job-snap")
    core.OUTPUT_DIR = data_dir
    snap_state = core.load_job_state("job-snap")
    snap_state["delivery_status"] = "final"
    core.save_job_state("job-snap", snap_state)
    snap_state = core.load_job_state("job-snap")
    core.create_delivery_snapshot("job-snap", snap_state, target_lang="English")
    core.save_job_state("job-snap", snap_state)
    current = _run_cli(["wait", "job-snap", "--until", "deliverable", "--json",
                        "--data-dir", str(data_dir)], data_dir=data_dir)
    assert current.returncode == 0, (current.stdout, current.stderr)
    cp = _json(current)
    _assert_schema("wait", cp)
    assert cp["snapshot_current"] is True and cp["deliverable"] is True
    assert cp["can_freeze"] is False and cp["can_deliver"] is False
    assert cp["reached"] == "deliverable"
    assert "snapshot_current" in cp["reason_codes"]

    st = core.load_job_state("job-snap")
    st["pairs"][0]["target"] = "您好，世界。"
    job_repository.save_job_state_atomic("job-snap", st, output_dir=data_dir)
    diverged = _run_cli(["wait", "job-snap", "--until", "deliverable", "--json",
                         "--data-dir", str(data_dir)], data_dir=data_dir)
    assert diverged.returncode == 0, (diverged.stdout, diverged.stderr)
    dp = _json(diverged)
    assert dp["snapshot_diverged"] is True and dp["snapshot_current"] is False
    assert dp["can_freeze"] is True and dp["deliverable"] is True
    assert dp["reached"] == "deliverable"

    _seed_wait_job(data_dir, "job-failed")
    _write_runtime(data_dir, "job-failed", {
        "status": "failed", "phase": "failed", "phase_label": "失败",
        "error": "provider failed", "worker": {"owner_pid": None}})
    failed = _run_cli(["wait", "job-failed", "--until", "deliverable",
                       "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert failed.returncode == 1, (failed.stdout, failed.stderr)
    fp = _json(failed)
    _assert_schema("wait", fp)
    assert fp["status"] == "failed" and fp["deliverable"] is False
    assert fp["execution"]["failed"] is True


def test_wait_business_timeout_exit_4_does_not_stop_task(tmp_path):
    data_dir = tmp_path / "data"
    _seed_wait_job(data_dir, "job-running")
    runtime = {"status": "running", "phase": "translation",
               "phase_label": "翻译中", "worker": {"owner_pid": os.getpid()}}
    _write_runtime(data_dir, "job-running", runtime)
    before = _tree_without_locks(data_dir)
    result = _run_cli(["wait", "job-running", "--until", "deliverable",
                       "--timeout", "0.05", "--json",
                       "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 4, (result.stdout, result.stderr)
    error = _json(result)["error"]
    assert error["code"] == "interrupted"
    assert "任务未被停止" in error["message"] or "超时" in error["message"]
    assert _tree_without_locks(data_dir) == before
    status = _run_cli(["status", "job-running", "--json",
                       "--data-dir", str(data_dir)], data_dir=data_dir)
    assert status.returncode == 0
