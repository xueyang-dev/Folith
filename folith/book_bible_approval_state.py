"""Persistence schema, migration and read/write helpers for #944 approvals.

The approved design (``design-944-approval.md``) adds one top-level task-state
key, ``book_bible_approval``.  This module owns its canonical v1 schema,
constants/limits, normalization (dropping bad entries with warnings), read-only
passthrough for newer schema versions, and thin read/write/approve/reject
wrappers around :mod:`folith.book_bible_approval`.

No UI, translation pipeline, startup gate, model or privacy logic lives here.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, MutableMapping, Optional, Sequence

from . import book_bible_approval as _approval

__all__ = [
    "APPROVAL_KEY",
    "DEFAULT_BOOK_BIBLE_APPROVAL",
    "DEFAULT_ENABLED",
    "DEFAULT_FEATURE_ENABLED",
    "ENABLED_CONFIG_KEY",
    "LIMITS",
    "MAX_PROPOSALS",
    "MAX_QUOTE_CHARS",
    "MAX_WORK_ORDER_PROPOSALS",
    "SCHEMA_VERSION",
    "SUPPORTED_SCHEMA_VERSION",
    "ApprovalMutation",
    "ApprovalRead",
    "ApprovalWriteResult",
    "approval_feature_enabled",
    "approve_book_bible_approval",
    "check_book_bible_approval_on_save",
    "feature_enabled",
    "is_high_version",
    "normalize_book_bible_approval",
    "normalize_state_approval",
    "read_book_bible_approval",
    "reject_book_bible_approval",
    "set_book_bible_approval",
    "submit_book_bible_approval",
    "validate_book_bible_approval",
    "write_book_bible_approval",
]

APPROVAL_KEY = "book_bible_approval"
SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSION = SCHEMA_VERSION

#: Approved director limits (2026-12-21): 2000 proposals in the task, 300 in
#: one work order, 500 characters per evidence quote.
MAX_PROPOSALS = 2000
MAX_WORK_ORDER_PROPOSALS = 300
MAX_QUOTE_CHARS = 500
LIMITS = {
    "proposals": MAX_PROPOSALS,
    "work_order_proposals": MAX_WORK_ORDER_PROPOSALS,
    "quote_chars": MAX_QUOTE_CHARS,
}

#: First release is explicitly off; the settings/switch layer can flip this
#: later without touching persistence code.  No new persisted setting key is
#: introduced by this step.
DEFAULT_FEATURE_ENABLED = False
DEFAULT_ENABLED = DEFAULT_FEATURE_ENABLED
ENABLED_CONFIG_KEY = "book_bible_approval_enabled"

#: Canonical no-approval value stored at state[APPROVAL_KEY].  A task with
#: proposals gets a schema-v1 object instead; missing/None/{} all normalize here.
DEFAULT_BOOK_BIBLE_APPROVAL = None

_MISSING = object()
_PROPOSAL_STATUSES = frozenset({
    _approval.STATUS_PROPOSED, _approval.STATUS_PENDING_APPROVAL,
    _approval.STATUS_APPROVED, _approval.STATUS_REJECTED,
    _approval.STATUS_SUPERSEDED, _approval.STATUS_WITHDRAWN,
})
_WORK_ORDER_STATUSES = frozenset({
    _approval.STATUS_PROPOSED, _approval.STATUS_PENDING_APPROVAL,
    _approval.STATUS_APPROVED, _approval.STATUS_REJECTED,
    _approval.STATUS_STALE,
})
_WARNING_PREFIX = "book_bible_approval"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _warn(warnings: Optional[list[str]], message: str) -> None:
    if warnings is None:
        return
    text = f"{_WARNING_PREFIX}: {message}"
    if text not in warnings:
        warnings.append(text)


def _append_state_warnings(state: MutableMapping[str, Any],
                           messages: Sequence[str]) -> None:
    if not messages:
        return
    current = state.get("warnings")
    if not isinstance(current, list):
        current = []
        state["warnings"] = current
    for message in messages:
        if message not in current:
            current.append(message)


_WORK_ORDER_DROPPED_PREFIX = f"{_WARNING_PREFIX}: work_order dropped"


def _has_work_order_dropped_warning(state: Mapping[str, Any]) -> bool:
    warnings = state.get("warnings") if isinstance(state, Mapping) else None
    return isinstance(warnings, list) and any(
        isinstance(message, str) and _WORK_ORDER_DROPPED_PREFIX in message
        for message in warnings)


def _clear_work_order_dropped_warning(state: MutableMapping[str, Any]) -> None:
    """Drop the stale corrupt-work-order marker once the task moves on."""
    current = state.get("warnings")
    if not isinstance(current, list):
        return
    kept = [message for message in current
            if not (isinstance(message, str)
                    and _WORK_ORDER_DROPPED_PREFIX in message)]
    if len(kept) != len(current):
        state["warnings"] = kept


def _text(value: Any, limit: Optional[int] = None) -> str:
    text = str(value).strip() if value is not None else ""
    if limit is not None and limit >= 0:
        text = text[:limit]
    return text


def _optional_text(value: Any, limit: Optional[int] = None) -> Optional[str]:
    if value is None:
        return None
    text = _text(value, limit)
    return text


def _as_int(value: Any, *, minimum: int = 0) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= minimum else None


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().casefold()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off", ""}:
            return False
    return default


def _text_list(value: Any, warnings: Optional[list[str]], label: str,
               *, dedupe: bool = True) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        _warn(warnings, f"{label} is not a list; ignored")
        return []
    output: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _text(item)
        if not text:
            continue
        if dedupe and text.casefold() in seen:
            continue
        seen.add(text.casefold())
        output.append(text)
    return output


def _quote_text(value: Any, warnings: Optional[list[str]], label: str) -> str:
    text = "" if value is None else str(value)
    if len(text) > MAX_QUOTE_CHARS:
        # One aggregated warning per normalization keeps large malformed
        # payloads from growing the warnings list by thousands of lines.
        _warn(warnings, f"evidence quote truncated to {MAX_QUOTE_CHARS} chars")
        text = text[:MAX_QUOTE_CHARS]
    return text


def _json_clone(value: Any, default: Any = None) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001 - malformed state must never crash load
        return default


def _normalize_evidence(value: Any, warnings: Optional[list[str]],
                        label: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        _warn(warnings, f"{label} is not a list; dropped")
        return []
    output: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        item_label = f"{label}[{index}]"
        if not isinstance(item, Mapping):
            _warn(warnings, f"{item_label} dropped: not an object")
            continue
        segment_uid = _text(item.get("segment_uid"))
        if not segment_uid:
            _warn(warnings, f"{item_label} dropped: missing segment_uid")
            continue
        start = _as_int(item.get("start"), minimum=0)
        end = _as_int(item.get("end"), minimum=0)
        if start is not None and end is not None and end < start:
            start = end = None
        output.append({
            "segment_uid": segment_uid,
            "quote": _quote_text(item.get("quote"), warnings,
                                 f"{item_label}"),
            "start": start,
            "end": end,
            "source_segment": _json_clone(
                item.get("source_segment"), None),
        })
    return output


def _normalize_exceptions(value: Any, warnings: Optional[list[str]],
                          label: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        _warn(warnings, f"{label} is not a list; ignored")
        return []
    return [_json_clone(item, None) for item in value
            if _json_clone(item, None) is not None]


def _normalize_proposal_row(raw: Any, warnings: Optional[list[str]],
                            index: int, seen_ids: set[str]) -> Optional[dict[str, Any]]:
    label = f"proposals[{index}]"
    if not isinstance(raw, Mapping):
        _warn(warnings, f"{label} dropped: not an object")
        return None
    proposal_id = _text(raw.get("proposal_id", raw.get("id")))
    if not proposal_id:
        _warn(warnings, f"{label} dropped: missing proposal_id")
        return None
    if proposal_id in seen_ids:
        _warn(warnings, f"{label} dropped: duplicate proposal_id {proposal_id!r}")
        return None
    kind = _text(raw.get("kind")).casefold() or _approval.KIND_TERM
    if kind not in _approval.PROPOSAL_KINDS:
        _warn(warnings, f"{label} dropped: unknown kind {raw.get('kind')!r}")
        return None
    status = _text(raw.get("status")).casefold() or _approval.STATUS_PROPOSED
    if status not in _PROPOSAL_STATUSES:
        _warn(warnings, f"{label} dropped: invalid status {raw.get('status')!r}")
        return None
    version = _as_int(raw.get("version", 1), minimum=1)
    if version is None:
        _warn(warnings, f"{label} dropped: invalid version")
        return None
    aliases = _text_list(raw.get("aliases", raw.get("source_aliases")),
                         warnings, f"{label}.aliases")
    evidence = _normalize_evidence(raw.get("evidence"), warnings,
                                   f"{label}.evidence")
    has_support = any(item["segment_uid"] and item["quote"]
                      for item in evidence)
    needs_verification = _as_bool(raw.get("needs_verification"), False) \
        or not has_support
    order_version = _as_int(raw.get("order_version"), minimum=0)
    if raw.get("order_version") is not None and order_version is None:
        _warn(warnings, f"{label}.order_version invalid; cleared")
    seen_ids.add(proposal_id)
    return {
        "proposal_id": proposal_id,
        "version": version,
        "kind": kind,
        "source": _text(raw.get("source", raw.get("source_form"))),
        "aliases": aliases,
        "target": _text(raw.get("target", raw.get("preferred_target"))),
        "entity_type": _text(raw.get("entity_type")).lower(),
        "speaker": _optional_text(raw.get("speaker")),
        "addressee": _optional_text(raw.get("addressee", raw.get("object"))),
        "relation": _optional_text(raw.get("relation", raw.get("relation_key"))),
        "usage": _text(raw.get("usage")),
        "scope": _json_clone(raw.get("scope"), None),
        "exceptions": _normalize_exceptions(raw.get("exceptions"), warnings,
                                            f"{label}.exceptions"),
        "evidence": evidence,
        "inferred": _as_bool(raw.get("inferred"), True),
        "needs_verification": needs_verification,
        "status": status,
        "order_id": _text(raw.get("order_id")),
        "order_version": order_version,
        "created_at": _optional_text(raw.get("created_at")),
        "decided_at": _optional_text(raw.get("decided_at")),
        "decided_by": _text(raw.get("decided_by")),
        "decision_reason": _text(raw.get("decision_reason"), 1000),
        "origin": _text(raw.get("origin")),
    }


def _normalize_strict_terms(raw: Any, warnings: Optional[list[str]],
                            label: str) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        _warn(warnings, f"{label} is not an object; reset")
        raw = {}
    frozen_version = _as_int(raw.get("frozen_glossary_version"), minimum=0)
    if raw.get("frozen_glossary_version") is not None and frozen_version is None:
        _warn(warnings, f"{label}.frozen_glossary_version invalid; cleared")
    return {
        "glossary_draft_hash": _text(raw.get("glossary_draft_hash")),
        "included_entry_ids": _text_list(
            raw.get("included_entry_ids"), warnings,
            f"{label}.included_entry_ids"),
        "included_proposal_ids": _text_list(
            raw.get("included_proposal_ids"), warnings,
            f"{label}.included_proposal_ids"),
        "frozen_glossary_version": frozen_version,
        "frozen_glossary_hash": _optional_text(
            raw.get("frozen_glossary_hash")),
    }


def _normalize_work_order(raw: Any, valid_proposal_ids: set[str],
                          warnings: Optional[list[str]]) -> Optional[dict[str, Any]]:
    if raw is None:
        return None
    label = "work_order"
    if not isinstance(raw, Mapping):
        _warn(warnings, f"{label} dropped: not an object")
        return None
    order_id = _text(raw.get("order_id"))
    if not order_id:
        _warn(warnings, f"{label} dropped: missing order_id")
        return None
    version = _as_int(raw.get("version", raw.get("order_version")), minimum=1)
    if version is None:
        _warn(warnings, f"{label} dropped: invalid version")
        return None
    status = _text(raw.get("status")).casefold()
    if status not in _WORK_ORDER_STATUSES:
        _warn(warnings, f"{label} dropped: invalid status {raw.get('status')!r}")
        return None
    raw_ids = _text_list(raw.get("proposal_ids"), warnings,
                         f"{label}.proposal_ids")
    proposal_ids: list[str] = []
    dropped_refs = 0
    for pid in raw_ids:
        if pid not in valid_proposal_ids:
            dropped_refs += 1
            continue
        proposal_ids.append(pid)
    if dropped_refs:
        _warn(warnings, f"{label}.proposal_ids dropped {dropped_refs} "
                        "unknown proposal id(s)")
    if len(proposal_ids) > MAX_WORK_ORDER_PROPOSALS:
        _warn(warnings, f"{label}.proposal_ids truncated from "
                        f"{len(proposal_ids)} to {MAX_WORK_ORDER_PROPOSALS}")
        proposal_ids = proposal_ids[:MAX_WORK_ORDER_PROPOSALS]
    approved_version = _as_int(raw.get("approved_version"), minimum=0)
    if raw.get("approved_version") is not None and approved_version is None:
        _warn(warnings, f"{label}.approved_version invalid; cleared")
    started_version = _as_int(raw.get("started_version"), minimum=0)
    if raw.get("started_version") is not None and started_version is None:
        _warn(warnings, f"{label}.started_version invalid; cleared")
    return {
        "order_id": order_id,
        "version": version,
        "status": status,
        "proposal_ids": proposal_ids,
        "proposal_hash": _text(raw.get("proposal_hash")),
        "source_signature": _text(raw.get("source_signature")),
        "submitted_at": _optional_text(raw.get("submitted_at")),
        "submitted_by": _text(raw.get("submitted_by")),
        "decided_at": _optional_text(raw.get("decided_at")),
        "decided_by": _text(raw.get("decided_by")),
        "decision_note": _text(raw.get("decision_note"), 1000),
        "approved_version": approved_version,
        "started_version": started_version,
        "start_attempt_id": _optional_text(raw.get("start_attempt_id")),
        "started_at": _optional_text(raw.get("started_at")),
        "started_by": _text(raw.get("started_by")),
        "strict_terms": _normalize_strict_terms(
            raw.get("strict_terms"), warnings, f"{label}.strict_terms"),
    }


def _normalize_approved_rule(raw: Any, warnings: Optional[list[str]],
                             index: int, seen_ids: set[str]) -> Optional[dict[str, Any]]:
    label = f"approved_rules[{index}]"
    if not isinstance(raw, Mapping):
        _warn(warnings, f"{label} dropped: not an object")
        return None
    rule_id = _text(raw.get("rule_id"))
    if not rule_id:
        _warn(warnings, f"{label} dropped: missing rule_id")
        return None
    if rule_id in seen_ids:
        _warn(warnings, f"{label} dropped: duplicate rule_id {rule_id!r}")
        return None
    status = _text(raw.get("status")).casefold()
    if status != _approval.STATUS_APPROVED:
        _warn(warnings, f"{label} dropped: status is not approved")
        return None
    version = _as_int(raw.get("version", 1), minimum=1)
    if version is None:
        _warn(warnings, f"{label} dropped: invalid version")
        return None
    order_version = _as_int(raw.get("order_version"), minimum=0)
    if raw.get("order_version") is not None and order_version is None:
        _warn(warnings, f"{label}.order_version invalid; cleared")
    seen_ids.add(rule_id)
    return {
        "rule_id": rule_id,
        "version": version,
        "status": status,
        "source": _text(raw.get("source")),
        "aliases": _text_list(raw.get("aliases"), warnings,
                              f"{label}.aliases"),
        "speaker": _optional_text(raw.get("speaker")),
        "addressee": _optional_text(raw.get("addressee", raw.get("object"))),
        "relation": _optional_text(raw.get("relation", raw.get("relation_key"))),
        "usage": _text(raw.get("usage")),
        "scope": _json_clone(raw.get("scope"), None),
        "rendering": _text(raw.get("rendering", raw.get("target"))),
        "forbidden": _text_list(raw.get("forbidden"), warnings,
                                f"{label}.forbidden"),
        "exceptions": _normalize_exceptions(raw.get("exceptions"), warnings,
                                            f"{label}.exceptions"),
        "source_proposal_id": _text(raw.get("source_proposal_id")),
        "source_segment": _json_clone(raw.get("source_segment"), None),
        "evidence": _normalize_evidence(raw.get("evidence"), warnings,
                                        f"{label}.evidence"),
        "order_id": _text(raw.get("order_id")),
        "order_version": order_version,
    }


def is_high_version(raw: Any) -> bool:
    if not isinstance(raw, Mapping):
        return False
    version = raw.get("schema_version")
    return isinstance(version, int) and not isinstance(version, bool) \
        and version > SUPPORTED_SCHEMA_VERSION


def _normalize_payload(raw: Mapping[str, Any],
                       warnings: Optional[list[str]]) -> dict[str, Any]:
    seq = _as_int(raw.get("seq", 0), minimum=0)
    if seq is None:
        _warn(warnings, "seq invalid; reset to 0")
        seq = 0
    raw_proposals = raw.get("proposals")
    if raw_proposals is None:
        raw_proposals = []
    if not isinstance(raw_proposals, (list, tuple)):
        _warn(warnings, "proposals is not a list; reset to []")
        raw_proposals = []
    proposals: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    excess_proposals = 0
    for index, item in enumerate(raw_proposals):
        row = _normalize_proposal_row(item, warnings, index, seen_ids)
        if row is None:
            continue
        if len(proposals) >= MAX_PROPOSALS:
            excess_proposals += 1
            continue
        proposals.append(row)
    if excess_proposals:
        _warn(warnings, f"proposals truncated to {MAX_PROPOSALS} "
                        f"({excess_proposals} extra row(s) dropped)")
    valid_ids = {row["proposal_id"] for row in proposals}
    work_order = _normalize_work_order(
        raw.get("work_order"), valid_ids, warnings)
    raw_rules = raw.get("approved_rules")
    if raw_rules is None:
        raw_rules = []
    if not isinstance(raw_rules, (list, tuple)):
        _warn(warnings, "approved_rules is not a list; reset to []")
        raw_rules = []
    approved_rules: list[dict[str, Any]] = []
    seen_rule_ids: set[str] = set()
    for index, item in enumerate(raw_rules):
        row = _normalize_approved_rule(item, warnings, index, seen_rule_ids)
        if row is not None:
            approved_rules.append(row)
    return {
        "schema_version": SCHEMA_VERSION,
        "seq": seq,
        "work_order": work_order,
        "proposals": proposals,
        "approved_rules": approved_rules,
    }


def normalize_book_bible_approval(
    raw: Any,
    *,
    warnings: Optional[list[str]] = None,
) -> Any:
    """Return the canonical persisted value for ``book_bible_approval``.

    Missing/None/``{}`` become ``None`` (no approval).  A schema-v1 object is
    normalized (bad entries dropped with warnings, limits enforced).  Objects
    from a newer schema version are returned unchanged as a value (read-only
    passthrough) with one warning; they are never rewritten or truncated.
    """
    if raw is _MISSING or raw is None:
        return DEFAULT_BOOK_BIBLE_APPROVAL
    if not isinstance(raw, Mapping):
        _warn(warnings, "value is not an object; reset to null")
        return DEFAULT_BOOK_BIBLE_APPROVAL
    if not raw:
        return DEFAULT_BOOK_BIBLE_APPROVAL
    if is_high_version(raw):
        version = raw.get("schema_version")
        _warn(warnings, f"schema_version {version} is newer than supported "
                        f"{SUPPORTED_SCHEMA_VERSION}; read-only passthrough")
        return copy.deepcopy(dict(raw))
    raw_version = raw.get("schema_version", 0)
    if raw_version is None:
        raw_version = 0
    if isinstance(raw_version, bool) or not isinstance(raw_version, int):
        _warn(warnings, f"invalid schema_version {raw.get('schema_version')!r}; "
                        "reset to null")
        return DEFAULT_BOOK_BIBLE_APPROVAL
    if raw_version > SUPPORTED_SCHEMA_VERSION:
        # bool already rejected; defensive branch for any future non-int types
        _warn(warnings, f"schema_version {raw_version} is newer than supported "
                        f"{SUPPORTED_SCHEMA_VERSION}; read-only passthrough")
        return copy.deepcopy(dict(raw))
    if raw_version <= 0:
        # Approved design: missing schema_version is the empty v0 object.
        return DEFAULT_BOOK_BIBLE_APPROVAL
    return _normalize_payload(raw, warnings)


#: Migration alias for state_migration callers.
normalize_state_approval = normalize_book_bible_approval


def normalize_state_book_bible_approval(
    state: MutableMapping[str, Any],
    *,
    warnings: Optional[list[str]] = None,
) -> Any:
    """Normalize ``state[book_bible_approval]`` in place and record warnings."""
    local: list[str] = []
    raw = state.get(APPROVAL_KEY, _MISSING)
    normalized = normalize_book_bible_approval(raw, warnings=local)
    state[APPROVAL_KEY] = normalized
    if warnings is not None:
        for message in local:
            if message not in warnings:
                warnings.append(message)
    _append_state_warnings(state, local)
    if (isinstance(normalized, Mapping)
            and normalized.get("work_order") is not None):
        # Current content carries a real work order; an old dropped marker
        # must not keep a repaired task blocked.
        _clear_work_order_dropped_warning(state)
    return normalized


def check_book_bible_approval_on_save(state: MutableMapping[str, Any]) -> None:
    """O(1) save-path check: never copy, traverse or normalize proposals.

    The save path is a #1009 hot path.  A None value is skipped immediately;
    a non-Mapping value leaves the stored value untouched and adds one
    warning.  Supported payloads were already normalized on load or by the
    approval write interfaces (submit/approve/reject).
    """
    if not isinstance(state, MutableMapping):
        return
    raw = state.get(APPROVAL_KEY)
    if raw is None:
        return
    if isinstance(raw, Mapping):
        return
    _append_state_warnings(
        state,
        [f"{_WARNING_PREFIX}: value is not an object; "
         "left unchanged on save"])


def validate_book_bible_approval(raw: Any) -> list[str]:
    warnings: list[str] = []
    normalize_book_bible_approval(raw, warnings=warnings)
    return warnings


def approval_feature_enabled(
    source: Any = None,
    *,
    explicit: Optional[bool] = None,
) -> bool:
    """Feature switch: first release is off unless explicitly enabled.

    Reads the existing task ``pipeline_config`` (nested or flat), or a plain
    setting mapping, and never writes a new setting field.  The default lives
    in :data:`DEFAULT_FEATURE_ENABLED` so a later release can change one
    constant.
    """
    if explicit is not None:
        return bool(explicit)
    value: Any = None
    if isinstance(source, Mapping):
        pipeline = source.get("pipeline_config")
        containers = [pipeline if isinstance(pipeline, Mapping) else None,
                      source]
        for container in containers:
            if not isinstance(container, Mapping):
                continue
            nested = container.get(APPROVAL_KEY)
            if isinstance(nested, Mapping) and "enabled" in nested:
                value = nested.get("enabled")
                break
            if ENABLED_CONFIG_KEY in container:
                value = container.get(ENABLED_CONFIG_KEY)
                break
    return DEFAULT_FEATURE_ENABLED if value is None \
        else _as_bool(value, DEFAULT_FEATURE_ENABLED)


# Short aliases for callers that read the switch directly.
feature_enabled = approval_feature_enabled


@dataclass(frozen=True)
class ApprovalRead:
    """Normalized read-only projection of one task's approval state."""

    schema_version: int
    read_only: bool
    passthrough: bool
    work_order: Optional[_approval.ApprovalWorkOrder]
    proposals: tuple[_approval.Proposal, ...]
    approved_rules: tuple[dict[str, Any], ...]
    payload: Any
    warnings: tuple[str, ...] = ()

    @property
    def high_version(self) -> bool:
        return self.passthrough

    @property
    def can_write(self) -> bool:
        return not self.read_only

    @property
    def can_approve(self) -> bool:
        return (not self.read_only and self.work_order is not None
                and self.work_order.status
                == _approval.STATUS_PENDING_APPROVAL)

    @property
    def can_reject(self) -> bool:
        return self.can_approve

    @property
    def has_pending_approval(self) -> bool:
        return bool(self.can_approve)

    @property
    def is_empty(self) -> bool:
        return self.payload is None or (
            isinstance(self.payload, Mapping)
            and not self.payload.get("work_order")
            and not self.payload.get("proposals")
            and not self.payload.get("approved_rules"))

    def to_payload(self) -> Any:
        return copy.deepcopy(self.payload)


