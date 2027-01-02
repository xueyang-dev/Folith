"""Pure protection and operation-tier guard for the Living Book Bible (#944).

This module implements two safety rules that are shared by ripple previews,
unification/repair previews and candidate staging:

* **Protect work in progress.**  Segments the user is editing or reviewing --
  CAT unsaved drafts, existing pending candidates, human-locked / confirmed /
  edited segments, read-only and excluded segments -- are always skipped by
  ripple/unification changes and the reason is reported.  No persisted field is
  added: protection is derived from the existing pair/candidate/draft fields.
* **Grade changes by impact.**  A change is classified as ``segment``,
  ``chapter`` or ``book``.  Book-wide changes require the existing preview +
  explicit human confirmation path (#794); no parallel confirmation mechanism
  is introduced.

It also provides the pure building blocks used by automatic rewrite callers:
model actors may never commit working text, approve a start or freeze
delivery; a high-risk issue may participate in at most one automatic rewrite;
multiple issues on the same segment + same translation baseline are aggregated
and keep every finding ID; and uncommitted candidates stay in the human queue.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Optional

__all__ = [
    "TIER_SEGMENT", "TIER_CHAPTER", "TIER_BOOK",
    "IMPACT_SEGMENT", "IMPACT_CHAPTER", "IMPACT_BOOK",
    "SEGMENT_TIER", "CHAPTER_TIER", "BOOK_TIER",
    "PROT_CAT_DRAFT", "PROT_PENDING_CANDIDATE", "PROT_LOCKED",
    "PROT_HUMAN_CONFIRMED", "PROT_HUMAN_ACCEPTED", "PROT_HUMAN_EDITED",
    "PROT_READONLY", "PROT_EXCLUDED", "PROT_REVIEWED",
    "PROTECTION_CAT_DRAFT", "PROTECTION_PENDING_CANDIDATE",
    "PROTECTION_LOCKED", "PROTECTION_HUMAN_CONFIRMED",
    "PROTECTION_HUMAN_ACCEPTED", "PROTECTION_HUMAN_EDITED",
    "PROTECTION_READONLY", "PROTECTION_EXCLUDED", "PROTECTION_REVIEWED",
    "PROTECTION_LABELS", "PROTECTION_ORDER",
    "OPERATION_READ_ONLY", "OPERATION_WRITE_CANDIDATE",
    "OPERATION_NEEDS_CONFIRMATION",
    "PERMISSION_READ_ONLY", "PERMISSION_WRITE_CANDIDATE",
    "PERMISSION_NEEDS_CONFIRMATION",
    "MANUAL_QUEUE", "HUMAN_QUEUE", "AUTO_QUEUE",
    "MODEL_FORBIDDEN_OPERATIONS", "MODEL_ALLOWED_OPERATIONS",
    "Protection", "ImpactAssessment", "GuardDecision", "RewriteLedger",
    "protection_marks", "protection_reasons", "segment_protection",
    "classify_protection", "is_protected", "skip_reason", "skip_detail",
    "assess_impact", "classify_impact", "impact_tier",
    "tier_requires_preview", "tier_requires_confirmation",
    "required_permission", "preview_is_valid", "preview_confirmation",
    "authorize_change", "check_change", "guard_change", "validate_apply",
    "is_model_actor", "is_model_action", "operation_permission",
    "model_allowed", "authorize_operation", "authorize_action",
    "issue_id_of", "is_high_risk", "existing_rewritten_issue_ids",
    "already_auto_rewritten", "can_auto_rewrite", "claim_auto_rewrite",
    "aggregate_issues", "aggregate_findings", "group_issues",
    "candidate_draft_for_group", "merge_drafts",
    "candidate_disposition", "manual_queue_entry", "route_candidate_result",
    "requires_human_queue", "plan_auto_rewrites", "guard_auto_rewrites",
    "guard_candidate_drafts", "preserve_pending_candidate",
    "filter_ripple_preview", "guard_ripple_preview",
    "classify_ripple_impact",
]

# ---------------- impact tiers ----------------
TIER_SEGMENT = "segment"
TIER_CHAPTER = "chapter"
TIER_BOOK = "book"
IMPACT_SEGMENT = TIER_SEGMENT
IMPACT_CHAPTER = TIER_CHAPTER
IMPACT_BOOK = TIER_BOOK
SEGMENT_TIER = TIER_SEGMENT
CHAPTER_TIER = TIER_CHAPTER
BOOK_TIER = TIER_BOOK
TIER_SINGLE_SEGMENT = TIER_SEGMENT
TIER_SINGLE_CHAPTER = TIER_CHAPTER
TIER_WHOLE_BOOK = TIER_BOOK
IMPACT_SINGLE_SEGMENT = TIER_SEGMENT
IMPACT_SINGLE_CHAPTER = TIER_CHAPTER
IMPACT_WHOLE_BOOK = TIER_BOOK
IMPACT_TIERS = (TIER_SEGMENT, TIER_CHAPTER, TIER_BOOK)
TIER_LABELS = {TIER_SEGMENT: "单段", TIER_CHAPTER: "单章", TIER_BOOK: "全书"}
IMPACT_LABELS = TIER_LABELS
_TIER_ALIASES = {
    "segment": TIER_SEGMENT, "single_segment": TIER_SEGMENT,
    "paragraph": TIER_SEGMENT, "occurrence": TIER_SEGMENT,
    "chapter": TIER_CHAPTER, "single_chapter": TIER_CHAPTER,
    "section": TIER_CHAPTER,
    "book": TIER_BOOK, "whole_book": TIER_BOOK, "document": TIER_BOOK,
    "global": TIER_BOOK,
}

# ---------------- operation / permission tiers ----------------
OPERATION_READ_ONLY = "read_only"
OPERATION_WRITE_CANDIDATE = "write_candidate"
OPERATION_NEEDS_CONFIRMATION = "needs_confirmation"
PERMISSION_READ_ONLY = OPERATION_READ_ONLY
PERMISSION_WRITE_CANDIDATE = OPERATION_WRITE_CANDIDATE
PERMISSION_NEEDS_CONFIRMATION = OPERATION_NEEDS_CONFIRMATION
PERMISSION_BY_TIER = {
    TIER_SEGMENT: OPERATION_WRITE_CANDIDATE,
    TIER_CHAPTER: OPERATION_NEEDS_CONFIRMATION,
    TIER_BOOK: OPERATION_NEEDS_CONFIRMATION,
}
MANUAL_QUEUE = "human"
HUMAN_QUEUE = MANUAL_QUEUE
AUTO_QUEUE = "auto"

# ---------------- protection reasons ----------------
PROT_CAT_DRAFT = "cat_draft"
PROT_PENDING_CANDIDATE = "pending_candidate"
PROT_LOCKED = "locked"
PROT_HUMAN_CONFIRMED = "human_confirmed"
PROT_HUMAN_ACCEPTED = "human_accepted"
PROT_HUMAN_EDITED = "human_edited"
PROT_READONLY = "readonly"
PROT_EXCLUDED = "excluded"
PROT_REVIEWED = "reviewed"
PROT_IN_REVIEW = "in_review"
PROT_PROTECTED = "protected"

PROTECTION_CAT_DRAFT = PROT_CAT_DRAFT
PROTECTION_PENDING_CANDIDATE = PROT_PENDING_CANDIDATE
PROTECTION_LOCKED = PROT_LOCKED
PROTECTION_HUMAN_CONFIRMED = PROT_HUMAN_CONFIRMED
PROTECTION_HUMAN_ACCEPTED = PROT_HUMAN_ACCEPTED
PROTECTION_HUMAN_EDITED = PROT_HUMAN_EDITED
PROTECTION_READONLY = PROT_READONLY
PROTECTION_EXCLUDED = PROT_EXCLUDED
PROTECTION_REVIEWED = PROT_REVIEWED

PROTECTION_LABELS = {
    PROT_EXCLUDED: "排除",
    PROT_READONLY: "只读",
    PROT_LOCKED: "锁定",
    PROT_HUMAN_CONFIRMED: "人工确认",
    PROT_HUMAN_ACCEPTED: "人工确认",
    PROT_HUMAN_EDITED: "人工编辑",
    PROT_PENDING_CANDIDATE: "已有在审候选",
    PROT_CAT_DRAFT: "CAT 未落盘草稿",
    PROT_IN_REVIEW: "审校中",
    PROT_REVIEWED: "已审校",
    PROT_PROTECTED: "受保护",
}
PROTECTION_ORDER = (
    PROT_EXCLUDED, PROT_READONLY, PROT_LOCKED, PROT_HUMAN_CONFIRMED,
    PROT_HUMAN_ACCEPTED, PROT_HUMAN_EDITED, PROT_PENDING_CANDIDATE,
    PROT_CAT_DRAFT, PROT_IN_REVIEW, PROT_REVIEWED, PROT_PROTECTED,
)

# ---------------- model permissions ----------------
MODEL_FORBIDDEN_OPERATIONS = frozenset({
    # committing working translation text
    "commit_text", "commit_translation", "commit_target",
    "submit_text", "submit_translation", "write_text",
    "apply_text", "apply_change", "apply_changes", "apply_repair",
    "apply_consistency_repair", "apply_ripple", "apply_ripple_preview",
    "adopt_candidate", "adopt_candidates", "commit_body",
    # approving start / launching work
    "approve_start", "approve_startup", "approve_task", "start_task",
    "continue_task", "launch_task", "begin_task", "resume_task",
    # freezing / approving delivery
    "freeze_delivery", "freeze_final_delivery", "approve_delivery",
    "finalize_delivery", "export_delivery", "freeze_glossary",
})
MODEL_ALLOWED_OPERATIONS = frozenset({
    "read_only", "read_segments", "read_status", "lookup_terms", "lookup_tm",
    "consistency_repair_suggestions", "preview_consistency_repair",
    "consistency_report", "preview_ripple", "write_candidate",
    "write_candidates", "submit_candidates", "propose", "stage_candidate",
    "stage_candidates", "stage_concept_revision", "stage_term_revision",
    "propose_change", "propose_changes", "propose_candidate",
})
_READ_ONLY_OPERATIONS = frozenset({
    "read_only", "read_segments", "read_status", "lookup_terms", "lookup_tm",
    "consistency_repair_suggestions", "preview_consistency_repair",
    "consistency_report", "preview_ripple", "preview_change",
})
_MODEL_ACTOR_TOKENS = frozenset({
    "model", "llm", "ai", "assistant", "bot", "gpt", "claude", "deepseek",
    "agent_model", "ai_agent",
})
_MODEL_ACTOR_PREFIXES = ("model:", "llm:", "ai:", "assistant:", "gpt:",
                         "claude:", "deepseek:")
_MODEL_ACTOR_TYPES = frozenset({"model", "llm", "ai", "assistant", "bot"})


# ======================================================================
# small helpers
# ======================================================================

def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _norm(value: Any) -> str:
    return _text(value).casefold().replace("-", "_").replace(" ", "_")


def _first(mapping: Optional[Mapping[str, Any]], *keys: str) -> Any:
    if not isinstance(mapping, Mapping):
        return None
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _mapping(obj: Any) -> Mapping[str, Any]:
    if isinstance(obj, Mapping):
        return obj
    if obj is None:
        return {}
    return {}


def _tuple_items(value: Any) -> tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes, Mapping)):
        return (value,)
    if isinstance(value, Iterable):
        return tuple(value)
    return (value,)


def _ordered_reasons(found: Iterable[str]) -> tuple[str, ...]:
    unique = {str(item) for item in found if str(item)}
    ordered = [name for name in PROTECTION_ORDER if name in unique]
    ordered.extend(sorted(unique - set(ordered)))
    return tuple(ordered)


def _normalize_mark(value: Any) -> Optional[str]:
    if value is None or value is False:
        return None
    text = _norm(value)
    if not text:
        return None
    aliases = {
        "human_edit": PROT_HUMAN_EDITED,
        "humanedited": PROT_HUMAN_EDITED,
        "humanaccepted": PROT_HUMAN_ACCEPTED,
        "confirmed": PROT_HUMAN_CONFIRMED,
        "humanconfirmed": PROT_HUMAN_CONFIRMED,
        "read_only": PROT_READONLY,
        "read_only_segment": PROT_READONLY,
        "exclude": PROT_EXCLUDED,
        "excluded_segment": PROT_EXCLUDED,
        "lock": PROT_LOCKED,
        "locked_segment": PROT_LOCKED,
        "unsaved_draft": PROT_CAT_DRAFT,
        "unsaved_edit": PROT_CAT_DRAFT,
        "draft": PROT_CAT_DRAFT,
        "pending": PROT_PENDING_CANDIDATE,
        "in_review_candidate": PROT_PENDING_CANDIDATE,
        "active_candidate": PROT_PENDING_CANDIDATE,
    }
    return aliases.get(text, text)


def skip_reason(marks: Any) -> str:
    """Ripple-compatible skip code (``protected:<a,b>``); empty when clean."""
    if isinstance(marks, Protection):
        marks = marks.reasons
    elif isinstance(marks, str):
        marks = (marks,)
    values = [str(item) for item in marks or () if str(item)]
    return ("protected:" + ",".join(values)) if values else ""


def skip_detail(marks: Any) -> str:
    """Human-readable skip reason with Chinese labels."""
    if isinstance(marks, Protection):
        labels = marks.labels
    else:
        if isinstance(marks, str):
            marks = (marks,)
        labels = tuple(PROTECTION_LABELS.get(str(item), str(item))
                       for item in marks or ())
    return "受保护（" + "、".join(labels) + "），跳过。" if labels else ""


# ======================================================================
# protection
# ======================================================================

@dataclass(frozen=True)
class Protection:
    """Ordered protection reasons and their user-facing labels."""

    reasons: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()

    @property
    def protected(self) -> bool:
        return bool(self.reasons)

    @property
    def skipped(self) -> bool:
        return bool(self.reasons)

    @property
    def reason(self) -> str:
        return skip_reason(self.reasons)

    @property
    def detail(self) -> str:
        return skip_detail(self.reasons)

    def __bool__(self) -> bool:
        return self.protected

    def __iter__(self):
        return iter(self.reasons)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reasons": list(self.reasons),
            "labels": list(self.labels),
            "skipped": self.skipped,
            "reason": self.reason,
            "detail": self.detail,
            "sources": list(self.sources),
        }


def _mark_source(found: dict[str, str], mark: Optional[str], source: str) -> None:
    if mark:
        found.setdefault(mark, source)


def _has_draft_value(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        for key in ("text", "draft_text", "target", "content"):
            if key in value and str(value.get(key) or "").strip():
                return True
        # A non-empty draft record still evidences an active draft.
        return bool(any(value.get(key) for key in
                        ("segment_uid", "segment_id", "baseline")) or value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_draft_value(item) for item in value)
    return bool(value)


def _candidate_is_pending(record: Any) -> bool:
    if isinstance(record, bool):
        return record
    if isinstance(record, str):
        return bool(record.strip())
    if isinstance(record, Mapping):
        status = _norm(_first(record, "status", "candidate_status"))
        if status and status not in {"pending", "待采用"}:
            return False
        return bool(
            not status
            or _first(record, "candidate_target", "text", "target")
            or _first(record, "segment_uid", "uid", "segment_index", "index")
            or record)
    return bool(record)


def _iter_records(value: Any, *, state_key: Optional[str] = None
                  ) -> list[tuple[Optional[str], Any]]:
    """Flatten mappings/lists of records into ``(key, value)`` pairs."""
    if value is None:
        return []
    if isinstance(value, Mapping):
        if state_key and state_key in value and isinstance(value[state_key], Mapping):
            value = value[state_key]
        if _looks_like_record(value):
            return [(None, value)]
        out: list[tuple[Optional[str], Any]] = []
        for key, item in value.items():
            if isinstance(item, Mapping) and _looks_like_record(item):
                out.append((str(key), item))
            elif isinstance(item, (str, bool)) or item is None:
                out.append((str(key), item))
            elif isinstance(item, (list, tuple)):
                for sub in item:
                    out.append((str(key), sub))
        return out
    if isinstance(value, (str, bytes, bool)):
        return [(None, value)]
    if isinstance(value, Iterable):
        return [(None, item) for item in value]
    return [(None, value)]


def _looks_like_record(mapping: Mapping[str, Any]) -> bool:
    keys = set(mapping)
    return bool(keys & {
        "segment_uid", "uid", "segment_index", "index", "candidate_id",
        "candidate_target", "target", "text", "status", "baseline", "draft",
        "draft_text", "has_draft",
    })


def _record_matches(record: Any, key: Optional[str], uid: Any,
                    index: Any) -> bool:
    if key is not None:
        if uid is not None and str(key) == str(uid):
            return True
        if index is not None and str(key) == str(index):
            return True
        return False
    if isinstance(record, Mapping):
        record_uid = _first(record, "segment_uid", "uid", "segment_id")
        record_index = _first(record, "segment_index", "index")
        if uid is not None and record_uid is not None \
                and str(record_uid) == str(uid):
            return True
        if index is not None and record_index is not None \
                and str(record_index) == str(index):
            return True
        return uid is None and index is None
    return uid is None and index is None


#: Bounded one-build indexes for the hot protection path.  A pathological
#: 10k-segment consistency report calls protection once per segment; scanning
#: ``state["pairs"]`` (and drafts/pending records) on every call was O(n²).
_PAIR_INDEX_CACHE: dict[Any, tuple[Any, Any, dict[str, int], int]] = {}
_RECORD_LOOKUP_CACHE: dict[Any, tuple[Any, tuple[dict, dict, dict, list]]] = {}
_CACHE_LIMIT = 8
_MISSING = object()


def _cache_put(cache: dict, key: Any, entry: Any) -> None:
    if len(cache) >= _CACHE_LIMIT and key not in cache:
        try:
            cache.pop(next(iter(cache)))
        except (StopIteration, KeyError):
            pass
    cache[key] = entry


def _state_pairs_index(state: Mapping[str, Any]) -> tuple[Any, dict[str, int]]:
    pairs = state.get("pairs")
    if not isinstance(pairs, Sequence) or isinstance(pairs, (str, bytes)):
        return None, {}
    key = id(state)
    cached = _PAIR_INDEX_CACHE.get(key)
    if cached is not None and cached[0] is state \
            and cached[1] is pairs and cached[3] == len(pairs):
        return pairs, cached[2]
    by_uid: dict[str, int] = {}
    for position, pair in enumerate(pairs):
        if not isinstance(pair, Mapping):
            continue
        pair_uid = _first(pair, "segment_uid", "uid")
        if pair_uid is not None:
            by_uid.setdefault(str(pair_uid), position)
    _cache_put(_PAIR_INDEX_CACHE, key, (state, pairs, by_uid, len(pairs)))
    return pairs, by_uid


def _state_pair(state: Any, uid: Any, index: Any) -> Optional[Mapping[str, Any]]:
    if not isinstance(state, Mapping):
        return None
    pairs, by_uid = _state_pairs_index(state)
    if pairs is None:
        return None
    idx: Optional[int] = None
    if index is not None and not isinstance(index, bool):
        try:
            idx = int(index)
        except (TypeError, ValueError):
            idx = None
    if uid is None:
        if idx is not None and 0 <= idx < len(pairs) \
                and isinstance(pairs[idx], Mapping):
            return pairs[idx]
        return None
    key = str(uid)
    uid_pos = by_uid.get(key)
    fallback_pos: Optional[int] = None
    direct_uid_pos: Optional[int] = None
    if idx is not None and 0 <= idx < len(pairs) \
            and isinstance(pairs[idx], Mapping):
        pair_uid = _first(pairs[idx], "segment_uid", "uid")
        if pair_uid is None:
            fallback_pos = idx
        elif str(pair_uid) == key:
            direct_uid_pos = idx
    if direct_uid_pos is not None and (
            uid_pos is None or direct_uid_pos < uid_pos):
        uid_pos = direct_uid_pos
    # Original scan returned the earliest matching position: a uid match or
    # the fallback position whose pair has no uid.
    if uid_pos is not None and 0 <= uid_pos < len(pairs):
        pair = pairs[uid_pos]
        pair_uid = (_first(pair, "segment_uid", "uid")
                    if isinstance(pair, Mapping) else _MISSING)
        if pair_uid is not None and pair_uid is not _MISSING \
                and str(pair_uid) == key:
            if fallback_pos is None or uid_pos < fallback_pos:
                return pair
            if fallback_pos is not None and isinstance(pairs[fallback_pos], Mapping):
                return pairs[fallback_pos]
        # Stale cache (pair mutated/replaced in place): rebuild once.
        _PAIR_INDEX_CACHE.pop(id(state), None)
        pairs, by_uid = _state_pairs_index(state)
        uid_pos = by_uid.get(key)
        if uid_pos is not None and 0 <= uid_pos < len(pairs):
            pair = pairs[uid_pos]
            if isinstance(pair, Mapping) \
                    and _first(pair, "segment_uid", "uid") is not None \
                    and str(_first(pair, "segment_uid", "uid")) == key:
                if fallback_pos is None or uid_pos < fallback_pos:
                    return pair
                if fallback_pos is not None and isinstance(
                        pairs[fallback_pos], Mapping):
                    return pairs[fallback_pos]
    if fallback_pos is not None and isinstance(pairs[fallback_pos], Mapping):
        return pairs[fallback_pos]
    return None


def _record_lookup(value: Any) -> tuple[dict, dict, dict, list]:
    if value is None:
        return {}, {}, {}, []
    key = id(value)
    length = None
    if hasattr(value, "__len__"):
        try:
            length = len(value)
        except TypeError:
            length = None
    entry_key = (key, type(value).__name__, length)
    cached = _RECORD_LOOKUP_CACHE.get(entry_key)
    if cached is not None and cached[0] is value:
        return cached[1]
    keyed: dict[str, list[Any]] = {}
    by_uid: dict[str, list[Mapping[str, Any]]] = {}
    by_index: dict[str, list[Mapping[str, Any]]] = {}
    unkeyed: list[Any] = []
    for record_key, item in _iter_records(value):
        if record_key is not None:
            keyed.setdefault(str(record_key), []).append(item)
            continue
        unkeyed.append(item)
        if isinstance(item, Mapping):
            record_uid = _first(item, "segment_uid", "uid", "segment_id")
            if record_uid is not None:
                by_uid.setdefault(str(record_uid), []).append(item)
            record_index = _first(item, "segment_index", "index")
            if record_index is not None:
                by_index.setdefault(str(record_index), []).append(item)
    lookup = (keyed, by_uid, by_index, unkeyed)
    _cache_put(_RECORD_LOOKUP_CACHE, entry_key, (value, lookup))
    return lookup


def _matching_records(value: Any, uid: Any, index: Any) -> list[Any]:
    if value is None:
        return []
    keyed, by_uid, by_index, unkeyed = _record_lookup(value)
    found: list[Any] = []
    if uid is not None:
        found.extend(keyed.get(str(uid), ()))
    if index is not None:
        found.extend(keyed.get(str(index), ()))
    if uid is None and index is None:
        found.extend(unkeyed)
        return found
    if uid is not None:
        found.extend(by_uid.get(str(uid), ()))
    if index is not None:
        found.extend(by_index.get(str(index), ()))
    return found


def _extract_uid_index(mappings: Sequence[Mapping[str, Any]],
                       uid: Any = None, index: Any = None) -> tuple[Any, Any]:
    for mapping in mappings:
        if not isinstance(mapping, Mapping):
            continue
        if uid is None:
            candidate = _first(mapping, "segment_uid", "uid", "segment_id")
            if candidate is not None and not isinstance(candidate, bool):
                uid = candidate
        if index is None:
            candidate = _first(mapping, "segment_index", "index")
            if isinstance(candidate, int) and not isinstance(candidate, bool):
                index = candidate
    return uid, index


def _state_drafts(state: Any) -> Any:
    if not isinstance(state, Mapping):
        return None
    for key in ("translation_drafts", "drafts", "unsaved_drafts"):
        if key in state:
            return state.get(key)
    return None


def _collect_protection(*mappings: Any, drafts: Any = None,
                        pending_candidates: Any = None, state: Any = None,
                        uid: Any = None, index: Any = None,
                        extra: Any = None) -> Protection:
    found: dict[str, str] = {}
    maps = [mapping for mapping in mappings if isinstance(mapping, Mapping)]
    uid, index = _extract_uid_index(maps, uid, index)
    pair = _state_pair(state, uid, index)
    if pair is not None:
        maps.append(pair)
    if isinstance(state, Mapping):
        # State-level protection is only meaningful when bound to a segment;
        # pending candidates and drafts are matched globally below.
        state_drafts = _state_drafts(state)
        if state_drafts is not None:
            drafts = state_drafts if drafts is None else drafts
        if pending_candidates is None and "translation_candidates" in state:
            pending_candidates = state.get("translation_candidates")
        if pending_candidates is None and "pending_candidates" in state:
            pending_candidates = state.get("pending_candidates")

    def add(value: Any, source: str) -> None:
        if value is None or value is False:
            return
        if isinstance(value, str):
            mark = _normalize_mark(value)
            if mark:
                _mark_source(found, mark, source)
            return
        if isinstance(value, bool):
            if value:
                _mark_source(found, PROT_PROTECTED, source)
            return
        if isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                add(item, source)
            return
        if isinstance(value, Mapping):
            for key in ("reason", "kind", "mark", "code", "name"):
                if value.get(key):
                    add(value.get(key), source)
                    return
            _mark_source(found, PROT_PROTECTED, source)

    for mapping in maps:
        for key in ("protected", "protection", "protection_marks",
                    "protected_marks", "protected_by"):
            if key in mapping:
                add(mapping.get(key), key)
        if mapping.get("human_edited") or mapping.get("human_edit") \
                or mapping.get("edited_by_human") \
                or _norm(mapping.get("target_provenance")) in {
                    "human_edit", "human_edited"}:
            _mark_source(found, PROT_HUMAN_EDITED, "human_edited")
        if mapping.get("human_accepted") or mapping.get("accepted_by_human") \
                or mapping.get("accepted_target") \
                or mapping.get("human_confirmed") \
                or mapping.get("confirmed_by_human"):
            _mark_source(found, PROT_HUMAN_ACCEPTED, "human_accepted")
        if mapping.get("confirmed") is True:
            _mark_source(found, PROT_HUMAN_CONFIRMED, "confirmed")
        if mapping.get("locked") or mapping.get("is_locked") \
                or mapping.get("segment_locked") or mapping.get("user_locked") \
                or mapping.get("human_locked") \
                or _norm(mapping.get("status")) == "locked":
            _mark_source(found, PROT_LOCKED, "locked")
        if mapping.get("readonly") or mapping.get("read_only") \
                or mapping.get("is_readonly"):
            _mark_source(found, PROT_READONLY, "readonly")
        if mapping.get("excluded") or mapping.get("is_excluded") \
                or mapping.get("exclude"):
            _mark_source(found, PROT_EXCLUDED, "excluded")
        if mapping.get("reviewed") or _norm(mapping.get("review_status")) \
                == "reviewed":
            _mark_source(found, PROT_REVIEWED, "reviewed")
        elif mapping.get("reviewing") or mapping.get("in_review") \
                or _norm(mapping.get("review_status")) in {
                    "in_review", "reviewing"}:
            _mark_source(found, PROT_IN_REVIEW, "in_review")
        # CAT unsaved draft indicators.
        if mapping.get("has_draft") or mapping.get("has_unsaved_draft") \
                or mapping.get("unsaved_draft") or mapping.get("unsaved") \
                or mapping.get("unsaved_changes") or mapping.get("cat_draft") \
                or mapping.get("editing") or mapping.get("is_editing") \
                or mapping.get("editor_dirty") or mapping.get("dirty") \
                or mapping.get("draft_present") \
                or _has_draft_value(mapping.get("draft")) \
                or _has_draft_value(mapping.get("draft_text")) \
                or _has_draft_value(mapping.get("unsaved_edit")):
            _mark_source(found, PROT_CAT_DRAFT, "cat_draft")
        # Existing pending candidate indicators.
        if mapping.get("pending_candidate") or mapping.get("has_pending_candidate") \
                or mapping.get("in_review_candidate") \
                or mapping.get("under_review_candidate") \
                or mapping.get("review_candidate") \
                or mapping.get("active_candidate") \
                or mapping.get("pending_candidate_id") \
                or mapping.get("pending_candidate_ids") \
                or (_norm(mapping.get("candidate_status")) == "pending") \
                or (mapping.get("candidate_id")
                    and _norm(mapping.get("status")) in {"", "pending"}):
            _mark_source(found, PROT_PENDING_CANDIDATE, "pending_candidate")

    # Explicit drafts (uid/index -> draft record or text).
    for value in _matching_records(drafts, uid, index):
        if _has_draft_value(value):
            _mark_source(found, PROT_CAT_DRAFT, "drafts")
            break

    # Explicit pending candidates (list/mapping/state field).
    for value in _matching_records(pending_candidates, uid, index):
        if _candidate_is_pending(value):
            _mark_source(found, PROT_PENDING_CANDIDATE, "pending_candidates")
            break

    if extra is not None:
        add(extra, "extra")

    reasons = _ordered_reasons(found)
    labels = tuple(PROTECTION_LABELS.get(mark, mark) for mark in reasons)
    sources = tuple(found.get(mark, "") for mark in reasons)
    return Protection(reasons=reasons, labels=labels, sources=sources)


def protection_marks(*mappings: Any, drafts: Any = None,
                     pending_candidates: Any = None, state: Any = None,
                     uid: Any = None, index: Any = None,
                     extra: Any = None) -> tuple[str, ...]:
    """Return ordered protection reason codes for one segment."""
    return _collect_protection(
        *mappings, drafts=drafts, pending_candidates=pending_candidates,
        state=state, uid=uid, index=index, extra=extra).reasons


protection_reasons = protection_marks
segment_protection = protection_marks


def classify_protection(*mappings: Any, drafts: Any = None,
                        pending_candidates: Any = None, state: Any = None,
                        uid: Any = None, index: Any = None,
                        extra: Any = None) -> Protection:
    return _collect_protection(
        *mappings, drafts=drafts, pending_candidates=pending_candidates,
        state=state, uid=uid, index=index, extra=extra)


def is_protected(*mappings: Any, **kwargs: Any) -> bool:
    return bool(protection_marks(*mappings, **kwargs))


def protected_segment_map(segment_uids: Iterable[str], *,
                          state: Any = None, drafts: Any = None,
                          pending_candidates: Any = None) -> dict[str, tuple[str, ...]]:
    """Map each segment uid to its protection reasons (only protected ones)."""
    result: dict[str, tuple[str, ...]] = {}
    for uid in segment_uids:
        marks = protection_marks(
            state=state, drafts=drafts, pending_candidates=pending_candidates,
            uid=uid)
        if marks:
            result[str(uid)] = marks
    return result


# ======================================================================
# impact grading
# ======================================================================

def _normalize_tier(value: Any) -> str:
    if isinstance(value, ImpactAssessment):
        return value.tier
    text = _norm(value)
    if text in _TIER_ALIASES:
        return _TIER_ALIASES[text]
    return TIER_SEGMENT


@dataclass(frozen=True)
class ImpactAssessment:
    """Impact surface of a set of changes."""

    tier: str = TIER_SEGMENT
    segment_uids: tuple[str, ...] = ()
    chapters: tuple[Any, ...] = ()
    count: int = 0
    requires_preview: bool = False
    requires_confirmation: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "segment_uids": list(self.segment_uids),
            "chapters": list(self.chapters),
            "count": self.count,
            "requires_preview": self.requires_preview,
            "requires_confirmation": self.requires_confirmation,
        }


def _items_from_changes(changes: Any) -> list[Any]:
    if changes is None:
        return []
    if isinstance(changes, (str, bytes)):
        return [changes]
    if isinstance(changes, Mapping):
        if hasattr(changes, "applicable") and hasattr(changes, "diffs"):
            return _items_from_changes(changes.applicable)
        for key in ("applicable", "changes", "diffs", "rows", "items"):
            value = changes.get(key)
            if isinstance(value, (list, tuple)):
                if value or key != "applicable":
                    return list(value)
        if any(key in changes for key in (
                "segment_uid", "uid", "segment_index", "index")):
            return [changes]
        # Mapping uid -> record/chapter.
        out = []
        for key, value in changes.items():
            if isinstance(value, Mapping):
                item = dict(value)
                item.setdefault("segment_uid", str(key))
                out.append(item)
            else:
                out.append({"segment_uid": str(key), "chapter": value})
        return out
    if hasattr(changes, "applicable"):
        return _items_from_changes(list(changes.applicable))
    if isinstance(changes, Iterable):
        return list(changes)
    return [changes]


def _item_identity(item: Any) -> tuple[Any, Any, Any]:
    mapping = item if isinstance(item, Mapping) else None
    def get(*names: str) -> Any:
        if mapping is not None:
            return _first(mapping, *names)
        for name in names:
            if hasattr(item, name):
                value = getattr(item, name)
                if value is not None:
                    return value
        return None
    uid = get("segment_uid", "uid", "segment_id")
    index = get("segment_index", "index")
    chapter = get("chapter", "chapter_id", "chapter_index")
    if chapter is None:
        position = get("position", "pos", "scope_position")
        if isinstance(position, Mapping):
            chapter = _first(position, "chapter", "chapter_index", "chapter_id")
        elif position is not None:
            chapter = getattr(position, "chapter", None)
    return uid, index, chapter


def _chapter_from_profile(uid: Any, index: Any, state: Any,
                          document_profile: Any) -> Any:
    profile = document_profile
    if profile is None and isinstance(state, Mapping):
        profile = state.get("document_profile")
    if not isinstance(profile, Mapping):
        return None
    pairs = state.get("pairs") if isinstance(state, Mapping) else None
    position = index
    if position is None and uid is not None and isinstance(pairs, Sequence):
        for idx, pair in enumerate(pairs):
            if isinstance(pair, Mapping) and str(
                    _first(pair, "segment_uid", "uid") or "") == str(uid):
                position = idx
                break
    if position is None:
        return None
    try:
        pos = int(position)
    except (TypeError, ValueError):
        return None
    sections = profile.get("sections") or profile.get("semantic_units") or []
    for section in sections:
        if not isinstance(section, Mapping):
            continue
        try:
            start = int(_first(section, "start_segment", "start") or 0)
            end = int(_first(section, "end_segment", "end",
                              "start_segment") or start)
        except (TypeError, ValueError):
            continue
        if start <= pos <= end:
            return _first(section, "section_id", "chapter", "chapter_id",
                          "topic", "label")
    return None


def assess_impact(changes: Any = None, *, segments: Any = None,
                  chapters: Optional[Mapping[Any, Any]] = None,
                  document_profile: Any = None, state: Any = None,
                  tier: Any = None) -> ImpactAssessment:
    """Classify a change set as single-segment, single-chapter or whole-book."""
    if tier is not None:
        chosen = _normalize_tier(tier)
        return ImpactAssessment(
            tier=chosen,
            requires_preview=tier_requires_preview(chosen),
            requires_confirmation=tier_requires_confirmation(chosen),
        )
    items = _items_from_changes(changes)
    segment_ids: list[str] = []
    chapter_values: dict[str, Any] = {}
    for position, item in enumerate(items):
        uid, index, chapter = _item_identity(item)
        if uid is None and index is None:
            uid = f"item:{position}"
        key = str(uid if uid is not None else index)
        if key not in segment_ids:
            segment_ids.append(key)
        if chapter is None and chapters:
            chapter = chapters.get(uid) if uid is not None else None
            if chapter is None and index is not None:
                chapter = chapters.get(index)
            if chapter is None:
                chapter = chapters.get(str(uid if uid is not None else index))
        if chapter is None and isinstance(item, Mapping):
            chapter = _first(item, "section_id", "section")
        if chapter is None:
            chapter = _chapter_from_profile(uid, index, state,
                                            document_profile)
        if chapter is not None:
            chapter_values.setdefault(key, chapter)
    if segments is not None:
        extra_items = _items_from_changes(segments)
        for item in extra_items:
            uid, index, chapter = _item_identity(item)
            key = str(uid if uid is not None else index)
            if key and key not in segment_ids:
                continue
            if chapter is not None and key not in chapter_values:
                chapter_values[key] = chapter
    unique_segments = tuple(dict.fromkeys(segment_ids))
    if len(unique_segments) <= 1:
        result_tier = TIER_SEGMENT
    else:
        known = [chapter_values.get(uid) for uid in unique_segments]
        if all(value is not None for value in known) \
                and len({str(value) for value in known}) == 1:
            result_tier = TIER_CHAPTER
        else:
            result_tier = TIER_BOOK
    chapter_tuple = tuple(sorted(
        {str(value) for value in chapter_values.values() if value is not None}))
    return ImpactAssessment(
        tier=result_tier,
        segment_uids=unique_segments,
        chapters=chapter_tuple,
        count=len(items),
        requires_preview=tier_requires_preview(result_tier),
        requires_confirmation=tier_requires_confirmation(result_tier),
    )


def classify_impact(changes: Any = None, **kwargs: Any) -> str:
    return assess_impact(changes, **kwargs).tier


impact_tier = classify_impact


def tier_requires_preview(tier: Any) -> bool:
    return _normalize_tier(tier) == TIER_BOOK


def tier_requires_confirmation(tier: Any) -> bool:
    return _normalize_tier(tier) in {TIER_CHAPTER, TIER_BOOK}


def required_permission(tier: Any) -> str:
    return PERMISSION_BY_TIER.get(_normalize_tier(tier),
                                  OPERATION_WRITE_CANDIDATE)


# ======================================================================
# operation / model gating
# ======================================================================

@dataclass(frozen=True)
class GuardDecision:
    """Result of a guard check; truthy only when allowed."""

    allowed: bool = True
    code: str = ""
    reason: str = ""
    tier: str = ""
    requires_confirmation: bool = False
    requires_preview: bool = False
    permission: str = OPERATION_READ_ONLY
    protected: tuple[str, ...] = ()
    queue: str = ""
    commits: bool = False
    committed: bool = True
    manual_queue: bool = False
    detail: str = ""

    def __bool__(self) -> bool:
        return self.allowed

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed, "code": self.code, "reason": self.reason,
            "tier": self.tier,
            "requires_confirmation": self.requires_confirmation,
            "requires_preview": self.requires_preview,
            "permission": self.permission,
            "protected": list(self.protected),
            "queue": self.queue, "commits": self.commits,
            "committed": self.committed,
            "manual_queue": self.manual_queue,
            "detail": self.detail,
        }


def is_model_actor(actor: Any = "", actor_type: Any = "") -> bool:
    kind = _norm(actor_type)
    if kind in _MODEL_ACTOR_TYPES:
        return True
    text = _text(actor).casefold()
    if not text:
        return False
    if text in _MODEL_ACTOR_TOKENS:
        return True
    if text.startswith(_MODEL_ACTOR_PREFIXES):
        return True
    normalized = _norm(actor)
    if normalized in _MODEL_ACTOR_TOKENS:
        return True
    return normalized.startswith(tuple(prefix[:-1] + "_"
                                       for prefix in _MODEL_ACTOR_PREFIXES))


def is_model_action(action: Any) -> bool:
    return _norm(action) in MODEL_FORBIDDEN_OPERATIONS


def operation_permission(operation: Any, *,
                         requires_confirmation: Optional[bool] = None) -> str:
    name = _norm(operation)
    if name in _READ_ONLY_OPERATIONS:
        return OPERATION_READ_ONLY
    if name in MODEL_ALLOWED_OPERATIONS:
        return OPERATION_WRITE_CANDIDATE
    if requires_confirmation is not None:
        return (OPERATION_NEEDS_CONFIRMATION if requires_confirmation
                else OPERATION_WRITE_CANDIDATE)
    if name in MODEL_FORBIDDEN_OPERATIONS or name.startswith(
            ("apply_", "adopt_", "approve_", "freeze_", "start_", "export_")):
        return OPERATION_NEEDS_CONFIRMATION
    return OPERATION_WRITE_CANDIDATE


def model_allowed(operation: Any, *, actor: Any = "", actor_type: Any = "",
                  requires_confirmation: Optional[bool] = None) -> bool:
    """Whether a model actor may perform ``operation``.

    Read-only and candidate-writing actions are allowed; committing working
    text, approving a start and freezing/approving delivery are forbidden.
    """
    if not is_model_actor(actor, actor_type):
        return True
    name = _norm(operation)
    if not name:
        return False
    if name in MODEL_FORBIDDEN_OPERATIONS:
        return False
    if name in MODEL_ALLOWED_OPERATIONS:
        return True
    permission = operation_permission(
        name, requires_confirmation=requires_confirmation)
    return permission in {OPERATION_READ_ONLY, OPERATION_WRITE_CANDIDATE}


def authorize_operation(operation: Any, *, actor: Any = "", actor_type: Any = "",
                        confirmed: bool = False, requires_confirmation: Any = None,
                        tier: Any = None, **_: Any) -> GuardDecision:
    """Authorize one typed operation, enforcing model restrictions and tiers."""
    name = _norm(operation)
    permission = required_permission(tier) if tier is not None \
        else operation_permission(operation, requires_confirmation=requires_confirmation)
    model = is_model_actor(actor, actor_type)
    if model and not model_allowed(
            operation, actor=actor, actor_type=actor_type,
            requires_confirmation=requires_confirmation):
        return GuardDecision(
            allowed=False, code="model_forbidden", reason="模型不得提交正文、批准开工或冻结交付",
            permission=permission, requires_confirmation=permission == OPERATION_NEEDS_CONFIRMATION,
            requires_preview=tier_requires_preview(tier) if tier else False,
            detail=f"model actor cannot perform {name or 'this operation'}",
        )
    if permission == OPERATION_NEEDS_CONFIRMATION and not confirmed:
        return GuardDecision(
            allowed=False, code="confirmation_required", reason="该操作需要人工确认后才能执行。",
            permission=permission, requires_confirmation=True,
            requires_preview=tier_requires_preview(tier) if tier else False,
        )
    return GuardDecision(
        allowed=True, permission=permission,
        requires_confirmation=permission == OPERATION_NEEDS_CONFIRMATION,
        requires_preview=tier_requires_preview(tier) if tier else False,
    )


authorize_action = authorize_operation


def preview_is_valid(preview: Any) -> bool:
    """A preview suitable for the #794 confirmation contract."""
    if preview is None:
        return False
    if hasattr(preview, "applicable") or hasattr(preview, "diffs"):
        items = list(getattr(preview, "applicable", ()) or ())
        diffs = list(getattr(preview, "diffs", ()) or ())
        return bool(items or diffs)
    if isinstance(preview, Mapping):
        if not preview:
            return False
        if any(key in preview for key in (
                "repair_id", "preview_id", "changes", "rows", "diffs",
                "applicable", "items", "id")):
            return True
        return bool(preview)
    if isinstance(preview, (list, tuple, set, frozenset)):
        return bool(preview)
    return bool(preview)


