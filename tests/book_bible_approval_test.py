"""OC-294 / #944: pure proposal approval state machine and production filter."""
from __future__ import annotations

import pytest

from folith.book_bible_approval import (
    KIND_ADDRESS_RULE,
    KIND_ENTITY,
    KIND_TERM,
    STATUS_APPROVED,
    STATUS_PENDING_APPROVAL,
    STATUS_PROPOSED,
    STATUS_REJECTED,
    ApprovalWorkOrder,
    EvidenceRef,
    Proposal,
    approve_proposal,
    approve_work_order,
    approved_proposals,
    can_start,
    coerce_proposal,
    create_work_order,
    filter_production_constraints,
    has_pending_approval,
    pending_proposals,
    reject_proposal,
    reject_work_order,
    start_gate,
    submit_for_approval,
    submit_proposal,
    submit_proposals,
    work_order,
)


def _proposal(pid="p-1", *, kind=KIND_TERM, status=STATUS_PROPOSED, evidence=True):
    return Proposal(
        id=pid,
        kind=kind,
        source="林小姐",
        aliases=("林岚",),
        target="阿岚",
        scope="chapter:7",
        evidence=(
            {"segment_uid": "seg-7", "quote": "周衡称她为林小姐。",
             "start": 6, "end": 9},
        ) if evidence else (),
        status=status,
    )


def test_proposal_is_flagged_for_verification_without_source_evidence():
    supported = _proposal("supported")
    assert supported.status == STATUS_PROPOSED
    assert supported.verified is True
    assert supported.evidence[0] == EvidenceRef(
        segment_uid="seg-7", quote="周衡称她为林小姐。", start=6, end=9)
    assert supported.status not in {STATUS_PENDING_APPROVAL, STATUS_APPROVED}

    unsupported = _proposal("unsupported", evidence=False)
    assert unsupported.verified is False
    assert unsupported.needs_verification is True
    assert unsupported.status == STATUS_PROPOSED

    coerced = coerce_proposal({
        "proposal_id": "mapped", "kind": KIND_ENTITY,
        "source_form": "林岚", "preferred_target": "阿岚",
        "evidence": [{"segment_uid": "seg-7", "quote": "周衡称她为林小姐。"}],
    })
    assert coerced.id == "mapped" and coerced.kind == KIND_ENTITY
    assert coerced.verified is True
    with pytest.raises(ValueError):
        Proposal(id="", source="x")
    with pytest.raises(ValueError):
        Proposal(id="bad-status", status="approved-ish")


def test_proposal_state_machine_proposed_pending_approved_rejected():
    proposed = _proposal()
    pending = submit_proposal(proposed)
    assert proposed.status == STATUS_PROPOSED, "inputs stay immutable"
    assert pending.status == STATUS_PENDING_APPROVAL
    assert submit_proposal(pending) is pending

    first = approve_proposal(pending, actor="chief", note="确认第七章称谓")
    assert isinstance(first.proposal, Proposal)
    assert first.changed and first.proposal.status == STATUS_APPROVED
    assert first.proposal.decided_by == "chief"
    assert first.proposal.decision_reason == "确认第七章称谓"
    assert first.start_allowed is False, "individual transitions never start a job"
    second = approve_proposal(first.proposal)
    assert not second.changed and second.proposal is first.proposal
    assert second.reason == "already_approved"

    rejected = reject_proposal(pending, actor="chief", note="证据不足")
    assert rejected.status == STATUS_REJECTED
    assert reject_proposal(rejected) is rejected
    assert not approve_proposal(rejected).changed

    with pytest.raises(ValueError):
        submit_proposal(first.proposal)
    with pytest.raises(ValueError):
        reject_proposal(first.proposal)


