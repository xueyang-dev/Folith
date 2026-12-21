"""PR-B kernel contract: deferred candidate stage+adopt and caller-owned save.

The Book Bible batch-commit coordinator (PR-C) needs to stage+adopt candidates
in a working copy with downstream truth propagation deferred, so it can merge
all changed indexes into one propagation call and save once.  Existing single
and batch adoption behavior must stay unchanged.
"""
from __future__ import annotations

import copy

import pytest

import core
from folith import translation_candidates as tc
from folith.annotation_staging import (
    STAGING_DIR_NAME,
    clear_staged_annotation,
    save_staged_annotation,
)
from folith.engine import candidates as engine_candidates
from folith.storage import job_repository as repository
from folith.storage import state_journal


@pytest.fixture()
def job_env(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repository.invalidate_cache()
    state_journal.reset_dir_cache()
    try:
        yield tmp_path
    finally:
        repository.invalidate_cache()
        state_journal.reset_dir_cache()


def _make_job(job_id, *, count=3, annotations=False):
    pairs = [
        {
            "segment_uid": f"s{index}",
            "source": f"第{index + 1}段原文足够长以通过完整性检查。",
            "target": f"旧译文第{index + 1}段。",
            "reviewed": False,
            "review_status": "not_reviewed",
            "target_provenance": "generated",
            "from_tm": False,
        }
        for index in range(count)
    ]
    state = core.new_job_state("book_bible_batch.docx")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "findings": [],
        "review_stats": {},
    })
    if annotations:
        state.update({
            "annotations_done": True,
            "annotations_done_offset": count,
            "annotation_batches": {
                "0": {"status": "done", "segment_count": count},
            },
            "annotations": {},
        })
    core.save_job_state(job_id, state)
    return core.load_job_state(job_id)


def _draft(index, target, pair):
    return {
        "segment_index": index,
        "segment_uid": pair["segment_uid"],
        "source": pair["source"],
        "candidate_target": target,
        "origin": tc.ORIGIN_BOOK_BIBLE_RIPPLE,
        "finding_ids": [f"finding-{index}"],
        "baseline": tc.pair_signature(pair),
        "rationale": "全书涟漪批次",
    }


def _version(state):
    return int((state.get("translation_truth") or {}).get("version") or 0)


