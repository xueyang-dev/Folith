"""PR-B kernel contract: deferred candidate stage+adopt and caller-owned save.

The Book Bible batch-commit coordinator (PR-C) needs to stage+adopt candidates
in a working copy with downstream truth propagation deferred, so it can merge
all changed indexes into one propagation call and save once.  Existing single
and batch adoption behavior must stay unchanged.
"""
from __future__ import annotations

import copy
import json
import os
import time

import pytest

import core
from folith import annotation_staging, delivery, models, operation_log
from folith import translation_candidates as tc
from folith.annotation_staging import (
    STAGING_DIR_NAME,
    clear_staged_annotation,
    save_staged_annotation,
)
from folith.application import operations
from folith.engine import book_bible_commit as book_bible_commit
from folith.engine import candidates as engine_candidates
from folith.engine import delivery_state as engine_delivery_state
from folith.engine import segments as engine_segments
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

# ---------------------------------------------------------------------------
# PR-C: Book Bible ripple transaction coordinator + operation layer
# ---------------------------------------------------------------------------

_RIPPLE_OLD = {"rules": [{
    "status": "approved", "version": 1, "speaker": "周衡",
    "addressee": "林岚", "usage": "address", "scope": "book",
    "rendering": "阿岚",
}]}
_RIPPLE_NEW = {"rules": [{
    "status": "approved", "version": 2, "speaker": "周衡",
    "addressee": "林岚", "usage": "address", "scope": "book",
    "rendering": "林小姐",
}]}
_RIPPLE_SOURCE = "周衡见到林岚。"
_RIPPLE_TARGET = "周衡见到阿岚。"


def _ripple_job(job_id, *, count=2, annotations=False):
    pairs = [{
        "segment_uid": f"s{index}",
        "source": _RIPPLE_SOURCE,
        "target": _RIPPLE_TARGET,
        "reviewed": False,
        "review_status": "not_reviewed",
        "target_provenance": "generated",
        "from_tm": False,
    } for index in range(count)]
    state = core.new_job_state("book_bible_ripple.docx")
    state.update({
        "p1_done": True, "p2_done": True,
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
                "0": {"status": "done", "segment_count": count}},
            "annotations": {},
        })
    core.save_job_state(job_id, state)
    return core.load_job_state(job_id)


def _ripple_occurrences(state):
    out = []
    for index, pair in enumerate(state.get("pairs") or []):
        source = str(pair.get("source") or "")
        start = source.index("林岚")
        out.append({
            "segment_uid": str(pair.get("segment_uid") or index),
            "start": start, "end": start + 2, "surface": "林岚",
            "speaker": "周衡", "addressee": "林岚", "usage": "address",
            "status": "confirmed", "chapter": 7, "paragraph": index,
        })
    return out


def _ripple_preview(job_id, *, old=None, new=None, occurrences=None,
                    findings=None):
    state = core.load_job_state(job_id)
    return book_bible_commit.preview_ripple_changes(
        job_id,
        old_rules=_RIPPLE_OLD if old is None else old,
        new_rules=_RIPPLE_NEW if new is None else new,
        occurrences=(_ripple_occurrences(state)
                     if occurrences is None else occurrences),
        findings=findings,
    )


def test_preview_is_read_only_idempotent_with_metadata_baseline_and_findings(job_env):
    job_id = "oc307-preview"
    state = _ripple_job(job_id, count=2)
    sig = tc.pair_signature(state["pairs"][0])
    state["findings"] = [
        {"finding_id": "f-1", "segment_uid": "s0", "baseline": sig},
        {"issue_id": "f-2", "segment_index": 0},
        {"finding_id": "f-3", "segment_uid": "s0",
         "baseline": {**sig, "target": "别的译文"}},
    ]
    core.save_job_state(job_id, state)
    before = copy.deepcopy(state)
    preview = _ripple_preview(job_id)
    repeated = _ripple_preview(job_id)
    assert preview["preview_id"].startswith("rb-")
    assert preview["preview_id"] == repeated["preview_id"]
    assert preview["rows"] == repeated["rows"]
    assert preview["rules_fingerprint"]
    assert preview["evidence_fingerprint"]
    assert preview["approval_fingerprint"] == ""
    assert preview["current_rules_fingerprint"]
    assert preview["tier"] == "book"
    assert len(preview["rows"]) == 2
    row = preview["rows"][0]
    assert row["segment_uid"] == "s0" and row["segment_index"] == 0
    assert row["baseline"] == sig
    assert row["before"] == _RIPPLE_TARGET
    assert row["after"] == "周衡见到林小姐。"
    assert row["edits"][0]["old_text"] == "阿岚"
    assert row["edits"][0]["new_text"] == "林小姐"
    assert row["finding_ids"] == ["f-1", "f-2"]
    assert core.load_job_state(job_id) == before


def test_apply_happy_path_one_save_candidate_journal_tm_cleanup_and_restart(
        job_env, monkeypatch):
    job_id = "oc307-happy"
    state = _ripple_job(job_id, count=2, annotations=True)
    old_version = _version(state)
    staged_file = core.job_dir(job_id) / STAGING_DIR_NAME / "0.json"
    assert save_staged_annotation(
        job_id, 0, 0, [{"segment_index": 0, "notes": []}], "fp-0") is True
    preview = _ripple_preview(job_id)
    assert preview["preview_id"]

    real_save = core.save_job_state
    save_calls = []

    def counting_save(jid, payload):
        save_calls.append((jid, _version(payload)))
        return real_save(jid, payload)

    tm_calls = []

    def fake_invalidate_tm(state_arg, indexes, reason, **kwargs):
        tm_calls.append((list(indexes), reason))
        return True

    monkeypatch.setattr(core, "save_job_state", counting_save)
    monkeypatch.setattr(core, "invalidate_tm_for_segments", fake_invalidate_tm)
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)

    assert result["status"] == "applied" and result["saved"] is True
    assert result["changed_indexes"] == [0, 1]
    assert len(result["applied"]) == 2
    assert result["operation_id"]
    assert [item["segment_index"] for item in result["applied"]] == [0, 1]
    assert all(item["candidate_id"] for item in result["applied"])
    assert save_calls == [(job_id, old_version + 1)]
    assert tm_calls and tm_calls[0][0] == [0, 1]
    assert not staged_file.exists()

    reloaded = core.load_job_state(job_id)
    assert [pair["target"] for pair in reloaded["pairs"]] == [
        "周衡见到林小姐。", "周衡见到林小姐。"]
    assert _version(reloaded) == old_version + 1
    records = tc.candidate_records(reloaded)
    assert len(records) == 2
    assert all(record["origin"] == tc.ORIGIN_BOOK_BIBLE_RIPPLE
               for record in records)
    assert all(record["status"] == tc.STATUS_ADOPTED for record in records)
    assert [item["action"] for item in reloaded.get("human_actions") or []].count(
        "candidate_adopted") == 2
    entry = reloaded["operation_log"][0]
    assert entry["operation"] == "apply_book_bible_ripple"
    assert entry["permission"] == operation_log.PERMISSION_NEEDS_CONFIRMATION
    assert entry["origin"] == preview["preview_id"]
    assert entry["created_count"] == 2
    sidecar = operation_log.read_operation_log(job_id)
    assert any(row.get("operation_id") == result["operation_id"]
               for row in sidecar)


