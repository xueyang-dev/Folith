"""Identical-source propagation (#151 C3) reuses candidate transactions."""
from __future__ import annotations

import pytest

from folith.propagation import (
    preview_source_propagation, stage_source_propagation, apply_source_propagation,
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
