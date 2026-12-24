"""OC-286 / #945 step 1: pure StudioSnapshot projection (no Qt painting)."""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from folith.qt.studios import projection as studio

ROOT = Path(__file__).resolve().parent.parent


def _state(**overrides):
    state = {
        "pipeline_config": {
            "translation_concurrency": 4,
            "enable_review": False,
            "max_review_in_flight": 2,
        },
        "batch_plan": {"concurrency": 4, "batch_size": 2, "batch_count": 2},
        "pairs": [
            {"source": f"source {index}", "target": f"target {index}"}
            for index in range(4)
        ],
        "paras": [f"source {index}" for index in range(4)],
        "document_profile": {"sections": [
            {"section_id": "ch1", "start_segment": 0, "end_segment": 1,
             "topic": "Chapter 1"},
            {"section_id": "ch2", "start_segment": 2, "end_segment": 3,
             "topic": "Chapter 2"},
        ]},
    }
    state.update(overrides)
    return state


def _runtime(status="running", stage="translation", in_flight=(1, 2, 3, 4),
             **overrides):
    runtime = {
        "status": status,
        "stage": stage,
        "stage_progress": {
            "completed": 2,
            "total": 4,
            "unit": "批次",
            "in_flight": list(in_flight),
        },
    }
    runtime.update(overrides)
    return runtime