def preview_confirmation(preview: Any, *, confirmed: bool = False,
                         live_preview: Any = None) -> GuardDecision:
    """Validate #794-style preview confirmation (same preview + human yes)."""
    if not preview_is_valid(preview):
        return GuardDecision(
            allowed=False, code="preview_required",
            reason="全书级改动必须先走预览确认（复用 #794 预览确认）",
            requires_preview=True, requires_confirmation=True,
        )
    if live_preview is not None and preview != live_preview:
        return GuardDecision(
            allowed=False, code="stale_preview",
            reason="译文已变化，请重新查看修改预览",
            requires_preview=True, requires_confirmation=True,
        )
    is_confirmed = bool(confirmed)
    if isinstance(preview, Mapping) and preview.get("confirmed") is True:
        is_confirmed = True
    if not is_confirmed:
        return GuardDecision(
            allowed=False, code="confirmation_required",
            reason="全书级改动必须在预览后由人工确认",
            requires_preview=True, requires_confirmation=True,
        )
    return GuardDecision(allowed=True, requires_preview=True,
                         requires_confirmation=True)


def _collect_change_protection(changes: Any, *, segments: Any = None,
                               drafts: Any = None, pending_candidates: Any = None,
                               state: Any = None, extra: Any = None
                               ) -> tuple[str, ...]:
    found: set[str] = set()
    sources = list(_items_from_changes(changes))
    if segments is not None:
        sources.extend(_items_from_changes(segments))
    for item in sources:
        uid, index, _chapter = _item_identity(item)
        mapping = item if isinstance(item, Mapping) else {}
        marks = protection_marks(
            mapping, drafts=drafts, pending_candidates=pending_candidates,
            state=state, uid=uid, index=index, extra=extra)
        found.update(marks)
    if not sources and (drafts is not None or pending_candidates is not None
                        or extra is not None):
        found.update(protection_marks(
            drafts=drafts, pending_candidates=pending_candidates,
            state=state, extra=extra))
    return _ordered_reasons(found)