def test_deferred_batch_stage_adopt_changes_only_selected_indexes_and_unifies_save(
        job_env, monkeypatch):
    job_id = "oc302-deferred-batch"
    state = _make_job(job_id, count=3, annotations=True)
    old_version = _version(state)
    staged_file = core.job_dir(job_id) / STAGING_DIR_NAME / "0.json"
    assert save_staged_annotation(
        job_id, 0, 0, [{"segment_index": 0, "notes": []}], "fp-0") is True
    before_bytes = core.job_state_path(job_id).read_bytes()

    working = copy.deepcopy(state)
    drafts = [
        _draft(0, "新译文第一段：已经统一。", working["pairs"][0]),
        _draft(1, "新译文第二段：将被跳过。", working["pairs"][1]),
        _draft(2, "新译文第三段：已经统一。", working["pairs"][2]),
    ]
    created, rejected = engine_candidates._stage_drafts_in_state(
        working, job_id, drafts)
    assert rejected == [] and len(created) == 3
    ids = [item["candidate_id"] for item in created]
    assert all(item["origin"] == tc.ORIGIN_BOOK_BIBLE_RIPPLE for item in created)
    assert all(item["origin_label"] == "全书涟漪更新" for item in created)

    # A manual edit after staging makes the middle candidate stale; deferred
    # adoption must record decisions only for the actually changed indexes.
    working["pairs"][1]["target"] = "预览后人工改写的译文。"

    real_save = core.save_job_state
    save_calls = []

    def counting_save(jid, payload):
        save_calls.append(jid)
        return real_save(jid, payload)

    monkeypatch.setattr(core, "save_job_state", counting_save)
    summary, dirty = engine_candidates._adopt_batch_in_state(
        working, job_id, ids,
        actor="user", allow_protected=False,
        record_type="book_bible_ripple",
        defer_downstream=True,
    )

    assert dirty is True and save_calls == []
    assert summary["changed"] == 2
    assert summary["changed_indexes"] == [0, 2]
    assert summary["committed"] == [ids[0], ids[2]]
    assert [(item["candidate_id"], item["conflict"])
            for item in summary["skipped"]] == [
        (ids[1], tc.CONFLICT_TARGET_CHANGED)]

    decisions = summary["adopted_decisions"]
    assert [item["finding_id"] for item in decisions] == [
        f"candidate:{ids[0]}", f"candidate:{ids[2]}"]
    for item, candidate_id in zip(decisions, [ids[0], ids[2]]):
        assert item["action"] == "candidate_adopted"
        assert item["finding_id"] == f"candidate:{candidate_id}"
        assert item["record_type"] == "book_bible_ripple"
    assert decisions == [
        dict(item) for item in working.get("human_actions") or []
        if item.get("action") == "candidate_adopted"
    ]

    # Deferred: no truth bump / review invalidation / staged-annotation clear,
    # and only the changed candidates carry adopted records + decisions.
    assert _version(working) == old_version
    assert working["annotation_batches"]["0"]["status"] == "done"
    assert staged_file.is_file()
    assert working["pairs"][0]["target"] == "新译文第一段：已经统一。"
    assert working["pairs"][1]["target"] == "预览后人工改写的译文。"
    assert working["pairs"][2]["target"] == "新译文第三段：已经统一。"
    for index, candidate_id in ((0, ids[0]), (2, ids[2])):
        record = tc.by_id(working, candidate_id)
        assert record["status"] == tc.STATUS_ADOPTED
        assert record["adopted_segment_index"] == index
        assert record["adopted_revision"] == old_version + 1
    stale = tc.by_id(working, ids[1])
    assert stale["status"] == tc.STATUS_STALE
    assert stale["conflict"] == tc.CONFLICT_TARGET_CHANGED
    adopted_actions = [
        item for item in working.get("human_actions") or []
        if item.get("action") == "candidate_adopted"
    ]
    assert [item["finding_id"] for item in adopted_actions] == [
        f"candidate:{ids[0]}", f"candidate:{ids[2]}"]

    # Caller merges the deferred propagation into one truth change, saves once,
    # then clears the deferred staged offsets.
    deferred_offsets = summary["deferred_staged_offsets"]
    assert deferred_offsets == []
    core._mark_translation_truth_changed(
        job_id, working, summary["changed_indexes"], "全书涟漪批量回写",
        actor="user", action="book_bible_ripple", defer_tm=True,
        deferred_staged_offsets=deferred_offsets)
    assert deferred_offsets == [0]
    assert _version(working) == old_version + 1
    assert working["annotation_batches"]["0"]["status"] == "stale"
    assert staged_file.is_file(), "staged annotation must survive until after save"
    for candidate_id in (ids[0], ids[2]):
        assert tc.by_id(working, candidate_id)["adopted_revision"] == old_version + 1

    core.save_job_state(job_id, working)
    assert save_calls == [job_id]
    assert core.job_state_path(job_id).read_bytes() != before_bytes
    for offset in sorted(set(deferred_offsets)):
        clear_staged_annotation(job_id, offset)
    assert not staged_file.exists()

    reloaded = core.load_job_state(job_id)
    assert _version(reloaded) == old_version + 1
    assert [pair["target"] for pair in reloaded["pairs"]] == [
        "新译文第一段：已经统一。",
        "预览后人工改写的译文。",
        "新译文第三段：已经统一。",
    ]
    assert [item["action"] for item in reloaded.get("human_actions") or []].count(
        "candidate_adopted") == 2
    assert tc.by_id(reloaded, ids[0])["status"] == tc.STATUS_ADOPTED
    assert tc.by_id(reloaded, ids[1])["status"] == tc.STATUS_STALE
    assert tc.by_id(reloaded, ids[2])["status"] == tc.STATUS_ADOPTED


