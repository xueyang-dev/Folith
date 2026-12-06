"""Identical-source propagation (#151 C3) reuses candidate transactions."""
from __future__ import annotations

import threading

import pytest

from folith.propagation import (
    apply_source_propagation, apply_source_propagation_exclusive,
    fresh_rows, preview_source_propagation, stage_source_propagation,
)


def _pairs():
    return [
        {"source": "Hello", "target": "你好", "segment_uid": "s0"},
        {"source": "Hello", "target": "世界你好", "segment_uid": "s1"},
        {"source": "Hello", "target": "你好", "segment_uid": "s2"},
        {"source": "Hello", "target": "定制", "segment_uid": "s3", "human_edited": True},
        {"source": "Hello", "target": "已审", "segment_uid": "s4", "reviewed": True},
        {"source": "Hello", "target": "只读", "segment_uid": "s5", "readonly": True},
        {"source": "Hello", "target": "锁定", "segment_uid": "s6", "locked": True},
        {"source": "Hello", "target": "排除", "segment_uid": "s7", "excluded": True},
        {"source": "Bye", "target": "再见", "segment_uid": "s8"},
    ]


def test_preview_classifies_without_mutating():
    pairs = _pairs()
    before = [dict(pair) for pair in pairs]
    preview = preview_source_propagation("Hello", "你好", pairs, current_index=0)
    assert pairs == before
    assert preview["source_occurrences"] == 8
    assert [row["segment_index"] for row in preview["rows"]] == [1]
    assert preview["already_correct"] == [2]
    assert [item["segment_index"] for item in preview["protected"]] == [3, 4, 5, 6]
    assert preview["excluded"] == [7]
    assert preview["rows"][0]["segment_uid"] == "s1"


def test_only_replaceable_rows_are_staged():
    pairs = _pairs()
    staged = []

    def commit(_job_id, rows, actor="user"):
        staged.extend(rows)
        return {"created": [{"candidate_id": f"c{i}", "segment_index": row["segment_index"]}
                            for i, row in enumerate(rows)], "rejected": []}

    result = stage_source_propagation(
        "job", "Hello", "你好", current_index=0,
        load_state_fn=lambda _job: {"pairs": pairs},
        commit_candidates_fn=commit)
    assert [draft["segment_index"] for draft in staged] == [1]
    assert staged[0]["candidate_target"] == "你好"
    assert staged[0]["origin"] == "propagation"
    assert result["selected"] == 1


def test_apply_with_no_replaceable_rows_changes_nothing():
    pairs = [{"source": "One", "target": "一", "segment_uid": "o0"}]
    result = apply_source_propagation(
        "job", "One", "壹", current_index=0,
        load_state_fn=lambda _job: {"pairs": pairs},
        commit_candidates_fn=lambda *_a, **_k: {"created": [], "rejected": []},
        adopt_candidates_fn=lambda *_a, **_k: pytest.fail("must not adopt"))
    assert result["staged"] == 0
    assert result["changed"] == 0


def test_apply_adopts_staged_candidate_ids():
    pairs = [{"source": "Hello", "target": "旧", "segment_uid": "s0"},
             {"source": "Hello", "target": "更旧", "segment_uid": "s1"}]
    seen = []

    def commit(_job_id, rows, actor="user"):
        return {"created": [{"candidate_id": "c1"} for _ in rows], "rejected": []}

    def adopt(_job_id, ids, **_kwargs):
        seen.extend(ids)
        return {"changed": 1, "committed": [{"candidate_id": "c1"}], "skipped": []}

    result = apply_source_propagation(
        "job", "Hello", "新", current_index=0,
        load_state_fn=lambda _job: {"pairs": pairs},
        commit_candidates_fn=commit, adopt_candidates_fn=adopt)
    assert seen == ["c1"]
    assert result["changed"] == 1
    assert result["staged"] == 1


