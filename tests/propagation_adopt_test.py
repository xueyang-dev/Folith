"""Single-transaction identical-source propagation adoption tests (#151 C3)."""
from __future__ import annotations

import copy
import threading

import pytest

from folith import translation_candidates as candidates
from folith.propagation_adopt import (
    adopt_identical_source_exclusive,
    adopt_identical_source_transaction,
)


def _real_job(tmp_path, monkeypatch, pairs):
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job = f"adopt-{len(pairs)}-{pairs[0].get('segment_uid', 'x')}"
    state = core.new_job_state("prop.docx")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "target_lang": "简体中文",
        "paras": [pair["source"] for pair in pairs],
        "pairs": [dict(pair) for pair in pairs],
        "findings": [],
        "review_stats": {},
        "use_tm": False,
    })
    core.save_job_state(job, state)
    return job


def _candidates_for(state, uid):
    return [
        copy.deepcopy(record)
        for record in (state.get(candidates.CANDIDATES_KEY) or [])
        if str(record.get("segment_uid") or "") == uid
    ]


def test_stale_historical_candidate_is_not_revived_when_segment_is_skipped(tmp_path, monkeypatch):
    """CX-121 blocker 1: skipped segment keeps stale=stale and pending=pending 1-for-1."""
    from folith.qt import adapter
    import core

    pairs = [
        {"source": "Same", "target": "源译", "segment_uid": "s0"},
        {"source": "Same", "target": "旧一", "segment_uid": "s1"},
        {"source": "Same", "target": "旧二", "segment_uid": "s2"},
    ]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)
    # Generate twice for s1: first becomes stale, second stays pending.
    first = core.commit_candidates(job, [{
        "segment_index": 1, "segment_uid": "s1", "source": "Same",
        "candidate_target": "淘汰旧建议", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][1]),
    }])["created"][0]
    second = core.commit_candidates(job, [{
        "segment_index": 1, "segment_uid": "s1", "source": "Same",
        "candidate_target": "当前待处理建议", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][1]),
    }])["created"][0]

    before_s1_records = _candidates_for(core.load_job_state(job), "s1")
    assert [r["status"] for r in before_s1_records] == [
        candidates.STATUS_STALE, candidates.STATUS_PENDING,
    ]

    # Save a draft on s1 after confirmation, before adoption transaction runs.
    adapter.save_draft(job, "s1", "人工草稿", baseline="旧一")

    result = adopt_identical_source_exclusive(
        job, "Same", "新译", current_index=0, confirmed_uids=["s1", "s2"])
    assert result["changed"] == 1
    assert any(item["segment_uid"] == "s1" and item["reason"] == "draft_added"
               for item in result["skipped"])

    after = core.load_job_state(job)
    assert after["pairs"][1]["target"] == "旧一"
    assert after["pairs"][2]["target"] == "新译"
    after_s1_records = _candidates_for(after, "s1")
    assert after_s1_records == before_s1_records

    # Trying to adopt the historical stale candidate must still be refused.
    refused = core.adopt_translation_candidate(job, first["candidate_id"])
    assert refused["committed"] is False
    assert refused["conflict"] == candidates.CONFLICT_NOT_PENDING
    assert candidates.by_id(core.load_job_state(job), second["candidate_id"])["status"] == candidates.STATUS_PENDING


def test_retention_limit_300_preserves_skipped_segment_pending_candidate(tmp_path, monkeypatch):
    """CX-121 blocker 2: at 300-record cap, skipped target's pending candidate is never pruned."""
    from folith.qt import adapter
    import core

    total = candidates.MAX_RECORDS + 2  # 302 segments
    pairs = [
        {"source": "Same" if i in (0, 1, 2) else f"Other {i}",
         "target": f"旧{i}", "segment_uid": f"s{i}"}
        for i in range(total)
    ]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)

    # Create 300 pending candidates for segments s1..s300; s1's is the oldest.
    batch = [{
        "segment_index": i,
        "segment_uid": f"s{i}",
        "source": pairs[i]["source"],
        "candidate_target": f"候选{i}",
        "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][i]),
    } for i in range(1, candidates.MAX_RECORDS + 1)]
    created = core.commit_candidates(job, batch)["created"]
    target_cand_id = created[0]["candidate_id"]
    before_s1_records = _candidates_for(core.load_job_state(job), "s1")
    assert len(core.load_job_state(job)[candidates.CANDIDATES_KEY]) == candidates.MAX_RECORDS

    # Draft added on s1 after confirmation.
    adapter.save_draft(job, "s1", "人工草稿", baseline="旧1")

    result = adopt_identical_source_exclusive(
        job, "Same", "统一新译", current_index=0, confirmed_uids=["s1", "s2"])
    assert result["changed"] == 1
    assert any(item["segment_uid"] == "s1" and item["reason"] == "draft_added"
               for item in result["skipped"])

    after = core.load_job_state(job)
    assert after["pairs"][1]["target"] == "旧1"
    assert after["pairs"][2]["target"] == "统一新译"
    # s1's candidate records must be 100% identical (not superseded, not pruned).
    assert _candidates_for(after, "s1") == before_s1_records
    kept = candidates.by_id(after, target_cand_id)
    assert kept is not None and kept["status"] == candidates.STATUS_PENDING


