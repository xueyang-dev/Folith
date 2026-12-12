"""Formal-target / shadow-target repair lifecycle."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


def _content_hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _input_hash(overlay: Dict[str, Any]) -> str:
    return _content_hash({
        "sources": list(overlay.get("input_sources") or []),
        "formal_targets": list(overlay.get("formal_targets") or []),
        "findings": list(overlay.get("input_findings") or []),
        "finding_segment_ids": list(overlay.get("finding_segment_ids") or []),
    })


#: Quoted / backticked spans that carry examples, original spellings or
#: metalinguistic citations.  Their content must stay readable after repair.
_QUOTE_PATTERNS = (
    re.compile(r"“([^”]+)”"),
    re.compile(r"「([^」]+)」"),
    re.compile(r"『([^』]+)』"),
    re.compile(r'"([^"\n]+)"'),
    re.compile(r"‘([^’]+)’"),
    re.compile(r"`([^`\n]+)`"),
)
_INLINE_PLACEHOLDER_RE = re.compile(r"⟦/?\d+⟧")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’\-]{1,}")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def _normalised(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _quoted_blocks(text: str) -> List[str]:
    blocks: List[str] = []
    for pattern in _QUOTE_PATTERNS:
        blocks.extend(match.group(1) for match in pattern.finditer(text))
    return [block for block in blocks if block.strip()]


def _visible(text: str) -> str:
    return _INLINE_PLACEHOLDER_RE.sub(" ", text)


def _target_is_cjk(target_lang: Any) -> bool:
    text = str(target_lang or "").strip().casefold()
    return any(marker in text for marker in ("zh", "中文", "ja", "日语", "日文"))


def _guard_result(accepted: bool, status: str, reason: str,
                  signals: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"accepted": bool(accepted), "status": status,
            "reason": reason, "signals": dict(signals or {})}


def repair_candidate_guard(
    source: Any,
    formal_target: Any,
    candidate_target: Any,
    *,
    finding: Optional[Mapping[str, Any]] = None,
    is_incomplete: Optional[Any] = None,
    target_lang: Any = None,
) -> Dict[str, Any]:
    """Decide whether a repair candidate may replace one formal target.

    A repair may not delete quoted/backticked examples, inline placeholders,
    numbers, or target-script text.  If it removes bare foreign tokens while the
    formal target already carries target text, the editor cannot prove whether
    those tokens are residue or an example: the candidate is returned as
    ``needs_review`` and the formal target is kept.  A fully untranslated target
    (no target script at all) can still be replaced.
    """
    formal = str(formal_target or "")
    candidate = str(candidate_target or "").strip()
    if not candidate:
        return _guard_result(False, "rejected", "empty_candidate")

    if is_incomplete is not None:
        try:
            candidate_incomplete = bool(is_incomplete(source, candidate))
            formal_incomplete = bool(is_incomplete(source, formal))
        except Exception:
            candidate_incomplete = formal_incomplete = False
        if candidate_incomplete and not formal_incomplete:
            return _guard_result(False, "rejected", "incomplete_translation")

    candidate_norm = _normalised(candidate)
    missing_quotes = [
        block for block in _quoted_blocks(formal)
        if _normalised(block) not in candidate_norm
    ]
    if missing_quotes:
        return _guard_result(
            False, "rejected", "quoted_span_removed",
            {"missing_quoted": missing_quotes[:5]})

    formal_placeholders = Counter(_INLINE_PLACEHOLDER_RE.findall(formal))
    candidate_placeholders = Counter(_INLINE_PLACEHOLDER_RE.findall(candidate))
    if formal_placeholders - candidate_placeholders:
        return _guard_result(
            False, "rejected", "inline_placeholder_removed",
            {"missing_placeholders": sorted(formal_placeholders - candidate_placeholders)})

    formal_numbers = Counter(_NUMBER_RE.findall(formal))
    candidate_numbers = Counter(_NUMBER_RE.findall(candidate))
    if formal_numbers - candidate_numbers:
        return _guard_result(
            False, "rejected", "number_removed",
            {"missing_numbers": sorted(formal_numbers - candidate_numbers)})

    formal_has_target = bool(_CJK_RE.search(formal))
    candidate_has_target = bool(_CJK_RE.search(candidate))
    if formal_has_target and not candidate_has_target:
        return _guard_result(False, "rejected", "target_script_removed")
    if not formal_has_target and candidate_has_target and _target_is_cjk(target_lang):
        return _guard_result(True, "accepted", "")

    formal_visible = _visible(formal)
    candidate_visible = _visible(candidate)
    formal_latin = Counter(_LATIN_WORD_RE.findall(formal_visible))
    candidate_latin = Counter(_LATIN_WORD_RE.findall(candidate_visible))
    missing_latin = formal_latin - candidate_latin
    if missing_latin:
        signals = {
            "missing_tokens": sorted(missing_latin)[:8],
            "finding_type": str((finding or {}).get("type") or ""),
        }
        return _guard_result(
            False, "needs_review", "foreign_tokens_removed", signals)

    if len(formal_visible) >= 12 \
            and len(candidate_visible) < len(formal_visible) * 0.70:
        return _guard_result(
            False, "rejected", "candidate_shorter",
            {"formal_chars": len(formal_visible),
             "candidate_chars": len(candidate_visible)})

    return _guard_result(True, "accepted", "")


def _finding_index(finding: Mapping[str, Any]) -> Optional[int]:
    value = finding.get("segment_index", finding.get("segment_id"))
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def apply_repair_candidates(
    formal_targets: Sequence[str],
    candidates: Sequence[str],
    applied_indexes: Sequence[int],
    pairs: Sequence[Mapping[str, Any]],
    *,
    findings: Sequence[Mapping[str, Any]],
    sources: Sequence[str] = (),
    is_incomplete: Optional[Any] = None,
    clean: Optional[Any] = None,
    target_lang: Any = None,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Apply only alerted, content-preserving candidates; keep the rest formal.

    The model may return rewrites for every segment in a batch.  This helper
    records a decision for every candidate but only writes ``shadow_targets``
    when the segment actually triggered one of ``findings`` and the candidate
    passes :func:`repair_candidate_guard`.
    """
    shadow = [str(item or "") for item in formal_targets]
    formal_by_index = {index: shadow[index] for index in range(len(shadow))}
    finding_by_index: Dict[int, Mapping[str, Any]] = {}
    for finding in findings:
        if not isinstance(finding, Mapping):
            continue
        index = _finding_index(finding)
        if index is not None and index not in finding_by_index:
            finding_by_index[index] = finding

    decisions: List[Dict[str, Any]] = []
    seen = set()
    for position, index in enumerate(applied_indexes):
        if index in seen or not 0 <= index < len(shadow):
            continue
        seen.add(index)
        decision: Dict[str, Any] = {
            "segment_index": index, "status": "rejected", "reason": "",
        }
        pair = pairs[index] if index < len(pairs) and isinstance(pairs[index], Mapping) else {}
        if pair.get("from_tm"):
            decision["reason"] = "from_tm"
            decisions.append(decision)
            continue
        if index not in finding_by_index:
            decision["reason"] = "not_alerted"
            decisions.append(decision)
            continue
        raw = candidates[position] if position < len(candidates) else ""
        if not str(raw or "").strip():
            decision["reason"] = "empty_candidate"
            decisions.append(decision)
            continue
        try:
            candidate = str(clean(raw) if clean is not None else raw).strip()
        except Exception:
            decision["reason"] = "candidate_clean_failed"
            decisions.append(decision)
            continue
        formal = formal_by_index[index]
        if candidate == formal:
            decision["status"] = "unchanged"
            decisions.append(decision)
            continue
        source = sources[index] if index < len(sources) else ""
        result = repair_candidate_guard(
            source, formal, candidate,
            finding=finding_by_index[index], is_incomplete=is_incomplete,
            target_lang=target_lang)
        decision["status"] = str(result["status"])
        decision["reason"] = str(result["reason"])
        if result.get("signals"):
            decision["signals"] = dict(result["signals"])
        if result["accepted"]:
            shadow[index] = candidate
            decision["status"] = "accepted"
        elif decision["status"] == "needs_review":
            decision["candidate"] = candidate
        decisions.append(decision)
    return shadow, decisions