@dataclass(frozen=True)
class ApprovalMutation:
    changed: bool
    start_allowed: bool
    reason: str
    view: ApprovalRead

    @property
    def work_order(self) -> Optional[_approval.ApprovalWorkOrder]:
        return self.view.work_order

    @property
    def started(self) -> bool:
        return self.start_allowed

    @property
    def allowed(self) -> bool:
        return self.start_allowed


@dataclass(frozen=True)
class ApprovalWriteResult:
    ok: bool
    reason: str
    payload: Any
    warnings: tuple[str, ...] = ()


def _proposal_from_row(row: Mapping[str, Any]) -> _approval.Proposal:
    return _approval.Proposal(
        id=row["proposal_id"],
        kind=row["kind"],
        source=row["source"],
        aliases=tuple(row.get("aliases") or ()),
        target=row["target"],
        entity_type=row.get("entity_type") or "",
        speaker=row.get("speaker"),
        addressee=row.get("addressee"),
        relation=row.get("relation"),
        usage=row.get("usage") or "",
        scope=row.get("scope"),
        exceptions=tuple(row.get("exceptions") or ()),
        evidence=tuple(row.get("evidence") or ()),
        version=row.get("version", 1),
        inferred=bool(row.get("inferred", True)),
        needs_verification=bool(row.get("needs_verification", False)),
        status=row["status"],
        order_id=row.get("order_id") or "",
        order_version=row.get("order_version"),
        decision_reason=row.get("decision_reason") or "",
        decided_by=row.get("decided_by") or "",
    )