def test_work_order_approval_is_idempotent_and_starts_once():
    proposals = [
        _proposal("p-address", kind=KIND_ADDRESS_RULE),
        _proposal("p-strict-term", kind=KIND_TERM),
        _proposal("p-entity", kind=KIND_ENTITY),
    ]
    order = work_order(proposals, order_id="wo-1", version=3)
    assert isinstance(order, ApprovalWorkOrder)
    assert order.status == STATUS_PENDING_APPROVAL
    assert has_pending_approval(order)
    assert [item.status for item in order.proposals] == [
        STATUS_PENDING_APPROVAL] * 3
    assert [item.status for item in proposals] == [STATUS_PROPOSED] * 3
    assert {item.order_id for item in order.proposals} == {""}

    # Legacy/missing work-order reads are allowed; a pending order blocks start.
    assert start_gate(None) == (True, "no_work_order")
    assert start_gate({}) == (True, "no_work_order")
    assert can_start({}) is True
    assert start_gate(order) == (False, "pending_chiefs_approval")
    assert can_start(order) is False

    first = approve_work_order(
        order, actor="chief_editor", note="批准开工", expected_version=3)
    assert first.changed is True and first.start_allowed is True
    assert first.reason == "approved"
    approved = first.work_order
    assert approved.status == STATUS_APPROVED
    assert approved.approved_version == approved.started_version == 3
    assert approved.start_count == 1
    assert all(item.status == STATUS_APPROVED for item in approved.proposals)
    assert all(item.order_id == "wo-1" and item.order_version == 3
               for item in approved.proposals)

    # Repeating approval of the same version never starts again and mutates
    # nothing (durable design stores approved_version/started_version).
    repeat = approve_work_order(approved, actor="chief_editor")
    assert repeat.changed is False
    assert repeat.start_allowed is False
    assert repeat.work_order is approved
    assert repeat.reason == "already_started"
    assert repeat.work_order.start_count == 1
    assert start_gate(approved) == (False, "already_started")

    # Stale UI submitting an older expected version cannot approve.
    stale = approve_work_order(order, expected_version=2)
    assert not stale.changed and not stale.start_allowed
    assert stale.reason == "stale_version"
    assert stale.work_order is order

    # Rejecting an approved work order is refused.
    refused = reject_work_order(approved)
    assert not refused.changed and not refused.start_allowed
    assert refused.reason == "already_approved"


def test_work_order_rejection_and_not_ready_states():
    order = work_order([_proposal("p-1"), _proposal("p-2")], order_id="wo-r",
                       version=1)
    rejected = reject_work_order(order, actor="chief", note="缺少出处",
                                 expected_version=1)
    assert rejected.changed is True and rejected.start_allowed is False
    assert rejected.work_order.status == STATUS_REJECTED
    assert all(item.status == STATUS_REJECTED
               for item in rejected.work_order.proposals)
    repeat = reject_work_order(rejected.work_order)
    assert repeat.changed is False and repeat.work_order is rejected.work_order
    assert approve_work_order(rejected.work_order).changed is False
    assert start_gate(rejected.work_order) == (False, "work_order_rejected")

    draft = create_work_order([_proposal("p-3")], order_id="wo-draft",
                              version=1)
    assert draft.status == STATUS_PROPOSED
    assert not has_pending_approval(draft)
    not_ready = approve_work_order(draft)
    assert not not_ready.changed and not not_ready.start_allowed
    assert not_ready.reason == "not_pending_approval"
    submitted = submit_for_approval(draft)
    assert submitted.status == STATUS_PENDING_APPROVAL
    assert submit_for_approval(submitted) is submitted
    assert submit_proposals is submit_for_approval


def test_only_approved_proposals_enter_production_constraints():
    proposed = _proposal("proposed", status=STATUS_PROPOSED)
    pending = _proposal("pending", status=STATUS_PENDING_APPROVAL)
    approved = _proposal("approved", status=STATUS_APPROVED,
                         kind=KIND_ADDRESS_RULE)
    rejected = _proposal("rejected", status=STATUS_REJECTED)
    mixed = [proposed, pending, approved, rejected]
    assert [item.id for item in filter_production_constraints(mixed)] == [
        "approved"]
    assert [item.id for item in approved_proposals(mixed)] == ["approved"]

    # A pending or rejected work order exposes no production constraints even
    # if one of its items was pre-marked approved; an approved one exposes all.
    pending_order = ApprovalWorkOrder(
        order_id="wo-p", version=1,
        proposals=(_proposal("a", status=STATUS_APPROVED),),
        status=STATUS_PENDING_APPROVAL)
    assert filter_production_constraints(pending_order) == []
    assert filter_production_constraints(
        [approved], work_order=pending_order) == []
    assert pending_proposals(pending_order) == []

    good_order = work_order(
        [_proposal("a"), _proposal("b", kind=KIND_ENTITY)], order_id="wo-ok",
        version=2)
    approved_order = approve_work_order(good_order).work_order
    constraints = filter_production_constraints(approved_order)
    assert [item.id for item in constraints] == ["a", "b"]
    # A proposal approved under another order/version does not leak into this
    # order's production constraints.
    foreign = _proposal("foreign", status=STATUS_APPROVED)
    assert [item.id for item in filter_production_constraints(
        [constraints[0], foreign], work_order=approved_order)] == ["a"]

    # Strict-term confirmation is part of the same approval, not a side gate.
    strict = _proposal("strict-term", kind=KIND_TERM)
    order_with_terms = work_order([_proposal("p-addr"), strict],
                                  order_id="wo-strict", version=1)
    assert has_pending_approval(order_with_terms)
    approved_terms = approve_work_order(order_with_terms).work_order
    assert "strict-term" in {
        item.id for item in filter_production_constraints(approved_terms)}
    # Rejected pending items never appear.
    assert filter_production_constraints(
        [rejected, pending]) == []
    assert approved_proposals(approved_order)[0].order_id == "wo-ok"