def test_selected_subset_and_target_edit_skip_while_other_rows_apply(job_env):
    job_id = "oc307-selected"
    state = _ripple_job(job_id, count=3)
    preview = _ripple_preview(job_id)
    # Select only the first and second rows; third stays untouched.
    result = operations.apply_book_bible_ripple(
        job_id, preview, selected=[0, 1], actor="user", confirmed=True)
    assert [row["segment_index"] for row in result["applied"]] == [0, 1]
    skipped = {row["segment_index"]: row for row in result["skipped"]}
    assert skipped[2]["reason"] == "not_selected"
    reloaded = core.load_job_state(job_id)
    assert reloaded["pairs"][0]["target"] == "周衡见到林小姐。"
    assert reloaded["pairs"][1]["target"] == "周衡见到林小姐。"
    assert reloaded["pairs"][2]["target"] == _RIPPLE_TARGET

    # A manual target edit after preview skips only that row.
    job2 = "oc307-target-changed"
    state = _ripple_job(job2, count=2)
    preview2 = _ripple_preview(job2)
    state = core.load_job_state(job2)
    state["pairs"][0]["target"] = "手改后的译文。"
    core.save_job_state(job2, state)
    result2 = operations.apply_book_bible_ripple(
        job2, preview2, actor="user", confirmed=True)
    assert result2["status"] == "partial"
    assert [row["segment_index"] for row in result2["applied"]] == [1]
    skipped = {row["segment_index"]: row for row in result2["skipped"]}
    assert skipped[0]["reason"] == "target_changed"
    reloaded = core.load_job_state(job2)
    assert reloaded["pairs"][0]["target"] == "手改后的译文。"
    assert reloaded["pairs"][1]["target"] == "周衡见到林小姐。"
    assert _version(reloaded) == 1

    # All rows conflict -> no save, no journal, no candidate.
    job3 = "oc307-all-conflict"
    _ripple_job(job3, count=2)
    preview3 = _ripple_preview(job3)
    state = core.load_job_state(job3)
    state["pairs"][0]["target"] = "手改一。"
    state["pairs"][1]["target"] = "手改二。"
    core.save_job_state(job3, state)
    before_bytes = core.job_state_path(job3).read_bytes()
    before = core.load_job_state(job3)
    result3 = operations.apply_book_bible_ripple(
        job3, preview3, actor="user", confirmed=True)
    assert result3["saved"] is False and result3["applied"] == []
    assert {row["reason"] for row in result3["skipped"]} == {"target_changed"}
    assert core.job_state_path(job3).read_bytes() == before_bytes
    assert core.load_job_state(job3) == before
    assert not before.get("operation_log")


def test_draft_pending_candidate_and_uid_drift_are_skipped(job_env):
    job_id = "oc307-protected"
    state = _ripple_job(job_id, count=4)
    preview = _ripple_preview(job_id)
    # Draft on s0.
    engine_segments.save_translation_drafts(
        job_id, {"s0": {"text": "正在编辑的草稿", "baseline": "旧译。"}})
    draft_path = core.job_dir(job_id) / core.TRANSLATION_DRAFTS_FILE
    draft_bytes = draft_path.read_bytes()
    # Existing pending candidate on s1.
    state = core.load_job_state(job_id)
    state.setdefault("translation_candidates", []).append({
        "candidate_id": "cand-old-pending", "segment_uid": "s1",
        "segment_index": 1, "status": tc.STATUS_PENDING,
        "candidate_target": "旧待审候选。",
        "baseline": tc.pair_signature(state["pairs"][1]),
        "origin": tc.ORIGIN_TARGETED, "finding_ids": [],
    })
    # UID drift on s2.
    state["pairs"][2]["segment_uid"] = "s2-moved"
    core.save_job_state(job_id, state)

    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert [row["segment_index"] for row in result["applied"]] == [3]
    skipped = {row["segment_index"]: row for row in result["skipped"]}
    assert skipped[0]["reason"] == "protected:cat_draft"
    assert "草稿" in skipped[0]["detail"]
    assert skipped[1]["reason"] == "protected:pending_candidate"
    assert skipped[2]["reason"] == "segment_uid_mismatch"
    assert draft_path.read_bytes() == draft_bytes
    reloaded = core.load_job_state(job_id)
    assert tc.by_id(reloaded, "cand-old-pending")["status"] == tc.STATUS_PENDING
    assert len(tc.candidate_records(reloaded)) == 2  # old pending + one applied
    assert reloaded["pairs"][0]["target"] == _RIPPLE_TARGET
    assert reloaded["pairs"][3]["target"] == "周衡见到林小姐。"


def test_protection_flags_source_and_review_changes_are_item_reasons(job_env):
    job_id = "oc307-flags"
    state = _ripple_job(job_id, count=9)
    preview = _ripple_preview(job_id)
    state = core.load_job_state(job_id)
    mutations = [
        {"human_edited": True},
        {"human_accepted": True},
        {"locked": True},
        {"readonly": True},
        {"excluded": True},
        {"reviewed": True},
        {"confirmed": True},
        {"source": "完全不同的原文。"},
        {"review_status": "reviewed"},
    ]
    for index, update in enumerate(mutations):
        state["pairs"][index].update(update)
    core.save_job_state(job_id, state)
    before_bytes = core.job_state_path(job_id).read_bytes()
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert result["saved"] is False and result["applied"] == []
    reasons = {row["segment_index"]: row["reason"]
               for row in result["skipped"]}
    assert reasons[0] == "protected:human_edited"
    assert reasons[1] == "protected:human_accepted"
    assert reasons[2] == "protected:locked"
    assert reasons[3] == "protected:readonly"
    assert reasons[4] == "protected:excluded"
    assert reasons[5] == "protected:reviewed"
    assert reasons[6] == "protected:human_confirmed"
    assert reasons[7] == "source_changed"
    assert reasons[8] in {"protected:reviewed", "review_state_changed"}
    assert core.job_state_path(job_id).read_bytes() == before_bytes


def test_source_quality_blocked_row_is_skipped_while_other_row_applies(
        job_env, monkeypatch):
    job_id = "oc307-source-quality"
    _ripple_job(job_id, count=2)
    preview = _ripple_preview(job_id)

    original = core._audit_source_quality_for_state

    def fake_audit(state, *args, **kwargs):
        report = original(state, *args, **kwargs)
        report = dict(report)
        report["flags"] = [{"segment_index": 0, "confirmed": False,
                            "resolved": False}]
        return report

    monkeypatch.setattr(core, "_audit_source_quality_for_state", fake_audit)
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert [row["segment_index"] for row in result["applied"]] == [1]
    skipped = {row["segment_index"]: row for row in result["skipped"]}
    assert skipped[0]["reason"] == "source_unconfirmed"