def _work_order_from_payload(
    payload: Mapping[str, Any],
    proposals: Mapping[str, _approval.Proposal],
) -> Optional[_approval.ApprovalWorkOrder]:
    raw = payload.get("work_order")
    if not isinstance(raw, Mapping):
        return None
    ordered = tuple(proposals[pid] for pid in raw.get("proposal_ids") or ()
                    if pid in proposals)
    version = int(raw.get("version") or 1)
    started_version = raw.get("started_version")
    return _approval.ApprovalWorkOrder(
        order_id=str(raw.get("order_id") or ""),
        version=version,
        proposals=ordered,
        status=str(raw.get("status") or _approval.STATUS_PROPOSED),
        approved_version=raw.get("approved_version"),
        started_version=started_version,
        start_count=1 if started_version == version else 0,
        decided_by=str(raw.get("decided_by") or ""),
        decision_note=str(raw.get("decision_note") or ""),
    )


def read_book_bible_approval(
    source: Any,
    *,
    warnings: Optional[list[str]] = None,
) -> ApprovalRead:
    """Read a state dict or raw approval object without mutating the source."""
    if source is _MISSING:
        raw: Any = None
    elif isinstance(source, Mapping) and APPROVAL_KEY in source:
        raw = source.get(APPROVAL_KEY)
    else:
        raw = source
    local: list[str] = []
    high = is_high_version(raw)
    if high:
        version = int(raw.get("schema_version") or 0)
        _warn(local, f"schema_version {version} is newer than supported "
                     f"{SUPPORTED_SCHEMA_VERSION}; read-only passthrough")
        payload = copy.deepcopy(dict(raw))
        view = ApprovalRead(
            schema_version=version, read_only=True, passthrough=True,
            work_order=None, proposals=(), approved_rules=(),
            payload=payload, warnings=tuple(local))
    else:
        normalized = normalize_book_bible_approval(raw, warnings=local)
        if normalized is None:
            view = ApprovalRead(
                schema_version=SCHEMA_VERSION, read_only=False,
                passthrough=False, work_order=None, proposals=(),
                approved_rules=(), payload=None, warnings=tuple(local))
        elif is_high_version(normalized):
            # defensive: normalize may return a future payload only if a
            # caller races; treat it exactly like the passthrough branch.
            version = int(normalized.get("schema_version") or 0)
            view = ApprovalRead(
                schema_version=version, read_only=True, passthrough=True,
                work_order=None, proposals=(), approved_rules=(),
                payload=copy.deepcopy(normalized), warnings=tuple(local))
        else:
            proposals = tuple(_proposal_from_row(row)
                              for row in normalized.get("proposals") or ())
            proposal_map = {item.id: item for item in proposals}
            work_order = _work_order_from_payload(normalized, proposal_map)
            rules = tuple(copy.deepcopy(row)
                          for row in normalized.get("approved_rules") or ())
            view = ApprovalRead(
                schema_version=int(normalized.get("schema_version")
                                  or SCHEMA_VERSION),
                read_only=False, passthrough=False,
                work_order=work_order, proposals=proposals,
                approved_rules=rules,
                payload=copy.deepcopy(normalized), warnings=tuple(local))
    if warnings is not None:
        for message in local:
            if message not in warnings:
                warnings.append(message)
    return view


