"""#943: role events feed the StageBar step hints and ActivityPanel, read-only."""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

import pytest

from folith import role_events

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "role_events" / "synthetic_task.json"


def _tree(root: Path) -> dict[str, tuple[str, str]]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            result[str(path.relative_to(root))] = ("dir", "")
        else:
            result[str(path.relative_to(root))] = (
                hashlib.sha256(path.read_bytes()).hexdigest(),
                f"{path.stat().st_size}:{path.stat().st_mtime_ns}",
            )
    return result


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _materialize(root: Path, *, job_id: str = "job-943", state=None,
                 journal=(), runtime_state=None, runtime_events=(),
                 delivery_manifest=None) -> Path:
    job = root / job_id
    job.mkdir(parents=True, exist_ok=True)
    _write(job / "state.json", state if isinstance(state, dict) else {})
    _write(job / "state_journal.jsonl",
           "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in journal))
    if runtime_state is not None:
        _write(job / "runtime_state.json", runtime_state)
    _write(job / "runtime_events.jsonl",
           "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in runtime_events))
    if delivery_manifest is not None:
        _write(job / "delivery_snapshots" / "v1" / "snapshot_manifest.json",
               delivery_manifest)
    return job


def _fixture_job(tmp_path: Path) -> tuple[Path, dict]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    job = _materialize(
        tmp_path, job_id=data["job_id"], state=data["state"],
        journal=data["journal"], runtime_state=data["runtime_state"],
        runtime_events=data["runtime_events"],
        delivery_manifest=data["delivery_manifest"])
    return job, data


def test_role_event_definition_and_missing_fields_are_not_fabricated(tmp_path):
    job = _materialize(
        tmp_path, job_id="job-minimal",
        state={"p2_done": True},
        journal=[{
            "schema": 2, "mutation": "translation_batch_committed",
            "seq": 1, "ts": "2026-12-16T08:00:00+00:00",
            "batch": 2, "segment_ids": [5, 6],
        }],
        runtime_state={
            "status": "running", "operation_id": "translation_generation",
            "attempt": 1,
        },
    )
    before = _tree(tmp_path)
    first = role_events.load_role_events("job-minimal", output_dir=tmp_path)
    second = role_events.load_role_events("job-minimal", output_dir=tmp_path)
    assert first == second
    assert _tree(tmp_path) == before, "read path must not create or modify files"
    assert len(first) == 2
    translator = next(event for event in first if event.operation == "translation_batch")
    assert translator.role == "translator"
    assert translator.stage == "translate"
    assert translator.batch == 2
    assert translator.segment_ids == (5, 6)
    assert translator.status == "completed"
    assert translator.attempt is None
    assert translator.section_id is None
    assert translator.reason is None
    assert translator.call_id is None
    assert translator.handoff_from is None and translator.handoff_to is None
    # A real artifact path is only reported when the file exists.
    assert translator.artifacts[0]["kind"] == "journal_record"
    assert translator.artifacts[0]["path"] == str(job / "state_journal.jsonl")
    snapshot = next(event for event in first if event.operation == "translation_generation")
    assert snapshot.status == "running"
    assert snapshot.role == "translator"
    assert snapshot.stage == "translate"
    assert snapshot.timestamp is None, "do not fill a missing timestamp with now()"
    assert snapshot.artifacts == ()
    as_dict = translator.as_dict()
    assert set(as_dict) == {
        "event_id", "job_id", "attempt", "operation", "role", "stage",
        "section_id", "batch", "segment_ids", "status", "reason", "artifacts",
        "handoff_from", "handoff_to", "timestamp", "call_id",
    }
    assert as_dict["segment_ids"] == [5, 6]


def test_interleaved_batches_and_single_batch_retry_keep_scope_and_order(tmp_path):
    job = _materialize(
        tmp_path, job_id="job-interleaved",
        state={"p2_done": False},
        journal=[
            {"schema": 2, "mutation": "translation_batch_committed", "seq": 1,
             "ts": "2026-12-16T08:00:00+00:00", "batch": 0, "segment_ids": [0, 1],
             "attempt": 1},
            {"schema": 2, "mutation": "translation_batch_committed", "seq": 2,
             "ts": "2026-12-16T08:00:10+00:00", "batch": 1, "segment_ids": [2, 3],
             "attempt": 1},
            {"schema": 2, "mutation": "translation_batch_committed", "seq": 3,
             "ts": "2026-12-16T08:00:20+00:00", "batch": 0, "segment_ids": [0, 1],
             "attempt": 1},
        ],
        runtime_state={"status": "idle"},
    )
    events = role_events.load_role_events("job-interleaved", output_dir=tmp_path)
    assert [(e.batch, e.segment_ids, e.status) for e in events] == [
        (0, (0, 1), "completed"),
        (1, (2, 3), "completed"),
        (0, (0, 1), "completed"),
    ]
    assert len({e.event_id for e in events}) == 3
    assert all(e.artifacts[0]["path"] == str(job / "state_journal.jsonl") for e in events)
    # Rereading does not double-count linked calls or duplicate events.
    assert role_events.call_counts(events) == role_events.call_counts(
        role_events.load_role_events("job-interleaved", output_dir=tmp_path))
    summary = role_events.stage_role_summary(events, runtime={"status": "idle"})
    assert summary["steps"]["translate"]["batch"] == 0
    assert summary["steps"]["translate"]["artifact"]["path"] == str(
        job / "state_journal.jsonl")
    assert summary["active_roles"] == []


def test_handoffs_artifacts_and_call_ids_are_linked(tmp_path):
    job, _data = _fixture_job(tmp_path)
    events = role_events.load_role_events("synthetic-role-task-001", output_dir=tmp_path)
    by_role = {}
    for event in events:
        by_role.setdefault(event.role, []).append(event)
    translator = next(e for e in by_role["translator"] if e.operation == "translation_batch")
    repairer = by_role["repairer"][0]
    reviewer = by_role["reviewer"][0]
    human = by_role["human"][0]
    deliverer = by_role["deliverer"][0]
    assert translator.handoff_to == "repairer"
    assert repairer.handoff_from == "translator" and repairer.handoff_to == "reviewer"
    assert reviewer.handoff_from == "repairer" and reviewer.handoff_to is None
    assert reviewer.call_id == "review-call-001"
    assert role_events.call_counts(events) == {"reviewer": 1, "translator": 1}
    assert translator.artifacts[0]["path"] == str(job / "state_journal.jsonl")
    assert human.artifacts[0]["path"] == str(job / "state.json")
    assert deliverer.artifacts[0]["path"] == str(
        job / "delivery_snapshots" / "v1" / "snapshot_manifest.json")
    assert deliverer.operation == "delivery_snapshot"
    rows = role_events.role_activity_rows(events)
    reviewer_row = next(row for row in rows if row.get("call_id") == "review-call-001")
    assert "交接：来自 修复" in reviewer_row["detail"]
    assert str(job / "state_journal.jsonl") in reviewer_row["detail"]
    assert any(row["role"] == "human" and row["operation"] == "finding_resolved"
               for row in rows)


def test_active_roles_show_only_the_actually_running_workstation(tmp_path):
    _materialize(
        tmp_path, job_id="job-active",
        state={"p2_done": True},
        journal=[{
            "schema": 2, "mutation": "translation_batch_committed", "seq": 1,
            "ts": "2026-12-16T08:00:00+00:00", "batch": 0, "segment_ids": [0],
            "extend": {"review_evidence": [{
                "batch": 0, "phase": "semantic_review", "decision": "completed",
                "segment_ids": [0], "review_event_id": "review-call-002",
                "completion_receipt": {"status": "completed"}}]},
        }],
    )
    events = role_events.load_role_events("job-active", output_dir=tmp_path)
    translating = role_events.stage_role_summary(
        events, runtime={"status": "running",
                         "operation_id": "translation_generation", "attempt": 2})
    assert [item["role"] for item in translating["active_roles"]] == ["translator"]
    assert translating["steps"]["translate"]["active"] is True
    assert translating["steps"]["review"]["active"] is False
    reviewing = role_events.stage_role_summary(
        events, runtime={"status": "running",
                         "operation_id": "translation_review", "attempt": 2})
    assert [item["role"] for item in reviewing["active_roles"]] == ["reviewer"]
    assert reviewing["steps"]["translate"]["active"] is False
    assert reviewing["steps"]["review"]["active"] is True
    paused = role_events.stage_role_summary(
        events, runtime={"status": "paused",
                         "operation_id": "translation_review", "attempt": 2})
    assert paused["active_roles"] == []
    assert paused["steps"]["review"]["active"] is False


def test_pause_cancel_and_failure_carry_role_reason_and_attempt(tmp_path):
    cases = [
        ("paused", "paused", "translation_review", "semantic_review",
         "privacy blocked", "reviewer", "review"),
        ("cancelled", "cancelled", "translation_generation", "translation_generation",
         "user cancelled", "translator", "translate"),
        ("failed", "failed", "repair", "repair",
         "repair boom", "repairer", "review"),
    ]
    for index, (name, status, op, phase, reason, role, stage) in enumerate(cases):
        _materialize(
            tmp_path, job_id=f"job-{name}",
            state={},
            runtime_state={
                "status": status, "operation_id": op, "phase": phase,
                "attempt": 2, "error": reason,
                "updated_at": f"2026-12-16T08:0{index}:00+00:00",
            },
            runtime_events=[{
                "event": {"paused": "interrupted", "cancelled": "job_cancelled",
                          "failed": "job_failed"}[name],
                "timestamp": f"2026-12-16T08:0{index}:01+00:00",
                "metadata": {"attempt": 2, "reason": reason},
            }],
        )
        events = role_events.load_role_events(f"job-{name}", output_dir=tmp_path)
        stop = [e for e in events if e.status == status]
        assert len(stop) == 1, (name, events)
        event = stop[0]
        assert event.role == role and event.stage == stage
        assert event.reason == reason
        assert event.attempt == 2
        assert event.timestamp is not None
        assert role_events.active_roles(
            {"status": status, "operation_id": op, "attempt": 2}) == []
        summary = role_events.stage_role_summary(
            events, runtime={"status": status, "operation_id": op, "attempt": 2})
        assert summary["active_roles"] == []
        assert summary["steps"][stage]["role"] == role
        rows = role_events.role_activity_rows(events)
        assert any(reason in row["label"] or reason in row["detail"] for row in rows)


def test_restart_keeps_previous_attempt_events_separate(tmp_path):
    _materialize(
        tmp_path, job_id="job-restart",
        state={},
        runtime_state={
            "status": "running", "operation_id": "translation_generation",
            "attempt": 3, "updated_at": "2026-12-16T08:10:00+00:00",
        },
        runtime_events=[
            {"event": "job_failed", "timestamp": "2026-12-16T08:00:00+00:00",
             "metadata": {"attempt": 2, "operation_id": "translation_generation",
                          "reason": "first attempt failed"}},
            {"event": "pipeline_resumed", "timestamp": "2026-12-16T08:09:00+00:00",
             "metadata": {"attempt": 3, "operation_id": "translation_generation"}},
        ],
    )
    events = role_events.load_role_events("job-restart", output_dir=tmp_path)
    failed = next(event for event in events if event.status == "failed")
    assert failed.attempt == 2 and failed.reason == "first attempt failed"
    running = next(event for event in events if event.status == "running")
    assert running.attempt == 3 and running.role == "translator"
    assert len([event for event in events if event.status == "running"]) == 1


def test_old_task_without_history_does_not_invent_events(tmp_path):
    _materialize(
        tmp_path, job_id="job-old",
        state={"p1_done": True, "p2_done": True, "paras": ["s"],
               "pairs": [{"source": "s", "target": "t"}]},
    )
    before = _tree(tmp_path)
    assert role_events.load_role_events("job-old", output_dir=tmp_path) == ()
    assert _tree(tmp_path) == before
    summary = role_events.stage_role_summary((), runtime={"status": "idle"})
    assert all(summary["steps"][step]["role"] is None for step in role_events.STAGES)


def test_large_snapshot_projection_is_bounded_and_does_not_walk_pairs(tmp_path):
    class _ExplodingPairs(list):
        def __iter__(self):
            raise AssertionError("role events must not scan every translated segment")

    state = {"p1_done": True, "p2_done": True,
             "paras": _ExplodingPairs(), "pairs": _ExplodingPairs(),
             "human_actions": [], "delivery_snapshots": []}
    started = time.perf_counter()
    events = role_events.load_role_events("job-large", state=state,
                                          output_dir=tmp_path)
    elapsed = time.perf_counter() - started
    assert events == ()
    assert elapsed < 1.0


def test_ten_thousand_segment_history_projects_within_half_a_second(tmp_path):
    records = []
    start = 0
    base, extra = divmod(10_000, 128)
    for batch in range(128):
        end = start + base + (1 if batch < extra else 0)
        ids = list(range(start, end))
        start = end
        records.append({
            "schema": 2, "mutation": "translation_batch_committed",
            "seq": batch + 1,
            "ts": f"2026-12-16T07:{batch // 60:02d}:{batch % 60:02d}+00:00",
            "batch": batch, "offset": ids[0] if ids else 0,
            "segment_ids": ids, "attempt": 1,
        })
    _materialize(tmp_path, job_id="job-10k-history",
                 state={"p2_done": False}, journal=records,
                 runtime_state={"status": "idle"})
    started = time.perf_counter()
    events = role_events.load_role_events(
        "job-10k-history", output_dir=tmp_path)
    elapsed = time.perf_counter() - started
    assert len(events) == 128
    assert events[-1].batch == 127
    assert events[-1].segment_ids[-1] == 9999
    assert elapsed < 0.5


def test_pipeline_and_agent_audit_rows_are_not_mislabeled_as_human(tmp_path):
    state = {"human_actions": [
        {"finding_id": "segment-mutation:0,1", "action": "translation_batch",
         "note": "pipeline wrote translation", "actor": "pipeline",
         "timestamp": "2026-12-16T08:00:00+00:00"},
        {"finding_id": "candidate:cand-1", "action": "candidate_proposed",
         "note": "agent proposal", "actor": "agent:claude-code",
         "timestamp": "2026-12-16T08:00:01+00:00"},
        {"finding_id": "f-002", "action": "finding_resolved",
         "note": "人工确认合成术语", "actor": "user",
         "timestamp": "2026-12-16T08:00:02+00:00"},
    ]}
    events = role_events.recover_role_events(
        "job-audit", state=state, journal_records=[], runtime_state={},
        runtime_events=[], job_dir=tmp_path)
    assert [event.operation for event in events] == ["finding_resolved"]
    assert events[0].role == "human" and events[0].stage == "review"


def test_runtime_event_ids_stay_stable_when_the_log_tail_rotates(tmp_path):
    events = [
        {"event": "job_failed", "timestamp": f"2026-12-16T08:00:0{i}+00:00",
         "metadata": {"attempt": i + 1, "reason": f"failure {i}"}}
        for i in range(5)
    ]
    _materialize(tmp_path, job_id="job-rotate", state={}, runtime_events=events)
    before = role_events.load_role_events(
        "job-rotate", output_dir=tmp_path, max_runtime_events=10)
    last_id = next(event.event_id for event in before
                   if event.timestamp == "2026-12-16T08:00:04+00:00")
    _materialize(tmp_path, job_id="job-rotate", state={},
                 runtime_events=events[-2:])
    after = role_events.load_role_events(
        "job-rotate", output_dir=tmp_path, max_runtime_events=10)
    rotated = next(event for event in after
                   if event.timestamp == "2026-12-16T08:00:04+00:00")
    assert rotated.event_id == last_id


def test_role_event_reads_use_the_shared_storage_helpers(tmp_path, monkeypatch):
    from folith.storage import atomic_file

    _fixture_job(tmp_path)
    calls = {"read": 0, "tail": 0, "stat": 0}
    original_read = atomic_file.read_shared_bytes
    original_tail = atomic_file.shared_binary_reader
    original_stat = atomic_file.stat_shared

    def read_bytes(path):
        calls["read"] += 1
        return original_read(path)

    def binary_reader(path):
        calls["tail"] += 1
        return original_tail(path)

    def stat(path):
        calls["stat"] += 1
        return original_stat(path)

    monkeypatch.setattr(atomic_file, "read_shared_bytes", read_bytes)
    monkeypatch.setattr(atomic_file, "shared_binary_reader", binary_reader)
    monkeypatch.setattr(atomic_file, "stat_shared", stat)
    role_events.load_role_events("synthetic-role-task-001", output_dir=tmp_path)
    role_events.activity_signature("synthetic-role-task-001", output_dir=tmp_path)
    assert calls["read"] >= 2 and calls["tail"] >= 2 and calls["stat"] >= 4


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_stagebar_renders_role_events_and_real_artifact_entry(tmp_path, qapp):
    from folith.qt import stage
    from folith.qt.stagebar import StageBar

    job, _data = _fixture_job(tmp_path)
    events = role_events.load_role_events("synthetic-role-task-001", output_dir=tmp_path)
    runtime = {"status": "running", "operation_id": "translation_generation",
               "attempt": 2}
    state = {"p2_done": True}
    view = stage.stage_view(
        started=True, runtime=runtime, state=state,
        review={"readiness": {"required": True, "ready": True, "status": "current"},
                "progress": {"failed": 0, "stale": 0, "blocking": 0,
                             "missing": 0, "skipped": 0}},
        delivery={"can_deliver": True, "snapshot": {}},
        role_events=events)
    assert view["role_steps"]["translate"]["role_label"] == "翻译"
    assert view["role_steps"]["translate"]["status_label"] == "运行中"
    assert view["role_steps"]["translate"]["artifact_path"] == str(
        job / "state_journal.jsonl")
    assert view["role_steps"]["review"]["role_label"] == "人工"
    assert view["role_steps"]["review"]["artifact_path"] == str(
        job / "state.json")
    assert view["role_steps"]["deliver"]["role_label"] == "交付"
    assert view["role_steps"]["deliver"]["artifact_path"] == str(
        job / "delivery_snapshots" / "v1" / "snapshot_manifest.json")
    assert [item["role"] for item in view["active_roles"]] == ["translator"]

    bar = StageBar()
    bar.set_stages(view)
    translate = bar.steps["translate"]
    assert translate.role() == "翻译" and translate.role_active() is True
    assert translate.artifact() == str(job / "state_journal.jsonl")
    assert str(job / "state_journal.jsonl") in translate.toolTip()
    assert "运行中" in translate.toolTip()
    assert str(job / "state_journal.jsonl") in translate.accessibleDescription()
    review = bar.steps["review"]
    assert review.role() == "人工" and review.role_active() is False
    assert str(job / "state.json") in review.toolTip()
    assert bar.active_roles()[0]["role"] == "translator"
    seen: list[str] = []
    bar.pageRequested.connect(seen.append)
    translate.click()
    assert seen == ["translate"]
    opened: list[str] = []
    bar.artifactRequested.connect(opened.append)
    translate.artifactRequested.emit(translate.artifact())
    assert opened == [str(job / "state_journal.jsonl")]
    bar.deleteLater()


def test_activity_panel_and_workbench_models_expose_role_rows(tmp_path, monkeypatch, qapp):
    import core
    from folith.qt import adapter
    from folith.qt.activity_panel import ActivityPanel
    from PySide6.QtCore import Qt

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job, data = _fixture_job(tmp_path)
    state = data["state"]
    before = _tree(tmp_path)
    rows = adapter.activity_events(data["job_id"], state=state)
    assert _tree(tmp_path) == before, "activity read path must stay read-only"
    role_rows = [row for row in rows if row.get("role")]
    assert {row["role"] for row in role_rows} >= {
        "translator", "repairer", "reviewer", "human", "deliverer"}
    review_row = next(row for row in role_rows
                      if row.get("call_id") == "review-call-001")
    assert review_row["artifacts"][0]["path"] == str(job / "state_journal.jsonl")
    assert str(job / "state_journal.jsonl") in review_row["detail"]
    panel = ActivityPanel()
    panel.set_rows(rows, signature="s")
    assert panel.rows() == rows
    tooltip = "\n".join(panel.list.item(i).toolTip() for i in range(panel.list.count()))
    assert str(job / "state_journal.jsonl") in tooltip
    assert str(job / "delivery_snapshots" / "v1" / "snapshot_manifest.json") in tooltip
    opened: list[str] = []
    panel.artifactRequested.connect(opened.append)
    artifact_items = [
        panel.list.item(i) for i in range(panel.list.count())
        if (panel.list.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("artifacts")
    ]
    assert artifact_items
    panel.list.itemDoubleClicked.emit(artifact_items[0])
    assert opened and Path(opened[0]).is_file()
    panel.deleteLater()

    models = adapter.workbench_models(data["job_id"], state, rows=[])
    assert models["role_events"]
    assert any(row.get("role") == "reviewer" for row in models["activity"])
    first_signature = adapter.activity_signature(data["job_id"])
    journal_path = job / "state_journal.jsonl"
    journal_path.write_text(journal_path.read_text(encoding="utf-8") + "\n",
                            encoding="utf-8")
    assert adapter.activity_signature(data["job_id"]) != first_signature


def test_two_views_are_consistent_for_the_synthetic_sample(tmp_path, qapp):
    from folith.qt import stage
    from folith.qt.stagebar import StageBar

    job, _data = _fixture_job(tmp_path)
    events = role_events.load_role_events("synthetic-role-task-001", output_dir=tmp_path)
    runtime = {"status": "running", "operation_id": "translation_generation",
               "attempt": 2}
    view = stage.stage_view(
        started=True, runtime=runtime, state={"p2_done": True},
        review={}, delivery={}, role_events=events)
    bar = StageBar()
    bar.set_stages(view)
    rows = role_events.role_activity_rows(events)
    activity_artifacts = {
        artifact.get("path") for row in rows for artifact in row.get("artifacts") or []
        if artifact.get("path")
    }
    for step in ("translate", "review", "deliver"):
        artifact_path = view["role_steps"][step]["artifact_path"]
        assert artifact_path and Path(artifact_path).is_file()
        assert artifact_path in activity_artifacts
        assert bar.steps[step].artifact() == artifact_path
    assert {item["role"] for item in bar.active_roles()} == {
        item["role"] for item in view["active_roles"]}
    assert bar.steps["translate"].role_active() is True
    assert bar.steps["review"].role_active() is False
    bar.deleteLater()


def test_missing_artifacts_do_not_become_fake_stage_or_panel_entries(tmp_path, qapp):
    from folith.qt import stage
    from folith.qt.stagebar import StageBar

    job_dir = tmp_path / "missing-job"
    events = role_events.recover_role_events(
        "missing-job",
        state={"human_actions": [{
            "action": "finding_resolved", "finding_id": "f-1", "actor": "user",
            "timestamp": "2026-12-16T08:00:00+00:00"}]},
        journal_records=[{
            "schema": 2, "mutation": "translation_batch_committed", "seq": 1,
            "ts": "2026-12-16T08:00:01+00:00", "batch": 0,
            "segment_ids": [0]}],
        runtime_state={"status": "idle"}, runtime_events=[],
        job_dir=job_dir)
    assert all("path" not in artifact
               for event in events for artifact in event.artifacts)
    view = stage.stage_view(
        started=True, runtime={"status": "idle"}, state={"p2_done": True},
        review={}, delivery={}, role_events=events)
    assert all(not info["artifact_path"]
               for info in view["role_steps"].values())
    bar = StageBar()
    bar.set_stages(view)
    assert bar.steps["translate"].artifact() == ""
    bar.deleteLater()


def test_mid_run_single_batch_retry_keeps_active_role_and_real_artifact(tmp_path):
    job = _materialize(
        tmp_path, job_id="job-retry-active",
        state={"p2_done": False},
        journal=[{
            "schema": 2, "mutation": "translation_batch_committed", "seq": 1,
            "ts": "2026-12-16T08:00:00+00:00", "batch": 0,
            "segment_ids": [0, 1], "attempt": 1}],
        runtime_state={
            "status": "running", "operation_id": "translation_retry",
            "phase": "retry", "attempt": 2,
            "updated_at": "2026-12-16T08:00:05+00:00",
            "stage_progress": {"segment_ids": [0, 1]}},
        runtime_events=[{
            "event": "translation_retry",
            "timestamp": "2026-12-16T08:00:05+00:00",
            "stage": "translation", "operation": "translation_retry",
            "message": "翻译请求未完成，正在重试（第 2/3 次尝试）",
            "metadata": {"attempt": 2}, "visibility": "user",
            "category": "external_wait"}],
    )
    events = role_events.load_role_events("job-retry-active", output_dir=tmp_path)
    summary = role_events.stage_role_summary(
        events, runtime={
            "status": "running", "operation_id": "translation_retry",
            "phase": "retry", "attempt": 2},
        state={"p2_done": False})
    assert [item["role"] for item in summary["active_roles"]] == ["translator"]
    translate = summary["steps"]["translate"]
    assert translate["active"] is True and translate["attempt"] == 2
    assert translate["artifact"]["path"] == str(job / "state_journal.jsonl")


def test_structured_error_dict_reason_is_recovered_for_failure_and_privacy_pause(tmp_path):
    _materialize(
        tmp_path, job_id="job-error-dict",
        state={},
        runtime_state={
            "status": "failed", "operation_id": "repair", "phase": "repair",
            "attempt": 2, "updated_at": "2026-12-16T08:00:01+00:00",
            "error": {
                "type": "RuntimeError", "message": "repair boom",
                "stage": "repair", "operation": "repair",
                "connection": "synthetic", "timestamp": "2026-12-16T08:00:01+00:00",
                "technical_log": "runtime_technical.log",
            },
        },
        runtime_events=[{
            "event": "job_failed", "timestamp": "2026-12-16T08:00:01+00:00",
            "stage": "repair", "operation": "repair",
            "message": "步骤失败：repair boom", "visibility": "user",
            "category": "error",
        }],
    )
    events = role_events.load_role_events("job-error-dict", output_dir=tmp_path)
    failed = next(event for event in events if event.status == "failed")
    assert failed.role == "repairer"
    assert failed.reason == "repair boom"

    _materialize(
        tmp_path, job_id="job-privacy-pause",
        state={},
        runtime_state={
            "status": "paused", "operation_id": "translation_generation",
            "phase": "paused", "attempt": 1,
            "updated_at": "2026-12-16T08:00:02+00:00",
            "error": {
                "type": "PrivacyModeBlockedError", "message": "privacy blocked",
                "stage": "translation", "operation": "translation_generation",
                "connection": "synthetic", "timestamp": "2026-12-16T08:00:02+00:00",
            },
        },
        runtime_events=[{
            "event": "job_paused_privacy_mode",
            "timestamp": "2026-12-16T08:00:02+00:00",
            "stage": "translation", "operation": "translation_generation",
            "message": "privacy blocked", "visibility": "user",
            "category": "lifecycle",
        }],
    )
    paused_events = role_events.load_role_events(
        "job-privacy-pause", output_dir=tmp_path)
    paused = [event for event in paused_events if event.status == "paused"]
    assert len(paused) == 1
    assert paused[0].reason == "privacy blocked"
    assert paused[0].role == "translator"


def test_real_pause_continue_and_exit_lifecycle_events_are_recovered(tmp_path):
    records = [
        ("job_paused", "2026-12-16T08:00:01+00:00"),
        ("job_continued", "2026-12-16T08:00:02+00:00"),
        ("continue_requested", "2026-12-16T08:00:03+00:00"),
        ("job_paused_privacy_mode", "2026-12-16T08:00:04+00:00"),
        ("job_stopped_for_exit", "2026-12-16T08:00:05+00:00"),
    ]
    _materialize(
        tmp_path, job_id="job-real-lifecycle",
        state={},
        runtime_state={
            "status": "interrupted", "operation_id": "translation_generation",
            "phase": "interrupted", "attempt": 1,
            "updated_at": "2026-12-16T08:00:05+00:00",
        },
        runtime_events=[{
            "event": name, "timestamp": stamp,
            "stage": "translation", "operation": "translation_generation",
            "message": name, "visibility": "user", "category": "lifecycle",
        } for name, stamp in records],
    )
    events = role_events.load_role_events(
        "job-real-lifecycle", output_dir=tmp_path)
    paused = [event for event in events if event.status == "paused"]
    running = [event for event in events if event.status == "running"]
    interrupted = [event for event in events if event.status == "interrupted"]
    assert {event.timestamp for event in paused} == {
        "2026-12-16T08:00:01+00:00", "2026-12-16T08:00:04+00:00"}
    assert {event.timestamp for event in running} == {
        "2026-12-16T08:00:02+00:00", "2026-12-16T08:00:03+00:00"}
    assert interrupted and all(event.role == "translator" for event in interrupted)


@pytest.mark.parametrize("status", ["queued", "starting", "resume_requested"])
def test_pre_execution_statuses_have_no_active_workstation(tmp_path, status):
    assert role_events.active_roles({
        "status": status, "operation_id": "translation_generation"}) == []
    events = role_events.recover_role_events(
        f"job-{status}", state={},
        runtime_state={
            "status": status, "operation_id": "translation_generation",
            "attempt": 1, "updated_at": "2026-12-16T08:00:00+00:00",
        },
        job_dir=tmp_path)
    summary = role_events.stage_role_summary(
        events, runtime={"status": status,
                         "operation_id": "translation_generation"})
    assert summary["active_roles"] == []
    snapshot = next(event for event in events if event.status == status)
    assert snapshot.role is None and snapshot.stage is None


@pytest.mark.parametrize("language", ["en", "es", "fr", "de", "ru", "ar"])
def test_activity_panel_role_rows_are_localized(tmp_path, qapp, language):
    from folith.qt import i18n
    from folith.qt.activity_panel import ActivityPanel

    _fixture_job(tmp_path)
    rows = role_events.role_activity_rows(
        role_events.load_role_events("synthetic-role-task-001", output_dir=tmp_path))
    i18n.set_language(language)
    try:
        panel = ActivityPanel()
        panel.set_rows(rows, signature="s")
        texts = panel.texts()
        tooltips = [
            panel.list.item(index).toolTip()
            for index in range(panel.list.count())
        ]
        visible = texts + tooltips
        assert visible
        assert all(not re.search(r"[\u4e00-\u9fff]", text) for text in visible)
        joined = "\n".join(visible)
        assert str(tmp_path / "synthetic-role-task-001" / "state_journal.jsonl") in joined
        panel.deleteLater()
    finally:
        i18n.set_language("zh-CN")
        i18n._catalog.cache_clear()


def test_continue_history_survives_when_current_snapshot_is_running(tmp_path):
    records = [
        ("job_paused", "2026-12-16T08:00:01+00:00"),
        ("job_continued", "2026-12-16T08:00:02+00:00"),
        ("continue_requested", "2026-12-16T08:00:03+00:00"),
    ]
    _materialize(
        tmp_path, job_id="job-continue-history",
        state={},
        runtime_state={
            "status": "running", "operation_id": "translation_generation",
            "phase": "translation_generation", "attempt": 1,
            "updated_at": "2026-12-16T08:00:03+00:00",
        },
        runtime_events=[{
            "event": name, "timestamp": stamp,
            "stage": "translation", "operation": "translation_generation",
            "message": name, "visibility": "user", "category": "lifecycle",
        } for name, stamp in records],
    )
    events = role_events.load_role_events(
        "job-continue-history", output_dir=tmp_path)
    paused = [event for event in events if event.status == "paused"]
    running = [event for event in events if event.status == "running"]
    assert {event.timestamp for event in paused} == {
        "2026-12-16T08:00:01+00:00"}
    assert {event.timestamp for event in running} == {
        "2026-12-16T08:00:02+00:00", "2026-12-16T08:00:03+00:00"}
    assert len(running) == 2


def test_repeated_pause_history_survives_when_current_snapshot_is_paused(tmp_path):
    records = [
        ("job_paused", "2026-12-16T08:00:01+00:00"),
        ("job_continued", "2026-12-16T08:00:02+00:00"),
        ("job_paused_privacy_mode", "2026-12-16T08:00:03+00:00"),
    ]
    _materialize(
        tmp_path, job_id="job-repeated-pause",
        state={},
        runtime_state={
            "status": "paused", "operation_id": "translation_generation",
            "phase": "paused", "attempt": 2,
            "updated_at": "2026-12-16T08:00:03+00:00",
            "error": {
                "type": "PrivacyModeBlockedError", "message": "privacy blocked",
                "stage": "translation", "operation": "translation_generation",
            },
        },
        runtime_events=[{
            "event": name, "timestamp": stamp,
            "stage": "translation", "operation": "translation_generation",
            "message": name, "visibility": "user", "category": "lifecycle",
        } for name, stamp in records],
    )
    events = role_events.load_role_events(
        "job-repeated-pause", output_dir=tmp_path)
    paused = [event for event in events if event.status == "paused"]
    running = [event for event in events if event.status == "running"]
    assert {event.timestamp for event in paused} == {
        "2026-12-16T08:00:01+00:00", "2026-12-16T08:00:03+00:00"}
    assert len(paused) == 2
    assert any(event.reason == "privacy blocked" for event in paused)
    assert {event.timestamp for event in running} == {
        "2026-12-16T08:00:02+00:00"}
