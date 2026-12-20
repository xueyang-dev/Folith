"""OC-270: operation log moved to an append-only task sidecar."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

import core
from folith import operation_log
from folith import translation_candidates as candidates
from folith.application import operations
from folith.storage import job_repository

JOB_ID = "sidecar-job"
STAMP = "2026-12-20T00:00:00+00:00"


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    job_repository.invalidate_cache()
    yield data_dir
    job_repository.invalidate_cache()


def _seed_job(data_dir: Path, job_id: str = JOB_ID) -> dict:
    state = core.new_job_state("sidecar.docx")
    pairs = [
        {"segment_uid": f"uid-{i}", "source": f"Source {i}.",
         "target": f"Target {i}.", "target_provenance": "generated",
         "reviewed": False}
        for i in range(2)
    ]
    state.update({
        "p1_done": True, "p2_done": True,
        "created_at": STAMP, "updated_at": STAMP,
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    job_repository.invalidate_cache(job_id)
    return state


def _draft(index: int, pair: dict, target: str) -> dict:
    return {
        "segment_index": index,
        "segment_uid": pair["segment_uid"],
        "source": pair["source"],
        "baseline": candidates.pair_signature(pair),
        "candidate_target": target,
        "origin": "test",
    }


def _sidecar_rows(job_id: str = JOB_ID) -> list[dict]:
    path = operation_log.operation_log_path(job_id)
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                rows.append(item)
    return rows


def _legacy_entry(sequence: int) -> dict:
    return {
        "schema_version": operation_log.OPERATION_LOG_VERSION,
        "sequence": sequence,
        "operation_id": f"op-{JOB_ID}-{sequence:05d}",
        "operation": "propose",
        "permission": operation_log.PERMISSION_WRITE_CANDIDATE,
        "source": operation_log.SOURCE_CLI,
        "author": "legacy",
        "timestamp": STAMP,
        "job_id": JOB_ID,
        "dry_run": False,
        "candidate_ids": [],
        "changes": [],
        "created_count": 0,
        "rejected_count": 0,
        "duplicate_count": 0,
    }


def test_candidate_write_appends_sidecar_and_keeps_bounded_state_window(outputs):
    state = _seed_job(outputs)
    pair = state["pairs"][0]
    result = operations.submit_candidates(
        JOB_ID, [_draft(0, pair, "New target.")],
        source=operations.SOURCE_GUI, actor="tester",
        operation="stage_candidates", origin="test")
    assert result["created"]

    sidecar = operation_log.operation_log_path(JOB_ID)
    assert sidecar == outputs / JOB_ID / "operation_log.jsonl"
    rows = _sidecar_rows()
    assert len(rows) == 1
    assert rows[0]["operation_id"] == f"op-{JOB_ID}-00001"
    assert rows[0]["candidate_ids"] == [result["created"][0]["candidate_id"]]

    saved = core.load_job_state(JOB_ID)
    assert isinstance(saved["operation_log"], list)
    assert len(saved["operation_log"]) == 1
    assert saved["operation_log"][0]["operation_id"] == rows[0]["operation_id"]
    summary = saved["operation_log_summary"]
    assert summary["job_id"] == JOB_ID
    assert summary["count"] == 1
    assert summary["last_sequence"] == 1
    assert summary["file"] == operation_log.OPERATION_LOG_FILE
    assert operation_log.operation_entries(saved) == rows
    assert operations.operation_log_entries(saved) == rows


def test_state_window_stays_bounded_while_sidecar_keeps_the_full_history(outputs):
    _seed_job(outputs)
    total = operation_log.OPERATION_LOG_RECENT_LIMIT + 5
    for _ in range(total):
        state = core.load_job_state(JOB_ID)
        operation_log.append_operation(
            state, operation="propose",
            permission=operation_log.PERMISSION_WRITE_CANDIDATE,
            source=operation_log.SOURCE_CLI, author="tester",
            job_id=JOB_ID)
        core.save_job_state(JOB_ID, state)

    rows = _sidecar_rows()
    assert [row["sequence"] for row in rows] == list(range(1, total + 1))
    saved = core.load_job_state(JOB_ID)
    assert len(saved["operation_log"]) == operation_log.OPERATION_LOG_RECENT_LIMIT
    assert [row["sequence"] for row in saved["operation_log"]] == list(
        range(total - operation_log.OPERATION_LOG_RECENT_LIMIT + 1, total + 1))
    assert saved["operation_log_summary"]["count"] == total
    assert saved["operation_log_summary"]["last_sequence"] == total
    full = operation_log.read_operation_log(JOB_ID, saved)
    assert [row["sequence"] for row in full] == list(range(1, total + 1))
    assert len(operation_log.operation_entries(saved)) == total


def test_legacy_state_entries_are_migrated_without_loss_or_duplicates(outputs):
    state = _seed_job(outputs)
    legacy = [_legacy_entry(sequence) for sequence in range(1, 4)]
    state["operation_log"] = [dict(row) for row in legacy]
    job_repository.save_job_state_atomic(JOB_ID, state, output_dir=outputs)
    job_repository.invalidate_cache(JOB_ID)
    assert not operation_log.operation_log_path(JOB_ID).exists()

    loaded = core.load_job_state(JOB_ID)
    assert operation_log.operation_entries(loaded) == legacy
    assert operation_log.read_operation_log(JOB_ID, loaded) == legacy

    operation_log.append_operation(
        loaded, operation="propose",
        permission=operation_log.PERMISSION_WRITE_CANDIDATE,
        source=operation_log.SOURCE_GUI, author="new", job_id=JOB_ID)
    core.save_job_state(JOB_ID, loaded)

    rows = _sidecar_rows()
    assert [row["sequence"] for row in rows] == [1, 2, 3, 4]
    assert rows[3]["author"] == "new"
    merged = operation_log.read_operation_log(JOB_ID, core.load_job_state(JOB_ID))
    assert [row["sequence"] for row in merged] == [1, 2, 3, 4]
    assert len({row["operation_id"] for row in merged}) == 4


def test_legacy_state_longer_than_the_window_is_trimmed_only_after_migration(outputs):
    state = _seed_job(outputs)
    total = operation_log.OPERATION_LOG_RECENT_LIMIT + 6
    state["operation_log"] = [_legacy_entry(seq) for seq in range(1, total + 1)]
    job_repository.save_job_state_atomic(JOB_ID, state, output_dir=outputs)
    job_repository.invalidate_cache(JOB_ID)

    loaded = core.load_job_state(JOB_ID)
    operation_log.append_operation(
        loaded, operation="propose",
        permission=operation_log.PERMISSION_WRITE_CANDIDATE,
        source=operation_log.SOURCE_CLI, author="new", job_id=JOB_ID)
    core.save_job_state(JOB_ID, loaded)

    rows = _sidecar_rows()
    assert [row["sequence"] for row in rows] == list(range(1, total + 2))
    saved = core.load_job_state(JOB_ID)
    assert len(saved["operation_log"]) == operation_log.OPERATION_LOG_RECENT_LIMIT
    merged = operation_log.read_operation_log(JOB_ID, saved)
    assert [row["sequence"] for row in merged] == list(range(1, total + 2))
    assert len({row["operation_id"] for row in merged}) == total + 1


def test_old_version_style_append_is_readable_and_backfilled_without_duplicates(outputs):
    _seed_job(outputs)
    for _ in range(2):
        state = core.load_job_state(JOB_ID)
        operation_log.append_operation(
            state, operation="propose",
            permission=operation_log.PERMISSION_WRITE_CANDIDATE,
            source=operation_log.SOURCE_CLI, author="new", job_id=JOB_ID)
        core.save_job_state(JOB_ID, state)
    assert len(_sidecar_rows()) == 2

    # An older build only knows state["operation_log"] as a list and writes
    # there, bypassing the sidecar.
    saved = core.load_job_state(JOB_ID)
    old_entry = _legacy_entry(len(saved["operation_log"]) + 1)
    old_entry["author"] = "old-build"
    saved["operation_log"].append(old_entry)
    job_repository.save_job_state_atomic(JOB_ID, saved, output_dir=outputs)
    job_repository.invalidate_cache(JOB_ID)

    loaded = core.load_job_state(JOB_ID)
    merged = operation_log.read_operation_log(JOB_ID, loaded)
    assert [row["sequence"] for row in merged] == [1, 2, 3]
    assert len({row["operation_id"] for row in merged}) == 3
    assert merged[-1]["author"] == "old-build"

    operation_log.append_operation(
        loaded, operation="propose",
        permission=operation_log.PERMISSION_WRITE_CANDIDATE,
        source=operation_log.SOURCE_GUI, author="new", job_id=JOB_ID)
    core.save_job_state(JOB_ID, loaded)
    rows = _sidecar_rows()
    assert [row["sequence"] for row in rows] == [1, 2, 3, 4]
    assert len({row["operation_id"] for row in rows}) == 4


def test_torn_and_corrupt_sidecar_lines_are_readable_and_append_stays_separate(outputs):
    _seed_job(outputs)
    sidecar = operation_log.operation_log_path(JOB_ID)
    first = _legacy_entry(1)
    torn = b'{"schema_version": 1, "sequence": 2, "operation": "prop'
    sidecar.write_bytes(
        json.dumps(first, ensure_ascii=False).encode("utf-8") + b"\n"
        + b"\xff\xfe not json\n" + torn)

    loaded = core.load_job_state(JOB_ID)
    loaded["operation_log"] = [dict(first)]
    loaded["operation_log_summary"] = {
        "job_id": JOB_ID, "count": 1, "last_sequence": 1,
        "file": operation_log.OPERATION_LOG_FILE,
    }
    assert operation_log.read_operation_log(JOB_ID, loaded) == [first]

    operation_log.append_operation(
        loaded, operation="propose",
        permission=operation_log.PERMISSION_WRITE_CANDIDATE,
        source=operation_log.SOURCE_GUI, author="after-crash", job_id=JOB_ID)
    core.save_job_state(JOB_ID, loaded)

    rows = operation_log.read_operation_log(JOB_ID, core.load_job_state(JOB_ID))
    assert [row["sequence"] for row in rows] == [1, 2]
    assert rows[1]["author"] == "after-crash"
    raw = sidecar.read_bytes()
    assert torn in raw
    assert raw.endswith(b"\n")


def test_failed_state_write_leaves_no_dangling_or_duplicate_sidecar_record(outputs, monkeypatch):
    state = _seed_job(outputs)
    pair = state["pairs"][0]
    operations.submit_candidates(
        JOB_ID, [_draft(0, pair, "First.")],
        source=operations.SOURCE_GUI, actor="tester")
    assert [row["sequence"] for row in _sidecar_rows()] == [1]

    with monkeypatch.context() as patch:
        def fail(*_args, **_kwargs):
            raise RuntimeError("simulated state write failure")

        patch.setattr(job_repository, "save_job_state_atomic", fail)
        with pytest.raises(RuntimeError, match="simulated state write failure"):
            operations.submit_candidates(
                JOB_ID, [_draft(0, pair, "Failed.")],
                source=operations.SOURCE_GUI, actor="tester")
        assert [row["sequence"] for row in _sidecar_rows()] == [1]
        assert len(core.load_job_state(JOB_ID)["operation_log"]) == 1

    retried = operations.submit_candidates(
        JOB_ID, [_draft(0, pair, "Failed.")],
        source=operations.SOURCE_GUI, actor="tester")
    assert retried["created"]
    rows = _sidecar_rows()
    assert [row["sequence"] for row in rows] == [1, 2]
    assert len({row["operation_id"] for row in rows}) == 2
    saved = core.load_job_state(JOB_ID)
    assert [row["sequence"] for row in saved["operation_log"]] == [1, 2]


def test_deleting_a_task_removes_its_operation_sidecar(outputs):
    _seed_job(outputs)
    state = core.load_job_state(JOB_ID)
    operation_log.append_operation(
        state, operation="propose",
        permission=operation_log.PERMISSION_WRITE_CANDIDATE,
        source=operation_log.SOURCE_CLI, author="tester", job_id=JOB_ID)
    core.save_job_state(JOB_ID, state)
    sidecar = operation_log.operation_log_path(JOB_ID)
    assert sidecar.is_file()
    assert core.delete_job(JOB_ID) is True
    assert not sidecar.exists()
    assert not (outputs / JOB_ID).exists()


def test_legacy_import_copies_the_operation_sidecar(outputs, tmp_path):
    _seed_job(outputs)
    state = core.load_job_state(JOB_ID)
    operation_log.append_operation(
        state, operation="propose",
        permission=operation_log.PERMISSION_WRITE_CANDIDATE,
        source=operation_log.SOURCE_CLI, author="tester", job_id=JOB_ID)
    core.save_job_state(JOB_ID, state)
    sidecar = operation_log.operation_log_path(JOB_ID)
    sidecar.write_bytes(sidecar.read_bytes() + b'{"sequence": 99, "torn"')

    from folith.desktop import legacy_import

    destination = tmp_path / "desktop"
    report = legacy_import.import_legacy_data(outputs, destination)
    assert report.ok, report.error
    copied = destination / JOB_ID / legacy_import.OPERATION_LOG_FILE
    assert copied.is_file()
    assert copied.read_bytes() == sidecar.read_bytes()
    assert operation_log.read_operation_log(JOB_ID, output_dir=destination)


def test_backup_export_includes_the_operation_sidecar(outputs, tmp_path, monkeypatch):
    _seed_job(outputs)
    state = core.load_job_state(JOB_ID)
    operation_log.append_operation(
        state, operation="propose",
        permission=operation_log.PERMISSION_WRITE_CANDIDATE,
        source=operation_log.SOURCE_CLI, author="tester", job_id=JOB_ID)
    core.save_job_state(JOB_ID, state)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(outputs))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(outputs))

    from folith.qt import support

    result = support.export_all_data(tmp_path / "backup.zip")
    with zipfile.ZipFile(result["path"]) as archive:
        names = set(archive.namelist())
        member = f"Folith-data/{JOB_ID}/operation_log.jsonl"
        assert member in names
        rows = [json.loads(line) for line in
                archive.read(member).decode("utf-8").splitlines() if line.strip()]
        assert [row["sequence"] for row in rows] == [1]
