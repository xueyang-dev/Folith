"""#940: read-only CLI projections for segments, findings, names and validate.

All commands reuse the #486 contract and never lock or mutate task state, so an
external agent can read review results while the GUI/worker owns the task.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_SKIP_ONBOARDING", "1")

import core  # noqa: E402
from folith.storage import job_repository  # noqa: E402

STAMP = "2026-12-15T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)
    return env


def _run_cli(args, *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    assert result.returncode == 0, (result.stdout, result.stderr)
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    payload = json.loads(lines[0])
    assert payload["schema_version"] == 1
    return payload


def _jsonl(result: subprocess.CompletedProcess[str]) -> list[dict]:
    assert result.returncode == 0, (result.stdout, result.stderr)
    rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    assert all(row.get("schema_version") == 1 for row in rows)
    return rows


def _tree(root: Path) -> dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == ".locks" or rel.startswith(".locks/"):
            continue
        out[rel] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _seed(data_dir: Path, job_id: str = "review-job") -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state("审校样书.docx")
    state.update({
        "project_id": "proj-review",
        "target_lang": "English",
        "created_at": STAMP,
        "updated_at": STAMP,
        "paras": ["Alice met Bob.", "Bob left.", "Alice returned."],
        "pairs": [
            {
                "segment_uid": "uid-0",
                "source": "Alice met Bob.",
                "target": "Alice 与 Bob 见面。",
                "readonly": True,
                "user_locked": True,
                "target_provenance": "human_edit",
                "human_edited": True,
                "reviewed": False,
                "review_status": "not_reviewed",
                "glossary_entry_ids": ["term-alice"],
            },
            {
                "segment_uid": "uid-1",
                "source": "Bob left.",
                "target": "",
                "target_provenance": "generated",
                "reviewed": False,
            },
            {
                "segment_uid": "uid-2",
                "source": "Alice returned.",
                "target": "Alice 回来了。",
                "from_tm": True,
                "reviewed": True,
                "review_status": "approved",
                "target_provenance": "tm_approved",
            },
        ],
        "p1_done": True,
        "p2_done": True,
        "findings": [
            {
                "finding_id": "core-review-1",
                "type": "review",
                "category": "semantic_accuracy",
                "severity": "blocking",
                "segment_index": 0,
                "reason": "术语译名不一致",
                "summary": "Alice 应统一为爱丽丝",
                "explanation": "同一人名出现两种译名",
                "recommendation": "全书统一为爱丽丝",
                "source_span": "Alice",
                "target_span": "Alice",
                "detected_text": "Alice",
                "evidence_refs": ["ev-1", "ev-unused"],
                "requires_human_confirmation": True,
                "review_event_id": "rev-1",
                "resolved": False,
            },
            {
                "finding_id": "core-check-2",
                "type": "check",
                "category": "completeness",
                "severity": "actionable",
                "segment_index": 1,
                "summary": "译文为空",
                "evidence_refs": ["ev-2"],
                "resolved": True,
            },
            {
                "finding_id": "core-info-3",
                "type": "check",
                "category": "style",
                "severity": "informational",
                "summary": "文档级提示",
                "resolved": False,
            },
        ],
        "review_evidence": [{
            "review_event_id": "rev-1",
            "segment_ids": [0],
            "phase": "review",
            "decision": "needs_revision",
            "evidence_ids": ["ev-1", "ev-other"],
            "requests": [{"evidence_id": "ev-1", "note": "check name"}],
            "completion_receipt": {"ok": True},
        }],
        "entity_registry": [
            {
                "id": "entity-alice",
                "source_form": "Alice",
                "preferred_target": "爱丽丝",
                "observed_target": "Alice",
                "entity_type": "person",
                "status": "locked",
                "provenance": "human_locked",
                "occurrences": [0, 2],
                "observations": [
                    {"target": "Alice", "segment_id": 0},
                    {"target": "Alice", "segment_id": 2},
                ],
            },
            {
                "id": "entity-bob",
                "source_form": "Bob",
                "preferred_target": "鲍勃",
                "observed_target": "Bob",
                "entity_type": "person",
                "status": "locked",
                "provenance": "human_locked",
                "accepted_variants": ["Bob"],
                "occurrences": [0],
                "observations": [{"target": "Bob", "segment_id": 0}],
            },
        ],
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    return state


def test_segments_exposes_ids_hashes_status_lock_provenance_and_filters(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    payload = _json(_run_cli(
        ["segments", "review-job", "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert payload["command"] == "segments"
    assert payload["job_id"] == "review-job"
    assert payload["segment_count"] == payload["total"] == 3
    rows = payload["segments"]
    assert [row["segment_id"] for row in rows] == ["uid-0", "uid-1", "uid-2"]
    assert rows[0]["status"] == "translated"
    assert rows[0]["locked"] is True and rows[0]["lock_kind"] == "user"
    assert rows[0]["provenance"] == rows[0]["target_provenance"] == "human_edit"
    assert rows[0]["human_edited"] is True
    assert rows[1]["status"] == "untranslated"
    assert rows[1]["locked"] is False and rows[1]["lock_kind"] is None
    assert rows[2]["reviewed"] is True and rows[2]["from_tm"] is True
    assert rows[2]["provenance"] == "tm_approved"
    expected = hashlib.sha256(rows[0]["target"].encode("utf-8")).hexdigest()
    assert rows[0]["target_hash"] == expected
    assert rows[0]["target_hash"] != rows[1]["target_hash"]

    ranged = _json(_run_cli(
        ["segments", "review-job", "--range", "1:3", "--fields",
         "segment_id,target_hash,status", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert ranged["range"] == {"start": 1, "end": 3}
    assert ranged["fields"] == ["segment_id", "target_hash", "status"]
    assert ranged["count"] == 2
    assert [set(row) for row in ranged["segments"]] == [
        {"segment_id", "target_hash", "status"}] * 2
    assert [row["segment_id"] for row in ranged["segments"]] == ["uid-1", "uid-2"]

    lines = _jsonl(_run_cli(
        ["segments", "review-job", "--jsonl", "--fields", "segment_id,target_hash",
         "--range", "0:1", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert len(lines) == 1
    assert lines[0]["segment_id"] == "uid-0"
    assert lines[0]["target_hash"] == expected
    assert lines[0]["schema_version"] == 1


def test_findings_keep_context_evidence_and_severity_filter(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    payload = _json(_run_cli(
        ["findings", "review-job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert payload["count"] == 3
    by_type = {row["type"]: row for row in payload["findings"]}
    blocking = next(row for row in payload["findings"] if row["severity"] == "blocking")
    assert blocking["type"] == "review"
    assert blocking["resolved"] is False
    assert blocking["segment_index"] == 0 and blocking["segment_id"] == "uid-0"
    assert blocking["summary"] == "Alice 应统一为爱丽丝"
    assert blocking["explanation"] == "同一人名出现两种译名"
    assert blocking["recommendation"] == "全书统一为爱丽丝"
    assert blocking["source_span"] == "Alice" and blocking["target_span"] == "Alice"
    assert blocking["detected_text"] == "Alice"
    assert blocking["evidence_refs"] == ["ev-1", "ev-unused"]
    assert blocking["evidence_ids"] == ["ev-1", "ev-unused"]
    assert blocking["review_event_id"] == "rev-1"
    evidence = blocking["evidence"]
    assert evidence["evidence_refs"] == ["ev-1", "ev-unused"]
    assert evidence["evidence_ids"] == ["ev-1", "ev-unused"]
    assert evidence["source_span"] == "Alice" and evidence["detected_text"] == "Alice"
    trace = evidence["review_evidence"]
    assert len(trace) == 1 and trace[0]["review_event_id"] == "rev-1"
    assert trace[0]["evidence_ids"] == ["ev-1"]
    assert trace[0]["requests"][0]["evidence_id"] == "ev-1"
    assert evidence["duplicate_count"] == 1
    assert by_type["check"]["summary"] in {"译文为空", "文档级提示"}

    filtered = _json(_run_cli(
        ["findings", "review-job", "--severity", "blocking,informational", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir))
    assert {row["severity"] for row in filtered["findings"]} == {"blocking", "informational"}
    lines = _jsonl(_run_cli(
        ["findings", "review-job", "--jsonl", "--severity", "actionable",
         "--data-dir", str(data_dir)], data_dir=data_dir))
    assert len(lines) == 1
    assert lines[0]["severity"] == "actionable" and lines[0]["resolved"] is True


def test_names_returns_book_wide_names_conflicts_and_source_evidence(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    payload = _json(_run_cli(
        ["names", "review-job", "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert payload["count"] == 2
    names = {row["source_form"]: row for row in payload["names"]}
    alice = names["Alice"]
    assert alice["preferred_target"] == "爱丽丝"
    assert alice["status"] == "locked"
    assert alice["segment_ids"] == ["uid-0", "uid-2"]
    assert [row["segment_index"] for row in alice["source_evidence"]] == [0, 2]
    assert alice["evidence"][0]["segment_id"] == "uid-0"
    assert alice["evidence"][0]["source"] == "Alice met Bob."
    assert "Alice" in alice["evidence"][0]["variants"]
    assert names["Bob"]["accepted_variants"] == ["Bob"]
    assert payload["unresolved_count"] == 1
    conflict = payload["conflicts"][0]
    assert conflict["source_form"] == "Alice"
    assert conflict["preferred_target"] == "爱丽丝"
    assert conflict["observed_targets"] == ["alice"]
    assert conflict["segment_indexes"] == [0, 2]
    assert [row["segment_id"] for row in conflict["occurrences"]] == ["uid-0", "uid-2"]
    assert conflict["occurrences"][0]["variants"] == ["Alice"]
    assert conflict["id"]


def test_validate_matches_gui_delivery_precheck_and_reports_findings(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    payload = _json(_run_cli(
        ["validate", "review-job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert payload["command"] == "validate"
    assert payload["can_deliver"] is False
    assert payload["has_blockers"] is True
    assert payload["blocking_count"] >= 1
    assert payload["next_action"] == "gui:review-job/review"
    status_payload = _json(_run_cli(
        ["status", "review-job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert payload["next_action"] == status_payload["next_action"]
    assert any(item["source"] == "persisted_finding"
               and item["severity"] == "blocking"
               and item["message"] for item in payload["findings"])
    assert any(item["source"] == "entity_consistency"
               for item in payload["findings"])
    assert payload["blockers"]

    core.OUTPUT_DIR = data_dir
    from folith.qt import adapter

    preview = adapter.delivery_preview("review-job")
    assert payload["can_deliver"] == preview["can_deliver"]
    assert payload["blocking"] == preview["blocking"]
    assert payload["blocking_count"] == preview["blocking_count"]
    assert payload["issues"] == preview["issues"]
    assert payload["review_issues"] == preview["issues"]


def _seed_stale_gate_state(data_dir: Path, job_id: str, *,
                           with_current_blocker: bool = False) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    reason = "译文仍是 JSON/Markdown transport wrapper，不能作为普通正文交付"
    source = "[1]"
    pairs = [{"segment_uid": "uid-0", "source": source, "target": source}]
    findings = [{
        "type": "delivery_invariant", "severity": "blocking",
        "segment_index": 0, "segment_id": 0,
        "invariant_code": "transport_wrapper",
        "summary": reason, "reason": reason,
    }]
    if with_current_blocker:
        pairs.append({
            "segment_uid": "uid-1", "source": "A source paragraph.",
            "target": '["真实包装"]',
        })
        findings.append({
            "type": "delivery_invariant", "severity": "blocking",
            "segment_index": 1, "segment_id": 1,
            "invariant_code": "transport_wrapper",
            "summary": reason, "reason": reason,
        })
    state = core.new_job_state("stale-gate.docx")
    state.update({
        "project_id": "proj-stale-gate",
        "target_lang": "简体中文",
        "created_at": STAMP,
        "updated_at": STAMP,
        "p1_done": True,
        "p2_done": True,
        "report_enabled": False,
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "findings": findings,
        "delivery_status": "draft",
    })
    core.save_job_state(job_id, state)


@pytest.mark.parametrize("with_current_blocker", [False, True])
def test_validate_projects_stale_delivery_gate_findings_like_gui_without_writing(
        tmp_path, with_current_blocker):
    data_dir = tmp_path / "data"
    job_id = "stale-gate-job"
    _seed_stale_gate_state(
        data_dir, job_id, with_current_blocker=with_current_blocker)
    before = _tree(data_dir)

    first = _json(_run_cli(
        ["validate", job_id, "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert _tree(data_dir) == before, (
        "validate must project stale gate findings in memory without writing")
    if with_current_blocker:
        assert first["can_deliver"] is False
        assert first["blocking_count"] == 1
        assert len(first["blockers"]) == 1
    else:
        assert first["can_deliver"] is True
        assert first["blocking"] is False
        assert first["blocking_count"] == 0
        assert first["has_blockers"] is False
        assert first["blockers"] == []
        assert first["issues"] == []
        assert first["findings"] == []

    core.OUTPUT_DIR = data_dir
    from folith.qt import adapter

    preview = adapter.delivery_preview(job_id)
    assert first["can_deliver"] == preview["can_deliver"]
    assert first["blocking"] == preview["blocking"]
    assert first["blocking_count"] == preview["blocking_count"]
    assert first["issues"] == preview["issues"]
    assert first["review_issues"] == preview["issues"]

    second = _json(_run_cli(
        ["validate", job_id, "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert second["can_deliver"] == first["can_deliver"]
    assert second["blocking_count"] == first["blocking_count"]
    assert second["issues"] == first["issues"]


def test_review_commands_are_read_only_and_do_not_wait_on_mutation_lock(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    before = _tree(data_dir)
    commands = [
        ["segments", "review-job", "--json", "--data-dir", str(data_dir)],
        ["segments", "review-job", "--jsonl", "--data-dir", str(data_dir)],
        ["findings", "review-job", "--json", "--data-dir", str(data_dir)],
        ["findings", "review-job", "--jsonl", "--data-dir", str(data_dir)],
        ["names", "review-job", "--json", "--data-dir", str(data_dir)],
        ["validate", "review-job", "--json", "--data-dir", str(data_dir)],
    ]
    with core.job_state_mutation_lock("review-job", timeout=10):
        for args in commands:
            result = _run_cli(args, data_dir=data_dir)
            assert result.returncode == 0, (args, result.stdout, result.stderr)
    assert _tree(data_dir) == before

    script = r"""
