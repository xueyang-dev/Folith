"""#672 point 2 · a human rewrite must not be shadowed or downgraded.

Two independent drops, both invisible because they look like normal state:

* ``save_translation_edit`` left ``accepted_target`` in place, and every consumer
  of target continuity reads ``accepted_target or target`` -- so the reviewer and
  the next batch kept seeing the **pre-edit** text (TM-approved segments, and any
  segment whose review was not invalidated, which is most of them).
* even without an ``accepted_target`` the edit fell through
  ``target_context_level`` to ``"generated"``, and ``previous_target_context``
  keeps only human_accepted / reviewed / tm_approved -- so the human's own text
  was excluded from the review context.

The tests drive the real ``save_translation_edit`` and then check what the
pipeline reads afterwards: the context selectors, the review context, and the
undo path (which must not turn "clear the acceptance" into "lose it").
"""
from __future__ import annotations

from pathlib import Path

import pytest

import core
from folith import context as _context
from folith import persistence_profiler
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal

TARGET_LANG = "简体中文"


@pytest.fixture
def job_env(tmp_path: Path, monkeypatch):
    old_out = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    repo.invalidate_cache()
    journal.reset_dir_cache()
    persistence_profiler.disable()
    persistence_profiler.reset()
    core.reset_tm_dir_cache()
    try:
        yield tmp_path
    finally:
        core.OUTPUT_DIR = old_out
        repo.invalidate_cache()
        journal.reset_dir_cache()
        persistence_profiler.disable()
        persistence_profiler.reset()
        core.reset_tm_dir_cache()


def _seed(job_id: str, pairs):
    state = core.new_job_state("edit.docx")
    state["paras"] = [pair["source"] for pair in pairs]
    state["pairs"] = [dict(pair) for pair in pairs]
    state["target_lang"] = TARGET_LANG
    core.save_job_state(job_id, state)
    return state


def _tm_approved_pair(index: int) -> dict:
    return {
        "source": f"Segment {index} records the northern archive.",
        "target": f"旧译文-{index}",
        "initial_target": f"旧译文-{index}",
        "accepted_target": f"旧译文-{index}",
        "reviewed": True,
        "review_status": "reviewed_clean",
        "target_provenance": "tm_approved",
        "from_tm": True,
    }


def test_editing_a_tm_approved_segment_drops_the_stale_acceptance(job_env: Path):
    job_id = "edit-tm"
    _seed(job_id, [_tm_approved_pair(0), _tm_approved_pair(1)])

    state = core.save_translation_edit(job_id, 0, "人工改写后的译文")

    pair = state["pairs"][0]
    assert pair["target"] == "人工改写后的译文"
    assert pair.get("accepted_target") in (None, ""), \
        "the pre-edit accepted text must not survive the rewrite"
    assert pair["target_provenance"] == "human_edit"
    assert pair["human_edited"] is True
    # The restore record keeps what the edit replaced, so undo can put it back.
    assert pair["_translation_edit_restore"]["accepted_target"] == "旧译文-0"


def test_an_unreviewed_segment_with_a_stale_acceptance_is_also_cleared(job_env: Path):
    job_id = "edit-unreviewed"
    stale = _tm_approved_pair(0)
    stale.update(reviewed=False, review_status="not_reviewed",
                 target_provenance="generated")
    _seed(job_id, [stale])

    state = core.save_translation_edit(job_id, 0, "新的译文")
    assert state["pairs"][0].get("accepted_target") in (None, "")


def test_the_edited_segment_is_human_level_and_carries_the_new_text(job_env: Path):
    job_id = "edit-level"
    _seed(job_id, [_tm_approved_pair(0), _tm_approved_pair(1), _tm_approved_pair(2)])
    state = core.save_translation_edit(job_id, 1, "人工改写后的译文")

    assert _context.target_context_level(state["pairs"][1]) == "human_accepted"

    selected = _context.select_target_context(state["pairs"], 2, limit=2)
    assert selected, "the edited segment must be selectable as context"
    edited = [item for item in selected if item["segment_index"] == 1]
    assert edited, selected
    assert edited[0]["target"] == "人工改写后的译文"
    assert edited[0]["level"] == "human_accepted"


def test_downstream_generation_context_sees_the_edited_text(job_env: Path):
    """``recent_target_context`` is the generation-side selector."""
    job_id = "edit-generation"
    _seed(job_id, [_tm_approved_pair(0), _tm_approved_pair(1)])
    state = core.save_translation_edit(job_id, 0, "人工改写后的译文")

    recent = _context.recent_target_context(state["pairs"], 1, count=2)
    assert [item["target"] for item in recent] == ["人工改写后的译文"]


def test_review_context_keeps_the_human_edit(job_env: Path):
    """``previous_target_context`` used to drop human edits as "generated"."""
    job_id = "edit-review"
    state = _seed(job_id, [_tm_approved_pair(0), _tm_approved_pair(1)])
    state = core.save_translation_edit(job_id, 0, "人工改写后的译文")

    review_context = core._runtime_review_context(
        state, 1, 1, "", "", TARGET_LANG)
    entries = review_context["previous_target_context"]
    assert entries, "the reviewer must see the edited segment"
    assert entries[0]["segment_index"] == 0
    assert entries[0]["target"] == "人工改写后的译文"
    assert entries[0]["level"] == "human_accepted"


def test_adjacent_review_targets_use_the_edited_text(job_env: Path):
    job_id = "edit-adjacent"
    state = _seed(job_id, [_tm_approved_pair(0), _tm_approved_pair(1)])
    state = core.save_translation_edit(job_id, 0, "人工改写后的译文")

    _ids, items = core._adjacent_review_targets(state["pairs"], 1, 1)
    assert [item["target"] for item in items] == ["人工改写后的译文"]


def test_undo_restores_the_acceptance_it_replaced(job_env: Path):
    job_id = "edit-undo"
    accepted = _tm_approved_pair(0)
    accepted.update(human_accepted=True, accepted_by_human="tester")
    _seed(job_id, [accepted])
    core.save_translation_edit(job_id, 0, "人工改写后的译文")

    state = core.restore_translation_edit(job_id, 0)

    pair = state["pairs"][0]
    assert pair["target"] == "旧译文-0"
    assert pair.get("accepted_target") == "旧译文-0"
    assert pair.get("human_accepted") is True
    assert pair.get("accepted_by_human") == "tester"
    assert "human_edited" not in pair


def test_undo_of_a_tm_approval_keeps_it_absent_when_it_never_had_one(job_env: Path):
    job_id = "edit-undo-tm"
    _seed(job_id, [_tm_approved_pair(0)])
    core.save_translation_edit(job_id, 0, "人工改写后的译文")

    pair = core.restore_translation_edit(job_id, 0)["pairs"][0]
    assert pair.get("accepted_target") == "旧译文-0"
    # The seed had no human acceptance, so undo must not invent one.
    assert pair.get("human_accepted") in (None, False)


def test_undo_of_a_segment_without_an_acceptance_stays_without_one(job_env: Path):
    job_id = "edit-undo-plain"
    plain = {"source": "A plain segment.", "target": "普通译文",
             "initial_target": "普通译文", "reviewed": False,
             "review_status": "not_reviewed", "target_provenance": "generated"}
    _seed(job_id, [plain])
    core.save_translation_edit(job_id, 0, "人工改写后的译文")

    state = core.restore_translation_edit(job_id, 0)
    pair = state["pairs"][0]
    assert pair["target"] == "普通译文"
    assert pair.get("accepted_target") in (None, "")
    assert pair.get("human_accepted") in (None, False)
