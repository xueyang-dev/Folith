"""OC-317 / #944 §5: stable agent-native CLI for Book Bible ripple preview/apply."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import translation_candidates as candidates  # noqa: E402
from folith.storage import job_repository as repository  # noqa: E402

OLD_RULES = {"rules": [{
    "status": "approved", "version": 1, "speaker": "周衡",
    "addressee": "林岚", "usage": "address", "scope": "book",
    "rendering": "阿岚",
}]}
NEW_RULES = {"rules": [{
    "status": "approved", "version": 2, "speaker": "周衡",
    "addressee": "林岚", "usage": "address", "scope": "book",
    "rendering": "林小姐",
}]}
SOURCE = "周衡见到林岚。"
OLD_TARGET = "周衡见到阿岚。"
NEW_TARGET = "周衡见到林小姐。"
JOB_ID = "cli-bible-job"


@pytest.fixture()
def env(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    old_output = core.OUTPUT_DIR
    core.OUTPUT_DIR = data_dir
    repository.invalidate_cache()
    try:
        yield tmp_path, data_dir
    finally:
        core.OUTPUT_DIR = old_output
        repository.invalidate_cache()


def _run_cli(args, *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    child_env = dict(os.environ)
    child_env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + child_env["PYTHONPATH"]
        if child_env.get("PYTHONPATH") else "")
    child_env["PYTHONUTF8"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    child_env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    child_env.pop("FOLITH_OUTPUT_DIR", None)
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=child_env, capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json_single(result: subprocess.CompletedProcess[str]) -> dict:
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (result.returncode, lines, result.stderr)
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    assert payload["schema_version"] == 1
    return payload


def _seed_job(data_dir: Path, job_id: str = JOB_ID, *,
              count: int = 2, locked_index: int | None = None) -> dict:
    pairs = []
    for index in range(count):
        pair = {
            "segment_uid": f"s{index}",
            "source": SOURCE,
            "target": OLD_TARGET,
            "reviewed": False,
            "review_status": "not_reviewed",
            "target_provenance": "generated",
            "from_tm": False,
        }
        if locked_index == index:
            pair["locked"] = True
        pairs.append(pair)
    state = core.new_job_state("cli_bible.docx")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "paras": [SOURCE for _ in range(count)],
        "pairs": pairs,
        "findings": [],
        "review_stats": {},
    })
    core.OUTPUT_DIR = data_dir
    repository.invalidate_cache()
    core.save_job_state(job_id, state)
    repository.invalidate_cache()
    return state


def _write_inputs(root: Path, *, count: int = 2) -> tuple[Path, Path, Path]:
    old = root / "old-rules.json"
    new = root / "new-rules.json"
    occurrences = root / "occurrences.json"
    old.write_text(json.dumps(OLD_RULES), encoding="utf-8")
    new.write_text(json.dumps(NEW_RULES), encoding="utf-8")
    occurrences.write_text(json.dumps([
        {
            "segment_uid": f"s{index}", "start": 4, "end": 6,
            "surface": "林岚", "speaker": "周衡", "addressee": "林岚",
            "usage": "address", "status": "confirmed",
            "chapter": 7, "paragraph": index,
        }
        for index in range(count)
    ]), encoding="utf-8")
    return old, new, occurrences


def _preview_args(old: Path, new: Path, occurrences: Path) -> list[str]:
    return ["--old-rules", str(old), "--new-rules", str(new),
            "--occurrences", str(occurrences)]


def test_preview_is_read_only_categorized_with_reasons_json_and_human(env):
    tmp, data_dir = env
    state = _seed_job(data_dir, count=3, locked_index=2)
    old, new, occurrences = _write_inputs(tmp, count=3)
    state_path = data_dir / JOB_ID / "state.json"
    before = state_path.read_bytes()
    candidates_before = list(state.get("translation_candidates") or [])

    result = _run_cli(
        ["bible", "preview", JOB_ID, *_preview_args(old, new, occurrences),
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 0, result.stderr
    payload = _json_single(result)
    assert payload["command"] == "bible"
    assert payload["action"] == "preview"
    assert payload["read_only"] is True
    assert payload["saved"] is False
    assert payload["job_id"] == JOB_ID
    assert payload["preview_id"].startswith("rb-")
    assert payload["preview_id"] == payload["preview"]["preview_id"]
    assert payload["tier"] == "book"
    assert set(payload["categories"]) == {
        "applicable", "protected", "exception", "changed", "needs_review",
        "already_ok"}
    assert payload["counts"]["applicable"] == 2
    assert payload["counts"]["protected"] == 1
    assert [row["segment_uid"] for row in payload["applicable"]] == ["s0", "s1"]
    assert all(row["reason"] and row["detail"] for row in payload["applicable"])
    protected = payload["protected"][0]
    assert protected["segment_uid"] == "s2"
    assert protected["reason"] == "protected:locked"
    assert "锁定" in protected["detail"]
    assert payload["applied"] == [] and payload["skipped"] == []
    assert payload["confirmation_required"] is False
    # Read-only: exact state bytes and no candidate/operation records written.
    assert state_path.read_bytes() == before
    reloaded = core.load_job_state(JOB_ID)
    assert list(reloaded.get("translation_candidates") or []) == candidates_before
    assert not reloaded.get("operation_log")

    human = _run_cli(
        ["bible", "preview", JOB_ID, *_preview_args(old, new, occurrences),
         "--data-dir", str(data_dir)], data_dir=data_dir)
    assert human.returncode == 0
    for category in ("applicable", "protected"):
        assert category in human.stdout
    assert "protected:locked" in human.stdout
    assert "safe_replacement" in human.stdout
    assert "影响面：book" in human.stdout
    assert state_path.read_bytes() == before


def test_apply_without_confirm_outputs_preview_and_nonzero_without_writing(env):
    tmp, data_dir = env
    _seed_job(data_dir, count=2)
    old, new, occurrences = _write_inputs(tmp)
    preview_result = _run_cli(
        ["bible", "preview", JOB_ID, *_preview_args(old, new, occurrences),
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert preview_result.returncode == 0
    preview_path = tmp / "preview.json"
    preview_path.write_text(preview_result.stdout, encoding="utf-8")
    state_path = data_dir / JOB_ID / "state.json"
    before = state_path.read_bytes()

    unconfirmed = _run_cli(
        ["bible", "apply", JOB_ID, "--preview", str(preview_path),
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert unconfirmed.returncode != 0
    assert "--confirm" in unconfirmed.stderr
    payload = _json_single(unconfirmed)
    assert payload["action"] == "apply"
    assert payload["status"] == "confirmation_required"
    assert payload["confirmation_required"] is True
    assert payload["confirm_required"] is True
    assert payload["needs_human"] is True
    assert payload["saved"] is False and payload["read_only"] is True
    assert payload["applied"] == [] and payload["skipped"] == []
    assert payload["counts"]["applicable"] == 2
    assert payload["preview_id"] == json.loads(preview_result.stdout)["preview_id"]
    assert state_path.read_bytes() == before
    assert not core.load_job_state(JOB_ID).get("translation_candidates")
    assert not core.load_job_state(JOB_ID).get("operation_log")

    # Same behavior when apply recomputes the preview from rule inputs.
    recomputed = _run_cli(
        ["bible", "apply", JOB_ID, *_preview_args(old, new, occurrences),
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert recomputed.returncode != 0
    assert "--confirm" in recomputed.stderr
    assert _json_single(recomputed)["status"] == "confirmation_required"
    assert state_path.read_bytes() == before


def test_apply_with_confirm_calls_coordinator_and_persists_once(env):
    tmp, data_dir = env
    _seed_job(data_dir, count=2)
    old, new, occurrences = _write_inputs(tmp)
    preview_result = _run_cli(
        ["bible", "preview", JOB_ID, *_preview_args(old, new, occurrences),
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert preview_result.returncode == 0
    preview_path = tmp / "preview.json"
    preview_path.write_text(preview_result.stdout, encoding="utf-8")

    confirmed = _run_cli(
        ["bible", "apply", JOB_ID, "--preview", str(preview_path),
         "--confirm", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert confirmed.returncode == 0, (confirmed.stdout, confirmed.stderr)
    payload = _json_single(confirmed)
    assert payload["command"] == "bible"
    assert payload["action"] == "apply"
    assert payload["status"] == "applied"
    assert payload["saved"] is True
    assert payload["confirmed"] is True and payload["read_only"] is False
    assert payload["confirmation_required"] is False
    assert len(payload["applied"]) == 2
    assert [row["segment_index"] for row in payload["applied"]] == [0, 1]
    assert payload["skipped"] == []
    assert payload["changed_indexes"] == [0, 1]
    assert payload["operation_id"]
    assert payload["preview_id"].startswith("rb-")
    reloaded = core.load_job_state(JOB_ID)
    assert [row["target"] for row in reloaded["pairs"]] == [NEW_TARGET, NEW_TARGET]
    records = candidates.candidate_records(reloaded)
    assert len(records) == 2
    assert all(record["origin"] == candidates.ORIGIN_BOOK_BIBLE_RIPPLE
               for record in records)
    entry = reloaded["operation_log"][0]
    assert entry["operation"] == "apply_book_bible_ripple"
    assert entry["permission"] == "needs_confirmation"
    assert entry["source"] == "cli"
    # Re-submitting the same preview is a conflict/no-op, never a second write.
    again = _run_cli(
        ["bible", "apply", JOB_ID, "--preview", str(preview_path),
         "--confirm", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert again.returncode == 0
    payload2 = _json_single(again)
    assert payload2["saved"] is False
    assert payload2["applied"] == []
    assert payload2["skipped"]

    # Recompute-and-apply in one command (no --preview file).
    job2 = "cli-bible-recompute"
    _seed_job(data_dir, job2, count=1)
    old, new, occurrences = _write_inputs(tmp, count=1)
    recomputed = _run_cli(
        ["bible", "apply", job2, *_preview_args(old, new, occurrences),
         "--confirm", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert recomputed.returncode == 0, (recomputed.stdout, recomputed.stderr)
    payload3 = _json_single(recomputed)
    assert payload3["status"] == "applied" and len(payload3["applied"]) == 1
    assert core.load_job_state(job2)["pairs"][0]["target"] == NEW_TARGET


def test_apply_reports_conflict_and_protected_rows_skipped(env):
    tmp, data_dir = env
    _seed_job(data_dir, count=3)
    old, new, occurrences = _write_inputs(tmp, count=3)
    preview_result = _run_cli(
        ["bible", "preview", JOB_ID, *_preview_args(old, new, occurrences),
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert preview_result.returncode == 0
    preview_path = tmp / "preview.json"
    preview_path.write_text(preview_result.stdout, encoding="utf-8")

    # Change state after preview: s0 becomes protected/locked, s1 target moves,
    # s2 stays applicable.
    state = core.load_job_state(JOB_ID)
    state["pairs"][0]["locked"] = True
    state["pairs"][1]["target"] = "预览后手改的译文。"
    core.save_job_state(JOB_ID, state)

    result = _run_cli(
        ["bible", "apply", JOB_ID, "--preview", str(preview_path),
         "--confirm", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json_single(result)
    assert payload["status"] == "partial"
    assert payload["saved"] is True
    assert [row["segment_index"] for row in payload["applied"]] == [2]
    skipped = {row["segment_index"]: row for row in payload["skipped"]}
    assert set(skipped) == {0, 1}
    assert skipped[0]["reason"] == "protected:locked"
    assert skipped[0]["detail"]
    assert skipped[1]["reason"] in {"target_changed", "baseline_changed"}
    assert skipped[1]["detail"]
    reloaded = core.load_job_state(JOB_ID)
    assert reloaded["pairs"][0]["target"] == OLD_TARGET  # locked untouched
    assert reloaded["pairs"][1]["target"] == "预览后手改的译文。"  # human edit kept
    assert reloaded["pairs"][2]["target"] == NEW_TARGET
    assert len(candidates.candidate_records(reloaded)) == 1


def test_model_actor_is_rejected_and_cli_errors_are_stable(env):
    tmp, data_dir = env
    _seed_job(data_dir, count=1)
    old, new, occurrences = _write_inputs(tmp, count=1)
    preview_result = _run_cli(
        ["bible", "preview", JOB_ID, *_preview_args(old, new, occurrences),
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert preview_result.returncode == 0
    preview_path = tmp / "preview.json"
    preview_path.write_text(preview_result.stdout, encoding="utf-8")
    state_path = data_dir / JOB_ID / "state.json"
    before = state_path.read_bytes()

    model = _run_cli(
        ["bible", "apply", JOB_ID, "--preview", str(preview_path),
         "--confirm", "--actor", "model", "--json", "--data-dir",
         str(data_dir)], data_dir=data_dir)
    assert model.returncode != 0
    assert "模型" in model.stdout + model.stderr
    error_payload = _json_single(model)
    assert error_payload["error"]["code"] == "invalid_operation"
    assert "模型" in error_payload["error"]["message"]
    assert state_path.read_bytes() == before
    assert not core.load_job_state(JOB_ID).get("operation_log")

    missing_job = _run_cli(
        ["bible", "preview", "no-such-job", "--json", "--data-dir",
         str(data_dir)], data_dir=data_dir)
    assert missing_job.returncode == 2
    assert _json_single(missing_job)["error"]["code"] == "job_not_found"

    bad_file = _run_cli(
        ["bible", "apply", JOB_ID, "--preview", str(tmp / "missing.json"),
         "--confirm", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert bad_file.returncode == 2
    error = _json_single(bad_file)["error"]
    assert error["code"] == "invalid_arguments"
    assert error["hint"]
    assert state_path.read_bytes() == before


def test_workspace_preview_json_file_is_apply_compatible_after_confirm(env):
    from folith.application import workspace

    tmp, data_dir = env
    _seed_job(data_dir, count=2)
    old, new, occurrences = _write_inputs(tmp, count=2)
    state = core.load_job_state(JOB_ID)
    preview = workspace.preview_book_bible_ripple(
        JOB_ID, state=state, old_rules=OLD_RULES, new_rules=NEW_RULES,
        occurrences=json.loads(occurrences.read_text(encoding="utf-8")))
    preview_path = tmp / "workspace-preview.json"
    preview_path.write_text(json.dumps(preview), encoding="utf-8")
    result = _run_cli(
        ["bible", "apply", JOB_ID, "--preview", str(preview_path),
         "--confirm", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json_single(result)
    assert payload["status"] == "applied"
    assert len(payload["applied"]) == 2
    assert [row["target"] for row in core.load_job_state(JOB_ID)["pairs"]] == [
        NEW_TARGET, NEW_TARGET]