def set_book_bible_approval(
    state: MutableMapping[str, Any],
    raw: Any,
    *,
    warnings: Optional[list[str]] = None,
) -> ApprovalWriteResult:
    """Validate/normalize and store ``raw`` into ``state[APPROVAL_KEY]``.

    A task already carrying a newer schema is read-only: this writer refuses
    without changing it.  Writing a newer raw object is accepted only as an
    opaque passthrough (read-only); supported data is normalized first.
    """
    if not isinstance(state, MutableMapping):
        raise TypeError("state must be a mutable mapping")
    existing = state.get(APPROVAL_KEY)
    if is_high_version(existing):
        local: list[str] = []
        _warn(local, f"existing schema_version {existing.get('schema_version')} "
                     "is read-only; write refused")
        if warnings is not None:
            warnings.extend(local)
        _append_state_warnings(state, local)
        return ApprovalWriteResult(
            False, "read_only_high_version", copy.deepcopy(existing),
            tuple(local))
    local = []
    if is_high_version(raw):
        _warn(local, f"schema_version {raw.get('schema_version')} is newer "
                     f"than supported {SUPPORTED_SCHEMA_VERSION}; "
                     "stored as read-only passthrough")
        payload = copy.deepcopy(dict(raw))
        reason = "read_only_passthrough"
    else:
        payload = normalize_book_bible_approval(raw, warnings=local)
        reason = "ok"
    state[APPROVAL_KEY] = payload
    _clear_work_order_dropped_warning(state)
    if warnings is not None:
        for message in local:
            if message not in warnings:
                warnings.append(message)
    _append_state_warnings(state, local)
    return ApprovalWriteResult(True, reason, copy.deepcopy(payload),
                               tuple(local))