def test_stale_rule_approval_and_evidence_fingerprints_reject_whole_batch(job_env):
    # Rule fingerprint changes after preview.
    job_id = "oc307-stale-rules"
    state = _ripple_job(job_id, count=1)
    state["glossary"] = [{
        "id": "g-lin", "source": "林岚", "preferred": "林岚",
        "target": "林岚", "status": "locked", "behavior": "translate",
        "scope": "document", "evidence": [{"evidence_type": "user"}],
    }]
    core.save_job_state(job_id, state)
    preview = _ripple_preview(job_id)
    state = core.load_job_state(job_id)
    state["glossary"][0]["preferred"] = "林岚新"
    state["glossary"][0]["target"] = "林岚新"
    core.save_job_state(job_id, state)
    before_bytes = core.job_state_path(job_id).read_bytes()
    with pytest.raises(ValueError, match="规则或证据已变化"):
        operations.apply_book_bible_ripple(
            job_id, preview, actor="user", confirmed=True)
    assert core.job_state_path(job_id).read_bytes() == before_bytes

    # Approval version/rules change after preview.
    job_id = "oc307-stale-approval"
    state = _ripple_job(job_id, count=1)
    state["book_bible_approval"] = {
        "schema_version": 1,
        "work_order": {"order_id": "bo-1", "version": 1,
                       "status": "approved", "approved_version": 1},
        "proposals": [],
        "approved_rules": [{
            "rule_id": "r-1", "version": 1, "status": "approved",
            "speaker": "周衡", "addressee": "林岚", "usage": "address",
            "scope": "book", "rendering": "林小姐",
            "order_id": "bo-1", "order_version": 1,
        }],
    }
    core.save_job_state(job_id, state)
    preview = _ripple_preview(job_id)
    state = core.load_job_state(job_id)
    state["book_bible_approval"]["approved_rules"][0]["rendering"] = "新译名"
    core.save_job_state(job_id, state)
    before_bytes = core.job_state_path(job_id).read_bytes()
    with pytest.raises(ValueError, match="规则或证据已变化"):
        operations.apply_book_bible_ripple(
            job_id, preview, actor="user", confirmed=True)
    assert core.job_state_path(job_id).read_bytes() == before_bytes

    # Evidence/occurrence records change after preview.
    job_id = "oc307-stale-evidence"
    state = _ripple_job(job_id, count=1)
    occurrences = _ripple_occurrences(state)
    state["book_bible_occurrences"] = copy.deepcopy(occurrences)
    core.save_job_state(job_id, state)
    preview = book_bible_commit.preview_ripple_changes(
        job_id, old_rules=_RIPPLE_OLD, new_rules=_RIPPLE_NEW)
    state = core.load_job_state(job_id)
    state["book_bible_occurrences"][0]["speaker"] = "林知夏"
    core.save_job_state(job_id, state)
    before_bytes = core.job_state_path(job_id).read_bytes()
    with pytest.raises(ValueError, match="规则或证据已变化"):
        operations.apply_book_bible_ripple(
            job_id, preview, actor="user", confirmed=True)
    assert core.job_state_path(job_id).read_bytes() == before_bytes


def test_verification_failure_rolls_back_single_row_and_keeps_other_row(
        job_env, monkeypatch):
    job_id = "oc307-verification-failure"
    _ripple_job(job_id, count=2)
    preview = _ripple_preview(job_id)
    real_recheck = core._recheck_delivery_invariants_for_segments

    def failing_recheck(state, indexes, **kwargs):
        real_recheck(state, indexes, **kwargs)
        if 0 in list(indexes):
            state.setdefault("findings", []).append({
                "finding_id": "verify-fail-0", "type": "delivery_invariant",
                "severity": "blocking", "segment_index": 0,
                "reason": "复验失败", "resolved": False,
            })

    monkeypatch.setattr(core, "_recheck_delivery_invariants_for_segments",
                        failing_recheck)
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert result["status"] == "partial"
    assert [row["segment_index"] for row in result["applied"]] == [1]
    skipped = {row["segment_index"]: row for row in result["skipped"]}
    assert skipped[0]["reason"] == "verification_failed"
    assert "回滚" in skipped[0]["detail"]
    reloaded = core.load_job_state(job_id)
    assert reloaded["pairs"][0]["target"] == _RIPPLE_TARGET
    assert reloaded["pairs"][1]["target"] == "周衡见到林小姐。"
    assert _version(reloaded) == 1
    candidates = tc.candidate_records(reloaded)
    failed = [record for record in candidates
              if record["segment_uid"] == "s0"]
    assert len(failed) == 1
    assert failed[0]["status"] in {tc.STATUS_FAILED, tc.STATUS_STALE}
    assert failed[0]["conflict"] == "verification_failed"
    assert not any(item.get("finding_id") == "candidate:cand-oc307-verification-failure-00001"
                   for item in reloaded.get("human_actions") or [])


def test_finding_resolution_report_tracks_only_matchable_ids(job_env):
    job_id = "oc307-finding-report"
    _ripple_job(job_id, count=1)
    state = core.load_job_state(job_id)
    sig = tc.pair_signature(state["pairs"][0])
    state["findings"] = [
        {"finding_id": "f-old", "type": "glossary", "segment_uid": "s0",
         "baseline": sig, "resolved": False, "reason": "旧冲突"},
        {"finding_id": "f-unrelated", "type": "review", "segment_uid": "s0",
         "baseline": sig, "resolved": False, "reason": "无关问题"},
    ]
    core.save_job_state(job_id, state)
    preview = _ripple_preview(job_id)
    # Simulate the live recheck resolving the old conflict but leaving the
    # unrelated finding open.
    def resolve_old(state_arg, indexes, **kwargs):
        for finding in state_arg.get("findings") or []:
            if finding.get("finding_id") == "f-old":
                finding["resolved"] = True

    import folith.engine.glossary_ops as real_glossary_ops
    # Monkeypatch the module functions used by the coordinator.
    old_segment_refresh = real_glossary_ops._refresh_segment_term_conflicts
    old_entity_refresh = real_glossary_ops._refresh_entity_consistency
    real_recheck = core._recheck_delivery_invariants_for_segments
    try:
        core._recheck_delivery_invariants_for_segments = resolve_old
        real_glossary_ops._refresh_segment_term_conflicts = lambda state, **kw: None
        real_glossary_ops._refresh_entity_consistency = lambda state, **kw: None
        result = operations.apply_book_bible_ripple(
            job_id, preview, actor="user", confirmed=True)
    finally:
        core._recheck_delivery_invariants_for_segments = real_recheck
        real_glossary_ops._refresh_segment_term_conflicts = old_segment_refresh
        real_glossary_ops._refresh_entity_consistency = old_entity_refresh
    assert result["applied"][0]["finding_ids"] == ["f-old", "f-unrelated"]
    assert result["applied"][0]["verification"] == {
        "resolved_finding_ids": ["f-old"],
        "remaining_finding_ids": ["f-unrelated"],
    }
    reloaded = core.load_job_state(job_id)
    assert next(f for f in reloaded["findings"]
                if f["finding_id"] == "f-unrelated")["resolved"] is False


