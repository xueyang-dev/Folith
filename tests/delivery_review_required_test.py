"""#798: unresolved entity conflicts / review_required must never look like final.

A long book can finish translation with ``translation_target_validation.status ==
"review_required"`` (unresolved entity conflicts) while every finding is
non-blocking.  The delivery state used to stay ``final`` with no notice; these
tests pin the downgrade in the status machine, the approve gate, the manifest
and the user-facing status label.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from folith import assets, delivery  # noqa: E402
from folith.engine import delivery_state  # noqa: E402


def _state(*, status: str = "final", validation_status: str = "pass",
           conflicts=None, issues=None) -> dict:
    return {
        "filename": "book.docx",
        "p2_done": True,
        "pairs": [{"source": "A", "target": "甲"}],
        "paras": ["A"],
        "delivery_status": status,
        "delivery_validation": {
            "status": validation_status,
            "blocking": False,
            "issues": list(issues or []),
            "entity_conflicts": list(conflicts or []),
        },
        "review_stats": {"blocking": 0, "actionable": 0, "informational": 0},
        "glossary_frozen": {},
    }


_CONFLICTS = [
    {"source": "Crown", "preferred_target": "皇冠", "observed_targets": ["皇冠", "皇冠社"]},
    {"source": "Violet", "preferred_target": "薇奥莱特", "observed_targets": ["薇奥莱特", "紫罗兰"]},
]


def test_no_conflicts_stays_final():
    state = _state()
    assert delivery.compute_delivery_status(state) == "final"
    manifest = assets.build_delivery_manifest(state, "job-1")
    assert manifest["delivery_status"] == "final"
    assert manifest["delivery_review"]["required"] is False
    assert manifest["delivery_review"]["entity_conflict_count"] == 0


def test_entity_conflicts_downgrade_to_review_required():
    state = _state(validation_status="review_required", conflicts=_CONFLICTS)
    assert delivery.compute_delivery_status(state) == "review_required"

    manifest = assets.build_delivery_manifest(state, "job-2")
    assert manifest["delivery_status"] == "review_required", \
        "a stale final must not reach the manifest"
    review = manifest["delivery_review"]
    assert review["required"] is True
    assert review["entity_conflict_count"] == len(_CONFLICTS)
    assert review["reasons"] == ["translation_target_validation", "entity_conflicts"]
    assert len(review["entity_conflicts"]) == len(_CONFLICTS)

    _state_after, ok, errors = delivery.approve_delivery(copy.deepcopy(state))
    assert ok is False
    assert any("2 组实体冲突" in message for message in errors), errors


def test_conflicts_resolved_return_to_final():
    state = _state(validation_status="review_required", conflicts=_CONFLICTS)
    assert delivery.compute_delivery_status(state) == "review_required"

    state["delivery_validation"] = {"status": "pass", "blocking": False,
                                    "issues": [], "entity_conflicts": []}
    assert delivery.compute_delivery_status(state) == "final"
    assert delivery_state.task_status_label(state) == "已冻结交付"
    manifest = assets.build_delivery_manifest(state, "job-3")
    assert manifest["delivery_status"] == "final"
    assert manifest["delivery_review"]["required"] is False


def test_review_required_without_entity_conflicts_also_downgrades():
    state = _state(validation_status="review_required",
                   issues=[{"code": "target_issue", "severity": "actionable"}])
    assert delivery.compute_delivery_status(state) == "review_required"
    _state_after, ok, errors = delivery.approve_delivery(copy.deepcopy(state))
    assert ok is False
    assert any("review_required" in message or "人工复核" in message
               for message in errors), errors


def test_legacy_final_with_conflicts_is_not_labelled_final():
    """A state persisted as final before this fix must stop reading as finished."""
    state = _state(validation_status="review_required", conflicts=_CONFLICTS)
    state["delivery_status"] = "final"
    assert delivery_state.task_status_label(state) == "待审校"
    assert delivery.delivery_review_required(state)["required"] is True


# ---------------------------------------------------------------------------
# CX-127: the live report (not a stale cache) decides preview/approve/snapshot
# ---------------------------------------------------------------------------
def _conflict_pairs():
    return [
        {"source": "Crown", "target": "皇冠"},
        {"source": "Crown", "target": "皇冠社"},
    ]


def _conflict_registry():
    return [{
        "source_form": "Crown",
        "preferred_target": "皇冠",
        "entity_type": "organization",
        "status": "observed",
        "confidence": 0.8,
        "observations": [
            {"target": "皇冠", "segment_id": 0, "provenance": "model_suggested"},
            {"target": "皇冠社", "segment_id": 1, "provenance": "model_suggested"},
        ],
    }]


def _live_conflict_state(**extra):
    pairs = _conflict_pairs()
    state = {
        "filename": "crown.docx",
        "p1_done": True,
        "p2_done": True,
        "p3_done": True,
        "report_enabled": False,
        "target_lang": "简体中文",
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "entity_registry": _conflict_registry(),
        # deliberately stale/absent: first validation happens now
        "delivery_validation": {"status": "pass", "blocking": False,
                                "issues": [], "entity_conflicts": []},
        "review_stats": {"blocking": 0, "actionable": 0, "informational": 0},
        "glossary_frozen": {},
    }
    state.update(extra)
    return state


def test_preview_uses_the_live_report_for_a_first_time_conflict(tmp_path):
    """CX-127 blocker 1: the preview must not trust the persisted pass."""
    from folith.qt import adapter

    state = _live_conflict_state()
    core_output = _temp_job(tmp_path, state)
    try:
        import core
        state = core.load_job_state("c798-live")
        report = delivery_state.validate_delivery_translation_state(state)
        assert report["status"] == "review_required"
        assert delivery.delivery_review_required(state, report)["required"] is True

        config = adapter.EngineConfig(provider="自定义中转站", model="m",
                                      api_key="k", target_lang="简体中文")
        preview = adapter.delivery_preview("c798-live", config, state=state)
        assert preview["status_label"] == "待审校", preview["status_label"]
        assert preview["can_deliver"] is False
        assert any("实体冲突" in str(item) and "1" in str(item)
                   for item in preview.get("issues") or []), preview.get("issues")
        assert preview["delivery_review"]["required"] is True
        assert preview["delivery_review"]["entity_conflict_count"] == 1
    finally:
        core_output()


def test_approve_refreshes_the_report_and_cannot_freeze_a_first_time_conflict(tmp_path):
    """CX-127 blocker 1: the public approve path must validate at freeze time."""
    import core

    state = _live_conflict_state()
    cleanup = _temp_job(tmp_path, state)
    try:
        job_id = "c798-live"
        _saved, ok, errors = core.approve_delivery(job_id)
        assert ok is False, "a first-time conflict must not freeze as final"
        assert any("实体冲突" in message for message in errors), errors
        persisted = core.load_job_state(job_id)
        assert persisted["delivery_status"] != "final"
        assert persisted.get("delivery_validation", {}).get("status") == "review_required"
        assert not persisted.get("delivery_snapshots")
    finally:
        cleanup()


def test_snapshot_archiving_refuses_while_review_is_required(tmp_path):
    """CX-127: even a direct snapshot attempt must not archive a final state."""
    import pytest

    state = _live_conflict_state()
    cleanup = _temp_job(tmp_path, state)
    try:
        import core
        state = core.load_job_state("c798-live")
        with pytest.raises(RuntimeError, match="人工复核|实体冲突"):
            delivery_state.create_delivery_snapshot("c798-live", state)
        assert not state.get("delivery_snapshots")
        assert state["delivery_status"] == "review_required"
    finally:
        cleanup()


def test_accepted_concept_variants_do_not_block_freezing():
    """CX-127 blocker 2: the delivery validation follows accepted decisions."""
    state = _live_conflict_state(
        concept_decisions={"cards": {
            "concept-crown": {"member_keys": ["crown"], "keep_variants": True},
        }})
    report = delivery_state.validate_delivery_translation_state(state)
    assert report["status"] == "pass", report
    assert report["entity_findings"] == []
    assert delivery.delivery_review_required(state, report)["required"] is False

    after, ok, errors = delivery.approve_delivery(copy.deepcopy(state))
    assert ok is True, errors
    assert after["delivery_status"] == "final"


def _temp_job(tmp_path: Path, state: dict):
    """Save *state* to a temporary job dir; returns a cleanup callback."""
    import core

    previous = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    job_id = "c798-live"
    core.save_job_state(job_id, copy.deepcopy(state))

    def cleanup():
        core.OUTPUT_DIR = previous
        import shutil
        shutil.rmtree(tmp_path, ignore_errors=True)

    return cleanup
