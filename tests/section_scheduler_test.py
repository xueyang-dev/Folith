"""Unit tests for :mod:`folith.engine.section_scheduler` (#647).

The pipeline is the scheduling half of the fix: sections run in parallel, the
batches *inside* a section run in order, and the consumer still commits in
global batch order.  These tests drive the scheduler with synthetic callbacks so
ordering, backpressure, cancellation and error propagation are observable
without a provider or a real job directory.  The end-to-end behaviour through
``translate_stage`` is covered by ``tests/sectioned_translation_pipeline_test.py``.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith.engine import section_scheduler as scheduler  # noqa: E402


# ---------------------------------------------------------------------------
# plan_section_groups
# ---------------------------------------------------------------------------

def _batches(*sizes):
    return [[f"p{index}-{offset}" for offset in range(size)] for index, size in enumerate(sizes)]


def test_groups_follow_section_boundaries():
    batches = _batches(2, 2, 2, 2, 1)          # offsets 0,2,4,6,8
    sections = [
        {"unit_id": "u1", "start_segment": 0, "end_segment": 3},
        {"unit_id": "u2", "start_segment": 4, "end_segment": 8},
    ]
    groups = scheduler.plan_section_groups(batches, sections)
    assert [(group.key, group.batch_indexes) for group in groups] == [
        ("u1", (0, 1)),
        ("u2", (2, 3, 4)),
    ]


def test_batch_straddling_a_boundary_belongs_to_the_section_it_starts_in():
    # Batch 1 covers segments 2-3 and is fully inside u1; batch 2 covers 4-5.
    batches = _batches(2, 2, 2)
    sections = [{"unit_id": "u1", "start_segment": 0, "end_segment": 3},
                {"unit_id": "u2", "start_segment": 4, "end_segment": 5}]
    groups = scheduler.plan_section_groups(batches, sections)
    assert [group.batch_indexes for group in groups] == [(0, 1), (2,)]

    # A batch that spans a boundary (segments 3-4) is assigned by its start.
    straddling = _batches(3, 2)                  # 0-2, 3-4
    sections = [{"unit_id": "u1", "start_segment": 0, "end_segment": 3},
                {"unit_id": "u2", "start_segment": 4, "end_segment": 4}]
    groups = scheduler.plan_section_groups(straddling, sections)
    assert [(group.key, group.batch_indexes) for group in groups] == [
        ("u1", (0, 1)),
    ]


def test_no_section_information_is_one_group():
    batches = _batches(2, 2, 2)
    groups = scheduler.plan_section_groups(batches, None)
    assert len(groups) == 1
    assert groups[0].batch_indexes == (0, 1, 2)
    assert groups[0].key is None


def test_start_batch_is_respected_and_gaps_stay_separate_groups():
    batches = _batches(2, 2, 2, 2)                # offsets 0,2,4,6
    sections = [{"unit_id": "u1", "start_segment": 0, "end_segment": 1},
                {"unit_id": "u2", "start_segment": 4, "end_segment": 5}]
    groups = scheduler.plan_section_groups(batches, sections, start_batch=1)
    assert [(group.key, group.batch_indexes) for group in groups] == [
        (None, (1,)),
        ("u2", (2,)),
        (None, (3,)),
    ]


def test_resumed_groups_carry_the_whole_section_range():
    """A resumed section keeps its full span, not just the remaining batches."""
    batches = _batches(2, 2, 2, 2)                # offsets 0,2,4,6
    sections = [{"unit_id": "u1", "start_segment": 0, "end_segment": 3},
                {"unit_id": "u2", "start_segment": 4, "end_segment": 7}]
    groups = scheduler.plan_section_groups(batches, sections, start_batch=3)
    assert len(groups) == 1
    assert groups[0].key == "u2"
    assert groups[0].batch_indexes == (3,)
    # The section, not the single remaining batch, defines the context window.
    assert (groups[0].start_segment, groups[0].end_segment) == (4, 7)


def test_malformed_sections_are_ignored():
    batches = _batches(2, 2)
    sections = ["nope", {"start_segment": "x"}, {"start_segment": 3, "end_segment": 1},
                {"unit_id": "ok", "start_segment": 0, "end_segment": 3}]
    groups = scheduler.plan_section_groups(batches, sections)
    assert [(group.key, group.batch_indexes) for group in groups] == [("ok", (0, 1))]


def test_empty_plan_has_no_groups():
    assert scheduler.plan_section_groups([], []) == []
    assert scheduler.plan_section_groups(_batches(1), [], start_batch=1) == []


# ---------------------------------------------------------------------------
# BatchPairContext
# ---------------------------------------------------------------------------

def test_pair_context_prefers_section_pairs_and_keeps_indexes_aligned():
    committed = [{"source": "s0", "target": "t0"}, {"source": "s1"}]
    staged = {1: {"source": "s1", "target": "t1"}, 3: {"source": "s3", "target": "t3"}}
    context = scheduler.BatchPairContext(committed, staged, 4)
    assert len(context) == 4
    assert [pair.get("target") for pair in context] == ["t0", "t1", None, "t3"]
    # A gap (a section that is still running) reads as "no translation yet".
    assert context[2] == {}
    assert context.staged_indexes() == (1, 3)


def test_pair_context_masks_other_sections():
    """Committed pairs outside the batch's own section never leak into context."""
    committed = [{"target": f"t{index}"} for index in range(6)]
    context = scheduler.BatchPairContext(committed, {}, 6, start=4, end=5)
    assert [pair.get("target") for pair in context] == [None, None, None, None, "t4", "t5"]