def test_save_failure_leaves_disk_tm_staging_and_journal_untouched_then_retries(
        job_env, monkeypatch):
    job_id = "oc307-save-failure"
    state = _ripple_job(job_id, count=2, annotations=True)
    old_version = _version(state)
    staged_file = core.job_dir(job_id) / STAGING_DIR_NAME / "0.json"
    assert save_staged_annotation(
        job_id, 0, 0, [{"segment_index": 0, "notes": []}], "fp-0") is True
    staged_bytes = staged_file.read_bytes()
    preview = _ripple_preview(job_id)
    before_bytes = core.job_state_path(job_id).read_bytes()
    before_state = core.load_job_state(job_id)
    tm_calls = []
    monkeypatch.setattr(
        core, "invalidate_tm_for_segments",
        lambda *args, **kwargs: tm_calls.append(True) or True)
    real_save = core.save_job_state

    def broken_save(*_args, **_kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(core, "save_job_state", broken_save)
    with pytest.raises(OSError, match="simulated disk full"):
        operations.apply_book_bible_ripple(
            job_id, preview, actor="user", confirmed=True)
    assert core.job_state_path(job_id).read_bytes() == before_bytes
    assert staged_file.is_file() and staged_file.read_bytes() == staged_bytes
    assert tm_calls == []
    assert tc.candidate_records(core.load_job_state(job_id)) == []
    assert not (core.job_dir(job_id) / operation_log.OPERATION_LOG_FILE).exists()
    assert not any(item.get("action") == "candidate_adopted"
                   for item in before_state.get("human_actions") or [])

    save_calls = []

    def counting_save(jid, payload):
        save_calls.append(jid)
        return real_save(jid, payload)

    monkeypatch.setattr(core, "save_job_state", counting_save)
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert result["status"] == "applied" and result["saved"] is True
    assert save_calls == [job_id]
    assert tm_calls == [True]
    assert not staged_file.exists()
    reloaded = core.load_job_state(job_id)
    assert _version(reloaded) == old_version + 1
    assert [pair["target"] for pair in reloaded["pairs"]] == [
        "周衡见到林小姐。", "周衡见到林小姐。"]
    assert len([record for record in tc.candidate_records(reloaded)
                if record["status"] == tc.STATUS_ADOPTED]) == 2
    assert (core.job_dir(job_id) / operation_log.OPERATION_LOG_FILE).is_file()


def test_post_save_cleanup_failure_warns_without_rolling_back_text(
        job_env, monkeypatch):
    job_id = "oc307-post-save-warning"
    state = _ripple_job(job_id, count=1, annotations=True)
    staged_file = core.job_dir(job_id) / STAGING_DIR_NAME / "0.json"
    assert save_staged_annotation(
        job_id, 0, 0, [{"segment_index": 0, "notes": []}], "fp-0") is True

    def fail_tm(*_args, **_kwargs):
        raise OSError("TM write failed")

    monkeypatch.setattr(core, "invalidate_tm_for_segments", fail_tm)
    real_clear = annotation_staging.clear_staged_annotation
    clear_calls = []

    def spy_clear(jid, offset, **kwargs):
        clear_calls.append(offset)
        return real_clear(jid, offset, **kwargs)

    monkeypatch.setattr(annotation_staging, "clear_staged_annotation", spy_clear)
    preview = _ripple_preview(job_id)
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert result["saved"] is True
    assert result["warnings"] and "TM" in result["warnings"][0]
    assert clear_calls == [0]
    assert not staged_file.exists()
    reloaded = core.load_job_state(job_id)
    assert reloaded["pairs"][0]["target"] == "周衡见到林小姐。"
    assert _version(reloaded) == _version(state) + 1


def test_same_segment_multiple_occurrences_merge_one_candidate_and_findings(job_env):
    job_id = "oc307-multi-occurrence"
    state = _ripple_job(job_id, count=1)
    source = "周衡叫林岚，随后又对林岚说话。"
    target = "周衡叫阿岚，随后又对阿岚说话。"
    state["pairs"][0]["source"] = source
    state["pairs"][0]["target"] = target
    state["paras"] = [source]
    first = source.index("林岚")
    second = source.index("林岚", first + 1)
    state["findings"] = [
        {"finding_id": "f-a", "segment_uid": "s0",
         "baseline": tc.pair_signature(state["pairs"][0])},
        {"finding_id": "f-b", "segment_uid": "s0"},
    ]
    core.save_job_state(job_id, state)
    occurrences = [
        {"segment_uid": "s0", "start": first, "end": first + 2,
         "surface": "林岚", "speaker": "周衡", "addressee": "林岚",
         "usage": "address", "status": "confirmed", "chapter": 7,
         "paragraph": 0},
        {"segment_uid": "s0", "start": second, "end": second + 2,
         "surface": "林岚", "speaker": "周衡", "addressee": "林岚",
         "usage": "address", "status": "confirmed", "chapter": 7,
         "paragraph": 0},
    ]
    preview = _ripple_preview(job_id, occurrences=occurrences)
    assert len(preview["rows"]) == 1
    row = preview["rows"][0]
    assert row["finding_ids"] == ["f-a", "f-b"]
    assert len(row["edits"]) == 2
    assert row["after"] == "周衡叫林小姐，随后又对林小姐说话。"
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert len(result["applied"]) == 1
    assert result["applied"][0]["finding_ids"] == ["f-a", "f-b"]
    reloaded = core.load_job_state(job_id)
    assert reloaded["pairs"][0]["target"] == "周衡叫林小姐，随后又对林小姐说话。"
    records = tc.candidate_records(reloaded)
    assert len(records) == 1
    assert records[0]["finding_ids"] == ["f-a", "f-b"]
    assert len(records[0]["checks"] or {}) == 0
    assert records[0]["origin"] == tc.ORIGIN_BOOK_BIBLE_RIPPLE


def test_permission_model_and_journal_contract(job_env):
    assert operations.OPERATIONS[
        operations.OPERATION_APPLY_BOOK_BIBLE_RIPPLE].permission is         operations.Permission.DANGEROUS
    assert operations.OPERATIONS[
        operations.OPERATION_APPLY_BOOK_BIBLE_RIPPLE].requires_confirmation
    job_id = "oc307-permission"
    _ripple_job(job_id, count=1)
    preview = _ripple_preview(job_id)
    before = core.job_state_path(job_id).read_bytes()
    with pytest.raises(operations.ConfirmationRequiredError):
        operations.apply_book_bible_ripple(
            job_id, preview, actor="user", confirmed=False)
    with pytest.raises(operations.OperationError, match="模型"):
        operations.apply_book_bible_ripple(
            job_id, preview, actor="model", confirmed=True)
    with pytest.raises(PermissionError):
        book_bible_commit.apply_book_bible_ripple(
            job_id, preview, actor="llm", confirmed=True)
    assert core.job_state_path(job_id).read_bytes() == before
    assert tc.candidate_records(core.load_job_state(job_id)) == []
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    reloaded = core.load_job_state(job_id)
    entry = reloaded["operation_log"][0]
    assert entry["operation"] == "apply_book_bible_ripple"
    assert entry["permission"] == operation_log.PERMISSION_NEEDS_CONFIRMATION
    assert entry["source"] == operations.SOURCE_GUI
    assert entry["author"] == "user"
    assert entry["origin"] == preview["preview_id"]
    assert entry["candidate_ids"] == [result["applied"][0]["candidate_id"]]
    assert reloaded["pairs"][0]["target"] == "周衡见到林小姐。"


def test_settings_only_branch_saves_once_without_truth_or_tm_changes(
        job_env, monkeypatch):
    job_id = "oc307-settings-only"
    state = _ripple_job(job_id, count=1)
    old_version = _version(state)
    tm_calls = []
    monkeypatch.setattr(
        core, "invalidate_tm_for_segments",
        lambda *args, **kwargs: tm_calls.append(True) or True)
    calls = []
    real_save = core.save_job_state

    def counting_save(jid, payload):
        calls.append(jid)
        return real_save(jid, payload)

    monkeypatch.setattr(core, "save_job_state", counting_save)
    preview = {
        "preview_id": "settings-preview-1",
        "kind": "settings",
        "rows": [],
        "settings": {
            "glossary": [{
                "source": "林岚", "target": "兰", "status": "locked",
                "aliases": ["岚"],
            }],
            "entities": [{
                "source_form": "周衡", "preferred_target": "衡",
                "entity_type": "person",
            }],
        },
    }
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert result["saved"] is True and result["changed_indexes"] == []
    assert result["settings_changed"] is True
    assert calls == [job_id]
    assert tm_calls == []
    reloaded = core.load_job_state(job_id)
    assert _version(reloaded) == old_version
    assert reloaded["pairs"][0]["target"] == _RIPPLE_TARGET
    assert any(entry["source"] == "林岚"
               and entry["preferred"] == "兰"
               for entry in reloaded["glossary"])
    assert any(record.get("source_form") == "周衡"
               and record.get("preferred_target") == "衡"
               for record in reloaded["entity_registry"])
    assert reloaded["operation_log"][0]["operation"] == \
        "apply_book_bible_ripple"
    assert tc.candidate_records(reloaded) == []

def test_old_task_without_segment_uids_is_assigned_and_applied(job_env):
    job_id = "oc307-legacy-uids"
    state = core.new_job_state("legacy_ripple.docx")
    state.update({
        "p1_done": True, "p2_done": True,
        "paras": [_RIPPLE_SOURCE],
        "pairs": [{
            "source": _RIPPLE_SOURCE, "target": _RIPPLE_TARGET,
            "reviewed": False, "review_status": "not_reviewed",
            "target_provenance": "generated", "from_tm": False,
        }],
        "findings": [], "review_stats": {},
    })
    core.save_job_state(job_id, state)
    start = _RIPPLE_SOURCE.index("林岚")
    occurrences = [{
        "start": start, "end": start + 2, "surface": "林岚",
        "speaker": "周衡", "addressee": "林岚", "usage": "address",
        "status": "confirmed", "chapter": 7, "paragraph": 0,
    }]
    preview = book_bible_commit.preview_ripple_changes(
        job_id, old_rules=_RIPPLE_OLD, new_rules=_RIPPLE_NEW,
        occurrences=occurrences)
    assert preview["rows"][0]["segment_uid"] == f"seg-{job_id}-0000"
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert result["status"] == "applied"
    reloaded = core.load_job_state(job_id)
    pair = reloaded["pairs"][0]
    assert pair["segment_uid"] == f"seg-{job_id}-0000"
    assert pair["target"] == "周衡见到林小姐。"


# ---------------------------------------------------------------------------
# PR-E: post-save cleanup compensation, diagnostics and performance
# ---------------------------------------------------------------------------

def _seed_tm_entry(state, source="周衡见到林岚。", target="周衡见到阿岚。"):
    from folith.engine.tm_store import tm_project_id

    key = core.tm_scope_key("简体中文", source)
    core.save_tm({key: core.tm_record(target, "简体中文")},
                 tm_project_id(state))
    loaded_tm = core.load_tm(tm_project_id(state))
    return key, loaded_tm


def _tm_has_key(state, key):
    from folith.engine.tm_store import tm_project_id

    return key in (core.load_tm(tm_project_id(state)) or {})


def _benchmark_job(job_id, page_count=300, paragraphs_per_page=5):
    count = int(page_count) * int(paragraphs_per_page)
    pairs = [{
        "segment_uid": f"p{index // paragraphs_per_page + 1}"
                       f"-s{index % paragraphs_per_page + 1}",
        "source": "周衡见到林岚。",
        "target": _RIPPLE_TARGET,
        "reviewed": False, "review_status": "not_reviewed",
        "target_provenance": "generated", "from_tm": False,
    } for index in range(count)]
    state = core.new_job_state("three_hundred_pages.docx")
    state.update({
        "p1_done": True, "p2_done": True,
        "target_lang": "简体中文",
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "findings": [], "review_stats": {},
    })
    core.save_job_state(job_id, state)
    return core.load_job_state(job_id)


def _benchmark_preview(job_id, state, start, count):
    occurrences = []
    for index in range(start, start + count):
        occurrences.append({
            "segment_uid": state["pairs"][index]["segment_uid"],
            "start": 4, "end": 6, "surface": "林岚",
            "speaker": "周衡", "addressee": "林岚", "usage": "address",
            "status": "confirmed", "chapter": 1, "paragraph": index,
        })
    return book_bible_commit.preview_ripple_changes(
        job_id, old_rules=_RIPPLE_OLD, new_rules=_RIPPLE_NEW,
        occurrences=occurrences)


def _apply_budget_seconds():
    """#1151: relax the UI-blocking budget on shared CI runners only."""
    return 1.5 if os.environ.get("CI") else 0.5


def test_post_save_cleanup_order_partial_failure_and_restart_compensation(
        job_env, monkeypatch):
    job_id = "oc313-cleanup-compensation"
    state = _ripple_job(job_id, count=2, annotations=True)
    state["target_lang"] = "简体中文"
    core.save_job_state(job_id, state)
    tm_key, _tm = _seed_tm_entry(state)
    staged_file = core.job_dir(job_id) / STAGING_DIR_NAME / "0.json"
    assert save_staged_annotation(
        job_id, 0, 0, [{"segment_index": 0, "notes": []}], "fp-0") is True
    preview = _ripple_preview(job_id)

    calls = []
    real_tm = core.invalidate_tm_for_segments
    real_clear = annotation_staging.clear_staged_annotation

    def failing_tm(state_arg, indexes, reason, **kwargs):
        calls.append("tm")
        raise OSError("TM write failed")

    def failing_clear(jid, offset, **kwargs):
        calls.append(("staged", offset))
        raise OSError("staging unlink failed")

    monkeypatch.setattr(core, "invalidate_tm_for_segments", failing_tm)
    monkeypatch.setattr(annotation_staging, "clear_staged_annotation",
                        failing_clear)
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert result["saved"] is True and result["status"] == "applied"
    assert result["cleanup"]["order"] == [
        "invalidate_tm_for_segments", "clear_staged_annotation"]
    assert result["cleanup"]["cleanup_pending"] is True
    assert result["cleanup"]["retryable"] is True
    assert result["cleanup_pending"] is True
    assert result["cleanup"]["tm_ok"] is False
    assert result["cleanup"]["staged_failed"] == [0]
    assert len(result["warnings"]) == 2
    assert any("TM" in item for item in result["warnings"])
    assert any("临时批注" in item for item in result["warnings"])
    assert calls == ["tm", ("staged", 0)]
    assert staged_file.is_file() and _tm_has_key(state, tm_key)
    saved_before = core.load_job_state(job_id)
    saved_keys = set(saved_before.keys())

    # Simulate a process restart: fresh load + restored external helpers.
    monkeypatch.setattr(core, "invalidate_tm_for_segments", real_tm)
    monkeypatch.setattr(annotation_staging, "clear_staged_annotation",
                        real_clear)
    repository.invalidate_cache()
    reloaded = core.load_job_state(job_id)
    assert reloaded["pairs"][0]["target"] == "周衡见到林小姐。"

    retry = book_bible_commit.retry_book_bible_ripple_cleanup(
        job_id, preview_id=result["preview_id"])
    assert retry["ok"] is True and retry["status"] == "compensated"
    assert retry["changed"] is True and retry["compensated"] is True
    assert retry["changed_indexes"] == [0, 1]
    assert retry["deferred_staged_offsets"] == [0]
    assert retry["staged_offsets_cleared"] == [0]
    assert retry["tm_invalidated"] is True
    assert retry["warnings"] == []
    assert not staged_file.exists()
    assert not _tm_has_key(state, tm_key)
    after_retry = core.load_job_state(job_id)
    assert after_retry == reloaded
    assert set(after_retry.keys()) == saved_keys
    assert "diagnostics" not in after_retry

    # Retrying the compensation again is a no-op and still warning-free.
    again = book_bible_commit.compensate_post_save_cleanup(
        job_id, preview_id=result["preview_id"])
    assert again["ok"] is True
    assert again["status"] == "clean"
    assert again["changed"] is False
    assert again["already_clean"] is True
    assert again["warnings"] == []
    assert again["staged_offsets_cleared"] == []
    assert again["tm_invalidated"] is False
    assert core.load_job_state(job_id) == after_retry


def test_cleanup_order_tm_before_staged_on_success_and_reapply_auto_retry(
        job_env, monkeypatch):
    original_tm = core.invalidate_tm_for_segments
    original_clear = annotation_staging.clear_staged_annotation
    job_id = "oc313-cleanup-order"
    state = _ripple_job(job_id, count=1, annotations=True)
    state["target_lang"] = "简体中文"
    core.save_job_state(job_id, state)
    tm_key, _tm = _seed_tm_entry(state)
    staged_file = core.job_dir(job_id) / STAGING_DIR_NAME / "0.json"
    assert save_staged_annotation(
        job_id, 0, 0, [{"segment_index": 0, "notes": []}], "fp-0") is True
    preview = _ripple_preview(job_id)
    order = []
    monkeypatch.setattr(
        core, "invalidate_tm_for_segments",
        lambda *args, **kwargs: order.append("tm") or True)
    real_clear = annotation_staging.clear_staged_annotation

    def spy_clear(jid, offset, **kwargs):
        order.append(("staged", offset))
        return real_clear(jid, offset, **kwargs)

    monkeypatch.setattr(annotation_staging, "clear_staged_annotation", spy_clear)
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert order == ["tm", ("staged", 0)]
    assert result["cleanup"]["order"] == [
        "invalidate_tm_for_segments", "clear_staged_annotation"]
    assert result["cleanup"]["tm_invalidated"] is True
    assert result["cleanup"]["staged_offsets_cleared"] == [0]
    assert result["cleanup_pending"] is False
    assert result["warnings"] == []
    assert not staged_file.exists()

    # Window: cleanup fails after a successful save, then the same preview is
    # re-applied after restart; the old cleanup is compensated automatically
    # without duplicating text/candidates/decisions/truth bumps.
    job2 = "oc313-reapply-auto"
    state2 = _ripple_job(job2, count=1, annotations=True)
    state2["target_lang"] = "简体中文"
    core.save_job_state(job2, state2)
    tm_key2, _tm2 = _seed_tm_entry(state2)
    staged2 = core.job_dir(job2) / STAGING_DIR_NAME / "0.json"
    assert save_staged_annotation(
        job2, 0, 0, [{"segment_index": 0, "notes": []}], "fp-0") is True
    preview2 = _ripple_preview(job2)
    real_tm2 = original_tm
    real_clear2 = original_clear
    monkeypatch.setattr(core, "invalidate_tm_for_segments",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            OSError("TM down")))
    monkeypatch.setattr(annotation_staging, "clear_staged_annotation",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            OSError("staged down")))
    first = operations.apply_book_bible_ripple(
        job2, preview2, actor="user", confirmed=True)
    assert first["saved"] is True and len(first["warnings"]) == 2
    assert staged2.is_file() and _tm_has_key(state2, tm_key2)
    before_reapply = core.load_job_state(job2)
    assert _version(before_reapply) == _version(state2) + 1
    monkeypatch.setattr(core, "invalidate_tm_for_segments", real_tm2)
    monkeypatch.setattr(annotation_staging, "clear_staged_annotation",
                        real_clear2)
    repository.invalidate_cache()
    reapply = operations.apply_book_bible_ripple(
        job2, preview2, actor="user", confirmed=True)
    assert reapply["saved"] is False
    assert reapply["applied"] == []
    assert not staged2.exists()
    assert not _tm_has_key(state2, tm_key2)
    after_reapply = core.load_job_state(job2)
    assert after_reapply["pairs"] == before_reapply["pairs"]
    assert tc.candidate_records(after_reapply) == tc.candidate_records(
        before_reapply)
    assert len(after_reapply.get("human_actions") or []) == len(
        before_reapply.get("human_actions") or [])
    assert after_reapply.get("translation_truth") == \
        before_reapply.get("translation_truth")
    assert len(after_reapply.get("operation_log") or []) == len(
        before_reapply.get("operation_log") or [])
    assert "diagnostics" not in after_reapply