def authorize_change(changes: Any = None, *, tier: Any = None,
                     impact: Any = None, preview: Any = None,
                     confirmed: bool = False, preview_confirmed: Any = None,
                     live_preview: Any = None, segments: Any = None,
                     drafts: Any = None, pending_candidates: Any = None,
                     state: Any = None, actor: Any = "", actor_type: Any = "",
                     operation: Any = "", chapters: Any = None,
                     document_profile: Any = None, extra: Any = None,
                     ) -> GuardDecision:
    """Authorize a change set after protection, tier and model checks."""
    assessment = None
    if impact is not None:
        if isinstance(impact, ImpactAssessment):
            selected_tier = impact.tier
            assessment = impact
        elif isinstance(impact, str) and _norm(impact) in _TIER_ALIASES:
            selected_tier = _normalize_tier(impact)
        else:
            assessment = assess_impact(impact, chapters=chapters,
                                       document_profile=document_profile,
                                       state=state)
            selected_tier = assessment.tier
    elif tier is not None:
        selected_tier = _normalize_tier(tier)
    elif changes is not None:
        assessment = assess_impact(changes, chapters=chapters,
                                   document_profile=document_profile,
                                   state=state)
        selected_tier = assessment.tier
    else:
        selected_tier = TIER_SEGMENT
    permission = required_permission(selected_tier)

    if is_model_actor(actor, actor_type) and (
            not operation or not model_allowed(operation, actor=actor,
                                               actor_type=actor_type)):
        return GuardDecision(
            allowed=False, code="model_forbidden", tier=selected_tier,
            permission=permission,
            requires_confirmation=tier_requires_confirmation(selected_tier),
            requires_preview=tier_requires_preview(selected_tier),
            reason="模型不得提交正文、批准开工或冻结交付",
            commits=False,
        )
    protected = _collect_change_protection(
        changes, segments=segments, drafts=drafts,
        pending_candidates=pending_candidates, state=state, extra=extra)
    if protected:
        return GuardDecision(
            allowed=False, code="protected_segment", tier=selected_tier,
            permission=permission,
            requires_confirmation=tier_requires_confirmation(selected_tier),
            requires_preview=tier_requires_preview(selected_tier),
            protected=protected, reason=skip_reason(protected),
            detail=skip_detail(protected), commits=False,
        )

    confirm_flag = bool(confirmed or preview_confirmed is True or preview_confirmed == 1)
    if isinstance(preview, Mapping) and preview.get("confirmed") is True:
        confirm_flag = True
    if tier_requires_preview(selected_tier):
        decision = preview_confirmation(
            preview, confirmed=confirm_flag, live_preview=live_preview)
        if not decision.allowed:
            return GuardDecision(
                allowed=False, code=decision.code, reason=decision.reason,
                tier=selected_tier, permission=permission,
                requires_confirmation=True, requires_preview=True,
                protected=protected, commits=True,
            )
    elif tier_requires_confirmation(selected_tier) and not confirm_flag:
        return GuardDecision(
            allowed=False, code="confirmation_required",
            reason="该影响面改动需要人工确认", tier=selected_tier,
            permission=permission, requires_confirmation=True,
            requires_preview=False, protected=protected, commits=True,
        )
    return GuardDecision(
        allowed=True, tier=selected_tier, permission=permission,
        requires_confirmation=tier_requires_confirmation(selected_tier),
        requires_preview=tier_requires_preview(selected_tier),
        protected=protected, commits=True,
    )