def test_skipped_protected_and_locked_segments_keep_candidate_state_unchanged(tmp_path, monkeypatch):
    import core

    pairs = [
        {"source": "Same", "target": "源译", "segment_uid": "s0"},
        {"source": "Same", "target": "锁定旧译", "segment_uid": "s1", "locked": True},
        {"source": "Same", "target": "可改旧译", "segment_uid": "s2"},
    ]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)
    core.commit_candidates(job, [{
        "segment_index": 1, "segment_uid": "s1", "source": "Same",
        "candidate_target": "待处理", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][1]),
    }])
    before_s1 = _candidates_for(core.load_job_state(job), "s1")

    result = adopt_identical_source_exclusive(
        job, "Same", "新译", current_index=0, confirmed_uids=["s1", "s2"])
    assert result["changed"] == 1
    assert any(item["segment_uid"] == "s1" and item["reason"] == "protected"
               for item in result["skipped"])
    after = core.load_job_state(job)
    assert after["pairs"][1]["target"] == "锁定旧译"
    assert after["pairs"][2]["target"] == "新译"
    assert _candidates_for(after, "s1") == before_s1


def test_draft_keyed_by_index_zero_is_skipped(tmp_path, monkeypatch):
    import core

    pairs = [
        {"source": "Same", "target": "旧零", "segment_uid": "s0"},
        {"source": "Same", "target": "旧一", "segment_uid": "s1"},
    ]
    job = _real_job(tmp_path, monkeypatch, pairs)
    core.save_translation_drafts(job, {"0": {"text": "零号草稿", "baseline": "旧零"}})

    result = adopt_identical_source_exclusive(
        job, "Same", "新译", current_index=1, confirmed_uids=["s0"])
    assert result["staged"] == 0
    assert result["changed"] == 0
    assert result["skipped"] == [{"segment_index": 0, "segment_uid": "s0",
                                  "reason": "draft_added"}]
    assert core.load_job_state(job)["pairs"][0]["target"] == "旧零"


def test_concurrent_draft_save_waits_for_adoption_lock_boundary(tmp_path, monkeypatch):
    from folith.qt import adapter
    import core

    pairs = [
        {"source": "Same", "target": "旧", "segment_uid": "s0"},
        {"source": "Same", "target": "旧一", "segment_uid": "s1"},
    ]
    job = _real_job(tmp_path, monkeypatch, pairs)
    checked_drafts, release_txn = threading.Event(), threading.Event()
    draft_done = threading.Event()
    draft_errors = []

    def gated_load_drafts(job_id):
        data = core.load_translation_drafts(job_id)
        checked_drafts.set()
        assert release_txn.wait(10)
        return data

    def writer():
        try:
            assert checked_drafts.wait(10)
            adapter.save_draft(job, "s1", "并发草稿", baseline="旧一")
        except BaseException as exc:  # pragma: no cover - test reports it
            draft_errors.append(exc)
        finally:
            draft_done.set()

    def ungate():
        assert checked_drafts.wait(10)
        # save_draft shares job_state_mutation_lock and must block until the
        # transaction commits instead of slipping between draft check and adopt.
        assert not draft_done.wait(0.15)
        release_txn.set()

    t_writer = threading.Thread(target=writer, daemon=True)
    t_ungate = threading.Thread(target=ungate, daemon=True)
    t_writer.start()
    t_ungate.start()
    try:
        result = adopt_identical_source_exclusive(
            job, "Same", "新译", current_index=0, confirmed_uids=["s1"],
            load_drafts_fn=gated_load_drafts)
    finally:
        release_txn.set()
        t_writer.join(10)
        t_ungate.join(10)

    assert not draft_errors
    assert draft_done.is_set()
    assert result["changed"] == 1
    assert core.load_job_state(job)["pairs"][1]["target"] == "新译"


