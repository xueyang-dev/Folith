"""Blocker 1: duplicate identical paragraphs must not be paired by blind order."""
from __future__ import annotations

import pytest

from folith.source_update.plan import create_source_update_plan


def _state(with_anchors: bool):
    sources = ["A", "X", "X", "B"]
    state = {
        "job_id": "duplicate-identity",
        "paras": list(sources),
        "pairs": [
            {"source": "A", "target": "T-A", "segment_uid": "u-a"},
            {"source": "X", "target": "T-X1", "human_edited": True, "segment_uid": "u-x1"},
            {"source": "X", "target": "T-X2", "human_edited": True, "segment_uid": "u-x2"},
            {"source": "B", "target": "T-B", "segment_uid": "u-b"},
        ],
    }
    if with_anchors:
        state["segment_source_anchors"] = [
            {"part": "word/document.xml", "kind": "paragraph", "index": i, "para_id": f"p-{name}"}
            for i, name in enumerate(["a", "x1", "x2", "b"])
        ]
    return state


V2 = ["X", "A", "X", "B"]
V2_ANCHORS = [
    {"part": "word/document.xml", "kind": "paragraph", "index": 0, "para_id": "p-x1"},
    {"part": "word/document.xml", "kind": "paragraph", "index": 1, "para_id": "p-a"},
    {"part": "word/document.xml", "kind": "paragraph", "index": 2, "para_id": "p-x2"},
    {"part": "word/document.xml", "kind": "paragraph", "index": 3, "para_id": "p-b"},
]


def test_stable_para_id_pairs_the_correct_duplicate():
    plan = create_source_update_plan(_state(True), V2, anchors_v2=V2_ANCHORS, job_id="duplicate-identity")
    x1 = next(e for e in plan.entries if e.v1_index == 1)
    x2 = next(e for e in plan.entries if e.v1_index == 2)
    assert (x1.v2_index, x1.v1_target) == (0, "T-X1")
    assert (x2.v2_index, x2.v1_target) == (2, "T-X2")


def test_without_stable_anchors_the_ambiguity_is_explicit():
    with pytest.raises(ValueError, match="歧义|无法安全"):
        create_source_update_plan(_state(False), V2, job_id="duplicate-identity")


def test_initial_import_can_capture_body_anchors():
    from pathlib import Path

    from folith.source_update.anchors import capture_docx_segment_anchors

    fixture = Path(__file__).parent / "fixtures" / "source_update" / "r4_v1.docx"
    data = fixture.read_bytes()
    import core

    paras, _warnings, _report = core.extract_document_paragraphs_with_report("R4.docx", data)
    segments, _seg = core.segment_source_paragraphs(paras, mode="paragraph")
    anchors = capture_docx_segment_anchors("R4.docx", data, segments)
    assert anchors is not None and len(anchors) == len(segments)
    assert anchors[0]["kind"] == "paragraph"