def test_pair_context_is_read_only_and_bounded():
    context = scheduler.BatchPairContext([{"target": "t0"}], {}, 2)
    assert context[1] == {}
    with pytest.raises(IndexError):
        context[2]
    assert context[-1] == {}


# ---------------------------------------------------------------------------
# SectionBatchPipeline
# ---------------------------------------------------------------------------

def _groups(*groups):
    return [scheduler.SectionGroup(f"g{index}", tuple(batch_indexes))
            for index, batch_indexes in enumerate(groups)]


def _pair_context_from_staged(bi, staged, group=None):
    staged_by_index = {}
    for previous_bi, pairs in staged:
        for pair in pairs:
            staged_by_index[previous_bi] = pair
    start = group.batch_indexes[0] if group is not None else 0
    return scheduler.BatchPairContext([], staged_by_index, bi, start=start)


def test_batches_inside_a_section_run_in_order_and_see_the_previous_batch():
    prepared = []
    committed = []

    def prepare(bi, context):
        staged = list(context.staged_indexes()) if context is not None else []
        prepared.append((bi, staged))
        return {"bi": bi, "batch_pairs": [{"source": f"s{bi}", "target": f"t{bi}"}]}

    pipeline = scheduler.SectionBatchPipeline(
        _groups([0, 1, 2], [3, 4]),
        prepare=prepare,
        commit=lambda bundle: committed.append(bundle["bi"]),
        concurrency=2,
        pair_context=_pair_context_from_staged,
    )
    stats = pipeline.run()

    assert sorted(prepared) == [(0, []), (1, [0]), (2, [0, 1]), (3, []), (4, [3])]
    assert committed == [0, 1, 2, 3, 4]
    assert stats["mode"] == "section_pipeline"
    assert stats["sections"] == 2 and stats["batches"] == 5


def test_sections_run_in_parallel_while_commits_stay_ordered():
    """Section B's first request starts before section A's first commit."""
    entered = {0: threading.Event(), 1: threading.Event()}
    observed = {}
    committed = []

    def prepare(bi, context):
        observed[bi] = (time.monotonic(), entered[1].is_set())
        if bi == 0:
            entered[0].set()
            # Wait for section B to enter while this batch is still uncommitted.
            assert entered[1].wait(2.0), "section B never started in parallel"
            time.sleep(0.02)
        else:
            entered[1].set()
        return {"bi": bi, "batch_pairs": []}

    pipeline = scheduler.SectionBatchPipeline(
        _groups([0, 1], [2]),
        prepare=prepare,
        commit=lambda bundle: committed.append(bundle["bi"]),
        concurrency=2,
    )
    pipeline.run()

    assert committed == [0, 1, 2]
    # Batch 2 (section B) was prepared before batch 0 was committed: the two
    # sections really overlapped.
    assert observed[2][0] < observed[0][0] + 1.0