write_book_bible_approval = set_book_bible_approval
submit_book_bible_approval = set_book_bible_approval


def _update_work_order_row(
    row: Mapping[str, Any],
    result_order: _approval.ApprovalWorkOrder,
    *,
    actor: str,
    note: str,
    at: str,
    status: str,
) -> dict[str, Any]:
    updated = dict(row)
    updated["status"] = status
    updated["decided_by"] = actor or result_order.decided_by
    updated["decision_note"] = note or result_order.decision_note
    updated["decided_at"] = at
    if result_order.approved_version is not None:
        updated["approved_version"] = result_order.approved_version
    if result_order.started_version is not None:
        updated["started_version"] = result_order.started_version
        if not updated.get("started_at"):
            updated["started_at"] = at
        if not updated.get("started_by"):
            updated["started_by"] = actor
    return updated


def _apply_decision_to_payload(
    payload: Mapping[str, Any],
    result_order: _approval.ApprovalWorkOrder,
    *,
    actor: str,
    note: str,
    at: str,
    work_status: str,
) -> dict[str, Any]:
    updated = copy.deepcopy(dict(payload))
    work_order = updated.get("work_order")
    if isinstance(work_order, Mapping):
        updated["work_order"] = _update_work_order_row(
            work_order, result_order, actor=actor, note=note, at=at,
            status=work_status)
    decisions = {item.id: item for item in result_order.proposals}
    proposals = []
    for row in updated.get("proposals") or []:
        if not isinstance(row, Mapping):
            proposals.append(row)
            continue
        item = decisions.get(str(row.get("proposal_id") or ""))
        if item is None:
            proposals.append(row)
            continue
        new_row = dict(row)
        new_row["status"] = item.status
        new_row["order_id"] = item.order_id or row.get("order_id") or ""
        new_row["order_version"] = (item.order_version
                                    if item.order_version is not None
                                    else row.get("order_version"))
        new_row["decided_by"] = item.decided_by or actor
        new_row["decision_reason"] = item.decision_reason or note
        new_row["decided_at"] = at
        proposals.append(new_row)
    updated["proposals"] = proposals
    return updated


