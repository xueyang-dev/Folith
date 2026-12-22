"""#941: changeset propose/candidates on the existing candidate layer.

The typed #484 operation layer and the Living Book Bible (#795) are not on
main yet; these tests cover the independently implementable CLI surface and
record the missing prerequisites through the reserved ``bible`` command.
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


def _run_cli(args: list[str], *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


def _payload(result: subprocess.CompletedProcess[str], *, code: int | None = None) -> dict:
    if code is not None:
        assert result.returncode == code, (result.returncode, result.stdout, result.stderr)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (lines, result.stderr)
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


def _tree(root: Path) -> dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        out[rel] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _seed(data_dir: Path, job_id: str = "propose-job") -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state("候选样书.docx")
    pairs = [
        {"segment_uid": "uid-0", "source": "你好。", "target": "Hello.",
         "target_provenance": "generated", "reviewed": False},
        {"segment_uid": "uid-1", "source": "锁定。", "target": "Locked.",
         "readonly": True, "user_locked": True,
         "target_provenance": "generated", "reviewed": False},
        {"segment_uid": "uid-2", "source": "人工。", "target": "Human.",
         "human_edited": True, "target_provenance": "human_edit", "reviewed": False},
        {"segment_uid": "uid-3", "source": "原文已改。", "target": "Source old.",
         "retranslation_required": True, "target_provenance": "generated",
         "reviewed": False},
    ]
    state.update({
        "project_id": "proj-propose",
        "target_lang": "English",
        "created_at": STAMP,
        "updated_at": STAMP,
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "p1_done": True,
        "p2_done": True,
        "findings": [],
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    return state


def _change(segment_id: str, base_hash: str, target: str, *,
            rationale: str = "说明", author: str = "agent:claude-code",
            source: str | None = None) -> dict:
    row = {"segment_id": segment_id, "base_hash": base_hash,
           "target": target, "rationale": rationale, "author": author}
    if source is not None:
        row["source"] = source
    return row


def _write_changes(path: Path, lines: list[str | dict]) -> Path:
    text = "\n".join(
        line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)
        for line in lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def test_propose_imports_candidates_with_protection_author_source_and_validation(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    changes = _write_changes(tmp_path / "changes.jsonl", [
        _change("uid-0", _hash("Hello."), "Hello, revised.",
                rationale="更自然的问候", author="agent:claude-code"),
        _change("uid-1", _hash("Locked."), "Changed locked."),
        _change("uid-0", "0" * 64, "Stale target."),
        _change("uid-2", _hash("Human."), "Human revised."),
        _change("uid-3", _hash("Source old."), "Source fixed."),
        _change("missing-segment", _hash("x"), "Unknown."),
    ])
    validate_before = _payload(_run_cli(
        ["validate", "propose-job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir), code=0)

    result = _run_cli(
        ["propose", "propose-job", "--changes", str(changes), "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir)
    payload = _payload(result, code=3)
    assert payload["command"] == "propose"
    assert payload["job_id"] == "propose-job"
    assert payload["dry_run"] is False
    assert payload["status"] == "needs_human"
    assert payload["next_action"] == payload["gui_target"] == "gui:propose-job/workbench"
    assert payload["created_count"] == 2
    assert payload["rejected_count"] == 4
    assert payload["duplicate_count"] == 0
    assert payload["validation"] == validate_before
    assert payload["validation_status"] == payload["validation"]["status"]
    assert payload["blocking_count"] == payload["validation"]["blocking_count"]
    assert payload["can_deliver"] == payload["validation"]["can_deliver"]

    created = {row["line"]: row for row in payload["created"]}
    assert set(created) == {1, 4}
    first = created[1]
    assert first["segment_id"] == "uid-0"
    assert first["segment_uid"] == "uid-0"
    assert first["target"] == first["candidate_target"] == "Hello, revised."
    assert first["source"] == "你好。"
    assert first["author"] == "agent:claude-code"
    assert first["candidate_source"] == first["change_source"] == "changeset"
    assert first["rationale"] == "更自然的问候"
    assert first["base_hash"] == _hash("Hello.")
    assert first["change_hash"]
    assert first["status"] == "pending" and first["protected"] is False
    assert first["target_hash"] == _hash("Hello.")
    human = created[4]
    assert human["segment_id"] == "uid-2"
    assert human["protected"] is True
    assert "human_edit" in human["protection"]
    assert human["target"] == "Human revised."

    rejected = {row["line"]: row for row in payload["rejected"]}
    assert set(rejected) == {2, 3, 5, 6}
    assert rejected[2]["code"] == "locked" and rejected[2]["stale"] is True
    assert rejected[3]["code"] == "target_changed" and rejected[3]["stale"] is True
    assert rejected[5]["code"] == "source_changed" and rejected[5]["stale"] is True
    assert rejected[6]["code"] == "segment_missing" and rejected[6]["stale"] is True
    assert all("stale" in row["reason"] for row in rejected.values())

    state = job_repository.load_job_state_view(
        "propose-job", output_dir=data_dir, include_layout=False)
    pairs = {pair["segment_uid"]: pair for pair in state["pairs"]}
    assert pairs["uid-0"]["target"] == "Hello."
    assert pairs["uid-1"]["target"] == "Locked."
    assert pairs["uid-2"]["target"] == "Human."
    assert pairs["uid-3"]["target"] == "Source old."
    records = state["translation_candidates"]
    assert len(records) == 2
    by_target = {record["candidate_target"]: record for record in records}
    stored = by_target["Hello, revised."]
    assert stored["author"] == "agent:claude-code"
    assert stored["candidate_source"] == "changeset"
    assert stored["rationale"] == "更自然的问候"
    assert stored["base_hash"] == _hash("Hello.")
    assert stored["change_hash"] == first["change_hash"]
    assert stored["origin"] == "changeset_import"
    audits = [item for item in state.get("human_actions") or []
              if item.get("action") == "candidate_proposed"]
    assert len(audits) == 2
    assert all(item.get("record_type") == "changeset" for item in audits)
    assert {item.get("actor") for item in audits} == {"agent:claude-code"}
    assert all(item.get("source") == "cli" for item in audits)
    log = state.get("operation_log")
    assert isinstance(log, list) and len(log) == 1
    entry = log[0]
    assert entry["schema_version"] == 1
    assert entry["sequence"] == 1
    assert entry["operation_id"] == "op-propose-job-00001"
    assert entry["operation"] == "propose"
    assert entry["permission"] == "write_candidate"
    assert entry["source"] == "cli"
    assert entry["author"] == "agent:claude-code"
    assert entry["authors"] == ["agent:claude-code"]
    assert entry["job_id"] == "propose-job"
    assert entry["dry_run"] is False
    assert entry["origin"] == "changeset_import"
    assert entry["created_count"] == 2
    assert entry["rejected_count"] == 4
    assert entry["duplicate_count"] == 0
    assert entry["change_source"] == "changeset"
    assert entry["change_sources"] == ["changeset"]
    assert entry["candidate_ids"] == [
        row["candidate_id"] for row in payload["created"]]
    assert {row["segment_id"] for row in entry["changes"]} == {"uid-0", "uid-2"}
    assert {row["base_hash"] for row in entry["changes"]} == {
        _hash("Hello."), _hash("Human.")}
    assert {row["change_hash"] for row in entry["changes"]} == {
        row["change_hash"] for row in payload["created"]}

    before_candidates = _tree(data_dir)
    listed = _payload(_run_cli(
        ["candidates", "propose-job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir), code=0)
    assert _tree(data_dir) == before_candidates
    assert listed["count"] == 2 and listed["pending_count"] == 2
    rows = {row["segment_id"]: row for row in listed["candidates"]}
    assert rows["uid-0"]["author"] == "agent:claude-code"
    assert rows["uid-0"]["change_source"] == "changeset"
    assert rows["uid-0"]["rationale"] == "更自然的问候"
    assert rows["uid-0"]["base_hash"] == _hash("Hello.")
    assert rows["uid-2"]["protected"] is True


def test_propose_dry_run_reports_creations_without_writing(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    changes = _write_changes(tmp_path / "changes.jsonl", [
        _change("uid-0", _hash("Hello."), "Dry run target.", rationale="dry"),
        _change("uid-1", _hash("Locked."), "Nope."),
    ])
    before = _tree(data_dir)
    result = _run_cli(
        ["propose", "propose-job", "--changes", str(changes), "--dry-run",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    payload = _payload(result, code=0)
    assert payload["dry_run"] is True
    assert payload["status"] == "dry_run"
    assert payload["created_count"] == 1
    assert payload["would_create"] == payload["created"]
    preview = payload["created"][0]
    assert preview["line"] == 1
    assert preview["target"] == "Dry run target."
    assert preview["author"] == "agent:claude-code"
    assert preview["candidate_id"].startswith("cand-propose-job-")
    assert payload["rejected"][0]["code"] == "locked"
    assert payload["rejected_count"] == 1
    assert payload["validation"]["command"] == "validate"
    assert _tree(data_dir) == before
    listed = _payload(_run_cli(
        ["candidates", "propose-job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir), code=0)
    assert listed["count"] == 0 and listed["candidates"] == []


def test_resubmitting_the_same_changeset_does_not_create_duplicates(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    changes = _write_changes(tmp_path / "changes.jsonl", [
        _change("uid-0", _hash("Hello."), "Hello again."),
    ])
    first = _payload(_run_cli(
        ["propose", "propose-job", "--changes", str(changes), "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir), code=3)
    assert first["created_count"] == 1
    candidate_id = first["created"][0]["candidate_id"]
    state_bytes = (data_dir / "propose-job" / "state.json").read_bytes()
    second = _payload(_run_cli(
        ["propose", "propose-job", "--changes", str(changes), "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir), code=3)
    assert second["created_count"] == 0
    assert second["rejected_count"] == 0
    assert second["duplicate_count"] == 1
    assert second["duplicates"][0]["candidate_id"] == candidate_id
    assert second["duplicates"][0]["line"] == 1
    assert (data_dir / "propose-job" / "state.json").read_bytes() == state_bytes
    listed = _payload(_run_cli(
        ["candidates", "propose-job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir), code=0)
    assert listed["count"] == 1
    assert listed["candidates"][0]["candidate_id"] == candidate_id


def test_malformed_lines_are_rejected_with_reasons_and_no_write(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    changes = _write_changes(tmp_path / "changes.jsonl", [
        "",
        "{bad json",
        "[]",
        {"segment_id": "uid-0", "base_hash": _hash("Hello."),
         "target": "Missing author."},
        _change("uid-0", _hash("Hello."), "  "),
    ])
    before = _tree(data_dir)
    payload = _payload(_run_cli(
        ["propose", "propose-job", "--changes", str(changes), "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir), code=3)
    assert payload["created_count"] == 0
    assert payload["rejected_count"] == 4
    assert {row["line"] for row in payload["rejected"]} == {2, 3, 4, 5}
    assert all(row["code"] == "invalid_change" and row["stale"] is False
               for row in payload["rejected"])
    assert any("author" in row["reason"] for row in payload["rejected"])
    assert payload["validation"]["command"] == "validate"
    assert _tree(data_dir) == before


def test_propose_missing_changes_file_and_bible_prerequisite_are_clear(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    missing = _run_cli(
        ["propose", "propose-job", "--changes", str(tmp_path / "nope.jsonl"),
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    payload = _payload(missing, code=2)
    assert payload["error"]["code"] == "invalid_arguments"

    absent_job = _run_cli(
        ["candidates", "ghost-job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert _payload(absent_job, code=2)["error"]["code"] == "job_not_found"

    bible = _run_cli(
        ["bible", "propose-job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    bible_payload = _payload(bible, code=2)
    # `bible` is a real command since #1143; an unknown subcommand is a usage error.
    assert bible_payload["error"]["code"] == "invalid_arguments"


def test_operation_log_records_multiple_authors_and_change_sources(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    changes = _write_changes(tmp_path / "authors.jsonl", [
        _change("uid-0", _hash("Hello."), "Agent A.", author="agent:a",
                source="agent:script"),
        _change("uid-2", _hash("Human."), "Agent B.", author="agent:b",
                source="cli"),
    ])
    payload = _payload(_run_cli(
        ["propose", "propose-job", "--changes", str(changes), "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir), code=3)
    state = job_repository.load_job_state_view(
        "propose-job", output_dir=data_dir, include_layout=False)
    entries = state["operation_log"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["source"] == "cli"
    assert entry["author"] == "agent:a"
    assert entry["authors"] == ["agent:a", "agent:b"]
    assert entry["change_sources"] == ["agent:script", "cli"]
    assert entry["change_source"] == ""
    rows = {row["segment_id"]: row for row in entry["changes"]}
    assert rows["uid-0"]["author"] == "agent:a"
    assert rows["uid-0"]["source"] == "agent:script"
    assert rows["uid-2"]["author"] == "agent:b"
    assert rows["uid-2"]["source"] == "cli"
    assert set(entry["candidate_ids"]) == {
        row["candidate_id"] for row in payload["created"]}
    candidates = {record["candidate_target"]: record
                  for record in state["translation_candidates"]}
    assert candidates["Agent A."]["candidate_source"] == "agent:script"
    assert candidates["Agent B."]["candidate_source"] == "cli"


def test_operation_log_is_only_written_for_actual_candidate_writes(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    changes = _write_changes(tmp_path / "changes.jsonl", [
        _change("uid-0", _hash("Hello."), "Logged once."),
    ])
    before = _tree(data_dir)
    dry = _payload(_run_cli(
        ["propose", "propose-job", "--changes", str(changes), "--dry-run",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir), code=0)
    assert dry["dry_run"] is True
    assert _tree(data_dir) == before
    state = job_repository.load_job_state_view(
        "propose-job", output_dir=data_dir, include_layout=False)
    assert "operation_log" not in state

    rejected = _write_changes(tmp_path / "rejected.jsonl", [
        _change("uid-1", _hash("Locked."), "Locked change."),
    ])
    rejected_payload = _payload(_run_cli(
        ["propose", "propose-job", "--changes", str(rejected), "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir), code=3)
    assert rejected_payload["created_count"] == 0
    assert _tree(data_dir) == before

    first = _payload(_run_cli(
        ["propose", "propose-job", "--changes", str(changes), "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir), code=3)
    assert first["created_count"] == 1
    state_path = data_dir / "propose-job" / "state.json"
    state_bytes = state_path.read_bytes()
    state = job_repository.load_job_state_view(
        "propose-job", output_dir=data_dir, include_layout=False)
    assert len(state["operation_log"]) == 1
    assert state["operation_log"][0]["operation_id"] == "op-propose-job-00001"

    duplicate = _payload(_run_cli(
        ["propose", "propose-job", "--changes", str(changes), "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir), code=3)
    assert duplicate["duplicate_count"] == 1
    assert state_path.read_bytes() == state_bytes
    state = job_repository.load_job_state_view(
        "propose-job", output_dir=data_dir, include_layout=False)
    assert len(state["operation_log"]) == 1

    second_changes = _write_changes(tmp_path / "second.jsonl", [
        _change("uid-0", _hash("Hello."), "Logged twice.",
                rationale="second write"),
    ])
    second = _payload(_run_cli(
        ["propose", "propose-job", "--changes", str(second_changes), "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir), code=3)
    assert second["created_count"] == 1
    state = job_repository.load_job_state_view(
        "propose-job", output_dir=data_dir, include_layout=False)
    assert [entry["sequence"] for entry in state["operation_log"]] == [1, 2]
    assert [entry["operation_id"] for entry in state["operation_log"]] == [
        "op-propose-job-00001", "op-propose-job-00002"]
    assert state["operation_log"][1]["candidate_ids"] == [
        second["created"][0]["candidate_id"]]
    assert {row["segment_id"] for row in state["operation_log"][1]["changes"]} == {
        "uid-0"}


def test_propose_validation_uses_the_shared_delivery_precheck_validator(
        tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    _seed(data_dir)
    from folith.application import cli_propose, cli_review, delivery_precheck

    seen: list[str] = []
    original = delivery_precheck.delivery_precheck

    def spy(job_id, state, **kwargs):
        seen.append(str(job_id))
        return original(job_id, state, **kwargs)

    monkeypatch.setattr(delivery_precheck, "delivery_precheck", spy)
    changes = _write_changes(tmp_path / "shared-validator.jsonl", [
        _change("uid-0", _hash("Hello."), "Preview.", rationale="same validator"),
    ])
    preview = cli_propose.propose_changes(
        "propose-job", data_dir, str(changes), dry_run=True)
    validate = cli_review.validate_view("propose-job", data_dir)
    assert seen == ["propose-job", "propose-job"]
    assert preview["validation"] == {
        "schema_version": 1, "command": "validate",
        "data_dir": str(data_dir.resolve()), **validate}
    assert preview["needs_human"] is True
    assert preview["next_action"] == preview["gui_target"] == "gui:propose-job/workbench"