check_change = authorize_change
guard_change = authorize_change
validate_apply = authorize_change


# ======================================================================
# one-time auto rewrite + issue aggregation
# ======================================================================

def _stable_key(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          default=str)
    except (TypeError, ValueError):
        return str(value)


def issue_id_of(finding: Any) -> str:
    if isinstance(finding, Mapping):
        for key in ("finding_id", "issue_id", "id", "triage_key"):
            value = finding.get(key)
            if _text(value):
                return _text(value)
    else:
        for key in ("finding_id", "issue_id", "id", "triage_key"):
            value = getattr(finding, key, None)
            if _text(value):
                return _text(value)
    mapping = finding if isinstance(finding, Mapping) else {}
    payload = _stable_key({
        "segment_index": _first(mapping, "segment_index", "segment_id", "index"),
        "type": _first(mapping, "type", "category", "kind"),
        "reason": _text(_first(mapping, "reason", "summary", "message")),
        "source_span": _text(_first(mapping, "source_span", "source")),
        "target_span": _text(_first(mapping, "target_span", "target")),
    })
    return "issue-" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def is_high_risk(finding: Any) -> bool:
    mapping = finding if isinstance(finding, Mapping) else getattr(
        finding, "__dict__", {})
    if mapping.get("high_risk") is True:
        return True
    risk = _norm(_first(mapping, "risk", "risk_level"))
    if risk in {"high", "critical", "severe"}:
        return True
    severity = _norm(_first(mapping, "severity", "level"))
    return severity in {"blocking", "actionable", "high", "critical"}