def _real_job(tmp_path, monkeypatch, pairs):
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job = f"prop-{len(pairs)}-{pairs[0].get('segment_uid', 'x')}"
    state = core.new_job_state("prop.docx")
    state.update({"p1_done": True, "p2_done": True, "target_lang": "简体中文",
                  "paras": [pair["source"] for pair in pairs],
                  "pairs": [dict(pair) for pair in pairs],
                  "findings": [], "review_stats": {}, "use_tm": False})
    core.save_job_state(job, state)
    return job


def test_locked_segments_are_never_staged_or_clear_existing_candidates(tmp_path, monkeypatch):
    from folith import translation_candidates as candidates
    import core

    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "锁定旧译", "segment_uid": "s1",
              "locked": True}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)
    created = core.commit_candidates(job, [{
        "segment_index": 1, "segment_uid": "s1", "source": "Same",
        "candidate_target": "待处理", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][1]),
    }])["created"]
    before = candidates.by_id(core.load_job_state(job), created[0]["candidate_id"])
    result = apply_source_propagation_exclusive(job, "Same", "新译", current_index=0)
    assert result["staged"] == 0
    after = core.load_job_state(job)
    assert after["pairs"][1]["target"] == "锁定旧译"
    record = candidates.by_id(after, created[0]["candidate_id"])
    assert record["status"] == before["status"] == candidates.STATUS_PENDING
    assert "propagation_batches" not in after


def test_target_drafts_are_protected_in_preview():
    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"}]
    preview = preview_source_propagation(
        "Same", "新", pairs, current_index=0, draft_indexes=[1])
    assert preview["rows"] == []
    assert preview["protected"] == [{"segment_index": 1,
                                     "protection": ["draft"]}]


def test_confirmed_uids_are_rechecked_at_the_write_point(tmp_path, monkeypatch):
    import core

    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"},
             {"source": "Same", "target": "旧二", "segment_uid": "s2"}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    # s2 changes after confirmation through the normal human edit path.
    core.save_translation_edit(job, 2, "人工改过")
    core.save_translation_drafts(job, {"s2": {"text": "草稿", "baseline": "旧二"}})
    state = core.load_job_state(job)
    rows = fresh_rows(job, state, "Same", "新译", confirmed_uids=["s1", "s2"])
    assert [row["segment_uid"] for row in rows] == ["s1"]
    # A locked segment created after confirmation is skipped too.
    state["pairs"][1]["locked"] = True
    assert fresh_rows(job, state, "Same", "新译", confirmed_uids=["s1"]) == []


def test_worker_first_keeps_execution_rights_and_leaves_no_side_effects(tmp_path, monkeypatch):
    """With the worker owning .worker.lock, propagation reports busy and writes nothing."""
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
        draft_before = core.load_translation_drafts(job)
        with pytest.raises(RuntimeError, match="正在后台处理"):
            apply_source_propagation_exclusive(job, "Same", "新译", current_index=0)
        assert core.load_job_state(job) == before
        assert core.load_translation_drafts(job) == draft_before
        assert not core.start_job_worker(job, "prop.docx", None, {})
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive()


def test_propagation_holds_lock_until_adoption_finishes(tmp_path, monkeypatch):
    """While propagation owns the lock a background worker cannot start."""
    import core

    job = _real_job(tmp_path, monkeypatch, [
        {"source": "Same", "target": "旧", "segment_uid": "s0"},
        {"source": "Same", "target": "旧一", "segment_uid": "s1"},
    ])
    entered, release = threading.Event(), threading.Event()

    def blocked_adopt(_job_id, _ids, **_kwargs):
        entered.set()
        assert release.wait(10)
        return {"changed": 0, "committed": [], "skipped": []}

    errors = []

    def run():
        try:
            apply_source_propagation_exclusive(
                job, "Same", "新译", current_index=0,
                adopt_candidates_fn=blocked_adopt)
        except BaseException as exc:  # pragma: no cover - test reports it
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        assert entered.wait(10)
        assert not core.start_job_worker(job, "prop.docx", None, {})
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive()
    assert not errors