def create_overlay(
    formal_targets: Sequence[str],
    shadow_targets: Sequence[str],
    findings: Sequence[Dict[str, Any]],
    source: str,
    sources: Sequence[str] = (),
    finding_segment_ids: Optional[Sequence[int]] = None,
    repair_decisions: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Create a pending repair overlay without mutating the formal target."""
    formal = list(formal_targets)
    shadow = list(shadow_targets)
    finding_records = [dict(item) for item in findings or []]
    segment_ids = list(finding_segment_ids) if finding_segment_ids is not None else [
        item.get("segment_id", item.get("segment_index")) for item in finding_records
    ]
    if len(segment_ids) == len(finding_records):
        for item, segment_id in zip(finding_records, segment_ids):
            item["segment_id"] = segment_id
            item.pop("segment_index", None)
    return {
        "source": source,
        "status": "pending",
        "formal_targets": formal,
        "shadow_targets": shadow,
        "finding_segment_ids": segment_ids,
        "input_sources": list(sources or []),
        "input_findings": finding_records,
        "input_hash": _input_hash({
            "input_sources": list(sources or []),
            "formal_targets": formal,
            "input_findings": finding_records,
            "finding_segment_ids": segment_ids,
        }),
        "candidate_hash": _content_hash(shadow),
        "repair_decisions": [dict(item) for item in repair_decisions or ()],
    }


def evaluate_overlay(
    overlay: Dict[str, Any],
    deterministic_findings: Sequence[Dict[str, Any]],
    blind_findings: Sequence[Dict[str, Any]] = (),
    blind_failed: bool = False,
    review_identity: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Promote only a clean overlay; otherwise keep the formal target intact."""
    severe = lambda finding: finding.get("severity") in ("blocking", "actionable")
    candidate_hash = overlay.get("candidate_hash")
    candidate_matches = candidate_hash == _content_hash(overlay.get("shadow_targets") or [])
    input_matches = not {"input_sources", "input_findings"}.issubset(overlay) \
        or overlay.get("input_hash") == _input_hash(overlay)
    identity_matches = review_identity is None or all(
        review_identity.get(key) == overlay.get(key)
        for key in ("input_hash", "candidate_hash")
    )
    if candidate_hash and not candidate_matches:
        overlay["status"] = "rejected"
        overlay["rejection"] = "candidate_hash_mismatch"
    elif not input_matches:
        overlay["status"] = "rejected"
        overlay["rejection"] = "input_hash_mismatch"
    elif not identity_matches:
        overlay["status"] = "rejected"
        overlay["rejection"] = "blind_review_identity_mismatch"
    elif any(severe(item) for item in deterministic_findings):
        overlay["status"] = "rejected"
        overlay["rejection"] = "deterministic_qa"
    elif blind_failed:
        overlay["status"] = "rejected"
        overlay["rejection"] = "blind_review_failed"
    elif any(severe(item) for item in blind_findings):
        overlay["status"] = "rejected"
        overlay["rejection"] = "blind_review"
    else:
        overlay["status"] = "accepted"
    overlay["deterministic_findings"] = [dict(item) for item in deterministic_findings]
    overlay["blind_findings"] = [dict(item) for item in blind_findings]
    return overlay


def promoted_targets(overlay: Dict[str, Any]) -> List[str]:
    """Return candidate targets only after explicit overlay acceptance."""
    if overlay.get("status") == "accepted":
        return list(overlay.get("shadow_targets") or [])
    return list(overlay.get("formal_targets") or [])