class RewriteLedger:
    """In-memory once-per-issue claim ledger (pure, no persistence)."""

    def __init__(self, used: Iterable[str] = ()):
        self._used: set[str] = {str(item) for item in used or () if str(item)}
        self.order: list[str] = []

    def claim(self, issue_id: Any) -> bool:
        key = _issue_key(issue_id)
        if not key or key in self._used:
            return False
        self._used.add(key)
        self.order.append(key)
        return True

    reserve = claim
    consume = claim
    mark = claim

    def used(self, issue_id: Any) -> bool:
        return _issue_key(issue_id) in self._used

    has = used
    contains = used

    def __contains__(self, issue_id: Any) -> bool:
        return self.used(issue_id)

    @property
    def used_ids(self) -> frozenset[str]:
        return frozenset(self._used)

    def copy(self) -> "RewriteLedger":
        copied = RewriteLedger(self._used)
        copied.order = list(self.order)
        return copied


def _candidate_records_from(state: Any, candidates: Any) -> list[Mapping[str, Any]]:
    records: list[Mapping[str, Any]] = []
    if isinstance(candidates, Mapping):
        for value in candidates.values():
            if isinstance(value, Mapping):
                records.append(value)
    elif isinstance(candidates, Sequence) and not isinstance(
            candidates, (str, bytes)):
        records.extend(item for item in candidates if isinstance(item, Mapping))
    if isinstance(state, Mapping):
        raw = state.get("translation_candidates")
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            records.extend(item for item in raw if isinstance(item, Mapping))
    return records