def test_apply_diagnostics_report_scans_timings_cache_and_zero_unsafe_edits(
        job_env):
    job_id = "oc313-benchmark-300p"
    state = _benchmark_job(job_id, page_count=300, paragraphs_per_page=5)
    from folith import incremental_delivery

    warmed = incremental_delivery.warm_delivery_validation_cache(
        state, job_id=job_id)
    assert warmed is not None
    core.save_job_state(job_id, state)
    reports = []
    start = 0
    budget = _apply_budget_seconds()
    for count in (10, 100, 500):
        preview = _benchmark_preview(job_id, state, start, count)
        started = time.perf_counter()
        result = operations.apply_book_bible_ripple(
            job_id, preview, actor="user", confirmed=True)
        elapsed = time.perf_counter() - started
        assert result["saved"] is True and result["status"] == "applied"
        assert len(result["applied"]) == count
        diag = result["diagnostics"]
        assert elapsed < budget, (count, elapsed, diag["timings_ms"])
        assert diag["timings_ms"]["total"] < budget * 1000.0
        assert diag["requested_rows"] == count
        assert diag["applied_rows"] == count
        assert diag["candidates_created"] == count
        assert diag["timings_ms"]["total"] > 0
        assert diag["timings_ms"]["save"] > 0
        assert diag["scan_counts"]["pairs"] == 1500
        assert diag["scan_counts"]["whole_book_scans"] == 5
        assert diag["scan_counts"]["incremental_validation_calls"] == 1
        assert diag["cache"]["incremental_cache_hit"] is True
        assert diag["cache"]["segments_revalidated"] == count
        assert diag["cache"]["segments_reused"] == 1500 - count
        for key in ("wrong_edit", "missed_edit", "needs_review",
                    "unapproved_applied", "locked_overwrite"):
            assert diag["correctness"][key] == 0, (count, key, diag)
            assert diag[key] == 0
        assert diag["performance_report"]["stages"][
            "book_bible_ripple_apply"]["metadata"]["scan_counts"] == \
            diag["scan_counts"]
        assert "stages" in diag["performance"]
        assert json.dumps(diag)  # JSON-serialisable diagnostic record
        reports.append(diag)
        start += count
    # Scan count is constant across 10/100/500 while revalidated work grows
    # linearly with the selected item count (incremental cache reused).
    assert {d["scan_counts"]["whole_book_scans"] for d in reports} == {5}
    assert {d["scan_counts"]["full_scan_segment_visits"] for d in reports} == {
        7500}
    reloaded = core.load_job_state(job_id)
    assert "diagnostics" not in reloaded
    assert "performance_report" not in reloaded
    assert _version(reloaded) == 3
    # Direct full-validation equivalence after the three applies: the state's
    # incremental cache still hits with zero revalidation and its report is
    # identical to the final full gate, including the persisted gate record.
    incremental_report = \
        incremental_delivery.validate_delivery_translation_state_incremental(
            copy.deepcopy(reloaded), [], job_id=job_id)
    stats = incremental_delivery.last_run_stats()
    assert stats["cache_hit"] is True
    assert stats["full_fallback"] is False
    assert stats["segments_revalidated"] == 0
    assert stats["segments_reused"] == 1500
    full_report = core.validate_delivery_translation_state(
        copy.deepcopy(reloaded))
    assert incremental_report == full_report
    assert reloaded["delivery_validation"] == \
        engine_delivery_state._delivery_validation_record(full_report)
    assert reloaded["delivery_status"] == \
        delivery.compute_delivery_status(reloaded)


