"""OC-330 / #944: single-source Book Bible fingerprints for preview and commit."""
from __future__ import annotations

import copy

from folith import book_bible
from folith import book_bible_fingerprint as fingerprint
from folith import book_bible_ripple as ripple
from folith.application import workspace
from folith.engine import book_bible_commit as commit
from folith.engine import book_bible_ops as ops


def _rules(rendering: str = "林小姐"):
    return {"rules": [{
        "status": "approved", "version": 1, "speaker": "周衡",
        "addressee": "林岚", "usage": "address", "scope": "book",
        "rendering": rendering,
    }]}


def _approval(rendering: str = "林小姐", version: int = 1):
    return {
        "schema_version": 1,
        "seq": 2,
        "work_order": {
            "order_id": "bo-fp", "version": version,
            "status": "approved", "approved_version": version,
        },
        "proposals": [{
            "proposal_id": "p-pending", "version": 1, "kind": "address_rule",
            "source": "林岚", "target": "待批译名", "speaker": "周衡",
            "addressee": "林岚", "usage": "address", "scope": "book",
            "status": "pending_approval",
        }],
        "approved_rules": [{
            "rule_id": "r-keep", "version": 1, "status": "approved",
            "source": "林岚", "speaker": "周衡", "addressee": "林岚",
            "usage": "address", "scope": "book", "rendering": rendering,
            "order_id": "bo-fp", "order_version": version,
            "source_proposal_id": "p-keep",
        }],
    }


def _state():
    return {
        "pairs": [{
            "segment_uid": "c7",
            "source": "第七章：周衡见到林岚。",
            "target": "第七章：周衡见到阿岚。",
            "reviewed": False, "review_status": "not_reviewed",
            "target_provenance": "generated", "from_tm": False,
        }],
        "paras": ["第七章：周衡见到林岚。"],
        "document_profile": {"sections": [{
            "section_id": "ch7", "start_segment": 0, "end_segment": 0,
            "chapter": 7,
        }]},
        "glossary": [],
        "entity_registry": [],
        "findings": [],
        "book_bible_approval": _approval(),
    }


def _occurrences(state, *, with_position=True):
    pair = state["pairs"][0]
    start = pair["source"].index("林岚")
    item = {
        "segment_uid": "c7", "start": start, "end": start + 2,
        "surface": "林岚", "speaker": "周衡", "addressee": "林岚",
        "usage": "address", "status": "confirmed",
    }
    if with_position:
        item.update({"chapter": 7, "paragraph": 0})
    return [item]


def test_fingerprint_functions_are_single_source_and_change_with_content():
    rules = _rules()
    approval = _approval()
    rules_snapshot = copy.deepcopy(rules)
    approval_snapshot = copy.deepcopy(approval)

    assert fingerprint.rule_set_fingerprint(rules) == \
        fingerprint.rule_set_fingerprint(copy.deepcopy(rules))
    assert ripple.rules_fingerprint(rules) == \
        commit._rule_set_fingerprint(rules) == \
        fingerprint.rule_set_fingerprint(rules)
    assert rules == rules_snapshot

    assert fingerprint.approval_fingerprint(approval) == \
        fingerprint.approval_fingerprint(copy.deepcopy(approval))
    assert ripple._approval_fingerprint_value(approval) == \
        commit._approval_fingerprint(approval) == \
        fingerprint.approval_fingerprint(approval)
    assert approval == approval_snapshot
    assert fingerprint.rule_set_fingerprint(rules, approval=approval) == \
        ripple.rules_fingerprint(rules, approval=approval)
    assert fingerprint.approval_fingerprint(None) == ""
    assert commit._approval_fingerprint(None) == ""

    assert fingerprint.rule_set_fingerprint(_rules("阿岚")) != \
        fingerprint.rule_set_fingerprint(rules)
    assert fingerprint.approval_fingerprint(
        _approval("阿岚")) != fingerprint.approval_fingerprint(approval)
    assert fingerprint.approval_fingerprint(
        _approval(version=2)) != fingerprint.approval_fingerprint(approval)
    # Pending proposal edits are not production constraints.
    pending_edited = copy.deepcopy(approval)
    pending_edited["proposals"][0]["target"] = "另一份待批译名"
    assert fingerprint.approval_fingerprint(pending_edited) == \
        fingerprint.approval_fingerprint(approval)
    approved_proposal = copy.deepcopy(approval)
    approved_proposal["proposals"][0]["status"] = "approved"
    assert fingerprint.approval_fingerprint(approved_proposal) != \
        fingerprint.approval_fingerprint(approval)


def test_preview_and_coordinator_share_rule_approval_and_evidence_values():
    state = _state()
    old_rules = _rules("阿岚")
    occurrences = _occurrences(state)
    preview = ops.preview_book_bible_ripple(
        state, old_rules=old_rules, occurrences=occurrences)
    coordinator = commit.preview_ripple_changes(
        "fingerprint-job", state=state, old_rules=old_rules,
        occurrences=occurrences)

    expected_rules = fingerprint.rule_set_fingerprint(
        book_bible.bible_rule_set(state))
    expected_approval = fingerprint.approval_fingerprint(
        state["book_bible_approval"])
    assert preview.rules_fingerprint == coordinator["rules_fingerprint"]
    assert preview.old_rules_fingerprint == coordinator["old_rules_fingerprint"]
    assert preview.new_rules_fingerprint == coordinator["new_rules_fingerprint"]
    assert preview.current_rules_fingerprint == \
        coordinator["current_rules_fingerprint"] == expected_rules
    assert preview.approval_fingerprint == \
        coordinator["approval_fingerprint"] == expected_approval
    assert preview.evidence_fingerprint == coordinator["evidence_fingerprint"]
    assert preview.approval_fingerprint == \
        commit._approval_fingerprint(state["book_bible_approval"])
    assert preview.rules_fingerprint == ripple.rules_fingerprint(
        book_bible.bible_rule_set(state))

    data = preview.to_dict()
    assert data["current_rules_fingerprint"] == expected_rules
    assert data["approval_fingerprint"] == expected_approval
    assert data["occurrences"][0]["segment_uid"] == "c7"


def test_preview_generation_fills_row_position_and_speaker_fields():
    state = _state()
    old_rules = _rules("阿岚")
    for occurrences in (_occurrences(state),
                        _occurrences(state, with_position=False)):
        preview = ops.preview_book_bible_ripple(
            state, old_rules=old_rules, occurrences=occurrences)
        row = preview.rows[0]
        assert row["segment_uid"] == "c7"
        assert row["chapter"] == 7
        assert row["paragraph"] == 0
        assert row["speaker"] == "周衡"
        assert row["addressee"] == "林岚"
        assert row["usage"] == "address"
        assert row["occurrence_index"] == 0

    # The workspace wrapper is a thin passthrough: it adds no metadata or
    # fingerprint mirrors and the unmodified preview passes coordinator checks.
    state = _state()
    occurrences = _occurrences(state, with_position=False)
    wrapped = workspace.preview_book_bible_ripple(
        "fingerprint-job", state=state, old_rules=_rules("阿岚"),
        occurrences=occurrences)
    assert wrapped == ops.preview_book_bible_ripple(
        state, old_rules=_rules("阿岚"), occurrences=occurrences).to_dict()
    assert wrapped["rows"][0]["chapter"] == 7
    assert wrapped["rows"][0]["paragraph"] == 0
    assert wrapped["rows"][0]["speaker"] == "周衡"
    assert wrapped["current_rules_fingerprint"]
    assert wrapped["approval_fingerprint"]
    commit._check_global_freshness(wrapped, state)