def test_draft_written_after_staging_is_skipped_and_old_candidate_survives(tmp_path, monkeypatch):
    """Race: a draft saved after staging must not be adopted nor stale its candidate."""
    from folith import translation_candidates as candidates
    from folith.qt import adapter
    import core

    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"},
             {"source": "Same", "target": "旧二", "segment_uid": "s2"}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)
    created = core.commit_candidates(job, [{
        "segment_index": 1, "segment_uid": "s1", "source": "Same",
        "candidate_target": "旧建议", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][1]),
    }])["created"]
    old_id = created[0]["candidate_id"]

    def write_draft(_staged):
        adapter.save_draft(job, "s1", "人工草稿", baseline="旧一")

    result = apply_source_propagation_exclusive(
        job, "Same", "新译", current_index=0, after_stage_fn=write_draft)
    assert result["changed"] == 1
    assert any(item.get("reason") == "draft_added" for item in result["skipped"])
    fresh = core.load_job_state(job)
    assert fresh["pairs"][1]["target"] == "旧一"
    assert fresh["pairs"][2]["target"] == "新译"
    assert candidates.by_id(fresh, old_id)["status"] == candidates.STATUS_PENDING
    assert core.load_translation_drafts(job)["s1"]["text"] == "人工草稿"


def test_preview_excludes_segments_without_stable_uid():
    pairs = [{"source": "Same", "target": "旧"},
             {"source": "Same", "target": "旧一"},
             {"source": "Same", "target": "旧二"}]
    preview = preview_source_propagation("Same", "新", pairs, current_index=0)
    assert preview["rows"] == []
    assert preview["excluded"] == [1, 2]
    assert preview["excluded_reasons"] == {1: "no_uid", 2: "no_uid"}


def test_draft_keyed_by_index_zero_after_staging_is_skipped(tmp_path, monkeypatch):
    import core

    pairs = [{"source": "Same", "target": "旧零", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"}]
    job = _real_job(tmp_path, monkeypatch, pairs)

    def write_index_zero_draft(_staged):
        core.save_translation_drafts(job, {"0": {"text": "零号草稿", "baseline": "旧零"}})

    result = apply_source_propagation_exclusive(
        job, "Same", "新译", current_index=1, after_stage_fn=write_index_zero_draft)
    assert result["changed"] == 0
    assert any(item.get("segment_index") == 0 and item.get("reason") == "draft_added"
               for item in result["skipped"])
    assert core.load_job_state(job)["pairs"][0]["target"] == "旧零"


def test_draft_write_shares_lock_boundary_with_final_check_and_adopt(tmp_path, monkeypatch):
    from folith.qt import adapter
    import core

    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    checked_final, release_adopt = threading.Event(), threading.Event()
    calls = [0]

    def gated_load_drafts(job_id):
        calls[0] += 1
        data = core.load_translation_drafts(job_id)
        if calls[0] == 2:  # inside the final lock boundary before adopt
            checked_final.set()
            assert release_adopt.wait(10)
        return data

    draft_done = threading.Event()
    draft_errors = []

    def writer():
        try:
            assert checked_final.wait(10)
            adapter.save_draft(job, "s1", "并发草稿", baseline="旧一")
        except BaseException as exc:  # pragma: no cover - test reports it
            draft_errors.append(exc)
        finally:
            draft_done.set()

    t = threading.Thread(target=writer, daemon=True)
    t.start()
    try:
        def ungate():
            assert checked_final.wait(10)
            # While the final check+adopt boundary owns job_state_mutation_lock,
            # save_draft must block instead of slipping onto disk mid-transaction.
            assert not draft_done.wait(0.15)
            release_adopt.set()

        helper = threading.Thread(target=ungate, daemon=True)
        helper.start()
        result = apply_source_propagation_exclusive(
            job, "Same", "新译", current_index=0, load_drafts_fn=gated_load_drafts)
        helper.join(10)
    finally:
        release_adopt.set()
        t.join(10)
    assert not draft_errors
    assert draft_done.is_set()
    assert result["changed"] == 1
    assert core.load_job_state(job)["pairs"][1]["target"] == "新译"