def test_ripple_and_settings_keep_glossary_versions_history(
        job_env):
    job_id = "oc345-glossary-history"
    state = _benchmark_job(job_id, page_count=300, paragraphs_per_page=5)

    def frozen(version, target, frozen_at):
        entries = [models.normalize_glossary_entry({
            "id": "g-history", "source": "旧词", "target": target,
            "preferred": target, "behavior": "translate",
            "status": "locked", "scope": "document",
        })]
        return {
            "version": version,
            "source_hash": f"source-{version}",
            "entries": entries,
            "frozen_at": frozen_at,
            "glossary_hash": models.glossary_hash(entries),
            "frozen_by": "user",
        }

    v1 = frozen(1, "旧译", "2026-12-01T00:00:00+00:00")
    v2 = frozen(2, "新译", "2026-12-02T00:00:00+00:00")
    state["glossary_versions"] = [copy.deepcopy(v1), copy.deepcopy(v2)]
    state["glossary_frozen"] = copy.deepcopy(v2)
    state["glossary"] = copy.deepcopy(v2["entries"])
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    from folith import incremental_delivery

    warmed = incremental_delivery.warm_delivery_validation_cache(
        state, job_id=job_id)
    assert warmed is not None
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    preview = _benchmark_preview(job_id, state, 0, 100)
    before_truth_version = _version(state)
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert result["saved"] is True and result["status"] == "applied"
    assert len(result["applied"]) == 100
    assert result["diagnostics"]["correctness"]["wrong_edit"] == 0
    assert result["diagnostics"]["correctness"]["missed_edit"] == 0
    assert result["diagnostics"]["correctness"]["needs_review"] == 0

    reloaded = core.load_job_state(job_id)
    assert _version(reloaded) == before_truth_version + 1
    assert reloaded["glossary_versions"] == [v1, v2]
    assert reloaded["glossary_frozen"] == v2
    assert reloaded["glossary"] == v2["entries"]
    assert reloaded["pairs"][0]["target"] == "周衡见到林小姐。"
    assert reloaded["pairs"][99]["target"] == "周衡见到林小姐。"
    assert reloaded["pairs"][100]["target"] == _RIPPLE_TARGET

    incremental_report = \
        incremental_delivery.validate_delivery_translation_state_incremental(
            copy.deepcopy(reloaded), [], job_id=job_id)
    stats = incremental_delivery.last_run_stats()
    assert stats["cache_hit"] is True and stats["full_fallback"] is False
    assert stats["segments_revalidated"] == 0
    assert incremental_report == core.validate_delivery_translation_state(
        copy.deepcopy(reloaded))

    settings_preview = {
        "preview_id": "oc345-settings-glossary-history",
        "kind": "settings",
        "rows": [],
        "settings": {"glossary": [{
            "id": "g-history", "source": "旧词", "target": "定稿",
            "preferred": "定稿", "status": "locked", "scope": "document",
        }]},
    }
    settings_result = operations.apply_book_bible_ripple(
        job_id, settings_preview, actor="user", confirmed=True)
    assert settings_result["saved"] is True
    assert settings_result["settings_changed"] is True
    assert settings_result["applied"] == []
    after_settings = core.load_job_state(job_id)
    assert _version(after_settings) == _version(reloaded)
    versions = after_settings["glossary_versions"]
    assert len(versions) == 3
    assert versions[:2] == [v1, v2]
    appended = versions[2]
    assert appended["version"] == 3
    assert appended["frozen_by"] == "user"
    assert appended["glossary_hash"] == models.glossary_hash(
        appended["entries"])
    assert after_settings["glossary_frozen"] == appended
    assert after_settings["glossary"] == appended["entries"]
    updated = [
        entry for entry in appended["entries"] if entry["id"] == "g-history"
    ]
    assert len(updated) == 1 and updated[0]["preferred"] == "定稿"
    assert v2["entries"][0]["preferred"] == "新译"

    incremental_after = \
        incremental_delivery.validate_delivery_translation_state_incremental(
            copy.deepcopy(after_settings), [], job_id=job_id)
    stats = incremental_delivery.last_run_stats()
    assert stats["full_fallback"] is True
    assert incremental_after == core.validate_delivery_translation_state(
        copy.deepcopy(after_settings))