def _issue_key(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (Mapping,)) or (
            value is not None and not isinstance(value, (bytes, int, float))):
        if not isinstance(value, (list, tuple, set, frozenset)):
            try:
                extracted = issue_id_of(value)
            except Exception:  # noqa: BLE001
                extracted = ""
            if extracted:
                return extracted
    return _text(value)


def existing_rewritten_issue_ids(state: Any = None, *,
                                candidates: Any = None,
                                triage: Any = None,
                                history: Any = None) -> set[str]:
    """Issue IDs that already participated in an automatic rewrite.

    Derived from existing persisted records only (candidate ``finding_ids`` and
    existing triage records) -- no new state field is written.
    """
    found: set[str] = {_issue_key(item) for item in history or () if _issue_key(item)}
    for record in _candidate_records_from(state, candidates):
        for issue_id in record.get("finding_ids") or ():
            if _text(issue_id):
                found.add(_text(issue_id))
    triage_map = triage
    if triage_map is None and isinstance(state, Mapping):
        triage_map = state.get("finding_triage")
    if isinstance(triage_map, Mapping):
        for key, record in triage_map.items():
            if not isinstance(record, Mapping):
                continue
            if record.get("committed") or _text(record.get("candidate_id")) \
                    or _norm(record.get("disposition")) == "auto_resolvable":
                found.add(_text(key))
                for issue_id in record.get("finding_ids") or ():
                    if _text(issue_id):
                        found.add(_text(issue_id))
    return found


def already_auto_rewritten(issue_id: Any, *, ledger: Any = None,
                           state: Any = None, candidates: Any = None,
                           triage: Any = None, history: Any = None) -> bool:
    key = _issue_key(issue_id)
    if not key:
        return False
    if isinstance(ledger, RewriteLedger) and ledger.used(key):
        return True
    if isinstance(ledger, Mapping) and ledger.get(key):
        return True
    return key in existing_rewritten_issue_ids(
        state, candidates=candidates, triage=triage, history=history)


def can_auto_rewrite(issue_id: Any, *, ledger: Any = None, state: Any = None,
                     candidates: Any = None, triage: Any = None,
                     history: Any = None) -> bool:
    return bool(_issue_key(issue_id)) and not already_auto_rewritten(
        issue_id, ledger=ledger, state=state, candidates=candidates,
        triage=triage, history=history)


def claim_auto_rewrite(issue_id: Any, *, ledger: Any = None, state: Any = None,
                       candidates: Any = None, triage: Any = None,
                       history: Any = None, used: Any = None) -> bool:
    """Claim the single automatic rewrite allowed for one high-risk issue."""
    key = _issue_key(issue_id)
    if not key:
        return False
    if isinstance(ledger, RewriteLedger):
        if already_auto_rewritten(
                key, state=state, candidates=candidates, triage=triage,
                history=history):
            return False
        return ledger.claim(key)
    if already_auto_rewritten(
            key, ledger=ledger, state=state, candidates=candidates,
            triage=triage, history=history):
        return False
    if isinstance(used, set):
        if key in used:
            return False
        used.add(key)
    elif isinstance(used, list):
        if key in used:
            return False
        used.append(key)
    elif isinstance(used, dict):
        if used.get(key):
            return False
        used[key] = True
    return True


def _baseline_for_issue(finding: Any, state: Any, baseline_of: Any) -> Any:
    mapping = finding if isinstance(finding, Mapping) else {}
    if callable(baseline_of):
        value = baseline_of(finding)
        if value is not None:
            return value
    explicit = mapping.get("baseline") if isinstance(mapping, Mapping) else None
    if explicit is not None:
        return explicit
    uid, index, _chapter = _item_identity(finding)
    pair = _state_pair(state, uid, index)
    if pair is not None:
        try:
            from . import translation_candidates as _candidates
            return _candidates.pair_signature(pair)
        except Exception:  # noqa: BLE001 - fall back to raw pair fields
            return {key: pair.get(key) for key in (
                "source", "target", "reviewed", "review_status",
                "target_provenance", "from_tm", "excluded", "human_accepted",
                "accepted_target")}
    # Last resort: use existing issue fields so two issues without state can
    # still be grouped when callers pass the same baseline values.
    return {
        "source": _text(_first(mapping, "source", "segment_source")),
        "target": _text(_first(mapping, "target", "segment_target",
                               "baseline_target")),
    }


