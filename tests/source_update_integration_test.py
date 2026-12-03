"""#152 · source update against the 0.8.5/0.8.6 state layer, not a v1 snapshot.

The feature was developed on a much older `main`.  Its own suites prove the
alignment/plan/executor logic; these tests are about the parts it has to share
with everything else after 0.8.2–0.8.6 moved underneath it:

* opening a task that never saw a source update must be *unchanged* (no
  recovery, no new keys, no extra reads that can fail);
* the state a source update writes must survive the journal and the snapshot
  revision contract (a stale replay would silently undo the update);
* the workbench read model, which was rewritten for 10k-segment books, must
  render the post-update shape (unchanged rows keep their target, changed rows
  are empty and waiting).
"""
from __future__ import annotations

import pytest

import core
from folith import source_update as _source_update
from folith.qt import adapter
from tests.source_update_helpers import source_args

SNAPSHOT_KEYS = ("source_update_plan", "source_update_transaction",
                 "source_update_history", "source_update_pending")


def _seed_unreviewed(job_id: str, tmp_path, *, paragraphs, targets, unreviewed):
    state = _seed(job_id, tmp_path, paragraphs=paragraphs, targets=targets)
    for index in unreviewed:
        state["pairs"][index]["reviewed"] = False
        state["pairs"][index]["review_status"] = "not_reviewed"
    core.save_job_state(job_id, state)
    return state


def _seed(job_id: str, tmp_path, *, paragraphs, targets):
    state = core.new_job_state("book.txt")
    state["paras"] = list(paragraphs)
    state["pairs"] = [
        {"source": source, "target": target, "initial_target": target,
         "segment_uid": f"seg-{index:04d}",
         "reviewed": bool(target), "review_status": "reviewed" if target else "not_reviewed"}
        for index, (source, target) in enumerate(zip(paragraphs, targets))
    ]
    state["p1_done"] = True
    state["p2_done"] = True
    state["delivery_status"] = "delivered"
    state["review_stats"] = {"reviewed_segments": sum(1 for t in targets if t),
                             "total_segments": len(paragraphs)}
    core.save_source(job_id, "\n\n".join(paragraphs).encode("utf-8"))
    core.save_job_state(job_id, state)
    return state


def test_opening_a_task_without_a_source_update_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "no-update"
    _seed(job_id, tmp_path, paragraphs=["First.", "Second."], targets=["第一。", "第二。"])
    before = core.load_job_state(job_id)

    opened = adapter.load_state(job_id)

    assert opened == before, "打开普通任务不能触发任何源更新逻辑"
    assert not any(key in opened for key in SNAPSHOT_KEYS)
    assert [pair["target"] for pair in opened["pairs"]] == ["第一。", "第二。"]


def test_the_updated_state_survives_the_journal_contract(tmp_path, monkeypatch):
    """A reload must return the updated book, never a replayed pre-update one."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "journal-safe"
    v1 = ["Alpha paragraph.", "Beta paragraph.", "Gamma paragraph."]
    # Beta is *not* reviewed: a changed unreviewed segment may be emptied for
    # retranslation.  (A reviewed one keeps its human translation — see
    # tests/source_update_protection_test.py.)
    _seed_unreviewed(job_id, tmp_path, paragraphs=v1, targets=["阿尔法。", "贝塔。", "伽马。"],
                     unreviewed=(1,))

    state = core.load_job_state(job_id)
    plan = core.create_source_update_plan(
        state, ["Alpha paragraph.", "Beta paragraph, revised.", "Gamma paragraph."],
        job_id=job_id)
    for entry in plan.entries:
        if entry.classification == _source_update.Classification.SUSPECTED_CHANGED:
            plan.resolve(entry.entry_id, _source_update.Resolution.CONFIRM_RETRANSLATE)
    revision_before = int(state.get("snapshot_revision") or 0)
    updated = core.apply_source_update_plan(job_id, plan, **source_args(job_id, plan))

    assert updated["pairs"][1]["source"] == "Beta paragraph, revised."
    assert updated["pairs"][1]["retranslation_required"] is True

    reloaded = core.load_job_state(job_id)
    assert [pair["source"] for pair in reloaded["pairs"]] == [
        "Alpha paragraph.", "Beta paragraph, revised.", "Gamma paragraph."]
    assert reloaded["pairs"][0]["target"] == "阿尔法。", "未改段译文必须原样保留"
    assert reloaded["pairs"][1]["target"] == ""
    assert int(reloaded.get("snapshot_revision") or 0) > revision_before
    # The snapshot the update wrote covers the journal: nothing stale to replay.
    assert (core._state_journal.cursor(reloaded)
            == core._state_journal.cursor(core.load_job_state(job_id)))


def test_the_workbench_model_renders_the_post_update_shape(tmp_path, monkeypatch):
    """The 10k-segment read model must handle empty (to-be-redone) targets."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "workbench-shape"
    _seed(job_id, tmp_path, paragraphs=["One.", "Two.", "Three."],
          targets=["一。", "二。", "三。"])
    state = core.load_job_state(job_id)
    plan = core.create_source_update_plan(
        state, ["One.", "Two, changed.", "Three.", "Four, brand new."], job_id=job_id)
    for entry in plan.entries:
        if entry.classification == _source_update.Classification.SUSPECTED_CHANGED:
            plan.resolve(entry.entry_id, _source_update.Resolution.CONFIRM_RETRANSLATE)
    updated = core.apply_source_update_plan(job_id, plan, **source_args(job_id, plan))

    model = adapter.new_workbench_model()
    model.reset_from(core.load_job_state(job_id))
    by_source = {row.source: row for row in model.rows}
    assert by_source["One."].target == "一。"
    assert by_source["Two, changed."].target == ""
    assert by_source["Four, brand new."].target == ""
    assert len(model.rows) == len(updated["pairs"])


def test_a_job_with_a_broken_transaction_still_recovers_on_open(tmp_path, monkeypatch):
    """The one path that *does* touch a task on open must stay narrow."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "half-applied"
    _seed(job_id, tmp_path, paragraphs=["Only paragraph."], targets=["唯一一段。"])
    state = core.load_job_state(job_id)
    plan = core.create_source_update_plan(
        state, ["Only paragraph.", "Another paragraph."], job_id=job_id)
    with pytest.raises(RuntimeError):
        core.apply_source_update_plan(job_id, plan, simulate_crash_at="after_snapshot",
                                      **source_args(job_id, plan))

    recovered = adapter.load_state(job_id)

    assert not recovered.get("source_update_transaction")
    assert recovered["pairs"][0]["target"] == "唯一一段。"
    assert len(recovered["pairs"]) == 1
