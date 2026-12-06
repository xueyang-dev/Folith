"""Identical-source propagation (#151 C3) reuses candidate transactions."""
from __future__ import annotations

import pytest

from folith.propagation import (
    preview_source_propagation, stage_source_propagation, apply_source_propagation,
    undo_source_propagation,
)


def _pairs():
    return [
        {"source": "Hello", "target": "你好", "segment_uid": "s0"},
        {"source": "Hello", "target": "世界你好", "segment_uid": "s1"},
        {"source": "Hello", "target": "你好", "segment_uid": "s2"},
        {"source": "Hello", "target": "定制", "segment_uid": "s3", "human_edited": True},
        {"source": "Hello", "target": "已审", "segment_uid": "s4", "reviewed": True},
        {"source": "Hello", "target": "只读", "segment_uid": "s5", "readonly": True},
        {"source": "Hello", "target": "排除", "segment_uid": "s6", "excluded": True},
        {"source": "Bye", "target": "再见", "segment_uid": "s7"},
    ]


def test_preview_classifies_without_mutating():
    pairs = _pairs()
    before = [dict(pair) for pair in pairs]
    preview = preview_source_propagation("Hello", "你好", pairs, current_index=0)
    assert pairs == before
    assert preview["source_occurrences"] == 7
    assert [row["segment_index"] for row in preview["rows"]] == [1]
    assert preview["already_correct"] == [2]
    assert [item["segment_index"] for item in preview["protected"]] == [3, 4, 5]
    assert preview["excluded"] == [6]
    assert "readonly" in preview["protected"][2]["protection"]


def test_only_replaceable_rows_are_staged():
    pairs = _pairs()
    drafts = []

    def commit(_job_id, rows, actor="user"):
        drafts.extend(rows)
        return {"created": [{"candidate_id": f"c{i}", "segment_index": row["segment_index"]}
                            for i, row in enumerate(rows)], "rejected": []}

    result = stage_source_propagation(
        "job", "Hello", "你好", current_index=0,
        load_state_fn=lambda _job: {"pairs": pairs},
        commit_candidates_fn=commit)
    assert [draft["segment_index"] for draft in drafts] == [1]
    assert drafts[0]["candidate_target"] == "你好"
    assert drafts[0]["origin"] == "propagation"
    assert result["selected"] == 1
    assert len(result["preview"]["protected"]) == 3


def test_apply_with_no_replaceable_rows_changes_nothing():
    pairs = [{"source": "One", "target": "一"}]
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
                  "findings": [], "review_stats": {}})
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
    assert created
    before = candidates.by_id(core.load_job_state(job), created[0]["candidate_id"])
    result = apply_source_propagation(job, "Same", "新译", current_index=0)
    assert result["staged"] == 0
    after = core.load_job_state(job)
    assert after["pairs"][1]["target"] == "锁定旧译"
    record = candidates.by_id(after, created[0]["candidate_id"])
    assert record["status"] == before["status"] == candidates.STATUS_PENDING


def test_batch_undo_restores_all_targets_with_transaction_id(tmp_path, monkeypatch):
    import core

    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"},
             {"source": "Same", "target": "旧二", "segment_uid": "s2"}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    result = apply_source_propagation(job, "Same", "新译", current_index=0)
    assert result["changed"] == 2
    assert result["transaction_id"].startswith("propagation-")
    state = core.load_job_state(job)
    assert state["pairs"][1]["target"] == state["pairs"][2]["target"] == "新译"
    assert state["propagation_batches"][result["transaction_id"]]["rows"]
    undone = undo_source_propagation(job, result["transaction_id"])
    assert undone == {"restored": 2, "skipped": []}
    state = core.load_job_state(job)
    assert [pair["target"] for pair in state["pairs"]] == ["旧", "旧一", "旧二"]
    assert result["transaction_id"] not in state["propagation_batches"]


def test_target_drafts_are_protected_in_preview():
    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"}]
    preview = preview_source_propagation(
        "Same", "新", pairs, current_index=0, draft_indexes=[1])
    assert preview["rows"] == []
    assert preview["protected"] == [{"segment_index": 1,
                                     "protection": ["draft"]}]


def test_undo_skips_a_segment_edited_after_the_batch(tmp_path, monkeypatch):
    import core

    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"},
             {"source": "Same", "target": "旧二", "segment_uid": "s2"}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    result = apply_source_propagation(job, "Same", "新译", current_index=0)
    assert result["changed"] == 2
    core.save_translation_edit(job, 1, "人工改过")
    undone = undo_source_propagation(job, result["transaction_id"])
    assert undone["restored"] == 1
    assert undone["skipped"] == [{"segment_index": 1, "reason": "edited"}]
    state = core.load_job_state(job)
    assert [pair["target"] for pair in state["pairs"]] == ["旧", "人工改过", "旧二"]


def test_commit_hook_only_records_actually_changed_candidates(tmp_path, monkeypatch):
    from folith import translation_candidates as candidates
    import core

    pairs = [{"source": "Same", "target": "旧", "segment_uid": "s0"},
             {"source": "Same", "target": "旧一", "segment_uid": "s1"}]
    job = _real_job(tmp_path, monkeypatch, pairs)
    state = core.load_job_state(job)
    ids = [item["candidate_id"] for item in core.commit_candidates(job, [
        {"segment_index": 0, "segment_uid": "s0", "source": "Same",
         "candidate_target": "新", "origin": candidates.ORIGIN_TARGETED,
         "baseline": candidates.pair_signature(state["pairs"][0])},
        {"segment_index": 1, "segment_uid": "s1", "source": "Same",
         "candidate_target": "新", "origin": candidates.ORIGIN_TARGETED,
         "baseline": candidates.pair_signature(state["pairs"][1])},
    ])["created"]]
    # Segment 1 already carries the propagated text, so adoption is a no-op
    # there; it must not be part of the undo record.
    core.save_translation_edit(job, 1, "新")
    recorded = []
    core.adopt_translation_candidates(
        job, ids,
        commit_hook=lambda _state, results, before: recorded.append((results, before)))
    assert recorded
    results, _before = recorded[-1]
    changed = [item["candidate_id"] for item in results
               if item.get("changed_text")]
    assert changed == [ids[0]]