def approve_book_bible_approval(
    state: MutableMapping[str, Any],
    *,
    actor: str = "chief_editor",
    note: str = "",
    expected_version: Optional[int] = None,
    at: Optional[str] = None,
) -> ApprovalMutation:
    """Run the approved state machine on persisted state (in memory only)."""
    if not isinstance(state, MutableMapping):
        raise TypeError("state must be a mutable mapping")
    raw = state.get(APPROVAL_KEY)
    if is_high_version(raw):
        view = read_book_bible_approval(state)
        return ApprovalMutation(False, False, "read_only_high_version", view)
    local: list[str] = []
    view = read_book_bible_approval(state, warnings=local)
    _append_state_warnings(state, local)
    if view.work_order is None:
        return ApprovalMutation(False, False, "no_work_order", view)
    result = _approval.approve_work_order(
        view.work_order, actor=actor, note=note,
        expected_version=expected_version)
    if not result.changed:
        return ApprovalMutation(False, result.start_allowed, result.reason, view)
    stamp = at or _now_iso()
    payload = _apply_decision_to_payload(
        view.payload, result.work_order, actor=actor, note=note, at=stamp,
        work_status=_approval.STATUS_APPROVED)
    local_after: list[str] = []
    normalized = normalize_book_bible_approval(payload, warnings=local_after)
    _append_state_warnings(state, local_after)
    state[APPROVAL_KEY] = normalized
    _clear_work_order_dropped_warning(state)
    return ApprovalMutation(True, result.start_allowed, result.reason,
                            read_book_bible_approval(state))