def test_cross_chapter_entity_conflict_resolves_after_real_rule_rename_recheck(
        job_env):
    job_id = "oc345-cross-chapter-entity"
    sources = [
        "第一章：周衡见到林岚。",
        "第二章：无关段落。",
        "第三章：周衡又见到林岚。",
    ]
    targets = [
        "第一章：周衡见到阿岚。",
        "第二章：无关段落。",
        "第三章：周衡又见到林小姐。",
    ]
    pairs = [{
        "segment_uid": f"seg-{index}",
        "source": source, "target": target,
        "reviewed": False, "review_status": "not_reviewed",
        "target_provenance": "generated", "from_tm": False,
    } for index, (source, target) in enumerate(zip(sources, targets))]
    state = core.new_job_state("cross_chapter.docx")
    state.update({
        "p1_done": True, "p2_done": True, "target_lang": "简体中文",
        "document_profile": {"sections": [
            {"section_id": "ch1", "start_segment": 0,
             "end_segment": 0, "chapter": 1},
            {"section_id": "ch2", "start_segment": 1,
             "end_segment": 1, "chapter": 2},
            {"section_id": "ch3", "start_segment": 2,
             "end_segment": 2, "chapter": 3},
        ]},
        "paras": list(sources), "pairs": pairs,
        "findings": [], "review_stats": {},
        "entity_registry": [{
            "source_form": "林岚", "preferred_target": "林小姐",
            "aliases": [],
            "observations": [
                {"target": "阿岚", "segment_id": 0},
                {"target": "林小姐", "segment_id": 2},
            ],
            "occurrences": [0, 2], "first_seen_segment": 0,
            "status": "locked",
        }],
    })
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    initial_report = core.validate_delivery_translation_state(
        copy.deepcopy(state))
    assert len(initial_report.get("entity_findings") or []) == 1
    core._record_delivery_validation_findings(state, initial_report)
    seeded = [
        finding for finding in state.get("findings") or []
        if finding.get("type") == "entity_conflict"
    ]
    assert len(seeded) == 1 and not seeded[0].get("resolved")
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    from folith import incremental_delivery

    warmed = incremental_delivery.warm_delivery_validation_cache(
        state, job_id=job_id)
    assert warmed is not None
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    occurrences = []
    for index in (0, 2):
        start = sources[index].index("林岚")
        occurrences.append({
            "segment_uid": pairs[index]["segment_uid"],
            "start": start, "end": start + len("林岚"),
            "surface": "林岚", "speaker": "周衡", "addressee": "林岚",
            "usage": "address", "status": "confirmed",
            "chapter": 1 if index == 0 else 3, "paragraph": index,
        })
    preview = book_bible_commit.preview_ripple_changes(
        job_id, old_rules=_RIPPLE_OLD, new_rules=_RIPPLE_NEW,
        occurrences=occurrences)
    assert [row["segment_uid"] for row in preview["applicable"]] == ["seg-0"]
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    assert result["saved"] is True and result["status"] == "applied"
    assert [row["segment_uid"] for row in result["applied"]] == ["seg-0"]
    reloaded = core.load_job_state(job_id)
    assert reloaded["pairs"][0]["target"] == "第一章：周衡见到林小姐。"
    assert reloaded["pairs"][2]["target"] == "第三章：周衡又见到林小姐。"
    resolved = [
        finding for finding in reloaded.get("findings") or []
        if finding.get("type") == "entity_conflict"
    ]
    assert len(resolved) == 1 and resolved[0].get("resolved") is True
    assert resolved[0]["resolution"]["action"] == "entity_consistency_rechecked"
    incremental_report = \
        incremental_delivery.validate_delivery_translation_state_incremental(
            copy.deepcopy(reloaded), [], job_id=job_id)
    full_report = core.validate_delivery_translation_state(
        copy.deepcopy(reloaded))
    assert incremental_report == full_report
    assert full_report.get("entity_findings") == []