def test_worker_lock_mutual_exclusion(tmp_path, monkeypatch):
    import core

    job = _real_job(tmp_path, monkeypatch, [
        {"source": "Same", "target": "旧", "segment_uid": "s0"},
        {"source": "Same", "target": "旧一", "segment_uid": "s1"},
    ])
    entered, release = threading.Event(), threading.Event()

    def call(*_args, **_kwargs):
        entered.set()
        assert release.wait(10)
        return "[]"

    thread = threading.Thread(
        target=lambda: core.review_translation_segments(
            job, [0], "p", "k", "m", "简体中文", call_llm_fn=call),
        name=f"folith-{job}", daemon=True)
    thread.start()
    try:
        assert entered.wait(10)
        before = core.load_job_state(job)
        with pytest.raises(RuntimeError, match="正在后台处理"):
            adopt_identical_source_exclusive(
                job, "Same", "新译", current_index=0, confirmed_uids=["s1"])
        assert core.load_job_state(job) == before
    finally:
        release.set()
        thread.join(10)


def test_transaction_with_mock_callers_skips_and_adopts_without_disk_lock():
    pairs = [
        {"source": "Same", "target": "源", "segment_uid": "s0"},
        {"source": "Same", "target": "旧1", "segment_uid": "s1", "human_edited": True},
        {"source": "Same", "target": "旧2", "segment_uid": "s2"},
    ]
    staged = []
    adopted = []

    def commit(_job, rows, actor="user"):
        staged.extend(rows)
        return {"created": [{"candidate_id": "c2", "segment_uid": "s2"}], "rejected": []}

    def adopt(_job, ids, **_kwargs):
        adopted.extend(ids)
        return {"changed": 1, "committed": ids, "skipped": []}

    result = adopt_identical_source_transaction(
        "mock-job", "Same", "新", current_index=0, confirmed_uids=["s1", "s2"],
        load_state_fn=lambda _j: {"pairs": pairs},
        load_drafts_fn=lambda _j: {},
        commit_candidates_fn=commit,
        adopt_candidates_fn=adopt,
    )
    assert [r["segment_uid"] for r in staged] == ["s2"]
    assert adopted == ["c2"]
    assert result["changed"] == 1
    assert result["skipped"] == [{"segment_index": 1, "segment_uid": "s1", "reason": "protected"}]


def test_single_snapshot_save_and_atomic_rollback_on_io_error(tmp_path, monkeypatch):
    """CX-123 blocker 1: adoption writes disk once; save OSError leaves disk untouched."""
    import core

    pairs = [
        {"source": "Same", "target": "源译", "segment_uid": "s0"},
        {"source": "Same", "target": "旧一", "segment_uid": "s1"},
        {"source": "Same", "target": "旧二", "segment_uid": "s2"},
    ]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)
    core.commit_candidates(job, [{
        "segment_index": 1, "segment_uid": "s1", "source": "Same",
        "candidate_target": "先存候选", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][1]),
    }])
    before_fail = core.load_job_state(job)
    real_save = core.save_job_state

    # 1. Inject OSError on save: disk state must remain completely untouched.
    def fail_save(*_args, **_kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(core, "save_job_state", fail_save)
    with pytest.raises(OSError, match="simulated disk full"):
        adopt_identical_source_exclusive(
            job, "Same", "新译", current_index=0, confirmed_uids=["s1", "s2"])
    assert core.load_job_state(job) == before_fail

    # 2. Normal save: disk is written exactly once with no intermediate snapshot.
    save_calls = []

    def counting_save(jid, payload):
        save_calls.append(int((payload.get("translation_truth") or {}).get("version") or 0))
        return real_save(jid, payload)

    monkeypatch.setattr(core, "save_job_state", counting_save)
    result = adopt_identical_source_exclusive(
        job, "Same", "新译", current_index=0, confirmed_uids=["s1", "s2"])
    assert len(save_calls) == 1
    assert save_calls == [2]
    assert result["changed"] == 2
    after = core.load_job_state(job)
    assert after["pairs"][1]["target"] == "新译"
    assert after["pairs"][2]["target"] == "新译"


def test_retention_limit_300_preserves_skipped_segment_oldest_stale_and_pending(tmp_path, monkeypatch):
    """CX-123 blocker 2: at 300-record cap, skipped segment's historical stale + pending both survive."""
    from folith.qt import adapter
    import core

    total = candidates.MAX_RECORDS + 5
    pairs = [
        {"source": "Same" if i in (0, 1, 2) else f"Other {i}",
         "target": f"旧{i}", "segment_uid": f"s{i}"}
        for i in range(total)
    ]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)

    # Generate twice for s1 first so s1 holds the earliest resolved (stale) record
    # plus a pending record inside the 300-record window.
    core.commit_candidates(job, [{
        "segment_index": 1, "segment_uid": "s1", "source": "Same",
        "candidate_target": "早期淘汰建议", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][1]),
    }])
    core.commit_candidates(job, [{
        "segment_index": 1, "segment_uid": "s1", "source": "Same",
        "candidate_target": "保留待处理建议", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][1]),
    }])
    filler = [{
        "segment_index": i,
        "segment_uid": f"s{i}",
        "source": pairs[i]["source"],
        "candidate_target": f"填充候选{i}",
        "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][i]),
    } for i in range(3, 3 + candidates.MAX_RECORDS - 2)]
    core.commit_candidates(job, filler)

    before_s1 = _candidates_for(core.load_job_state(job), "s1")
    assert [r["status"] for r in before_s1] == [
        candidates.STATUS_STALE, candidates.STATUS_PENDING,
    ]
    assert len(core.load_job_state(job)[candidates.CANDIDATES_KEY]) == candidates.MAX_RECORDS

    adapter.save_draft(job, "s1", "人工草稿", baseline="旧1")
    result = adopt_identical_source_exclusive(
        job, "Same", "新译文", current_index=0, confirmed_uids=["s1", "s2"])
    assert result["changed"] == 1
    assert any(item["segment_uid"] == "s1" and item["reason"] == "draft_added"
               for item in result["skipped"])

    after = core.load_job_state(job)
    assert after["pairs"][1]["target"] == "旧1"
    assert after["pairs"][2]["target"] == "新译文"
    assert _candidates_for(after, "s1") == before_s1