def reject_book_bible_approval(
    state: MutableMapping[str, Any],
    *,
    actor: str = "chief_editor",
    note: str = "",
    expected_version: Optional[int] = None,
    at: Optional[str] = None,
) -> ApprovalMutation:
    """Reject the pending order in persisted state; repeat is a no-op."""
    if not isinstance(state, MutableMapping):
        raise TypeError("state must be a mutable mapping")
    raw = state.get(APPROVAL_KEY)
    if is_high_version(raw):
        view = read_book_bible_approval(state)
        return ApprovalMutation(False, False, "read_only_high_version", view)
    local: list[str] = []
    view = read_book_bible_approval(state, warnings=local)
    _append_state_warnings(state, local)
    if view.work_order is None:
        if _has_work_order_dropped_warning(state):
            # The persisted work order was corrupt and dropped on
            # normalization.  An explicit reject discards that corrupt content
            # and clears the warning marker so the conservative start block
            # does not outlive the recovery action.
            state[APPROVAL_KEY] = copy.deepcopy(view.payload)
            _clear_work_order_dropped_warning(state)
            return ApprovalMutation(True, True, "rejected",
                                    read_book_bible_approval(state))
        return ApprovalMutation(False, False, "no_work_order", view)
    result = _approval.reject_work_order(
        view.work_order, actor=actor, note=note,
        expected_version=expected_version)
    if not result.changed:
        return ApprovalMutation(False, False, result.reason, view)
    stamp = at or _now_iso()
    payload = _apply_decision_to_payload(
        view.payload, result.work_order, actor=actor, note=note, at=stamp,
        work_status=_approval.STATUS_REJECTED)
    local_after: list[str] = []
    normalized = normalize_book_bible_approval(payload, warnings=local_after)
    _append_state_warnings(state, local_after)
    state[APPROVAL_KEY] = normalized
    _clear_work_order_dropped_warning(state)
    return ApprovalMutation(True, False, result.reason,
                            read_book_bible_approval(state))