def aggregate_issues(findings: Iterable[Any], *, state: Any = None,
                     baseline_of: Any = None) -> list[dict[str, Any]]:
    """Group issues by segment + translation baseline, keeping every issue ID."""
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []
    for finding in findings or ():
        if finding is None:
            continue
        uid, index, _chapter = _item_identity(finding)
        baseline = _baseline_for_issue(finding, state, baseline_of)
        baseline_key = _stable_key(baseline)
        segment_key = str(uid if uid is not None else index)
        key = (segment_key, baseline_key)
        group = groups.get(key)
        if group is None:
            group = {
                "segment_uid": str(uid) if uid is not None else "",
                "segment_index": index,
                "baseline": baseline,
                "baseline_key": baseline_key,
                "finding_ids": [],
                "issues": [],
                "count": 0,
            }
            groups[key] = group
            order.append(key)
        if index is not None and group["segment_index"] is None:
            group["segment_index"] = index
        if uid is not None and not group["segment_uid"]:
            group["segment_uid"] = str(uid)
        issue_id = issue_id_of(finding)
        if issue_id and issue_id not in group["finding_ids"]:
            group["finding_ids"].append(issue_id)
        group["issues"].append(finding)
        group["count"] = len(group["issues"])
    return [groups[key] for key in order]


aggregate_findings = aggregate_issues
group_issues = aggregate_issues


def candidate_draft_for_group(group: Mapping[str, Any], candidate_target: str,
                              *, origin: str = "", instruction: str = "",
                              source: str = "", **extra: Any) -> dict[str, Any]:
    """Build one candidate draft linking every aggregated issue ID."""
    draft = {
        "segment_index": group.get("segment_index"),
        "segment_uid": str(group.get("segment_uid") or ""),
        "source": source,
        "candidate_target": str(candidate_target or ""),
        "baseline": group.get("baseline"),
        "finding_ids": list(group.get("finding_ids") or ()),
        "origin": str(origin or ""),
        "instruction": str(instruction or ""),
    }
    draft.update(extra)
    return draft


def merge_drafts(drafts: Iterable[Any], *, state: Any = None) -> list[dict[str, Any]]:
    """Merge same-segment same-baseline drafts while preserving all issue IDs."""
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    order: list[tuple[str, str, str]] = []
    for raw in drafts or ():
        if not isinstance(raw, Mapping):
            continue
        draft = dict(raw)
        baseline = draft.get("baseline")
        if not isinstance(baseline, Mapping):
            uid, index, _chapter = _item_identity(draft)
            pair = _state_pair(state, uid, index if index is not None
                               else draft.get("segment_index"))
            if pair is not None:
                try:
                    from . import translation_candidates as _candidates
                    baseline = _candidates.pair_signature(pair)
                except Exception:  # noqa: BLE001
                    baseline = pair
            else:
                baseline = draft.get("baseline")
        key = (
            str(draft.get("segment_uid") or draft.get("segment_index") or ""),
            _stable_key(baseline),
            str(draft.get("candidate_target") or ""),
        )
        existing = merged.get(key)
        if existing is None:
            draft["baseline"] = baseline
            draft["finding_ids"] = list(dict.fromkeys(
                str(item) for item in draft.get("finding_ids") or ()
                if _text(item)))
            merged[key] = draft
            order.append(key)
        else:
            ids = list(existing.get("finding_ids") or ())
            for issue_id in draft.get("finding_ids") or ():
                text = _text(issue_id)
                if text and text not in ids:
                    ids.append(text)
            existing["finding_ids"] = ids
    return [merged[key] for key in order]


# ======================================================================
# candidate result routing
# ======================================================================

def candidate_disposition(committed: Any, *, finding_ids: Iterable[str] = (),
                          segment_uid: str = "", candidate_id: str = "",
                          reason: str = "", **extra: Any) -> dict[str, Any]:
    """Route a candidate result: uncommitted results stay in the human queue."""
    if isinstance(committed, Mapping):
        result = dict(committed)
        flag = bool(result.get("committed"))
        ids = list(result.get("finding_ids") or finding_ids or ())
        uid = str(result.get("segment_uid") or segment_uid or "")
        cid = str(result.get("candidate_id") or candidate_id or "")
        why = str(result.get("reason") or reason or "")
    else:
        result = {}
        flag = bool(committed)
        ids = list(finding_ids or ())
        uid = str(segment_uid or "")
        cid = str(candidate_id or "")
        why = str(reason or "")
    disposition = {
        "committed": flag,
        "queue": AUTO_QUEUE if flag else MANUAL_QUEUE,
        "manual_queue": not flag,
        "requires_human": not flag,
        "finding_ids": [str(item) for item in ids if _text(item)],
        "segment_uid": uid,
        "candidate_id": cid,
        "reason": why,
    }
    disposition.update(extra)
    return disposition


def manual_queue_entry(result: Any = None, *, finding_ids: Iterable[str] = (),
                       segment_uid: str = "", reason: str = "",
                       **extra: Any) -> dict[str, Any]:
    if isinstance(result, Mapping):
        payload = dict(result)
        payload.setdefault("finding_ids", list(finding_ids)
                           if finding_ids else payload.get("finding_ids") or [])
        payload.setdefault("segment_uid", segment_uid)
        payload.setdefault("reason", reason)
        payload.update(extra)
        payload["committed"] = False
        payload["queue"] = MANUAL_QUEUE
        payload["manual_queue"] = True
        payload["requires_human"] = True
        return payload
    return candidate_disposition(False, finding_ids=finding_ids,
                                 segment_uid=segment_uid, reason=reason,
                                 **extra)


route_candidate_result = candidate_disposition


def requires_human_queue(result_or_committed: Any) -> bool:
    if isinstance(result_or_committed, Mapping):
        if "committed" in result_or_committed:
            return not bool(result_or_committed.get("committed"))
        if "manual_queue" in result_or_committed:
            return bool(result_or_committed.get("manual_queue"))
        return False
    return not bool(result_or_committed)


# ======================================================================
# higher-level planning helpers
# ======================================================================

def plan_auto_rewrites(findings: Iterable[Any], *, state: Any = None,
                       drafts: Any = None, pending_candidates: Any = None,
                       ledger: Any = None, chapters: Any = None,
                       document_profile: Any = None, preview: Any = None,
                       confirmed: bool = False,
                       baseline_of: Any = None) -> list[dict[str, Any]]:
    """Plan guarded automatic rewrites for a set of findings.

    Each group is aggregated by segment + baseline; protected segments are
    skipped with their reason; an issue already used in an automatic rewrite is
    skipped (at most once); the result always routes candidates as uncommitted
    (``committed=False``) to the human queue.
    """
    groups = aggregate_issues(findings, state=state, baseline_of=baseline_of)
    active_ledger = ledger if isinstance(ledger, RewriteLedger) else RewriteLedger()
    existing = existing_rewritten_issue_ids(state)
    plans: list[dict[str, Any]] = []
    for group in groups:
        finding_objects = group.get("issues") or ()
        representative = finding_objects[0] if finding_objects else {}
        uid = group.get("segment_uid") or ""
        index = group.get("segment_index")
        marks = protection_marks(
            representative if isinstance(representative, Mapping) else None,
            drafts=drafts, pending_candidates=pending_candidates,
            state=state, uid=uid or None, index=index)
        base_plan = {
            "segment_uid": uid,
            "segment_index": index,
            "baseline": group.get("baseline"),
            "baseline_key": group.get("baseline_key"),
            "finding_ids": list(group.get("finding_ids") or ()),
            "issues": list(finding_objects),
            "committed": False,
            "queue": MANUAL_QUEUE,
            "manual_queue": True,
        }
        if marks:
            base_plan.update({
                "status": "skipped", "allowed": False,
                "reason": skip_reason(marks), "detail": skip_detail(marks),
                "protection": list(marks),
            })
            plans.append(base_plan)
            continue
        claimable = []
        skipped_issues = []
        for issue_id in group.get("finding_ids") or ():
            if issue_id in existing or active_ledger.used(issue_id):
                skipped_issues.append(issue_id)
            else:
                claimable.append(issue_id)
        if not claimable:
            base_plan.update({
                "status": "skipped", "allowed": False,
                "reason": "already_rewritten",
                "detail": "该问题已参与过一次自动改写",
                "skipped_finding_ids": skipped_issues,
            })
            plans.append(base_plan)
            continue
        # Only claim after the tier/preview gate allows the group; otherwise a
        # rejected whole-book plan would still consume the one rewrite.
        tier = assess_impact([representative], chapters=chapters,
                             document_profile=document_profile,
                             state=state).tier if finding_objects else TIER_SEGMENT
        decision = authorize_change(
            tier=tier, preview=preview, confirmed=confirmed,
            drafts=drafts, pending_candidates=pending_candidates,
            state=state, segments=[representative],
            chapters=chapters, document_profile=document_profile)
        if not decision.allowed:
            base_plan.update({
                "status": "rejected", "allowed": False,
                "reason": decision.code, "detail": decision.reason,
                "tier": tier,
                "requires_confirmation": decision.requires_confirmation,
                "requires_preview": decision.requires_preview,
                "finding_ids": claimable,
                "skipped_finding_ids": skipped_issues,
            })
            plans.append(base_plan)
            continue
        for issue_id in claimable:
            active_ledger.claim(issue_id)
        base_plan.update({
            "status": "planned", "allowed": True, "reason": decision.reason,
            "tier": tier,
            "requires_confirmation": decision.requires_confirmation,
            "requires_preview": decision.requires_preview,
            "finding_ids": claimable,
            "skipped_finding_ids": skipped_issues,
        })
        plans.append(base_plan)
    return plans


