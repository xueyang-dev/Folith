"""交付状态机、人工处理记录与定点重译。

交付状态：draft -> review_required -> approved/final
- 翻译完成但有 blocking -> review_required；
- draft 资产可下载，但不得显示为最终交付完成；
- 人工处理记录（finding ID / action / note / timestamp）全部落盘；
- 只有 blocking 被解决或明确接受风险后才能进入 final；
- retranslate_segments 抽取自 scripts/fix_segments.py 的能力（不破坏原脚本），
  但现在只生成**候选**：写入正文必须经过 core.adopt_translation_candidate。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from . import copy_through as _copy_through
from . import project_style as _project_style
from . import segmentation as _segmentation, translation_target, workflow_errors
from .engine import link_integrity as _link_integrity

DELIVERY_STATUSES = ("draft", "review_required", "approved", "final")
_HUMAN_ACTIONS = ("human_fixed", "accepted_risk", "retranslated",
                  "approve_final", "bypass_freeze", "preserved")
SEVERITY_LABELS = {
    "blocking": "必须处理",
    "actionable": "建议检查",
    "informational": "仅供参考",
}
SEVERITY_ORDER = {"blocking": 0, "actionable": 1, "informational": 2}
_DETECTED_TEXT_RE = re.compile(r"[「『“\"]([^」』”\"]+)[」』”\"]")
_CATEGORY_LABELS = {
    "semantic_accuracy": "语义准确性",
    "terminology_consistency": "术语一致性",
    "completeness": "完整性",
    "translation_completion": "翻译完成度",
    "format_integrity": "格式完整性",
    "source_language_residue": "源语残留",
    "source_quality": "原文质量",
    "deterministic_qa": "确定性检查",
    "review_finding": "审校发现",
    "fluency": "语言表达",
    "style": "风格一致性",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def finding_fingerprint(f: Dict[str, Any]) -> str:
    """Return semantic identity, independent of evidence or render identity."""
    segment_index = f.get("segment_index")
    if segment_index is None:
        segment_index = f.get("segment_id")
    payload = json.dumps({
        "type": f.get("type"),
        "entry_id": f.get("entry_id"),
        "segment_index": segment_index,
        "reason": f.get("reason"),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _uncached_finding_id(f: Dict[str, Any]) -> str:
    existing = str(f.get("finding_id") or f.get("id") or "")
    event_id = f.get("review_event_id") or f.get("finding_instance_id")
    evidence = sorted(set(_values(f.get("evidence_refs"))
                          + _values(f.get("evidence_ids"))))
    anonymous_instance = {
        "evidence": evidence,
        "detected_text": str(f.get("detected_text") or ""),
        "suggested_target": str(f.get("suggested_target") or ""),
        "review_detail": str(f.get("review_detail") or ""),
    }
    has_anonymous_instance = any(anonymous_instance.values())
    if existing and not event_id and not has_anonymous_instance:
        return existing
    identity = event_id or (json.dumps(anonymous_instance, ensure_ascii=False,
                                       sort_keys=True) if has_anonymous_instance else "")
    payload = json.dumps({
        "fingerprint": finding_fingerprint(f),
        "identity": identity,
        "legacy_id": existing,
    }, ensure_ascii=False, sort_keys=True)
    return "f-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _typed_cache_value(value):
    """Type-tagged cache token for JSON-ambiguous numbers/bools.

    ``None`` and ``str`` are left as-is: Python equality never conflates them
    with ints/floats/bools, so only numeric values pay for a type tag.  True/1/
    1.0 and -0.0/0.0 stay distinct instead of colliding in the LRU key.
    """
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return ("bool", bool(value))
    if isinstance(value, int):
        return ("int", int(value))
    if isinstance(value, float):
        return ("float", repr(value))
    raise TypeError("uncacheable finding field")


def _untyped_cache_value(token):
    if isinstance(token, tuple):
        tag, value = token
        return float(value) if tag == "float" else value
    return token


@lru_cache(maxsize=32768)
def _cached_finding_id(existing_t, event_id_t, finding_type_t, entry_id_t,
                       segment_index_t, reason_t, evidence, detected_text,
                       suggested_target, review_detail) -> str:
    existing = _untyped_cache_value(existing_t)
    event_id = _untyped_cache_value(event_id_t)
    finding_type = _untyped_cache_value(finding_type_t)
    entry_id = _untyped_cache_value(entry_id_t)
    segment_index = _untyped_cache_value(segment_index_t)
    reason = _untyped_cache_value(reason_t)
    anonymous_instance = {
        "evidence": list(evidence),
        "detected_text": detected_text,
        "suggested_target": suggested_target,
        "review_detail": review_detail,
    }
    has_anonymous_instance = any(anonymous_instance.values())
    if existing and not event_id and not has_anonymous_instance:
        return existing
    identity = event_id or (json.dumps(anonymous_instance, ensure_ascii=False,
                                       sort_keys=True) if has_anonymous_instance else "")
    fingerprint_payload = json.dumps({
        "type": finding_type,
        "entry_id": entry_id,
        "segment_index": segment_index,
        "reason": reason,
    }, ensure_ascii=False, sort_keys=True)
    fingerprint = hashlib.sha256(fingerprint_payload.encode("utf-8")).hexdigest()[:12]
    payload = json.dumps({
        "fingerprint": fingerprint,
        "identity": identity,
        "legacy_id": existing,
    }, ensure_ascii=False, sort_keys=True)
    return "f-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def finding_id(f: Dict[str, Any], index: Optional[int] = None) -> str:
    """Stable action/render ID: semantic identity plus event/evidence instance.

    The same findings are walked repeatedly during one save (normalisation,
    delivery preview, blocking scans, summary).  Memoising by the exact input
    fields avoids recomputing two JSON payloads and SHA-256 twice per row on
    every pass while keeping the ID a pure function of its content.
    """
    existing = str(f.get("finding_id") or f.get("id") or "")
    event_id = f.get("review_event_id") or f.get("finding_instance_id")
    refs, ids = f.get("evidence_refs"), f.get("evidence_ids")
    if refs is not None or ids is not None:
        evidence = tuple(sorted(set(_values(refs) + _values(ids))))
    else:
        evidence = ()
    segment_index = f.get("segment_index")
    if segment_index is None:
        segment_index = f.get("segment_id")
    detected = str(f.get("detected_text") or "")
    suggested = str(f.get("suggested_target") or "")
    detail = str(f.get("review_detail") or "")
    try:
        return _cached_finding_id(
            _typed_cache_value(existing), _typed_cache_value(event_id),
            _typed_cache_value(f.get("type")), _typed_cache_value(f.get("entry_id")),
            _typed_cache_value(segment_index), _typed_cache_value(f.get("reason")),
            evidence, detected, suggested, detail)
    except TypeError:
        # Unhashable/non-scalar legacy fields: keep the original slow path exact.
        return _uncached_finding_id(f)


def severity_label(severity: str) -> str:
    return SEVERITY_LABELS.get(str(severity or ""), str(severity or "未知"))


def _segment_index(finding: Dict[str, Any]) -> Optional[int]:
    value = finding.get("segment_index")
    if isinstance(value, bool) or not isinstance(value, int):
        value = finding.get("segment_id")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _values(value: Any) -> List[str]:
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)] if value is not None and str(value).strip() else []


def _merge_finding(target: Dict[str, Any], incoming: Dict[str, Any]) -> None:
    """Merge same-instance duplicates without dropping evidence metadata."""
    target["duplicate_count"] = (
        int(target.get("duplicate_count") or 1)
        + int(incoming.get("duplicate_count") or 1))
    for key in ("evidence_refs", "evidence_ids"):
        merged = list(dict.fromkeys(_values(target.get(key)) + _values(incoming.get(key))))
        if merged:
            target[key] = merged
    suggested = _values(incoming.get("suggested_target"))
    if suggested:
        all_targets = list(dict.fromkeys(
            _values(target.get("suggested_target"))
            + _values(target.get("suggested_targets")) + suggested))
        target["suggested_target"] = all_targets[0]
        if len(all_targets) > 1:
            target["suggested_targets"] = all_targets
    for key in ("detected_text", "review_detail"):
        if incoming.get(key) and not target.get(key):
            target[key] = incoming[key]
    for key in ("category", "summary", "source_span", "target_span",
                "explanation", "recommendation", "confidence", "detector",
                "diagnostic_version"):
        if incoming.get(key) is not None and not target.get(key):
            target[key] = incoming[key]


def _merge_unresolved_findings(
    findings: Iterable[Dict[str, Any]],
    severities: Iterable[str],
) -> List[Dict[str, Any]]:
    allowed = set(severities)
    out: List[Dict[str, Any]] = []
    positions: Dict[str, int] = {}
    for source in findings:
        if not isinstance(source, dict):
            continue
        f = dict(source)
        if f.get("status") == "stale" and f.get("superseded_by_review_event_id"):
            continue
        if f.get("resolved"):
            continue
        if f.get("severity") not in allowed:
            continue
        fid = finding_id(f)
        if fid not in positions:
            positions[fid] = len(out)
            f["duplicate_count"] = int(f.get("duplicate_count") or 1)
            out.append(f)
            continue
        existing = out[positions[fid]]
        _merge_finding(existing, f)
        if SEVERITY_ORDER.get(f.get("severity"), 99) < \
                SEVERITY_ORDER.get(existing.get("severity"), 99):
            existing["severity"] = f["severity"]
    return out


def is_missing_translation_finding(state: Dict[str, Any], finding: Dict[str, Any]) -> bool:
    """Whether *finding* describes a source paragraph with an empty target."""
    if not (finding.get("invariant_code") == "empty_target"
            or finding.get("category") == "completeness"
            or finding.get("type") == "source_quality_gate"):
        return False
    index = _segment_index(finding)
    pairs = state.get("pairs") or []
    if index is None or not 0 <= index < len(pairs):
        return False
    pair = pairs[index]
    from folith.tabular.pipeline import is_tabular_locked_pair  # noqa: PLC0415
    if is_tabular_locked_pair(pair):
        return False
    return isinstance(pair, dict) and not str(pair.get("target") or "").strip()


def is_untranslated_target_blocker(state: Dict[str, Any], blocker: Any) -> bool:
    """Whether *blocker* is only a source paragraph whose target is empty.

    Working-copy and original-format export must still build and report these
    units instead of aborting the export chain (#1020/OC-196).  The delivery
    gate keeps them blocking for preview, approval, snapshot and CLI prompts.
    """
    if not isinstance(blocker, dict):
        return False
    code = str(blocker.get("code") or blocker.get("invariant_code") or "")
    category = str(blocker.get("category") or "")
    summary = str(blocker.get("summary") or blocker.get("reason") or "")
    # A source fragment held back by the quality gate has no translation by
    # design; with an empty target it is one more untranslated unit (#1229).
    if code != "empty_target" and blocker.get("type") != "source_quality_gate" and not (
            category == "completeness" and summary == "译文为空"):
        return False
    index = _segment_index(blocker)
    pairs = state.get("pairs") or []
    if index is None or not 0 <= index < len(pairs):
        return False
    pair = pairs[index]
    from folith.tabular.pipeline import is_tabular_locked_pair  # noqa: PLC0415
    return (isinstance(pair, dict) and not pair.get("excluded") and not is_tabular_locked_pair(pair)
            and str(pair.get("source") or "").strip()
            and not str(pair.get("target") or "").strip())


def _empty_target_finding(index: int, pair: Dict[str, Any]) -> Dict[str, Any]:
    """The blocking completeness finding for one source-with-empty-target pair."""
    source = str(pair.get("source") or "")
    return {
        "segment_index": index,
        "segment_id": index,
        "type": "check",
        "severity": "blocking",
        "category": "completeness",
        "summary": "译文为空",
        "source_span": source,
        "target_span": "",
        "explanation": (
            "原文存在，但当前段落没有任何译文内容，无法确认信息是否被完整传达。"),
        "recommendation": (
            "补译本段后，检查是否覆盖原文的全部句子、限制条件和专有名词。"),
        "confidence": None,
        "detector": "Deterministic QA",
        "diagnostic_version": 1,
        "reason": "译文为空",
    }


def _delivery_findings(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    covered_missing: set[int] = set()
    translation_finished = bool(state.get("p2_done"))
    for finding in state.get("findings") or []:
        if not isinstance(finding, dict):
            findings.append(finding)
            continue
        if is_missing_translation_finding(state, finding):
            if not translation_finished:
                # While translation is still running (or a failed/stopped task
                # has not finished it), an empty target is unfinished work, not
                # a delivered blocker.  The task overview must stay in its
                # translating/resume state; delivery validation remains strict.
                findings.append({**finding, "severity": "actionable"})
                continue
            if not finding.get("resolved") and not (
                    finding.get("status") == "stale"
                    and finding.get("superseded_by_review_event_id")):
                index = _segment_index(finding)
                if index is not None:
                    covered_missing.add(index)
            findings.append({**finding, "severity": "blocking"})
            continue
        # #883: a whole segment still identical to its source, with no target-
        # language letters left, is not a "suggestion" even when the detector
        # recorded it as actionable.  Promotion happens only at the delivery
        # boundary, so the finding keeps its detection severity everywhere else.
        if _copy_through.is_unresolved_copy_through(state, finding):
            findings.append({
                **finding,
                "severity": "blocking",
                "delivery_blocker": _copy_through.DELIVERY_BLOCKER,
            })
            continue
        findings.append(finding)
    # A source paragraph with no target is a blocking item even when an old
    # task never persisted a finding for it (or its finding was downgraded by
    # the old delivery-notice path).  One projection source, so every surface
    # (delivery gate, CLI blocking_count, review queue) sees the same blocker.
    if translation_finished:
        from folith.tabular.pipeline import is_tabular_locked_pair  # noqa: PLC0415
        for index, pair in enumerate(state.get("pairs") or []):
            if not isinstance(pair, dict) or pair.get("excluded") or is_tabular_locked_pair(pair):
                continue
            if not str(pair.get("source") or "").strip():
                continue
            if str(pair.get("target") or "").strip():
                continue
            if index in covered_missing:
                continue
            findings.append(_empty_target_finding(index, pair))
    return findings


def unresolved_counts(state: Dict[str, Any]) -> Dict[str, int]:
    """The one UI/aggregation count: unresolved findings by severity.

    ``review_stats`` can be stale (a finding resolved by a later action, a
    severity changed by a migration), so every surface that says "must fix N"
    must derive N from the findings list through this function.  Missing-text
    findings keep their documented delivery-notice downgrade in
    ``_delivery_findings``; every other unresolved blocking finding is counted
    as blocking.
    """
    counts = {"blocking": 0, "actionable": 0, "informational": 0}
    for finding in review_queue_findings(state):
        severity = str(finding.get("severity") or "")
        if severity in counts:
            counts[severity] += 1
    return counts


def record_finding_counts(state: Dict[str, Any], findings: Iterable[Dict[str, Any]],
                          stats: Dict[str, int]) -> None:
    """Record unresolved severity counts and the blocking flag on ``state``."""
    unresolved = [f for f in findings if not f.get("resolved")]
    stats["blocking"] = sum(1 for f in unresolved if f["severity"] == "blocking")
    stats["actionable"] = sum(1 for f in unresolved if f["severity"] == "actionable")
    stats["informational"] = sum(1 for f in unresolved if f["severity"] == "informational")
    state["has_blocking"] = stats["blocking"] > 0


def refresh_review_state(state: Dict[str, Any]) -> None:
    """Refresh review_stats, has_blocking and delivery_status from findings."""
    state.setdefault("review_stats", {}).update(unresolved_counts(state))
    state["has_blocking"] = bool(unresolved_blocking(state))
    state["delivery_status"] = compute_delivery_status(state)


def review_queue_findings(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """所有未解决发现的审查视图（含 informational），同实例合并。"""
    return _merge_unresolved_findings(
        _delivery_findings(state), SEVERITY_LABELS.keys())


def unresolved_findings(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """未解决且需要动作的 findings（blocking / actionable）。"""
    return _merge_unresolved_findings(
        _delivery_findings(state), ("blocking", "actionable"))


def normalize_state_findings(state: Dict[str, Any]) -> Dict[str, Any]:
    """归并同一审校实例的重复记录；保留已解决记录和不同事件实例。"""
    raw = state.get("findings") or []
    if not isinstance(raw, list):
        return state
    # Already-canonical, unique active findings are common after the first
    # load/save.  Returning that untouched list is provably identical to the
    # copy-and-normalise loop below (no merge, no duplicate_count type change,
    # no aliased object to self-merge); any duplicate/alias/odd count falls
    # through to the full copy path and keeps byte-for-byte legacy semantics.
    seen_active = set()
    canonical = True
    for source in raw:
        if not isinstance(source, dict) or source.get("resolved") \
                or source.get("severity") not in SEVERITY_LABELS:
            continue
        if id(source) in seen_active:
            canonical = False
            break
        seen_active.add(id(source))
        count = source.get("duplicate_count")
        if type(count) is not int or count != int(count or 1):
            canonical = False
            break
    if canonical:
        seen_findings = set()
        for source in raw:
            if not isinstance(source, dict) or source.get("resolved") \
                    or source.get("severity") not in SEVERITY_LABELS:
                continue
            fid = finding_id(source)
            if fid in seen_findings:
                canonical = False
                break
            seen_findings.add(fid)
        if canonical:
            return state
    merged: List[Dict[str, Any]] = []
    positions: Dict[str, int] = {}
    for source in raw:
        if not isinstance(source, dict) or source.get("resolved") \
                or source.get("severity") not in SEVERITY_LABELS:
            merged.append(source)
            continue
        finding = dict(source)
        fid = finding_id(finding)
        if fid not in positions:
            positions[fid] = len(merged)
            finding["duplicate_count"] = int(finding.get("duplicate_count") or 1)
            merged.append(finding)
            continue
        existing = merged[positions[fid]]
        _merge_finding(existing, finding)
        if SEVERITY_ORDER.get(finding.get("severity"), 99) < \
                SEVERITY_ORDER.get(existing.get("severity"), 99):
            existing["severity"] = finding["severity"]
    # Update the list in place; never rebind it.  `translate_stage` holds
    # `findings_all = state.setdefault("findings", [])` as a document-lifetime
    # alias (core.py:1566), and this function runs from `save_job_state`, which
    # `_commit_translation_batch` calls once per batch.  Rebinding here orphans
    # that alias, so every finding recorded after the first batch is silently
    # dropped from state (while `review_stats`/`has_blocking`, computed from the
    # orphan, keep counting them).
    if isinstance(state.get("findings"), list):
        state["findings"][:] = merged
    else:
        state["findings"] = merged
    return state


def finding_detected_text(finding: Dict[str, Any]) -> str:
    explicit = str(finding.get("detected_text") or "").strip()
    if explicit:
        return explicit
    match = _DETECTED_TEXT_RE.search(str(finding.get("reason") or ""))
    return match.group(1).strip() if match else ""


def is_source_residue_finding(finding: Dict[str, Any]) -> bool:
    reason = str(finding.get("reason") or "")
    return finding.get("kind") == "source_residue" \
        or "残留源语" in reason or "源语片段" in reason


def likely_proper_noun(text: str) -> bool:
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", str(text or ""))
    if len(words) < 2:
        return bool(words and words[0][0].isupper() and len(words[0]) >= 3)
    return sum(word[0].isupper() for word in words) >= 2


class FindingContextIndex:
    """One-pass lookup over review_evidence for building many finding contexts."""

    __slots__ = ("_records", "_no_event", "_by_event", "_by_segment",
                 "_by_segment_text", "_has_unhashable_event")

    def __init__(self, state: Dict[str, Any]) -> None:
        self._records: List[Tuple[int, Mapping[str, Any], Any, set[str]]] = []
        self._no_event: List[Tuple[int, Mapping[str, Any], Any, set[str]]] = []
        self._by_event: Dict[Any, List[Tuple[int, Mapping[str, Any], Any, set[str]]]] = {}
        self._by_segment: Dict[Any, List[Tuple[int, Mapping[str, Any], Any, set[str]]]] = {}
        self._by_segment_text: Dict[str, List[Tuple[int, Mapping[str, Any], Any, set[str]]]] = {}
        self._has_unhashable_event = False
        for position, entry in enumerate(state.get("review_evidence") or []):
            if not isinstance(entry, Mapping):
                continue
            segment_ids = entry.get("segment_ids") or []
            segment_texts = {str(value) for value in segment_ids}
            record = (position, entry, segment_ids, segment_texts)
            self._records.append(record)
            event_id = entry.get("review_event_id")
            if event_id:
                try:
                    self._by_event.setdefault(event_id, []).append(record)
                except TypeError:
                    self._has_unhashable_event = True
            else:
                self._no_event.append(record)
            seen_raw: set[Any] = set()
            seen_text: set[str] = set()
            for value in segment_ids:
                try:
                    if value not in seen_raw:
                        self._by_segment.setdefault(value, []).append(record)
                        seen_raw.add(value)
                except TypeError:
                    pass
                text = str(value)
                if text not in seen_text:
                    self._by_segment_text.setdefault(text, []).append(record)
                    seen_text.add(text)

    @staticmethod
    def _segment_matches(record: Tuple[int, Mapping[str, Any], Any, set[str]],
                         segment_index: Any) -> bool:
        _, _, segment_ids, segment_texts = record
        return segment_index in segment_ids or str(segment_index) in segment_texts

    def _segment_candidates(self, segment_index: Any):
        try:
            raw = self._by_segment.get(segment_index, [])
        except TypeError:
            raw = []
        text = self._by_segment_text.get(str(segment_index), [])
        if not raw:
            return list(text)
        if not text:
            return list(raw)
        merged = []
        left = right = 0
        while left < len(raw) and right < len(text):
            if raw[left][0] < text[right][0]:
                merged.append(raw[left])
                left += 1
            elif text[right][0] < raw[left][0]:
                merged.append(text[right])
                right += 1
            else:
                merged.append(raw[left])
                left += 1
                right += 1
        merged.extend(raw[left:])
        merged.extend(text[right:])
        return merged

    def matches(self, event_id: Any, segment_index: Any, *,
                review_type: bool) -> List[Mapping[str, Any]]:
        if event_id:
            try:
                hash(event_id)
            except TypeError:
                return [record[1] for record in self._records
                        if record[1].get("review_event_id") == event_id
                        and self._segment_matches(record, segment_index)]
            if self._has_unhashable_event:
                return [record[1] for record in self._records
                        if record[1].get("review_event_id") == event_id
                        and self._segment_matches(record, segment_index)]
            event_records = self._by_event.get(event_id, [])
            segment_records = self._segment_candidates(segment_index)
            if len(event_records) <= len(segment_records):
                return [record[1] for record in event_records
                        if self._segment_matches(record, segment_index)]
            return [record[1] for record in segment_records
                    if record[1].get("review_event_id") == event_id]
        if not review_type:
            return []
        segment_records = self._segment_candidates(segment_index)
        if len(self._no_event) <= len(segment_records):
            return [record[1] for record in self._no_event
                    if self._segment_matches(record, segment_index)]
        return [record[1] for record in segment_records
                if not record[1].get("review_event_id")]


def finding_context_index(state: Dict[str, Any]) -> FindingContextIndex:
    """Build one reusable review_evidence index for finding_context."""
    return FindingContextIndex(state)


def finding_context(state: Dict[str, Any], finding: Dict[str, Any], *,
                    evidence_index: Optional[FindingContextIndex] = None) -> Dict[str, Any]:
    """Build the review card context from persisted translation/evidence state."""
    index = _segment_index(finding)
    event_id = finding.get("review_event_id") or finding.get("finding_instance_id")
    finding_evidence_refs = set(_values(finding.get("evidence_refs")))
    pairs = state.get("pairs") or []
    pair = pairs[index] if index is not None and 0 <= index < len(pairs) else {}
    review_evidence = []
    if evidence_index is None:
        evidence_index = finding_context_index(state)
    for entry in evidence_index.matches(
            event_id, index, review_type=finding.get("type") == "review"):
        trace_evidence_ids = [str(item) for item in entry.get("evidence_ids") or []
                              if str(item) in finding_evidence_refs]
        trace_requests = [dict(request) for request in entry.get("requests") or []
                          if str(request.get("evidence_id")) in finding_evidence_refs]
        review_evidence.append({
            "phase": entry.get("phase"),
            "decision": entry.get("decision"),
            "evidence_ids": trace_evidence_ids,
            "requests": trace_requests,
            "completion_receipt": entry.get("completion_receipt") or {},
            "review_event_id": entry.get("review_event_id"),
        })
    detected = finding_detected_text(finding)
    finding_type = str(finding.get("type") or "")
    category = str(finding.get("category") or "").strip()
    if not category:
        if finding_type in {"review", "semantic"}:
            category = "semantic_accuracy"
        elif finding_type in {"glossary", "glossary_stale", "knowledge_conflict"}:
            category = "terminology_consistency"
        elif finding.get("kind") == "source_residue":
            category = "source_language_residue"
        elif finding_type == "check":
            category = "deterministic_qa"
        else:
            category = finding_type or "review_finding"
    detector = str(finding.get("detector") or "").strip()
    if not detector:
        detector = {
            "review": "Semantic QA", "glossary": "Terminology QA",
            "glossary_stale": "Terminology QA", "knowledge_conflict": "Knowledge QA",
            "check": "Deterministic QA",
        }.get(finding_type, "审校记录")
    evidence_ids = list(dict.fromkeys(_values(finding.get("evidence_refs"))))
    for trace in review_evidence:
        evidence_ids.extend(str(item) for item in trace.get("evidence_ids") or [])
    evidence_ids = list(dict.fromkeys(evidence_ids))
    required_diagnostics = ("summary", "explanation", "recommendation")
    diagnostic_complete = all(str(finding.get(field) or "").strip()
                               for field in required_diagnostics)
    return {
        "finding_id": finding_id(finding),
        "finding_type": finding_type,
        "segment_index": index,
        "segment_number": index + 1 if index is not None else "?",
        "severity": finding.get("severity"),
        "severity_label": severity_label(finding.get("severity")),
        "reason": str(finding.get("reason") or "审校发现问题"),
        "category": category,
        "category_label": _CATEGORY_LABELS.get(category, category),
        "summary": str(finding.get("summary") or "").strip(),
        "source_span": str(finding.get("source_span") or "").strip(),
        "target_span": str(finding.get("target_span") or "").strip(),
        "explanation": str(finding.get("explanation") or "").strip(),
        "recommendation": str(finding.get("recommendation") or "").strip(),
        "confidence": finding.get("confidence"),
        "detector": detector,
        "diagnostic_version": finding.get("diagnostic_version"),
        "diagnostic_complete": diagnostic_complete,
        "legacy_diagnostic": not diagnostic_complete,
        "detected_text": detected,
        "source": str(pair.get("source") or ""),
        "target": str(pair.get("target") or ""),
        "initial_target": str(pair.get("initial_target") or ""),
        "source_residue": is_source_residue_finding(finding),
        "proper_noun_candidate": is_source_residue_finding(finding)
        and likely_proper_noun(detected),
        "bibliography_candidate": (
            str(finding.get("category") or "") in _copy_through.COPY_THROUGH_CATEGORIES
            and _copy_through.looks_like_bibliography_entry(str(pair.get("source") or ""))
        ),
        "evidence_refs": _values(finding.get("evidence_refs")),
        "evidence_ids": evidence_ids,
        "review_evidence": review_evidence,
        "duplicate_count": int(finding.get("duplicate_count") or 1),
        "review_event_id": event_id,
        "translation_core_finding_id": finding.get("finding_id"),
        "finding_status": finding.get("status") or (
            "resolved" if finding.get("resolved") else "open"),
        "stale_reason": finding.get("stale_reason"),
        "requires_human_confirmation": bool(
            finding.get("requires_human_confirmation")),
    }


def _finding_bucket_key(finding: Dict[str, Any]) -> tuple:
    seg = finding.get("segment_index")
    if seg is None:
        seg = finding.get("segment_id")
    return (finding.get("type"), seg)


def unresolved_blocking(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Unresolved blocking findings without fingerprinting unrelated actionable rows (#454).

    Produces exact field-for-field, order-preserving parity with
    ``[f for f in unresolved_findings(state) if f.get("severity") == "blocking"]``
    while skipping SHA-256 ``finding_id`` computation for actionable rows whose
    ``(type, segment_index)`` and legacy ID cannot collide with any blocking row.
    """
    raw = _delivery_findings(state)
    if not raw:
        return []
    candidates: List[tuple[bool, Dict[str, Any]]] = []
    blocking_buckets = set()
    blocking_legacy_ids = set()
    has_blocking = False
    for source in raw:
        if not isinstance(source, dict):
            continue
        if source.get("resolved"):
            continue
        if source.get("status") == "stale" and source.get("superseded_by_review_event_id"):
            continue
        sev = source.get("severity")
        if sev == "blocking":
            has_blocking = True
            blocking_buckets.add(_finding_bucket_key(source))
            legacy = str(source.get("finding_id") or source.get("id") or "")
            if legacy:
                blocking_legacy_ids.add(legacy)
            candidates.append((True, source))
        elif sev == "actionable":
            candidates.append((False, source))
    if not has_blocking:
        return []

    relevant: List[Dict[str, Any]] = []
    for is_blocking, item in candidates:
        if is_blocking:
            relevant.append(item)
            continue
        legacy = str(item.get("finding_id") or item.get("id") or "")
        if (_finding_bucket_key(item) in blocking_buckets
                or (legacy and legacy in blocking_legacy_ids)):
            relevant.append(item)
    return [
        f for f in _merge_unresolved_findings(relevant, ("blocking", "actionable"))
        if f.get("severity") == "blocking"
    ]


def blocking_explanations(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Read-only: join each unresolved blocking finding with its triage record.

    Explanation only — this never changes ``unresolved_blocking``,
    ``compute_delivery_status`` or the ``approve_delivery`` predicate.  When QA
    triage is off it returns an empty list, so the delivery view is unchanged.
    """
    from . import finding_triage as _triage

    if not _triage.enabled(state):
        return []
    records = _triage.records(state)
    explanations: List[Dict[str, Any]] = []
    for finding in unresolved_blocking(state):
        core_id = str(finding.get("finding_id") or "")
        key = core_id or finding_id(finding)
        record = records.get(key) or {}
        explanations.append({
            "finding_id": key,
            "reason": str(finding.get("reason") or finding.get("summary") or ""),
            "disposition": _triage.disposition_of(state, finding),
            "evidence": list(record.get("evidence") or []),
            "committed": bool(record.get("committed")),
        })
    return explanations


def add_human_action(state: Dict[str, Any], finding_id_: str, action: str,
                     note: str = "", actor: str = "user", *,
                     record_type: str = "", source: str = "") -> Dict[str, Any]:
    entry = {
        "finding_id": finding_id_,
        "action": action,
        "note": note,
        "timestamp": now_iso(),
        "actor": actor,
    }
    # Additive: only stamp a marker when the caller asks for one, so existing
    # audit rows stay byte-identical.
    if record_type:
        entry["record_type"] = record_type
    if source:
        entry["source"] = source
    state.setdefault("human_actions", []).append(entry)
    return state


def record_finding_confirmation(state: Dict[str, Any], finding_ids: List[str],
                                note: str = "", actor: str = "user"
                                ) -> Tuple[Dict[str, Any], List[str]]:
    """记录"问题是真的、但还没改"的人工决定，**不**把 finding 标成已解决。

    这是"确认有问题"与"确认已解决"分开的地方：确认存在只是把人的判断写进历史，
    问题仍然待处理，交付门禁也照旧拦着。``mark_findings`` 做不到这一点——它总是
    顺手把 finding 标成 resolved，那会把"我同意这里有错"记成"这里已经修好了"。
    """
    ids = set(finding_ids or [])
    recorded: List[str] = []
    for f in state.get("findings") or []:
        fid = finding_id(f)
        if fid in ids and not f.get("resolved"):
            state.setdefault("human_actions", []).append({
                "finding_id": fid,
                "action": "confirmed_open",
                "record_type": "finding_confirmation",
                "note": note or "确认问题存在，仍待修订",
                "timestamp": now_iso(),
                "actor": actor,
            })
            recorded.append(fid)
    return state, recorded


def mark_findings(state: Dict[str, Any], finding_ids: List[str], action: str,
                  note: str = "", actor: str = "user") -> Tuple[Dict[str, Any], List[str]]:
    """标记指定 findings 为已处理，并写入人工处理记录。返回 (state, marked_ids)。"""
    ids = set(finding_ids or [])
    marked: List[str] = []
    for f in state.get("findings") or []:
        fid = finding_id(f)
        if fid in ids and not f.get("resolved"):
            timestamp = now_iso()
            f["resolved"] = True
            f["resolution"] = {"action": action, "note": note,
                               "timestamp": timestamp, "actor": actor}
            audit = {
                "finding_id": fid,
                "action": action,
                "note": note,
                "timestamp": timestamp,
                "actor": actor,
            }
            if action == "accepted_risk" and f.get("type") == "review" \
                    and f.get("input_fingerprint"):
                audit.update({
                    "record_type": "delivery_risk_acceptance",
                    "actor_type": "human",
                    "translation_core_finding_id": f.get("finding_id"),
                    "review_event_id": f.get("review_event_id"),
                    "input_fingerprint": f.get("input_fingerprint"),
                    "status": "current",
                })
            state.setdefault("human_actions", []).append(audit)
            marked.append(fid)
    return state, marked


#: Reasons that force the delivery back to ``review_required`` even when no
#: *blocking* finding exists (#798): an unresolved target-invariant report or
#: entity conflicts must never be presented as a final delivery without notice.
REVIEW_REQUIRED_TRANSLATION_TARGET = "translation_target_validation"
REVIEW_REQUIRED_ENTITY_CONFLICTS = "entity_conflicts"

#: Non-blocking target issues that have always been human-approvable.
_ACCEPTED_REVIEW_ISSUE_CODES = frozenset()


def delivery_review_required(state: Dict[str, Any],
                             validation: Optional[Dict[str, Any]] = None
                             ) -> Dict[str, Any]:
    """Read-only: does the delivery gate still require human review?

    ``review_required`` is the non-blocking verdict of the target validation
    (e.g. unresolved entity conflicts: one entity with different accepted
    targets).  ``validation`` may be the report the caller just computed; when
    omitted the persisted ``delivery_validation`` record is read.  Passing the
    fresh report is what keeps the preview and the freeze decision consistent
    (CX-127: a first-time conflict was only in the fresh report).

    Returns ``{"required", "reasons", "status", "entity_conflict_count",
    "entity_conflicts"}``.  Empty when there is no validation record.
    """
    validation = (validation if isinstance(validation, dict)
                  else state.get("delivery_validation")) or {}
    if not isinstance(validation, dict):
        return {"required": False, "reasons": [], "status": "",
                "entity_conflict_count": 0, "entity_conflicts": []}
    raw_conflicts = validation.get("entity_conflicts")
    if raw_conflicts is None:
        # A freshly validated report names them ``entity_findings``.
        raw_conflicts = validation.get("entity_findings") or []
    conflicts = [item for item in raw_conflicts or [] if isinstance(item, dict)]
    reasons: List[str] = []
    issues = [item for item in validation.get("issues") or []
              if isinstance(item, dict)]
    # A missing target is now a blocking item, never an approvable notice
    # (#1020); every non-blocking target issue plus any entity conflict must
    # not silently become final (#798/CX-127).
    review_issues = [item for item in issues
                     if str(item.get("code") or "") not in _ACCEPTED_REVIEW_ISSUE_CODES]
    if str(validation.get("status") or "") == "review_required" and (review_issues or conflicts):
        reasons.append(REVIEW_REQUIRED_TRANSLATION_TARGET)
    if conflicts:
        reasons.append(REVIEW_REQUIRED_ENTITY_CONFLICTS)
    return {
        "required": bool(reasons),
        "reasons": reasons,
        "status": str(validation.get("status") or ""),
        "entity_conflict_count": len(conflicts),
        "entity_conflicts": conflicts,
    }


def blocking_finding_messages(validation: dict) -> list[str]:
    """Locate the deterministic blockers the gate reports but ``issues`` omits.

    ``validation.blocking_findings`` (deterministic QA: empty/truncated/wrapped
    targets) is part of the gate verdict but used to be invisible in the preview,
    so the page said "可以冻结交付" while the gate blocked.  One message per
    finding, with the segment number; a finding already described by a
    segment-level issue is not repeated (one problem, one line).
    """
    seen = {
        (issue.get("segment_index"), str(issue.get("message") or ""))
        for issue in validation.get("issues") or [] if isinstance(issue, dict)
    }
    messages: list[str] = []
    for finding in validation.get("blocking_findings") or []:
        if not isinstance(finding, dict):
            continue
        index = finding.get("segment_index")
        index = index if isinstance(index, int) and not isinstance(index, bool) else None
        summary = str(finding.get("summary") or finding.get("reason")
                      or "译文未通过交付检查")
        reason = str(finding.get("reason") or "").strip()
        text = summary if not reason or reason == summary else f"{summary}（{reason}）"
        if (index, summary) in seen or (index, text) in seen:
            continue
        seen.add((index, summary))
        location = f"第 {index + 1} 段" if index is not None else "全文"
        messages.append(f"{location}：{text}")
    return messages


def compute_delivery_status(state: Dict[str, Any]) -> str:
    """由当前状态推导交付状态；final/approved 只能由人工确认产生。"""
    if not state.get("p2_done"):
        return "draft"
    from .translation_evidence import translation_review_readiness
    if not translation_review_readiness(state)["ready"]:
        return "review_required"
    if unresolved_blocking(state):
        return "review_required"
    # #798: the target validation can ask for review without any blocking
    # finding (unresolved entity conflicts / a review_required report).  A
    # delivery must not silently stay "final" in that case.
    if delivery_review_required(state)["required"]:
        return "review_required"
    current = state.get("delivery_status")
    if current in ("approved", "final"):
        return current
    return "draft"


def unrecovered_scan_pages(state: Dict[str, Any]) -> List[int]:
    """扫描书里读失败、至今没有补读成功的页（页码从 1 起）。

    这些页的原文不在 ``pairs`` 里：译稿缺页，不能冻结交付，也不能「接受风险」跳过。
    """
    ingest = state.get("streaming_ingest")
    rows = ingest.get("failed_pages") if isinstance(ingest, dict) else None
    pages = {int(row["page"]) for row in rows or []
             if isinstance(row, dict) and str(row.get("page") or "").isdigit()}
    return sorted(pages)


def scan_pages_message(pages: List[int]) -> str:
    shown = "、".join(str(page) for page in pages[:8]) + ("…" if len(pages) > 8 else "")
    return (f"第 {shown} 页识别失败，原文缺失（共 {len(pages)} 页）；"
            "请在「检查与修复」补读失败页后再交付")


def report_ready(state: Dict[str, Any]) -> bool:
    """A requested academic report must pass its final report gate."""
    if not state.get("report_enabled", False):
        return True
    academic = state.get("academic_state") or {}
    return (state.get("report_status") or academic.get("report_status")) == "generated"


def approve_delivery(state: Dict[str, Any], note: str = "", actor: str = "user",
                     accept_blocking: bool = False) -> Tuple[Dict[str, Any], bool, List[str]]:
    """人工交付确认 -> final。

    - 存在未解决 blocking 且未接受风险 -> 拒绝进入 final，返回错误说明；
    - accept_blocking=True：把所有未解决 blocking 记录为 accepted_risk 后进入 final；
    - 全部人工处理记录保存到 state["human_actions"]。
    """
    if not state.get("p2_done"):
        return state, False, ["翻译尚未完成，不能创建最终交付版本"]
    review_needed = delivery_review_required(state)
    if review_needed["required"]:
        conflicts = int(review_needed.get("entity_conflict_count") or 0)
        if conflicts:
            return state, False, [
                f"有 {conflicts} 组实体冲突未解决，需先确认统一译名后才能创建最终交付版本"]
        return state, False, [
            "交付校验要求人工复核（review_required），请先处理标记的问题后再创建最终交付版本"]
    missing_pages = unrecovered_scan_pages(state)
    if missing_pages:
        return state, False, [scan_pages_message(missing_pages)]
    if not report_ready(state):
        return state, False, ["实践报告尚未完成或未通过校验，不能创建最终交付版本"]
    from .translation_evidence import translation_review_readiness
    review = translation_review_readiness(state)
    can_accept_current_review_risk = (
        accept_blocking
        and review["status"] == "missing"
        and review["blocking_finding_ids"]
        and not review["missing_segment_ids"]
        and not review["stale_segment_ids"]
        and not review["failed_segment_ids"]
        and all(item.get("status") == "missing"
                for item in review["decision_errors"])
    )
    if not review["ready"] and not can_accept_current_review_risk:
        return state, False, [
            f"Translation Core review gate={review['status']}，不能进入 final"]
    target_report = translation_target.validate_translation_pairs(
        state.get("pairs") or [], allow_empty=False)
    pair_count_mismatch = bool(
        state.get("paras") and len(state.get("pairs") or []) != len(state.get("paras") or [])
    )
    if target_report["blocking"] or pair_count_mismatch:
        existing = {
            (item.get("type"), item.get("segment_index"), item.get("invariant_code"))
            for item in state.setdefault("findings", [])
        }
        for finding in translation_target.target_invariant_findings(target_report):
            key = (finding.get("type"), finding.get("segment_index"),
                   finding.get("invariant_code"))
            if key not in existing:
                state["findings"].append(finding)
        if pair_count_mismatch and not any(
                item.get("type") == "delivery_invariant"
                and item.get("invariant_code") == "pair_count_mismatch"
                for item in state["findings"] if isinstance(item, dict)):
            state["findings"].append({
                "type": "delivery_invariant", "severity": "blocking",
                "category": "format_integrity", "segment_index": None,
                "segment_id": None, "invariant_code": "pair_count_mismatch",
                "summary": "双语 pairs 数量与源文段落数量不一致",
                "reason": "双语 pairs 数量与源文段落数量不一致，不能进入最终交付",
                "detector": "Translation Target Invariant",
            })
        errors = [
            item.get("message", "译文未通过 Translation Target Invariant")
            for item in target_report.get("issues") or []
        ]
        if pair_count_mismatch:
            errors.append("双语 pairs 数量与源文段落数量不一致，不能进入最终交付")
        return state, False, errors
    blockers = unresolved_blocking(state)
    if blockers:
        if not accept_blocking:
            ids = "、".join(finding_id(f) for f in blockers)
            return state, False, [f"存在未解决的 blocking 问题，不能进入 final：{ids}"]
        for f in blockers:
            state, _ = mark_findings(state, [finding_id(f)], "accepted_risk",
                                     note or "接受风险（人工确认）", actor)
    state["delivery_status"] = "final"
    state["stage"] = "FINAL"
    # Delivery approval is document-scoped authority.  It does not prove that
    # the user inspected and accepted every segment, so segment-level
    # human_accepted fields remain unchanged.
    state["delivery_approved_by_human"] = True
    state["delivery_approval"] = {
        "timestamp": now_iso(), "actor": actor, "note": note,
    }
    add_human_action(state, "*delivery*", "approve_final", note, actor)
    return state, True, []


def _retranslation_request(state: Dict[str, Any], index: int,
                           target_lang: str) -> Dict[str, Any]:
    """Capture what one model call needs, before the call leaves the lock.

    The baseline is captured *now*, not after the response: that is what lets a
    late result be recognised as stale instead of being written over text the
    user edited while the model was thinking.
    """
    from . import translation_candidates as _candidates

    pairs = state.get("pairs") or []
    paras = state.get("paras") or []
    pair = pairs[index]
    return {
        "segment_index": index,
        "segment_uid": str(pair.get("segment_uid") or ""),
        "source": str(pair.get("source") or ""),
        "baseline": _candidates.pair_signature(pair),
        "truth_version": int((state.get("translation_truth") or {}).get("version") or 0),
        "context_prev": paras[max(0, index - 2):index],
        "context_next": paras[index + 1:index + 3],
        "source_links": _link_integrity.source_links_from_state(state) or None,
        # Explicit TXT poem mode must survive the retranslation candidate path.
        "preserve_lines": str(
            (state.get("segmentation") or {}).get("mode") or "") == "lines",
    }


def _retranslation_context_packet(state: Dict[str, Any], request: Dict[str, Any],
                                  glossary: List[Dict[str, Any]], style_rules: str,
                                  instruction: str, registry: Any
                                  ) -> Tuple[Any, str, Dict[str, Any]]:
    """Compile the scoped context page for one retranslated segment (#672).

    Retranslation used to call the model with ``context_packet=None``: no
    document profile, no synopsis, no section digest, no previous accepted
    translation, no entity/temporary hints -- and the *whole* glossary regardless
    of ``section:`` / ``segment:`` scope.  The candidate was therefore produced
    with strictly less information than the same segment got during the batch
    run, and a scoped term from another section could leak into it.

    Returns ``(section_profile, scoped_glossary_text, packet)``.  The packet is
    also what carries the user's instruction, so the instruction reaches the
    model and the request fingerprint together.
    """
    import core
    from .terminology import glossary_block, select_glossary_for_segments

    index = int(request["segment_index"])
    source = str(request.get("source") or "")
    document_profile = state.get("document_profile") or {}
    section_digests = state.get("section_digests") or []
    section_profile = core._batch_section_profile(document_profile, index, 1)
    provisional = core._knowledge.provisional_hints(
        state.get("knowledge_candidates") or [],
        authoritative_entries=glossary, sources=[source])
    entity_hints = registry.hints_for(
        [source], glossary_entries=glossary, limit=12,
        document_profile=document_profile, section_profile=section_profile,
        segment_id=index)
    selected, _injected_ids = select_glossary_for_segments(
        [source], glossary + provisional, document_profile, section_profile,
        segment_ids=[index], concept_decisions=state.get("concept_decisions"))
    # 选择逻辑（scope / 歧义过滤 / 别名）与批量路径一致，但**不**带审计用的
    # entry ID：定点重译的提示词原本就没有 ID，界面/模型都不该因为 #711 多出来
    # 一段 `（ID: t-…）`（E-8 二分确认 #711 把这条路径换成了带 ID 的渲染器）。
    scoped_glossary_text = glossary_block(selected, include_ids=False)
    previous_target = core._context.recent_target_context(
        state.get("pairs") or [], index, 2)
    document_entities, character_relations = core._book_prompt_context(
        state.get("paras") or [], section_digests)
    packet = core._context.compile_context_packet(
        document_profile=document_profile,
        document_synopsis=state.get("document_synopsis") or {},
        section_digest=core._context.digest_for_segment(section_digests, index),
        glossary_text=scoped_glossary_text,
        previous_source=request.get("context_prev") or [],
        previous_target=previous_target,
        next_source=request.get("context_next") or [],
        current_batch=[source],
        style_rules=style_rules,
        entity_hints=entity_hints,
        instruction=instruction,
        document_entities=document_entities,
        character_relations=character_relations,
    )
    return section_profile, scoped_glossary_text, packet


def _generate_candidate_text(request: Dict[str, Any], provider: str, api_key: str,
                             model: str, target_lang: str, glossary_text: str,
                             style_rules: str, glossary: List[Dict[str, Any]],
                             section_profile: Any,
                             context_packet: Optional[Dict[str, Any]] = None,
                             document_profile: Optional[Dict[str, Any]] = None,
                             state: Optional[Mapping[str, Any]] = None,
                             call_llm_fn=None,
                             emphasis_map: Optional[Mapping[int, List[Dict[str, Any]]]] = None) -> Dict[str, Any]:
    """One model call plus the existing integrity pass; returns text and counts.

    ``context_packet`` is the compiled page of context for this one segment
    (document profile/synopsis, section digest, neighbour source and accepted
    targets, entity hints, scope-filtered glossary, user instruction).  Without
    it the model only saw two neighbour sentences and the whole glossary
    (CX-58 / #672).

    Nothing here touches the task state.  The completeness checks and the single
    repair round still run -- on the *candidate*, so the preview can say "this
    candidate still has a blocking problem" without rewriting anything.
    """
    import core

    capped = {"call_llm_fn": call_llm_fn} if call_llm_fn else {}
    source = request["source"]
    preserve_lines = bool(request.get("preserve_lines"))
    source_links = request.get("source_links") or None
    from . import epub_emphasis_keep as _emp_keep
    prompt_source, expected_markers, whole_tags = _emp_keep.prepare_retranslation_source(
        state, int(request.get("segment_index") or 0), source,
        emphasis_map=emphasis_map)
    call_packet = (
        {**context_packet, "current_batch": [prompt_source]}
        if isinstance(context_packet, dict) and prompt_source != source
        else context_packet
    )
    raw_target = core.translate_batch(
        [prompt_source], request["context_prev"], request["context_next"], glossary_text,
        style_rules, target_lang, provider, api_key, model,
        context_packet=call_packet, **capped)[0]
    cleaned_raw = core.clean_xml_chars(raw_target)
    plain_target, cand_spans, cand_whole, cand_fallback = _emp_keep.extract_retranslation_emphasis(
        cleaned_raw, expected_markers, whole_tags, source=source)
    target = _segmentation.target_line_text(
        source, plain_target, preserve_lines=preserve_lines)
    if cand_spans and target != plain_target:
        cand_spans, dropped = _emp_keep.reproject_target_spans(plain_target, target, cand_spans)
        if not cand_spans and dropped:
            cand_fallback = {"reason": "edited_after_translation", "dropped_count": dropped}
    def _candidate_findings(candidate: str) -> List[Dict[str, Any]]:
        found = core.check_translation_batch(
            [source], [candidate], glossary, target_lang,
            section_profile=section_profile, source_links=source_links,
            document_profile=document_profile,
            concept_decisions=state.get("concept_decisions") if isinstance(state, Mapping) else None)
        if isinstance(state, Mapping):
            found.extend(_project_style.check_state_batch(
                [source], [candidate], state,
                int(request.get("segment_index") or 0)))
        return found

    findings = _candidate_findings(target)
    fixable = [item for item in findings
               if item.get("severity") in ("blocking", "actionable")]
    if fixable:
        repaired = core.repair_batch([source], [target], fixable, glossary_text,
                                     style_rules, target_lang, provider,
                                     api_key, model, **capped)
        if repaired and repaired[0].strip() \
                and not core.is_incomplete_translation(source, repaired[0]):
            repaired_clean = _emp_keep._clean_leaked_markers(core.clean_xml_chars(repaired[0]), source)
            candidate = _segmentation.target_line_text(
                source, repaired_clean,
                preserve_lines=preserve_lines)
            if core._repair.adoptable_repaired(source, target, candidate, target_lang, core.is_incomplete_translation, glossary):
                if cand_spans:
                    cand_spans, dropped = _emp_keep.reproject_target_spans(target, candidate, cand_spans)
                    if not cand_spans and dropped:
                        cand_fallback = {"reason": "edited_after_translation", "dropped_count": dropped}
                target = candidate
    remaining = _candidate_findings(target)
    payload: Dict[str, Any] = {
        "candidate_target": target,
        "checks": {
            "blocking": sum(1 for item in remaining
                            if item.get("severity") == "blocking"),
            "actionable": sum(1 for item in remaining
                              if item.get("severity") == "actionable"),
            "informational": sum(1 for item in remaining
                                 if item.get("severity") == "informational"),
        },
    }
    if cand_spans:
        payload["inline_styles"] = cand_spans
    if cand_whole:
        payload["whole_paragraph_styles"] = cand_whole
    if cand_fallback and not cand_spans:
        payload["inline_styles_fallback"] = cand_fallback
    return payload


def retranslate_segments(
    job_id: str,
    indexes: List[int],
    provider: str,
    api_key: str,
    model: str,
    target_lang: str,
    style_rules: str = "",
    glossary: Optional[List[Dict[str, Any]]] = None,
    on_status=None,
    on_caption=None,
    actor: str = "user",
    base_url: str = "",
    instruction: str = "",
    origin: str = "",
    finding_ids: Optional[List[str]] = None,
    source: str = "",
) -> Tuple[Dict[str, Any], List[int]]:
    """Generate retranslation **candidates** for the given segments.

    This used to overwrite ``pairs[i]["target"]``, rewrite ``initial_target``,
    clear the human-acceptance markers and close the old findings -- one model
    call destroyed work a human had done.  Generation is now separated from
    commit:

    1. read the authoritative state and capture a baseline per segment (no lock);
    2. call the model and run the integrity checks (no lock -- a network call
       must never hold the task transaction open);
    3. persist the results as candidates in one short transaction, together
       with any rejection (the segment moved, was excluded, disappeared).

    The working translation, the review state, the findings, TM eligibility and
    the delivery gate are all unchanged by this call.  Only
    ``core.adopt_translation_candidate`` turns a candidate into text.

    ``base_url`` is accepted for compatibility with the caller that sets the
    thread-local endpoint; the value itself is already applied there.
    """
    import core
    from . import translation_candidates as _candidates

    state = core.load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    pairs = state.get("pairs") or []
    indexes = sorted({int(i) for i in indexes if 0 <= int(i) < len(pairs)})
    if not indexes:
        return state, []
    source_gate = core._audit_source_quality_for_state(state)
    blocked_source_indexes = {
        item.get("segment_index") for item in source_gate.get("flags") or []
    }
    still_blocked = [index for index in indexes if index in blocked_source_indexes]
    if still_blocked:
        numbers = "、".join(str(index + 1) for index in still_blocked)
        raise ValueError(f"第 {numbers} 段原文尚未核对，不能重译")

    glossary = core.normalize_glossary(
        glossary if glossary is not None else state.get("glossary") or [])
    registry = core._entity_registry.EntityRegistry(state.get("entity_registry") or [])
    requested_instruction = str(instruction or "").strip()
    requests = [_retranslation_request(state, index, target_lang) for index in indexes]

    drafts: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    stopped = None
    from folith import epub_emphasis as _epub_emphasis  # noqa: PLC0415
    from folith import usage_caps  # noqa: PLC0415

    precomputed_emphasis_map = _epub_emphasis.segment_emphasis_map(state)
    with usage_caps.direct_calls(job_id, "translation") as capped_call:
        for request in requests:
            index = request["segment_index"]
            try:
                section_profile, scoped_glossary_text, context_packet = \
                    _retranslation_context_packet(
                        state, request, glossary, style_rules, requested_instruction,
                        registry)
                result = _generate_candidate_text(
                    request, provider, api_key, model, target_lang,
                    scoped_glossary_text, style_rules, glossary, section_profile,
                    context_packet=context_packet,
                    document_profile=state.get("document_profile"),
                    state=state, call_llm_fn=capped_call,
                    emphasis_map=precomputed_emphasis_map)
                if not str(result["candidate_target"] or "").strip():
                    raise ValueError("模型没有返回译文")
                draft_entry: Dict[str, Any] = {
                    **request,
                    "candidate_target": result["candidate_target"],
                    "checks": result["checks"],
                    "origin": origin or _candidates.ORIGIN_TARGETED,
                    "instruction": instruction,
                    "provider": provider,
                    "model": model,
                    "usage": {"unknown": True},
                    "finding_ids": list(finding_ids or []),
                }
                for style_key in ("inline_styles", "whole_paragraph_styles", "inline_styles_fallback"):
                    if style_key in result:
                        draft_entry[style_key] = result[style_key]
                drafts.append(draft_entry)
                if on_caption:
                    on_caption(
                        f"段 {index + 1} 已生成候选（{len(request['source'])} -> "
                        f"{len(result['candidate_target'])} 字符，尚未写入译文）")
            except Exception as e:  # noqa: BLE001 - one bad segment must not sink the batch
                if workflow_errors.fatal_reason(e):
                    stopped = e
                    break
                failures.append({"segment_index": index, "error": str(e)})
                if on_caption:
                    on_caption(f"段 {index + 1} 生成候选失败：{str(e)[:120]}")

    created: List[int] = []
    if drafts:
        from folith.application import operations as _operations  # noqa: PLC0415

        committed = _operations.submit_candidates(
            job_id, drafts, actor=actor,
            source=str(source or _operations.SOURCE_GUI),
            operation="retranslate_segments",
            origin=str(origin or _candidates.ORIGIN_TARGETED))
        for view in committed.get("created") or []:
            # A candidate that was already stale when it landed is reported, but
            # it is not "created for this segment" from the caller's point of view.
            if view.get("status") != _candidates.STATUS_PENDING:
                if on_caption:
                    on_caption(
                        f"段 {int(view.get('segment_index') or 0) + 1} 的候选已过期："
                        f"{view.get('note') or ''}")
                continue
            created.append(int(view.get("segment_index") or 0))
        for rejected in committed.get("rejected") or []:
            failures.append({"segment_index": rejected.get("segment_index"),
                             "error": _candidates.CONFLICT_REASONS.get(
                                 str(rejected.get("reason") or ""),
                                 str(rejected.get("reason") or "候选未能保存"))})
        state = committed.get("state") or core.load_job_state(job_id) or state

    if stopped is not None:
        workflow_errors.raise_if_fatal(stopped, job_id)
    if failures and not created:
        # A run where nothing was produced must say so: otherwise the caller
        # sees created == [] and cannot tell it from "nothing to retranslate".
        raise ValueError(
            "重译没有生成候选：" + "；".join(
                f"第 {(item['segment_index'] or 0) + 1} 段 {item['error'][:160]}"
                for item in failures))
    if failures and on_caption:
        on_caption(f"{len(failures)} 段没有生成候选，其余已保存为待采用")
    return core.load_job_state(job_id) or state, created