def test_save_failure_preserves_staged_annotation_files_and_clears_after_success(tmp_path, monkeypatch):
    """CX-124: OSError on single snapshot save must preserve staged annotation file 0.json."""
    from folith.annotation_staging import STAGING_DIR_NAME, save_staged_annotation
    import core

    pairs = [
        {"source": "Same", "target": "源译", "segment_uid": "s0"},
        {"source": "Same", "target": "旧一", "segment_uid": "s1"},
    ]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)
    state["annotations_done"] = True
    state["annotations_done_offset"] = 2
    state["annotation_batches"] = {"0": {"status": "done", "segment_count": 2}}
    core.save_job_state(job, state)

    ok = save_staged_annotation(
        job, 0, 0, [{"segment_index": 0, "notes": []}], "fp-0",
    )
    assert ok is True
    staged_file = core.job_dir(job) / STAGING_DIR_NAME / "0.json"
    assert staged_file.is_file()
    staged_bytes = staged_file.read_bytes()
    before_state = core.load_job_state(job)
    real_save = core.save_job_state

    def fail_save(*_args, **_kwargs):
        raise OSError("disk write failure")

    monkeypatch.setattr(core, "save_job_state", fail_save)
    with pytest.raises(OSError, match="disk write failure"):
        adopt_identical_source_exclusive(
            job, "Same", "新译", current_index=0, confirmed_uids=["s1"])

    assert core.load_job_state(job) == before_state
    assert staged_file.is_file()
    assert staged_file.read_bytes() == staged_bytes

    # Once snapshot save succeeds, the invalidated staged annotation is cleaned up.
    monkeypatch.setattr(core, "save_job_state", real_save)
    result = adopt_identical_source_exclusive(
        job, "Same", "新译", current_index=0, confirmed_uids=["s1"])
    assert result["changed"] == 1
    assert core.load_job_state(job)["pairs"][1]["target"] == "新译"
    assert not staged_file.exists()


def test_confirmed_propagation_accepts_human_number_spelling(tmp_path, monkeypatch):
    import core

    source = "Wait 12 days."
    target = "等待十二天。"
    job = _real_job(tmp_path, monkeypatch, [
        {"source": source, "target": target, "segment_uid": "s0"},
        {"source": source, "target": "等待12天。", "segment_uid": "s1"},
    ])
    result = adopt_identical_source_exclusive(
        job, source, target, current_index=0, confirmed_uids=["s1"])
    assert result["changed"] == 1, result
    assert core.load_job_state(job)["pairs"][1]["target"] == target
