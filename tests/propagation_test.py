"""Read-only identical-source propagation preview (#151 C3)."""
from __future__ import annotations

from folith import propagation
from folith.propagation import (
    fresh_rows,
    preview_job_source_propagation,
    preview_source_propagation,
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


def test_target_drafts_are_protected_in_preview():
    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"}]
    preview = preview_source_propagation(
        "Same", "新", pairs, current_index=0, draft_indexes=[1])
    assert preview["rows"] == []
    assert preview["protected"] == [{"segment_index": 1,
                                     "protection": ["draft"]}]


def test_preview_excludes_segments_without_stable_uid():
    pairs = [{"source": "Same", "target": "旧"},
             {"source": "Same", "target": "旧一"},
             {"source": "Same", "target": "旧二"}]
    preview = preview_source_propagation("Same", "新", pairs, current_index=0)
    assert preview["rows"] == []
    assert preview["excluded"] == [1, 2]
    assert preview["excluded_reasons"] == {1: "no_uid", 2: "no_uid"}


def test_confirmed_uids_are_rechecked_under_fresh_state_and_drafts(tmp_path, monkeypatch):
    import core

    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"},
             {"source": "Same", "target": "旧二", "segment_uid": "s2"}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    core.save_translation_edit(job, 2, "人工改过")
    core.save_translation_drafts(job, {"s2": {"text": "草稿", "baseline": "旧二"}})
    state = core.load_job_state(job)
    rows = fresh_rows(job, state, "Same", "新译", confirmed_uids=["s1", "s2"])
    assert [row["segment_uid"] for row in rows] == ["s1"]
    state["pairs"][1]["locked"] = True
    assert fresh_rows(job, state, "Same", "新译", confirmed_uids=["s1"]) == []


def test_fresh_rows_protects_draft_keyed_by_index_zero(tmp_path, monkeypatch):
    import core

    pairs = [{"source": "Same", "target": "旧零", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    core.save_translation_drafts(job, {"0": {"text": "零号草稿", "baseline": "旧零"}})
    state = core.load_job_state(job)
    assert fresh_rows(job, state, "Same", "新译", current_index=1) == []


def test_preview_job_reads_state_and_drafts_under_lock_without_mutation(tmp_path, monkeypatch):
    from folith import translation_candidates as candidates
    import core

    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"},
             {"source": "Same", "target": "旧二", "segment_uid": "s2"},
             {"source": "Same", "target": "无标识"}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)
    core.commit_candidates(job, [{
        "segment_index": 1, "segment_uid": "s1", "source": "Same",
        "candidate_target": "待处理", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(state["pairs"][1]),
    }])
    # Simulate a legacy row that still has no segment_uid on disk.
    state = core.load_job_state(job)
    state["pairs"][3].pop("segment_uid", None)
    core.save_job_state(job, state)
    core.save_translation_drafts(job, {"s2": {"text": "人工草稿", "baseline": "旧二"}})
    before_state = core.load_job_state(job)
    before_drafts = core.load_translation_drafts(job)

    preview = preview_job_source_propagation(job, "Same", "新译", current_index=0)
    assert [row["segment_uid"] for row in preview["rows"]] == ["s1"]
    assert preview["protected"] == [{"segment_index": 2, "protection": ["draft"]}]
    assert preview["excluded"] == [3]
    assert preview["excluded_reasons"] == {3: "no_uid"}
    assert core.load_job_state(job) == before_state
    assert core.load_translation_drafts(job) == before_drafts


def test_readonly_scope_exposes_no_batch_adoption_entrypoints():
    assert not hasattr(propagation, "apply_source_propagation")
    assert not hasattr(propagation, "apply_source_propagation_exclusive")
    assert not hasattr(propagation, "stage_source_propagation")


def test_preview_does_not_trigger_source_update_recovery_or_write_state(tmp_path, monkeypatch):
    """CX-124: previewing an interrupted source-update job must never recover/write state."""
    import core

    pairs = [
        {"source": "Same", "target": "译文一", "segment_uid": "s0"},
        {"source": "Same", "target": "旧译二", "segment_uid": "s1"},
    ]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)
    state["source_update_transaction"] = {"status": "applying", "tx_id": "tx-interrupted"}
    core.save_job_state(job, state)
    before = core.load_job_state(job)
    rev_before = before.get("snapshot_revision")

    def fail_recover(*_args, **_kwargs):
        raise AssertionError("preview must never call recover_source_update")

    monkeypatch.setattr(core, "recover_source_update", fail_recover)
    preview = preview_job_source_propagation(job, "Same", "新译文", current_index=0)
    assert len(preview["rows"]) == 1
    after = core.load_job_state(job)
    assert after == before
    assert after.get("source_update_transaction", {}).get("status") == "applying"
    assert after.get("snapshot_revision") == rev_before