# ---------------------------------------------------------------------------
# Startup gate read-only helpers (#944 OC-304).  Implemented in the sibling
# approval module; re-exported here so existing approval-state callers/tests
# find the canonical state-level API in one place.
# ---------------------------------------------------------------------------
from .book_bible_approval_gate import (  # noqa: E402
    BLOCKED_RUNTIME_STATUS,
    PENDING_CHIEF_APPROVAL,
    PENDING_REASON,
    StartGateResult,
    StartGateTuple,
    approval_start_gate,
    block_worker_start,
    blocked_pipeline_state,
    evaluate_start_gate,
    gate_pipeline_state,
    publish_blocked_start,
    start_gate_for_state,
    start_gate_projection,
    start_gate_result,
    start_gate_tuple,
    state_start_gate,
)


def start_gate(state: Any = None, *, enabled: Optional[bool] = None,
               feature: Optional[bool] = None) -> StartGateTuple:
    """Tuple form of the startup gate (mirrors the pure #294 helper)."""
    return start_gate_tuple(state, enabled=enabled, feature=feature)


__all__ = list(__all__) + [
    "BLOCKED_RUNTIME_STATUS", "PENDING_CHIEF_APPROVAL", "PENDING_REASON",
    "StartGateResult", "StartGateTuple", "approval_start_gate",
    "block_worker_start", "blocked_pipeline_state", "evaluate_start_gate",
    "gate_pipeline_state", "publish_blocked_start",
    "start_gate", "start_gate_for_state", "start_gate_projection",
    "start_gate_result", "start_gate_tuple", "state_start_gate",
]
