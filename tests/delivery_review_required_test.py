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
           conflicts=None) -> dict:
    return {
        "filename": "book.docx",
        "p2_done": True,
        "pairs": [{"source": "A", "target": "甲"}],
        "paras": ["A"],
        "delivery_status": status,
        "delivery_validation": {
            "status": validation_status,
            "blocking": False,
            "issues": [],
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
    state = _state(validation_status="review_required")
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
