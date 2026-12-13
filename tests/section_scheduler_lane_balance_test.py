"""#657 slice 1: idle section lanes must claim the next chapter.

``SectionBatchPipeline`` used to assign chapters to lanes once, round-robin, at
start (``_plan_lanes``).  With uneven chapter sizes that leaves one lane holding
most of the work while other lanes finish early and sit idle: a 120-segment book
whose chapter batch counts are 10/7/5/4/3/2 with concurrency 4 gives lane loads
13/9/5/4 (measured below).  The fix is a shared chapter queue: a lane that
finishes claims the next chapter instead of waiting for its pre-assigned tail.

The test is deliberately timing-free: one lane is parked inside chapter 0 while
the other lane must finish its own chapter *and* claim chapter 2.  With static
assignment chapter 2 belongs to the parked lane, so the event cannot fire.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith.engine.section_scheduler import SectionBatchPipeline, SectionGroup  # noqa: E402


def test_idle_lane_claims_the_next_chapter_instead_of_waiting_for_a_slow_lane():
    # Three chapters: the first has two batches, the other two one batch each.
    groups = [
        SectionGroup("slow", (0, 1), 0, 7),
        SectionGroup("small-a", (2,), 8, 11),
        SectionGroup("small-b", (3,), 12, 15),
    ]
    release_slow = threading.Event()
    small_b_done = threading.Event()
    commits: list[int] = []

    def prepare(bi, _context):
        if bi in (0, 1):
            # Park this lane inside the first chapter; the consumer cannot commit
            # batch 0 until we return, so the other lane's work is the only thing
            # that can make progress.
            release_slow.wait(2.0)
        elif bi == 3:
            small_b_done.set()
        return {"bi": bi}

    def commit(bundle):
        commits.append(bundle["bi"])

    pipeline = SectionBatchPipeline(
        groups, prepare=prepare, commit=commit, concurrency=2)
    thread = threading.Thread(target=pipeline.run, name="pipeline-test", daemon=True)
    thread.start()
    try:
        # Dynamic assignment: lane 2 finishes batch 2, claims chapter 3 and
        # produces batch 3 while lane 1 is still parked in batch 0.
        assert small_b_done.wait(1.0), (
            "an idle lane waited for the parked lane's pre-assigned chapter")
    finally:
        release_slow.set()
        thread.join(5.0)
    assert not thread.is_alive()
    assert commits == [0, 1, 2, 3]


def test_uneven_chapters_get_a_wider_window_than_even_ones():
    """A long chapter beside short ones must not pin the short ones behind it.

    Chapters are 10/1/1/.../1 batches with concurrency 2: the first lane parks
    in the long chapter (the consumer cannot commit batch 0), while the second
    lane has ten one-batch chapters to prepare.  A uniform ``concurrency * 3``
    window (6) stops it after five; the uneven-chapter window
    (``concurrency * 6`` = 12, chosen by :meth:`_default_window`) reaches the
    last one.  Chapter requests are independent, so preparing early changes no
    request -- it only stops an idle lane from stalling.
    """
    groups = [SectionGroup("long", tuple(range(10)), 0, 39)]
    groups += [SectionGroup(f"short-{i}", (10 + i,), 40 + i * 4, 43 + i * 4)
               for i in range(10)]
    release_first = threading.Event()
    last_done = threading.Event()
    commits: list[int] = []

    def prepare(bi, _context):
        if bi < 10:
            release_first.wait(2.0)
        elif bi == 19:
            last_done.set()
        return {"bi": bi}

    pipeline = SectionBatchPipeline(
        groups, prepare=prepare,
        commit=lambda bundle: commits.append(bundle["bi"]), concurrency=2)
    thread = threading.Thread(target=pipeline.run, name="pipeline-window", daemon=True)
    thread.start()
    try:
        assert last_done.wait(1.0), (
            "window backpressure stalled short chapters behind the long one")
    finally:
        release_first.set()
        thread.join(5.0)
    assert not thread.is_alive()
    assert commits == list(range(20))


def test_even_chapters_keep_the_narrow_window():
    groups = [SectionGroup(f"g{i}", tuple(range(i * 3, i * 3 + 3))) for i in range(6)]
    pipeline = SectionBatchPipeline(
        groups, prepare=lambda bi, _context: {"bi": bi},
        commit=lambda bundle: None, concurrency=4)
    # 3 batches per chapter is uniform, so the historical window is kept.
    assert pipeline._window == 12


def test_uneven_chapters_choose_the_wider_window():
    groups = [SectionGroup("long", tuple(range(10)))]
    groups += [SectionGroup(f"g{i}", (10 + i,)) for i in range(10)]
    pipeline = SectionBatchPipeline(
        groups, prepare=lambda bi, _context: {"bi": bi},
        commit=lambda bundle: None, concurrency=4)
    assert pipeline._window == 24