def test_ten_thousand_segment_apply_stays_below_half_second_budget(job_env):
    job_id = "oc313-perf-10k"
    state = _benchmark_job(job_id, page_count=2000, paragraphs_per_page=5)
    from folith import incremental_delivery

    warmed = incremental_delivery.warm_delivery_validation_cache(
        state, job_id=job_id)
    assert warmed is not None
    core.save_job_state(job_id, state)
    preview = _benchmark_preview(job_id, state, 2000, 500)
    started = time.perf_counter()
    result = operations.apply_book_bible_ripple(
        job_id, preview, actor="user", confirmed=True)
    elapsed = time.perf_counter() - started
    assert result["saved"] is True and len(result["applied"]) == 500
    diag = result["diagnostics"]
    assert diag["scan_counts"]["pairs"] == 10000
    assert diag["cache"]["incremental_cache_hit"] is True
    assert diag["cache"]["segments_revalidated"] == 500
    assert diag["cache"]["segments_reused"] == 9500
    assert diag["scan_counts"]["whole_book_scans"] == 5
    for key in ("wrong_edit", "missed_edit", "unapproved_applied",
                "locked_overwrite"):
        assert diag["correctness"][key] == 0
    # The operation layer completes a 500-row / 10k-segment apply without the
    # ~0.5 s UI-blocking stall budget; persistence stays in that layer.
    # Shared CI runners were measured at 0.59-0.83 s for the same work that
    # takes ~0.155 s locally, so CI gets a looser budget; local stays at 0.5 s.
    budget = _apply_budget_seconds()
    assert elapsed < budget, (elapsed, diag["timings_ms"])
    assert diag["timings_ms"]["total"] < budget * 1000.0