def test_commit_order_is_global_even_when_later_batches_finish_first():
    committed = []
    slow_started = threading.Event()
    overlapped = []

    def prepare(bi, context):
        if bi == 0:
            slow_started.set()
            time.sleep(0.15)          # first batch is the slow one
        else:
            # Batch 1 (a later section) runs while batch 0 is still generating.
            overlapped.append(slow_started.wait(2.0))
        return {"bi": bi}

    pipeline = scheduler.SectionBatchPipeline(
        _groups([0], [1, 2]),
        prepare=prepare,
        commit=lambda bundle: committed.append(bundle["bi"]),
        concurrency=2,
    )
    pipeline.run()

    assert committed == [0, 1, 2]
    assert overlapped and all(overlapped)


def test_a_failing_batch_is_raised_at_its_position_and_later_commits_stop():
    committed = []

    def prepare(bi, context):
        if bi == 1:
            raise RuntimeError("provider exploded")
        return {"bi": bi}

    pipeline = scheduler.SectionBatchPipeline(
        _groups([0, 1, 2], [3]),
        prepare=prepare,
        commit=lambda bundle: committed.append(bundle["bi"]),
        concurrency=2,
    )
    with pytest.raises(RuntimeError, match="provider exploded"):
        pipeline.run()
    assert committed == [0]
    assert pipeline.cancelled is True


def test_a_broken_context_builder_fails_instead_of_hanging():
    def pair_context(bi, staged, group):
        raise TypeError("context builder exploded")

    pipeline = scheduler.SectionBatchPipeline(
        _groups([0, 1]),
        prepare=lambda bi, context: {"bi": bi},
        commit=lambda bundle: None,
        concurrency=1,
        pair_context=pair_context,
    )
    with pytest.raises(TypeError, match="context builder exploded"):
        pipeline.run()


def test_cancel_check_stops_the_consumer_and_the_lanes():
    committed = []

    def prepare(bi, context):
        time.sleep(0.02)
        return {"bi": bi}

    pipeline = scheduler.SectionBatchPipeline(
        _groups([0, 1, 2]),
        prepare=prepare,
        commit=lambda bundle: committed.append(bundle["bi"]),
        concurrency=1,
        cancel_check=lambda: len(committed) >= 1,
    )
    with pytest.raises(RuntimeError, match="任务已请求取消"):
        pipeline.run()
    assert committed == [0]


def test_window_bounds_batches_in_flight():
    pipeline_stats = {}

    def prepare(bi, context):
        return {"bi": bi}

    def commit(bundle):
        time.sleep(0.01)

    pipeline = scheduler.SectionBatchPipeline(
        _groups([0], [1], [2], [3]),
        prepare=prepare,
        commit=commit,
        concurrency=2,
        window=1,
    )
    pipeline_stats = pipeline.run()
    assert pipeline_stats["max_in_flight"] <= 2
    assert pipeline_stats["window"] == 1


def test_lane_count_matches_the_configured_concurrency():
    """One lane per concurrent request; sections beyond that queue up."""
    in_flight = []
    peak = {"value": 0}
    lock = threading.Lock()

    def prepare(bi, context):
        with lock:
            in_flight.append(bi)
            peak["value"] = max(peak["value"], len(in_flight))
        time.sleep(0.02)
        with lock:
            in_flight.remove(bi)
        return {"bi": bi}

    pipeline = scheduler.SectionBatchPipeline(
        _groups([0], [1], [2], [3], [4]),
        prepare=prepare,
        commit=lambda bundle: None,
        concurrency=2,
    )
    stats = pipeline.run()
    assert stats["lanes"] == 2                     # min(5 sections, concurrency)
    assert stats["concurrency"] == 2
    assert peak["value"] <= 2                      # provider concurrency honoured

    single = scheduler.SectionBatchPipeline(
        _groups([0]),
        prepare=lambda bi, context: {"bi": bi},
        commit=lambda bundle: None,
        concurrency=4,
    )
    assert single.run()["lanes"] == 1