def test_commit_and_adopt_deferred_returns_working_for_caller_single_save(
        job_env, monkeypatch):
    job_id = "oc302-commit-deferred"
    state = _make_job(job_id, count=2)
    old_version = _version(state)
    drafts = [
        _draft(0, "新译文一。", state["pairs"][0]),
        _draft(1, "新译文二。", state["pairs"][1]),
    ]
    before_bytes = core.job_state_path(job_id).read_bytes()
    real_save = core.save_job_state
    save_calls = []

    def counting_save(jid, payload):
        save_calls.append(jid)
        return real_save(jid, payload)

    monkeypatch.setattr(core, "save_job_state", counting_save)
    txn = engine_candidates.commit_and_adopt_in_state(
        job_id, state, drafts, actor="user", allow_protected=False,
        defer_downstream=True)

    assert save_calls == []
    assert txn["staged"] == 2 and txn["changed"] == 2
    assert txn["changed_indexes"] == [0, 1]
    assert len(txn["adopted_decisions"]) == 2
    assert txn["deferred_staged_offsets"] == []
    assert txn["state"] is not state
    assert _version(txn["state"]) == old_version
    assert [pair["target"] for pair in txn["state"]["pairs"]] == [
        "新译文一。", "新译文二。"]
    assert core.job_state_path(job_id).read_bytes() == before_bytes
    assert core.load_job_state(job_id)["pairs"][0]["target"] == "旧译文第1段。"

    # Failed caller save leaves the on-disk snapshot untouched.
    def broken_save(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(core, "save_job_state", broken_save)
    with pytest.raises(OSError, match="disk full"):
        core.save_job_state(job_id, txn["state"])
    assert core.job_state_path(job_id).read_bytes() == before_bytes

    # Caller runs unified propagation and one save.
    monkeypatch.setattr(core, "save_job_state", counting_save)
    core._mark_translation_truth_changed(
        job_id, txn["state"], txn["changed_indexes"], "全书涟漪批量回写",
        actor="user", action="book_bible_ripple", defer_tm=True,
        deferred_staged_offsets=txn["deferred_staged_offsets"])
    core.save_job_state(job_id, txn["state"])
    assert save_calls == [job_id]

    reloaded = core.load_job_state(job_id)
    assert _version(reloaded) == old_version + 1
    assert [pair["target"] for pair in reloaded["pairs"]] == [
        "新译文一。", "新译文二。"]
    adopted = [record for record in tc.candidate_records(reloaded)
               if record["status"] == tc.STATUS_ADOPTED]
    assert len(adopted) == 2
    assert len([item for item in reloaded.get("human_actions") or []
                if item.get("action") == "candidate_adopted"]) == 2


def test_commit_and_adopt_default_save_failure_preserves_disk_then_retries_once(
        job_env, monkeypatch):
    job_id = "oc302-commit-default-failure"
    state = _make_job(job_id, count=2, annotations=True)
    old_version = _version(state)
    staged_file = core.job_dir(job_id) / STAGING_DIR_NAME / "0.json"
    assert save_staged_annotation(
        job_id, 0, 0, [{"segment_index": 0, "notes": []}], "fp-0") is True
    before_bytes = core.job_state_path(job_id).read_bytes()
    staged_bytes = staged_file.read_bytes()
    drafts = [
        _draft(0, "重试后的新译文一。", state["pairs"][0]),
        _draft(1, "重试后的新译文二。", state["pairs"][1]),
    ]

    real_save = core.save_job_state

    def broken_save(*_args, **_kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(core, "save_job_state", broken_save)
    with pytest.raises(OSError, match="simulated disk full"):
        engine_candidates.commit_and_adopt_in_state(
            job_id, state, drafts, actor="user", allow_protected=False)

    assert core.job_state_path(job_id).read_bytes() == before_bytes
    assert staged_file.is_file() and staged_file.read_bytes() == staged_bytes
    after_failure = core.load_job_state(job_id)
    assert [pair["target"] for pair in after_failure["pairs"]] == [
        "旧译文第1段。", "旧译文第2段。"]
    assert tc.candidate_records(after_failure) == []
    assert not any(item.get("action") == "candidate_adopted"
                   for item in after_failure.get("human_actions") or [])

    save_calls = []

    def counting_save(jid, payload):
        save_calls.append(jid)
        return real_save(jid, payload)

    monkeypatch.setattr(core, "save_job_state", counting_save)
    result = engine_candidates.commit_and_adopt_in_state(
        job_id, core.load_job_state(job_id), drafts,
        actor="user", allow_protected=False)
    assert save_calls == [job_id]
    assert result["changed"] == 2
    assert result["changed_indexes"] == [0, 1]
    assert len(result["adopted_decisions"]) == 2
    assert not staged_file.exists(), "staged annotation clears after successful save"

    reloaded = core.load_job_state(job_id)
    assert [pair["target"] for pair in reloaded["pairs"]] == [
        "重试后的新译文一。", "重试后的新译文二。"]
    assert _version(reloaded) == old_version + 2
    records = [record for record in tc.candidate_records(reloaded)
               if record["status"] == tc.STATUS_ADOPTED]
    assert len(records) == 2
    assert sorted(record["adopted_revision"] for record in records) == [
        old_version + 1, old_version + 2]