import builtins, sys
real_import = builtins.__import__
def blocked(name, *args, **kwargs):
    if name == "PySide6" or name.startswith("PySide6."):
        raise ImportError("PySide6 is deliberately unavailable")
    return real_import(name, *args, **kwargs)
builtins.__import__ = blocked
from folith.cli import main
raise SystemExit(main(sys.argv[1:]))
"""
    for args in (
        ["segments", "review-job", "--json", "--data-dir", str(data_dir)],
        ["findings", "review-job", "--json", "--data-dir", str(data_dir)],
        ["names", "review-job", "--json", "--data-dir", str(data_dir)],
        ["validate", "review-job", "--json", "--data-dir", str(data_dir)],
    ):
        result = subprocess.run(
            [sys.executable, "-c", script, *args], cwd=str(ROOT),
            env=_env(data_dir), capture_output=True, text=True,
            encoding="utf-8", check=False)
        assert result.returncode == 0, (args, result.stdout, result.stderr)
        payload = _json(result)
        assert payload["command"] == args[0]


def test_review_command_errors_use_stable_codes_and_schema_lists_them(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    for args, code in (
        (["segments", "missing", "--json", "--data-dir", str(data_dir)], "job_not_found"),
        (["segments", "review-job", "--range", "3:1", "--json", "--data-dir", str(data_dir)],
         "invalid_arguments"),
        (["segments", "review-job", "--fields", "nope", "--json", "--data-dir", str(data_dir)],
         "invalid_arguments"),
        (["findings", "review-job", "--severity", "urgent", "--json",
          "--data-dir", str(data_dir)], "invalid_arguments"),
        (["names", "missing", "--json", "--data-dir", str(data_dir)], "job_not_found"),
        (["validate", "missing", "--json", "--data-dir", str(data_dir)], "job_not_found"),
    ):
        result = _run_cli(args, data_dir=data_dir)
        assert result.returncode == 2, (args, result.stdout, result.stderr)
        payload = json.loads(result.stdout)
        assert payload["schema_version"] == 1
        assert payload["error"]["code"] == code
        assert payload["error"]["hint"] and payload["error"]["next_command"]
    schema = _json(_run_cli(
        ["schema", "segments", "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    entry = schema["commands"][0]
    arg_names = [arg["name"] for arg in entry["arguments"]]
    assert {"--range", "--fields", "--jsonl", "--json", "--data-dir"} <= set(arg_names)
    schema_all = _json(_run_cli(["schema", "--json"], data_dir=data_dir))
    names = [entry["name"] for entry in schema_all["commands"]]
    assert {"segments", "findings", "names", "validate"} <= set(names)