def test_projection_imports_without_pyside_and_creates_no_widgets():
    script = r"""
import builtins, sys
real_import = builtins.__import__
def blocked(name, *args, **kwargs):
    if name == "PySide6" or name.startswith("PySide6."):
        raise ImportError("PySide6 deliberately unavailable")
    return real_import(name, *args, **kwargs)
builtins.__import__ = blocked
from folith.qt.studios.projection import build_studio_snapshot
snapshot = build_studio_snapshot({}, {"status": "idle"})
assert snapshot.translator_seat_count == 1
assert "PySide6" not in sys.modules
print("ok")
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=str(ROOT), env=env,
        capture_output=True, text=True, encoding="utf-8", check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.strip() == "ok"


@pytest.mark.parametrize("concurrency,seats,overflow,working,active", [
    (1, 1, 0, 1, (1,)),
    (4, 4, 0, 4, (1, 2, 3, 4)),
    (8, 6, 2, 6, (1, 2, 3, 4, 5, 6, 7, 8)),
])
def test_translator_seats_map_concurrency_and_overflow(
        concurrency, seats, overflow, working, active):
    state = _state(
        pipeline_config={"translation_concurrency": concurrency,
                         "enable_review": False},
        batch_plan={"concurrency": concurrency, "batch_size": 2,
                    "batch_count": concurrency},
    )
    runtime = _runtime(in_flight=active)
    snapshot = studio.build_studio_snapshot(state, runtime)
    assert snapshot.effective_concurrency == concurrency
    assert snapshot.active_batches == active
    assert snapshot.in_flight == active
    zone = snapshot.translator_zone
    assert zone.seat_count == seats
    assert len(snapshot.translator_seats) == seats
    assert snapshot.overflow_seats == overflow
    assert zone.overflow == overflow
    assert zone.overflow_badge == (f"+{overflow} 席" if overflow else "")
    assert sum(1 for seat in zone.seats if seat.state == "working") == working
    assert snapshot.planning_zone.seat_count == 2
    assert snapshot.delivery_zone.seat_count == 1
    assert snapshot.chief_seat is not None
    # Every visible seat is one of the three documented states.
    assert all(seat.state in {"working", "idle", "needs_chief"}
               for seat in snapshot.seats)


def test_seats_idle_when_fewer_batches_are_in_flight():
    state = _state(pipeline_config={"translation_concurrency": 4,
                                    "enable_review": False})
    snapshot = studio.build_studio_snapshot(state, _runtime(in_flight=(2,)))
    zone = snapshot.translator_zone
    assert zone.seat_count == 4
    assert [seat.state for seat in zone.seats] == [
        "working", "idle", "idle", "idle"]
    assert zone.seats[0].batches == (2,)
    assert zone.seats[0].active is True
    assert zone.seats[1].batches == ()
    assert zone.seats[1].active is False


def test_batches_map_to_chapters_and_per_seat_progress():
    state = _state(
        pipeline_config={"translation_concurrency": 2,
                         "enable_review": False},
        batch_plan={"concurrency": 2, "batch_size": 2, "batch_count": 2},
        pairs=[
            {"source": "s0", "target": "t0"},
            {"source": "s1", "target": ""},
            {"source": "s2", "target": "t2"},
            {"source": "s3", "target": "t3"},
        ],
    )
    snapshot = studio.build_studio_snapshot(
        state, _runtime(in_flight=(1, 2)))
    first, second = snapshot.translator_seats
    assert first.batches == (1,)
    assert first.segment_range == (0, 1)
    assert first.section_ids == ("ch1",)
    assert first.chapter_range == "Chapter 1"
    assert first.progress == 50
    assert (first.progress_completed, first.progress_total) == (1, 2)
    assert second.batches == (2,)
    assert second.segment_range == (2, 3)
    assert second.section_ids == ("ch2",)
    assert second.chapter_range == "Chapter 2"
    assert second.progress == 100


def test_review_disabled_has_zero_reviewer_seats_and_notice():
    snapshot = studio.build_studio_snapshot(
        _state(pipeline_config={"translation_concurrency": 1,
                                "enable_review": False}),
        _runtime(in_flight=(1,)))
    assert snapshot.review_enabled is False
    assert snapshot.review_disabled is True
    zone = snapshot.reviewer_zone
    assert zone.seat_count == 0
    assert zone.seats == ()
    assert zone.notice == studio.REVIEW_DISABLED_NOTICE == "本任务未启用审校"
    assert snapshot.review_notice == "本任务未启用审校"
    assert "review_disabled" in snapshot.markers
    assert "本任务未启用审校" in snapshot.notices


def test_review_enabled_maps_max_in_flight_to_0_4_seats():
    state = _state(
        translation_core_review_required=True,
        pipeline_config={"translation_concurrency": 1,
                         "enable_review": True,
                         "max_review_in_flight": 3},
        batch_plan={"concurrency": 1, "review_overlap_in_flight_cap": 3},
    )
    snapshot = studio.build_studio_snapshot(
        state, _runtime(stage="review", in_flight=(1,)))
    assert snapshot.review_enabled is True
    assert snapshot.review_disabled is False
    assert snapshot.review_overlap_max_in_flight == 3
    assert snapshot.reviewer_seat_count == 3
    assert snapshot.reviewer_zone.notice == ""
    assert "review_disabled" not in snapshot.markers

    capped = studio.build_studio_snapshot(
        _state(
            translation_core_review_required=True,
            pipeline_config={"enable_review": True,
                             "max_review_in_flight": 8},
        ),
        _runtime(stage="review", in_flight=()))
    assert capped.review_overlap_max_in_flight == 8
    assert capped.reviewer_seat_count == 4


def test_pending_approval_sets_needs_chief_bubbles():
    state = _state(
        pipeline_config={"translation_concurrency": 4, "enable_review": True},
        work_order={"status": "pending", "kind": "editorial_work_order"},
    )
    snapshot = studio.build_studio_snapshot(state, _runtime(in_flight=()))
    assert snapshot.pending_approval is True
    assert snapshot.work_order_status == "pending"
    archivist = snapshot.planning_seats[0]
    assert archivist.role == studio.ROLE_ARCHIVIST
    assert archivist.state == "needs_chief"
    assert archivist.hint_kind == studio.HINT_PENDING_APPROVAL
    assert archivist.hint_text == "待审批"
    assert snapshot.chief_seat.state == "needs_chief"
    assert snapshot.chief_seat.hint_kind == studio.HINT_PENDING_APPROVAL
    assert "pending_approval" in snapshot.markers

    waiting = studio.build_studio_snapshot(
        _state(enable_review=False),
        {"status": "waiting_manual"})
    assert waiting.pending_approval is True


def test_failure_has_priority_over_working_and_marks_failed_seat():
    state = _state(pipeline_config={"translation_concurrency": 2,
                                    "enable_review": False})
    runtime = _runtime(
        status="failed", in_flight=(1,),
        error={"type": "ProviderError", "message": "模型连接失败"})
    snapshot = studio.build_studio_snapshot(state, runtime)
    assert snapshot.failed is True
    assert snapshot.error == "模型连接失败"
    assert "failed" in snapshot.markers
    working_seat = snapshot.translator_seats[0]
    assert working_seat.batches == (1,)
    assert working_seat.active is True
    assert working_seat.state == "needs_chief"
    assert working_seat.hint_kind == studio.HINT_FAILED
    assert working_seat.hint_text == "失败"
    assert snapshot.chief_seat.state == "needs_chief"
    assert snapshot.chief_seat.hint_kind == studio.HINT_FAILED


def test_needs_chief_outranks_working_for_active_reviewer():
    state = _state(
        translation_core_review_required=True,
        pipeline_config={"translation_concurrency": 1,
                         "enable_review": True,
                         "max_review_in_flight": 2},
        batch_plan={"concurrency": 1, "review_overlap_in_flight_cap": 2},
        findings=[{
            "type": "check", "severity": "blocking", "segment_index": 0,
            "summary": "阻断项", "resolved": False,
        }],
    )
    runtime = _runtime(stage="review", in_flight=(1,))
    snapshot = studio.build_studio_snapshot(state, runtime)
    assert snapshot.blocking_count == 1
    assert snapshot.must_review_count >= 1
    reviewer = snapshot.reviewer_seats[0]
    assert reviewer.active is True
    assert reviewer.batches == (1,)
    assert reviewer.state == "needs_chief"
    assert reviewer.hint_kind == studio.HINT_BLOCKING
    assert reviewer.hint_text == "待核"
    assert reviewer.hint_count == 1
    assert snapshot.chief_seat.state == "needs_chief"


def test_delivery_ready_projects_delivery_handoff_and_ready_bubble():
    state = _state(
        p2_done=True,
        pipeline_config={"translation_concurrency": 1,
                         "enable_review": False},
        pairs=[{"source": "s0", "target": "t0"}],
        paras=["s0"],
    )
    snapshot = studio.build_studio_snapshot(
        state, _runtime(status="completed", stage="delivery", in_flight=()))
    assert snapshot.delivery_ready is True
    assert snapshot.delivery_blocked is False
    delivery_seat = snapshot.delivery_seats[0]
    assert delivery_seat.state == "working"
    assert delivery_seat.hint_kind == studio.HINT_DELIVERY_READY
    assert delivery_seat.hint_text == "可交付"
    assert snapshot.chief_seat.hint_kind == studio.HINT_DELIVERY_READY
    assert "delivery_ready" in snapshot.markers

    from_view = studio.build_studio_snapshot(
        {}, delivery={"can_deliver": True, "blocking_count": 0})
    assert from_view.delivery_ready is True
    assert from_view.delivery_seats[0].hint_kind == studio.HINT_DELIVERY_READY


def test_snapshot_is_immutable_serializable_and_missing_fields_are_none():
    snapshot = studio.build_studio_snapshot()
    with pytest.raises(dataclasses.FrozenInstanceError):
        snapshot.effective_concurrency = 4  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        snapshot.zones[0].seats[0].state = "working"  # type: ignore[misc]
    assert isinstance(snapshot.zones, tuple)
    assert isinstance(snapshot.seats, tuple)
    assert snapshot.effective_concurrency is None
    assert snapshot.pending_approval is None
    assert snapshot.delivery_ready is None
    assert snapshot.failed is None
    assert snapshot.review_overlap_max_in_flight is None
    assert "effective_concurrency" in snapshot.missing_fields
    assert "pending_approval" in snapshot.missing_fields
    assert len(snapshot.planning_seats) == 2
    payload = snapshot.as_dict()
    json.dumps(payload, ensure_ascii=False)
    assert payload["zones"][0]["key"] == studio.ZONE_PLANNING

def test_real_core_job_state_projects_read_only():
    import core

    state = core.new_job_state("studio.docx")
    state.update(
        p1_done=True,
        p2_done=True,
        paras=["First paragraph.", "Second paragraph."],
        pairs=[
            {"source": "First paragraph.", "target": "第一段。"},
            {"source": "Second paragraph.", "target": "第二段。"},
        ],
        pipeline_config={"translation_concurrency": 2, "enable_review": True},
    )
    before = json.dumps(state, ensure_ascii=False, sort_keys=True)
    snapshot = studio.build_studio_snapshot(
        state, {"status": "running", "stage": "translation",
                "stage_progress": {"completed": 1, "total": 2,
                                   "unit": "批次", "in_flight": [1]}})
    assert json.dumps(state, ensure_ascii=False, sort_keys=True) == before
    assert snapshot.review_enabled is True
    assert snapshot.reviewer_seat_count >= 1
    assert snapshot.translator_seat_count == 2
    assert snapshot.planning_zone.seat_count == 2
    assert snapshot.delivery_zone.seat_count == 1
    assert snapshot.chief_seat is not None
    assert snapshot.overall_progress == 50
    assert "review_overlap_max_in_flight" in snapshot.missing_fields
    assert "review_in_flight" in snapshot.missing_fields


def _role_event(**overrides):
    from folith import role_events
    base = dict(
        event_id="evt-1",
        job_id="job-role",
        attempt=1,
        operation="translation_generation",
        role=role_events.ROLE_TRANSLATOR,
        stage=role_events.STAGE_TRANSLATE,
        status=role_events.STATUS_RUNNING,
    )
    base.update(overrides)
    return role_events.RoleEvent(**base)


def test_role_event_maps_running_events_one_to_one_onto_real_seats():
    state = _state(
        pipeline_config={"translation_concurrency": 2,
                         "enable_review": True,
                         "max_review_in_flight": 2},
        batch_plan={"concurrency": 2, "batch_size": 2, "batch_count": 2},
    )
    events = [
        _role_event(event_id="t-7", batch=7, section_id="ch2",
                    segment_ids=(2, 3)),
        _role_event(event_id="t-8", batch=8, section_id="ch1",
                    segment_ids=(0, 1)),
        _role_event(event_id="r-7", role="reviewer", stage="review",
                    operation="review", batch=7, section_id="ch2",
                    segment_ids=(2,)),
        _role_event(event_id="d-1", role="deliverer", stage="deliver",
                    operation="delivery", batch=None),
    ]
    snapshot = studio.build_studio_snapshot(
        state, _runtime(status="running", in_flight=()), role_events=events)
    assert snapshot.active_roles == ("translator", "reviewer", "deliverer")
    assert snapshot.translator_seats[0].state == "working"
    assert snapshot.translator_seats[0].batches == (7,)
    assert snapshot.translator_seats[0].segment_range == (2, 3)
    assert snapshot.translator_seats[0].section_ids == ("ch2",)
    assert snapshot.translator_seats[0].chapter_range == "Chapter 2"
    assert snapshot.translator_seats[0].role_event.event_id == "t-7"
    assert snapshot.translator_seats[1].state == "working"
    assert snapshot.translator_seats[1].batches == (8,)
    assert snapshot.translator_seats[1].role_event.event_id == "t-8"
    reviewer = snapshot.reviewer_seats[0]
    assert reviewer.state == "working" and reviewer.batches == (7,)
    assert reviewer.role_event.event_id == "r-7"
    assert snapshot.reviewer_seats[1].state == "idle"
    assert snapshot.delivery_seats[0].state == "working"
    assert snapshot.delivery_seats[0].role_event.event_id == "d-1"


def test_role_event_failure_needs_chief_is_derived_not_invented():
    state = _state(
        pipeline_config={"translation_concurrency": 2,
                         "enable_review": True,
                         "max_review_in_flight": 2},
        batch_plan={"concurrency": 2, "batch_size": 2, "batch_count": 2},
    )
    events = [
        _role_event(event_id="t-fail", batch=7, status="failed",
                    reason="模型连接失败", section_id="ch2",
                    segment_ids=(2, 3)),
        _role_event(event_id="r-needs", role="reviewer", stage="review",
                    operation="review", batch=7, status="needs_review",
                    reason="称谓待核", section_id="ch2", segment_ids=(2,)),
    ]
    snapshot = studio.build_studio_snapshot(
        state, _runtime(status="idle", in_flight=()), role_events=events)
    assert snapshot.active_roles == ()
    translator = snapshot.translator_seats[0]
    assert translator.state == "needs_chief"
    assert translator.hint_kind == studio.HINT_FAILED
    assert translator.failure == "模型连接失败"
    assert translator.role_event.reason == "模型连接失败"
    assert snapshot.translator_seats[1].state == "idle"
    reviewer = snapshot.reviewer_seats[0]
    assert reviewer.state == "needs_chief"
    assert reviewer.hint_kind == studio.HINT_REVIEW_NEEDED
    assert reviewer.role_event.reason == "称谓待核"
    assert snapshot.reviewer_seats[1].state == "idle"
    assert snapshot.chief_seat.state == "needs_chief"


def test_historical_completed_role_event_is_evidence_not_active_work():
    state = _state(pipeline_config={"translation_concurrency": 1,
                                    "enable_review": False},
                   batch_plan={"concurrency": 1, "batch_size": 2,
                               "batch_count": 1})
    event = _role_event(
        event_id="t-done", batch=1, status="completed", section_id="ch1",
        segment_ids=(0, 1),
        artifacts=({"kind": "journal_record",
                    "ref": "state_journal.jsonl#seq=1"},),
    )
    snapshot = studio.build_studio_snapshot(
        state, _runtime(status="idle", in_flight=()), role_events=[event])
    seat = snapshot.translator_seats[0]
    assert seat.state == "idle" and seat.active is False
    assert seat.batches == (1,)
    assert seat.role_event.status == "completed"
    assert seat.role_event.artifacts[0]["kind"] == "journal_record"
    assert "role_event" in snapshot.as_dict()["zones"][1]["seats"][0]
    assert snapshot.role_events[0].event_id == "t-done"
    json.dumps(snapshot.as_dict(), ensure_ascii=False)


def test_translator_fallback_progress_uses_book_segments_not_batch_counter():
    state = _state(
        pipeline_config={"translation_concurrency": 1, "enable_review": False},
        batch_plan={},
        pairs=[
            {"source": "s0", "target": "t0"},
            {"source": "s1", "target": "t1"},
            {"source": "s2", "target": ""},
            {"source": "s3", "target": ""},
        ],
    )
    snapshot = studio.build_studio_snapshot(
        state, _runtime(in_flight=(1,)))
    seat = snapshot.translator_seats[0]
    assert (seat.progress_completed, seat.progress_total) == (2, 4)
    assert seat.progress == 50
