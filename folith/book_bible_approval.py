"""In-memory approval state machine for Book Bible proposals (#944).

Pure logic only: no persistence, no UI, no model calls and no task writes.
The persisted design described in ``.loop/outbox/design-944-approval.md``
(awaiting chief-editor approval) maps directly onto these immutable objects:
a proposal moves ``proposed -> pending_approval -> approved | rejected``; a
work order bundles proposals (including strict-term confirmations) into one
approval; approving the same work-order version twice is idempotent and can
start the translation only once.

Only ``approved`` proposals pass :func:`filter_production_constraints`; model
proposals, pending items and rejected items never become production
constraints.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Sequence

__all__ = [
    "KIND_ADDRESS_RULE",
    "KIND_CONCEPT",
    "KIND_ENTITY",
    "KIND_RELATION",
    "KIND_TERM",
    "KIND_WORK_TITLE",
    "PROPOSAL_KINDS",
    "STATUS_APPROVED",
    "STATUS_PENDING_APPROVAL",
    "STATUS_PROPOSED",
    "STATUS_REJECTED",
    "STATUS_STALE",
    "STATUS_SUPERSEDED",
    "STATUS_WITHDRAWN",
    "STATUSES",
    "ApprovalResult",
    "ApprovalWorkOrder",
    "EvidenceRef",
    "Proposal",
    "ProposalTransition",
    "approve_proposal",
    "approve_work_order",
    "approved_proposals",
    "can_start",
    "coerce_proposal",
    "create_work_order",
    "filter_production_constraints",
    "has_pending_approval",
    "pending_proposals",
    "production_constraints",
    "reject_proposal",
    "reject_work_order",
    "start_gate",
    "submit_for_approval",
    "submit_proposal",
    "submit_proposals",
    "work_order",
]

STATUS_PROPOSED = "proposed"
STATUS_PENDING_APPROVAL = "pending_approval"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
# Persisted schema v1 recognises these terminal/historical states even though
# they do not participate in the in-memory approval transitions.
STATUS_STALE = "stale"
STATUS_SUPERSEDED = "superseded"
STATUS_WITHDRAWN = "withdrawn"
STATUSES = frozenset({
    STATUS_PROPOSED, STATUS_PENDING_APPROVAL, STATUS_APPROVED, STATUS_REJECTED,
    STATUS_STALE, STATUS_SUPERSEDED, STATUS_WITHDRAWN,
})

KIND_ENTITY = "entity"
KIND_WORK_TITLE = "work_title"
KIND_TERM = "term"
KIND_CONCEPT = "concept"
KIND_ADDRESS_RULE = "address_rule"
KIND_RELATION = "relation"
PROPOSAL_KINDS = frozenset({
    KIND_ENTITY, KIND_WORK_TITLE, KIND_TERM, KIND_CONCEPT,
    KIND_ADDRESS_RULE, KIND_RELATION,
})


def _clean(value: Any, limit: int = 320) -> str:
    text = " ".join(str(value or "").strip().split())
    return text[:limit].rstrip()


def _status(value: Any, *, default: str = STATUS_PROPOSED) -> str:
    text = _clean(value).casefold() or default
    if text not in STATUSES:
        raise ValueError(
            f"unknown proposal status {value!r}; expected one of {sorted(STATUSES)}")
    return text


def _kind(value: Any) -> str:
    text = _clean(value).casefold() or KIND_TERM
    if text not in PROPOSAL_KINDS:
        return KIND_TERM
    return text


def _string_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        values: Iterable[Any] = (value,)
    elif isinstance(value, Mapping):
        values = (value,)
    else:
        values = value
    output: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = _clean(item)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            output.append(text)
    return tuple(output)


@dataclass(frozen=True)
class EvidenceRef:
    """One source evidence pointer back to the task segment and quote."""

    segment_uid: str
    quote: str = ""
    start: Optional[int] = None
    end: Optional[int] = None
    source_segment: Any = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "segment_uid", _clean(self.segment_uid))
        object.__setattr__(self, "quote", _clean(self.quote, 4000))
        for key in ("start", "end"):
            value = getattr(self, key)
            if value is not None:
                try:
                    object.__setattr__(self, key, int(value))
                except (TypeError, ValueError):
                    object.__setattr__(self, key, None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_uid": self.segment_uid,
            "quote": self.quote,
            "start": self.start,
            "end": self.end,
            "source_segment": self.source_segment,
        }


def _coerce_evidence(value: Any) -> EvidenceRef:
    if isinstance(value, EvidenceRef):
        return value
    if isinstance(value, Mapping):
        return EvidenceRef(
            segment_uid=value.get("segment_uid") or value.get("uid")
            or value.get("segment_id") or "",
            quote=value.get("quote") or value.get("text") or "",
            start=value.get("start"),
            end=value.get("end"),
            source_segment=value.get("source_segment", value.get("segment")),
        )
    return EvidenceRef(segment_uid=_clean(value))


@dataclass(frozen=True)
class Proposal:
    """One model/human proposal, never a production constraint until approved."""

    id: str
    kind: str = KIND_TERM
    source: str = ""
    aliases: tuple[str, ...] = ()
    target: str = ""
    entity_type: str = ""
    speaker: Optional[str] = None
    addressee: Optional[str] = None
    relation: Optional[str] = None
    usage: str = ""
    scope: Any = None
    exceptions: tuple[Any, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()
    version: int = 1
    inferred: bool = True
    needs_verification: bool = False
    status: str = STATUS_PROPOSED
    order_id: str = ""
    order_version: Optional[int] = None
    decision_reason: str = ""
    decided_by: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _clean(self.id, 120))
        if not self.id:
            raise ValueError("Proposal requires an independent id")
        object.__setattr__(self, "kind", _kind(self.kind))
        object.__setattr__(self, "source", _clean(self.source))
        object.__setattr__(self, "aliases", _string_tuple(self.aliases))
        object.__setattr__(self, "target", _clean(self.target))
        object.__setattr__(self, "entity_type", _clean(self.entity_type).lower())
        for key in ("speaker", "addressee", "relation"):
            value = getattr(self, key)
            object.__setattr__(self, key, _clean(value) or None)
        object.__setattr__(self, "usage", _clean(self.usage))
        if isinstance(self.exceptions, Mapping):
            object.__setattr__(self, "exceptions", (dict(self.exceptions),))
        else:
            object.__setattr__(self, "exceptions", tuple(self.exceptions or ()))
        if isinstance(self.evidence, Mapping):
            evidence = (self.evidence,)
        elif isinstance(self.evidence, (EvidenceRef, str)):
            evidence = (self.evidence,)
        else:
            evidence = tuple(self.evidence or ())
        object.__setattr__(
            self, "evidence", tuple(_coerce_evidence(item) for item in evidence))
        try:
            version = int(self.version)
        except (TypeError, ValueError):
            version = 1
        object.__setattr__(self, "version", max(1, version))
        object.__setattr__(self, "status", _status(self.status))
        object.__setattr__(self, "order_id", _clean(self.order_id, 120))
        if self.order_version is not None:
            try:
                object.__setattr__(self, "order_version", int(self.order_version))
            except (TypeError, ValueError):
                object.__setattr__(self, "order_version", None)
        object.__setattr__(self, "decision_reason",
                           _clean(self.decision_reason, 1000))
        object.__setattr__(self, "decided_by", _clean(self.decided_by, 120))
        # An unsupported proposal (no segment/quote evidence) stays flagged
        # for verification rather than inventing relations or time points.
        if not self.evidence and not self.needs_verification:
            object.__setattr__(self, "needs_verification", True)

    @property
    def verified(self) -> bool:
        return bool(self.evidence) and not self.needs_verification

    @property
    def approved(self) -> bool:
        return self.status == STATUS_APPROVED

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "source": self.source,
            "aliases": list(self.aliases),
            "target": self.target,
            "entity_type": self.entity_type,
            "speaker": self.speaker,
            "addressee": self.addressee,
            "relation": self.relation,
            "usage": self.usage,
            "scope": self.scope,
            "exceptions": [dict(item) if isinstance(item, Mapping) else item
                           for item in self.exceptions],
            "evidence": [item.to_dict() for item in self.evidence],
            "version": self.version,
            "inferred": bool(self.inferred),
            "needs_verification": bool(self.needs_verification),
            "status": self.status,
            "order_id": self.order_id,
            "order_version": self.order_version,
            "decision_reason": self.decision_reason,
            "decided_by": self.decided_by,
        }


def coerce_proposal(raw: Any) -> Proposal:
    """Accept a :class:`Proposal` or an equivalent mapping."""
    if isinstance(raw, Proposal):
        return raw
    if isinstance(raw, Mapping):
        return Proposal(
            id=raw.get("id") or raw.get("proposal_id") or "",
            kind=raw.get("kind") or raw.get("proposal_kind") or KIND_TERM,
            source=raw.get("source") or raw.get("source_form") or "",
            aliases=raw.get("aliases") or raw.get("source_aliases") or (),
            target=raw.get("target") or raw.get("preferred_target")
            or raw.get("rendering") or "",
            entity_type=raw.get("entity_type") or "",
            speaker=raw.get("speaker"),
            addressee=raw.get("addressee") or raw.get("object"),
            relation=raw.get("relation") or raw.get("relation_key"),
            usage=raw.get("usage") or "",
            scope=raw.get("scope"),
            exceptions=raw.get("exceptions") or (),
            evidence=raw.get("evidence") or (),
            version=raw.get("version", 1),
            inferred=bool(raw.get("inferred", True)),
            needs_verification=bool(raw.get("needs_verification", False)),
            status=raw.get("status") or STATUS_PROPOSED,
            order_id=raw.get("order_id") or "",
            order_version=raw.get("order_version"),
            decision_reason=raw.get("decision_reason") or "",
            decided_by=raw.get("decided_by") or "",
        )
    raise TypeError(f"unsupported proposal value: {raw!r}")


def _order_id(proposals: Sequence[Proposal], version: int) -> str:
    payload = json.dumps(
        [[item.id, item.version, item.source, item.target] for item in proposals],
        ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(f"{version}\u241f{payload}".encode("utf-8")).hexdigest()
    return "approval-" + digest[:20]


@dataclass(frozen=True)
class ApprovalWorkOrder:
    """One reviewable bundle; approval/start are versioned and idempotent."""

    order_id: str
    version: int
    proposals: tuple[Proposal, ...]
    status: str = STATUS_PROPOSED
    approved_version: Optional[int] = None
    started_version: Optional[int] = None
    start_count: int = 0
    decided_by: str = ""
    decision_note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "order_id", _clean(self.order_id, 120))
        if not self.order_id:
            raise ValueError("ApprovalWorkOrder requires order_id")
        try:
            version = int(self.version)
        except (TypeError, ValueError):
            version = 1
        object.__setattr__(self, "version", max(1, version))
        props = self.proposals
        if isinstance(props, (Proposal, Mapping)):
            props = (props,)
        object.__setattr__(self, "proposals",
                           tuple(coerce_proposal(item) for item in props or ()))
        object.__setattr__(self, "status", _status(self.status))
        for key in ("approved_version", "started_version"):
            value = getattr(self, key)
            if value is not None:
                try:
                    object.__setattr__(self, key, int(value))
                except (TypeError, ValueError):
                    object.__setattr__(self, key, None)
        object.__setattr__(self, "start_count",
                           max(0, int(self.start_count or 0)))
        object.__setattr__(self, "decided_by", _clean(self.decided_by, 120))
        object.__setattr__(self, "decision_note",
                           _clean(self.decision_note, 1000))

    @property
    def is_pending_approval(self) -> bool:
        return self.status == STATUS_PENDING_APPROVAL

    @property
    def is_approved(self) -> bool:
        return self.status == STATUS_APPROVED

    @property
    def approved(self) -> bool:
        return self.is_approved and self.approved_version == self.version

    @property
    def started(self) -> bool:
        return self.started_version == self.version

    def proposal(self, proposal_id: str) -> Optional[Proposal]:
        for item in self.proposals:
            if item.id == str(proposal_id):
                return item
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "version": self.version,
            "status": self.status,
            "proposals": [item.to_dict() for item in self.proposals],
            "approved_version": self.approved_version,
            "started_version": self.started_version,
            "start_count": self.start_count,
            "decided_by": self.decided_by,
            "decision_note": self.decision_note,
        }


@dataclass(frozen=True)
class ApprovalResult:
    work_order: ApprovalWorkOrder
    changed: bool = False
    start_allowed: bool = False
    reason: str = ""

    @property
    def order(self) -> ApprovalWorkOrder:
        return self.work_order

    @property
    def started(self) -> bool:
        return self.start_allowed

    @property
    def allowed(self) -> bool:
        return self.start_allowed


@dataclass(frozen=True)
class ProposalTransition:
    proposal: Proposal
    changed: bool = False
    reason: str = ""

    @property
    def start_allowed(self) -> bool:
        return False


def create_work_order(
    proposals: Any,
    *,
    order_id: str = "",
    version: int = 1,
) -> ApprovalWorkOrder:
    """Bundle fresh proposals (still ``proposed``) as a draft work order."""
    if isinstance(proposals, (Proposal, Mapping)):
        items = [proposals]
    else:
        items = list(proposals or ())
    normalized = tuple(coerce_proposal(item) for item in items)
    if not normalized:
        raise ValueError("an approval work order needs at least one proposal")
    for item in normalized:
        if item.status not in (STATUS_PROPOSED, STATUS_PENDING_APPROVAL):
            raise ValueError(
                f"proposal {item.id!r} is already {item.status}; "
                "revise it as a new version instead of re-bundling")
    try:
        version_value = max(1, int(version))
    except (TypeError, ValueError):
        version_value = 1
    return ApprovalWorkOrder(
        order_id=order_id or _order_id(normalized, version_value),
        version=version_value,
        proposals=normalized,
        status=STATUS_PROPOSED,
    )


def submit_proposal(proposal: Any) -> Proposal:
    """Individual ``proposed -> pending_approval`` transition."""
    item = coerce_proposal(proposal)
    if item.status == STATUS_PENDING_APPROVAL:
        return item
    if item.status != STATUS_PROPOSED:
        raise ValueError(
            f"proposal {item.id!r} cannot enter approval from {item.status}")
    return dataclasses.replace(item, status=STATUS_PENDING_APPROVAL)


def submit_for_approval(
    source: Any,
    *,
    order_id: str = "",
    version: Optional[int] = None,
) -> ApprovalWorkOrder:
    """Move proposals/work order to ``pending_approval`` (idempotent)."""
    if isinstance(source, ApprovalWorkOrder):
        order = source
        if order.status == STATUS_PENDING_APPROVAL:
            return order
        if order.status != STATUS_PROPOSED:
            raise ValueError(
                f"work order {order.order_id!r} is already {order.status}")
        return dataclasses.replace(
            order,
            status=STATUS_PENDING_APPROVAL,
            proposals=tuple(
                submit_proposal(item) for item in order.proposals),
        )
    if isinstance(source, (Proposal, Mapping)):
        items = [source]
    else:
        items = list(source or ())
    normalized = [coerce_proposal(item) for item in items]
    if not normalized:
        raise ValueError("submitting for approval needs at least one proposal")
    pending = []
    for item in normalized:
        if item.status == STATUS_APPROVED or item.status == STATUS_REJECTED:
            raise ValueError(
                f"proposal {item.id!r} is already {item.status}")
        pending.append(submit_proposal(item))
    version_value = max(1, int(version or 1))
    return ApprovalWorkOrder(
        order_id=order_id or _order_id(pending, version_value),
        version=version_value,
        proposals=tuple(pending),
        status=STATUS_PENDING_APPROVAL,
    )


submit_proposals = submit_for_approval


def _decision_fields(item: Proposal, status: str, *, actor: str, note: str,
                     order: ApprovalWorkOrder) -> Proposal:
    return dataclasses.replace(
        item,
        status=status,
        order_id=order.order_id,
        order_version=order.version,
        decided_by=_clean(actor, 120),
        decision_reason=_clean(note, 1000),
    )


def approve_work_order(
    order: Any,
    *,
    actor: str = "chief_editor",
    note: str = "",
    expected_version: Optional[int] = None,
) -> ApprovalResult:
    """Approve one pending order version; repeating it never starts twice."""
    current = order if isinstance(order, ApprovalWorkOrder) \
        else ApprovalWorkOrder(
            order_id=getattr(order, "order_id", "approval"),
            version=getattr(order, "version", 1),
            proposals=getattr(order, "proposals", ()),
            status=getattr(order, "status", STATUS_PROPOSED),
            approved_version=getattr(order, "approved_version", None),
            started_version=getattr(order, "started_version", None),
            start_count=getattr(order, "start_count", 0),
            decided_by=getattr(order, "decided_by", ""),
            decision_note=getattr(order, "decision_note", ""),
        )
    if expected_version is not None:
        try:
            expected = int(expected_version)
        except (TypeError, ValueError):
            return ApprovalResult(current, False, False, "invalid_version")
        if expected != current.version:
            return ApprovalResult(current, False, False, "stale_version")
    if current.status == STATUS_PENDING_APPROVAL:
        if not current.proposals:
            return ApprovalResult(current, False, False, "no_proposals")
        approved = tuple(
            _decision_fields(item, STATUS_APPROVED, actor=actor, note=note,
                             order=current)
            for item in current.proposals
        )
        updated = dataclasses.replace(
            current,
            status=STATUS_APPROVED,
            proposals=approved,
            approved_version=current.version,
            started_version=current.version,
            start_count=current.start_count + 1,
            decided_by=_clean(actor, 120),
            decision_note=_clean(note, 1000),
        )
        return ApprovalResult(updated, True, True, "approved")
    if current.status == STATUS_APPROVED and current.approved_version == current.version:
        return ApprovalResult(current, False, False, "already_started"
                              if current.started else "already_approved")
    if current.status == STATUS_REJECTED:
        return ApprovalResult(current, False, False, "rejected")
    return ApprovalResult(current, False, False, "not_pending_approval")


def approve_proposal(
    proposal: Any,
    *,
    actor: str = "chief_editor",
    note: str = "",
) -> ProposalTransition:
    """Approve a pending proposal; repeated calls are idempotent."""
    item = coerce_proposal(proposal)
    if item.status == STATUS_APPROVED:
        return ProposalTransition(item, False, "already_approved")
    if item.status != STATUS_PENDING_APPROVAL:
        return ProposalTransition(item, False, "not_pending_approval")
    updated = dataclasses.replace(
        item,
        status=STATUS_APPROVED,
        decided_by=_clean(actor, 120),
        decision_reason=_clean(note, 1000),
    )
    return ProposalTransition(updated, True, "approved")


def reject_work_order(
    order: Any,
    *,
    actor: str = "chief_editor",
    note: str = "",
    expected_version: Optional[int] = None,
) -> ApprovalResult:
    """Reject a pending order; repeated rejection is a no-op."""
    current = order if isinstance(order, ApprovalWorkOrder) \
        else ApprovalWorkOrder(
            order_id=getattr(order, "order_id", "approval"),
            version=getattr(order, "version", 1),
            proposals=getattr(order, "proposals", ()),
            status=getattr(order, "status", STATUS_PROPOSED),
            approved_version=getattr(order, "approved_version", None),
            started_version=getattr(order, "started_version", None),
            start_count=getattr(order, "start_count", 0),
            decided_by=getattr(order, "decided_by", ""),
            decision_note=getattr(order, "decision_note", ""),
        )
    if expected_version is not None:
        try:
            expected = int(expected_version)
        except (TypeError, ValueError):
            return ApprovalResult(current, False, False, "invalid_version")
        if expected != current.version:
            return ApprovalResult(current, False, False, "stale_version")
    if current.status == STATUS_REJECTED:
        return ApprovalResult(current, False, False, "already_rejected")
    if current.status == STATUS_APPROVED:
        return ApprovalResult(current, False, False, "already_approved")
    if current.status != STATUS_PENDING_APPROVAL:
        return ApprovalResult(current, False, False, "not_pending_approval")
    rejected = tuple(
        _decision_fields(item, STATUS_REJECTED, actor=actor, note=note,
                         order=current)
        for item in current.proposals
    )
    updated = dataclasses.replace(
        current,
        status=STATUS_REJECTED,
        proposals=rejected,
        decided_by=_clean(actor, 120),
        decision_note=_clean(note, 1000),
    )
    return ApprovalResult(updated, True, False, "rejected")


def reject_proposal(proposal: Any, *, actor: str = "chief_editor",
                    note: str = "") -> Proposal:
    item = coerce_proposal(proposal)
    if item.status == STATUS_REJECTED:
        return item
    if item.status == STATUS_APPROVED:
        raise ValueError(f"proposal {item.id!r} is already approved")
    return dataclasses.replace(
        item,
        status=STATUS_REJECTED,
        decided_by=_clean(actor, 120),
        decision_reason=_clean(note, 1000),
    )


def filter_production_constraints(
    source: Any,
    *,
    work_order: Optional[ApprovalWorkOrder] = None,
) -> list[Proposal]:
    """Return only approved proposals (pending/rejected/model proposals excluded)."""
    if isinstance(source, ApprovalWorkOrder):
        order = source
        if not order.approved:
            return []
        items = list(order.proposals)
        order_id, order_version = order.order_id, order.version
    else:
        order = work_order
        if order is not None and not order.approved:
            return []
        if isinstance(source, (Proposal, Mapping)):
            items = [coerce_proposal(source)]
        else:
            items = [coerce_proposal(item) for item in source or ()]
        order_id = order.order_id if order is not None else None
        order_version = order.version if order is not None else None
    output = []
    for item in items:
        if item.status != STATUS_APPROVED:
            continue
        if order_id is not None:
            if item.order_id != order_id:
                continue
            if order_version is not None and item.order_version is not None \
                    and item.order_version != order_version:
                continue
        output.append(item)
    return output


def approved_proposals(source: Any,
                       work_order: Optional[ApprovalWorkOrder] = None
                       ) -> list[Proposal]:
    return filter_production_constraints(source, work_order=work_order)


production_constraints = filter_production_constraints


def pending_proposals(source: Any) -> list[Proposal]:
    if isinstance(source, ApprovalWorkOrder):
        if not source.is_pending_approval:
            return []
        items = list(source.proposals)
    elif isinstance(source, (Proposal, Mapping)):
        items = [coerce_proposal(source)]
    else:
        items = [coerce_proposal(item) for item in source or ()]
    return [item for item in items if item.status == STATUS_PENDING_APPROVAL]


def has_pending_approval(source: Any) -> bool:
    if isinstance(source, ApprovalWorkOrder):
        return source.is_pending_approval
    if isinstance(source, Mapping):
        status = source.get("status")
        if status is not None:
            return str(status).casefold() == STATUS_PENDING_APPROVAL
        source = source.get("proposals") or ()
    return bool(pending_proposals(source))


def can_start(source: Any) -> bool:
    """Whether the approved version may start translation (once)."""
    allowed, _reason = start_gate(source)
    return allowed


def start_gate(source: Any) -> tuple[bool, str]:
    """Return ``(allowed, reason)`` for translation startup.

    A missing/old work order has no pending approval and stays allowed (legacy
    compatibility).  Pending/approved orders gate on the approved version.
    """
    if source is None:
        return True, "no_work_order"
    if not isinstance(source, ApprovalWorkOrder):
        if not isinstance(source, Mapping):
            return True, "no_work_order"
        status = str(source.get("status") or "").casefold()
        if not status:
            return True, "no_work_order"
        if status == STATUS_PENDING_APPROVAL:
            return False, "pending_chiefs_approval"
        if status == STATUS_REJECTED:
            return False, "work_order_rejected"
        if status != STATUS_APPROVED:
            return False, "work_order_not_approved"
        version = source.get("version", 1)
        approved_version = source.get("approved_version")
        started_version = source.get("started_version")
        if approved_version is None or int(approved_version) != int(version):
            return False, "work_order_not_approved"
        if started_version is not None and int(started_version) == int(version):
            return False, "already_started"
        return True, "approved"
    if source.status == STATUS_PROPOSED:
        return False, "pending_chiefs_approval"
    if source.status == STATUS_PENDING_APPROVAL:
        return False, "pending_chiefs_approval"
    if source.status == STATUS_REJECTED:
        return False, "work_order_rejected"
    if not source.approved:
        return False, "work_order_not_approved"
    if source.started:
        return False, "already_started"
    return True, "approved"


def work_order(
    proposals: Any,
    *,
    order_id: str = "",
    version: int = 1,
    submit: bool = True,
) -> ApprovalWorkOrder:
    """Convenience constructor: create and optionally submit for approval."""
    order = create_work_order(proposals, order_id=order_id, version=version)
    return submit_for_approval(order) if submit else order