guard_auto_rewrites = plan_auto_rewrites


def guard_candidate_drafts(drafts: Iterable[Any], *, state: Any = None,
                           drafts_uncommitted: Any = None,
                           pending_candidates: Any = None) -> dict[str, Any]:
    """Filter candidate drafts against protection and aggregate duplicates."""
    allowed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for raw in drafts or ():
        if not isinstance(raw, Mapping):
            continue
        draft = dict(raw)
        uid = draft.get("segment_uid")
        index = draft.get("segment_index")
        marks = protection_marks(
            draft, drafts=drafts_uncommitted,
            pending_candidates=pending_candidates, state=state,
            uid=uid, index=index)
        if marks:
            skipped.append({
                "draft": draft,
                "protection": list(marks),
                "reason": skip_reason(marks),
                "detail": skip_detail(marks),
            })
            continue
        allowed.append(draft)
    merged = merge_drafts(allowed, state=state)
    return {"allowed": merged, "skipped": skipped,
            "allowed_count": len(merged), "skipped_count": len(skipped)}


def preserve_pending_candidate(existing: Any, incoming: Any = None) -> bool:
    """Whether an existing pending candidate must be protected from a new one.

    The candidate store keeps its historical supersede behavior for explicit
    user submissions; background/automatic results (ripple, retrospective,
    deterministic fix, review suggestion) never replace a candidate that is
    already being reviewed.
    """
    if isinstance(existing, Mapping):
        status = _norm(existing.get("status"))
        if status and status != "pending":
            return False
        if not status and not existing.get("candidate_target"):
            return False
        if isinstance(incoming, Mapping):
            origin = _norm(incoming.get("origin"))
            if origin and origin not in {
                    "retrospective_revision", "deterministic_fix",
                    "review_suggestion", "book_bible", "book_bible_ripple",
                    "ripple", "ripple_unify", "auto_rewrite",
                    "batch_revision", "batch_replace", "length_compress"}:
                return False
            if incoming.get("background") is False:
                return False
        return True
    return False


# ======================================================================
# ripple integration
# ======================================================================

def filter_ripple_preview(preview: Any, *, drafts: Any = None,
                          pending_candidates: Any = None, state: Any = None,
                          segments: Any = None, translations: Any = None,
                          extra: Any = None) -> Any:
    """Move protected applicable rows of a RipplePreview to ``protected``.

    The ripple preview already handles protection flags present on its input
    mappings; this helper applies the same guard to already computed previews
    and to globally supplied drafts/pending candidates/state, preserving the
    preview type and rebuilding diffs for remaining applicable edits.
    """
    try:
        from .book_bible_ripple import (
            CATEGORY_PROTECTED, RippleDiff, RipplePreview,
        )
    except Exception:  # pragma: no cover - defensive standalone use
        CATEGORY_PROTECTED = "protected"
        RippleDiff = None
        RipplePreview = None
    if preview is None:
        return preview
    applicable = list(getattr(preview, "applicable", ()) or ())
    protected_items = list(getattr(preview, "protected", ()) or ())
    remaining: list[Any] = []
    protected_occurrences: dict[str, set[int]] = {}
    for item in applicable:
        uid = str(getattr(item, "segment_uid", "") or "")
        index = getattr(item, "occurrence_index", None)
        marks = protection_marks(
            drafts=drafts, pending_candidates=pending_candidates,
            state=state, uid=uid, extra=extra)
        if marks:
            protected_items.append(replace(
                item, category=CATEGORY_PROTECTED,
                reason=skip_reason(marks), detail=skip_detail(marks),
                protection=tuple(marks)))
            if index is not None:
                protected_occurrences.setdefault(uid, set()).add(int(index))
            continue
        remaining.append(item)
    diffs = []
    for diff in list(getattr(preview, "diffs", ()) or ()):
        uid = str(getattr(diff, "segment_uid", "") or "")
        edits = []
        for edit in list(getattr(diff, "edits", ()) or ()):
            occ = getattr(edit, "occurrence_index", None)
            if uid in protected_occurrences and occ is not None \
                    and int(occ) in protected_occurrences[uid]:
                continue
            edits.append(edit)
        # Only drop edits from protected occurrences; segments without
        # protected rows keep their merged diff untouched.
        if uid not in protected_occurrences:
            diffs.append(diff)
            continue
        if not edits:
            continue
        if RippleDiff is not None:
            before = str(diff.before)
            ordered = sorted(edits, key=lambda e: (
                getattr(e, "target_start", 0), getattr(e, "target_end", 0)),
                reverse=True)
            after = before
            for edit in ordered:
                after = after[:edit.target_start] + edit.new_text \
                    + after[edit.target_end:]
            diffs.append(RippleDiff(uid, before, after, list(ordered)))
    try:
        return RipplePreview(
            applicable=remaining,
            protected=protected_items,
            exception=list(preview.exception),
            changed=list(preview.changed),
            needs_review=list(preview.needs_review),
            already_ok=list(preview.already_ok),
            diffs=diffs,
        )
    except Exception:  # pragma: no cover - duck-typed fallback
        return replace(preview, applicable=remaining,
                       protected=protected_items, diffs=diffs)


guard_ripple_preview = filter_ripple_preview


def classify_ripple_impact(preview: Any, *, segments: Any = None,
                           chapters: Any = None,
                           document_profile: Any = None,
                           state: Any = None) -> str:
    items = list(getattr(preview, "applicable", ()) or ())
    if not items:
        items = list(getattr(preview, "diffs", ()) or ())
    return assess_impact(items, segments=segments, chapters=chapters,
                         document_profile=document_profile,
                         state=state).tier


def ripple_guard_decision(preview: Any, *, confirmed: bool = False,
                          live_preview: Any = None,
                          drafts: Any = None,
                          pending_candidates: Any = None, state: Any = None,
                          segments: Any = None, chapters: Any = None,
                          document_profile: Any = None,
                          actor: Any = "", actor_type: Any = "",
                          operation: Any = "") -> GuardDecision:
    filtered = filter_ripple_preview(
        preview, drafts=drafts, pending_candidates=pending_candidates,
        state=state)
    protected = tuple(
        mark for item in getattr(filtered, "protected", ()) or ()
        for mark in getattr(item, "protection", ()) or ())
    if getattr(filtered, "protected", None) and not protected:
        protected = (PROT_PROTECTED,)
    items = list(getattr(filtered, "applicable", ()) or ())
    if not items:
        return GuardDecision(
            allowed=False, code="nothing_applicable",
            reason="没有可应用的改动", protected=_ordered_reasons(protected),
            commits=False)
    tier = assess_impact(items, segments=segments, chapters=chapters,
                         document_profile=document_profile, state=state).tier
    if actor and is_model_actor(actor, actor_type):
        return GuardDecision(
            allowed=False, code="model_forbidden", tier=tier,
            permission=required_permission(tier),
            requires_confirmation=tier_requires_confirmation(tier),
            requires_preview=tier_requires_preview(tier),
            protected=_ordered_reasons(protected),
            reason="模型不得提交正文、批准开工或冻结交付", commits=False)
    if tier_requires_preview(tier):
        decision = preview_confirmation(
            filtered, confirmed=confirmed, live_preview=live_preview)
        if not decision.allowed:
            return replace(decision, tier=tier,
                           permission=required_permission(tier),
                           protected=_ordered_reasons(protected))
    elif tier_requires_confirmation(tier) and not confirmed:
        return GuardDecision(
            allowed=False, code="confirmation_required",
            reason="该影响面改动需要人工确认", tier=tier,
            permission=required_permission(tier),
            requires_confirmation=True,
            requires_preview=False,
            protected=_ordered_reasons(protected))
    return GuardDecision(
        allowed=True, tier=tier, permission=required_permission(tier),
        requires_confirmation=tier_requires_confirmation(tier),
        requires_preview=tier_requires_preview(tier),
        protected=_ordered_reasons(protected))


# ---------------- convenient aliases ----------------
requires_preview = tier_requires_preview
requires_confirmation = tier_requires_confirmation
whole_book_requires_preview = tier_requires_preview
guard_apply = authorize_change
authorize_apply = authorize_change
check_operation = authorize_operation
model_can_perform = model_allowed
protection_reason = skip_reason
protection_detail = skip_detail
group_findings = aggregate_issues
aggregate_rewrites = plan_auto_rewrites
RewriteTracker = RewriteLedger
needs_manual_queue = requires_human_queue
manual_queue = candidate_disposition

confirm_preview = preview_confirmation
require_preview_confirmation = preview_confirmation
check_preview_confirmation = preview_confirmation
protect_segment = protection_marks
protect_reasons = protection_marks
resolve_protection = classify_protection
guard_impact = classify_impact
authorize_book_change = authorize_change
issue_ledger = RewriteLedger


# ---------------- OC-301 PR-A pure batch row revalidation ----------------
def revalidate_preview_rows(preview: Any, context: Any = None) -> Any:
    """Pure row-level revalidation planner (lives in book_bible_batch_plan)."""
    from .book_bible_batch_plan import revalidate_preview_rows as _impl
    return _impl(preview, context)

__all__.append("revalidate_preview_rows")
