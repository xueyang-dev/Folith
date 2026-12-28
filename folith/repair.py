"""Formal-target / shadow-target repair lifecycle."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence

from . import copy_through, list_markers, script_leak


_DIGITS_RE = re.compile(r"[0-9]+")


def _foreign_words(text: str, non_latin: bool = True) -> Counter:
    counts, run = Counter(), ""
    for char in str(text or "") + " ":
        script = script_leak.script_of(char) if char.isalpha() else None
        if script is not None and (script != "latin") == non_latin:
            run += char
        elif run:
            counts[run] += 1
            run = ""
    return counts


def content_loss(formal: str, candidate: str, target_lang: Any) -> bool:
    """Whether candidate drops any Latin/foreign word or Arabic digit from formal."""
    latin_target = script_leak.allowed_scripts(
        str(target_lang or "")) == frozenset({"latin"})
    formal, candidate = (unicodedata.normalize("NFC", str(value or ""))
                         for value in (formal, candidate))
    before = _foreign_words(formal, latin_target) + Counter(_DIGITS_RE.findall(formal))
    after = _foreign_words(candidate, latin_target) + Counter(_DIGITS_RE.findall(candidate))
    return any(after[token] < count for token, count in before.items())


def _without_invented_marker(source: str, formal: str, target_lang: Any) -> str:
    """Drop one leading "3." the source never had: removing it loses no content."""
    text = str(formal or "").lstrip()
    for marker in list_markers.added_markers(source, formal, str(target_lang or ""))[:1]:
        if marker and text.startswith(marker):
            return text[len(marker):]
    return formal


def adoptable_repaired(source, formal, candidate, target_lang, is_incomplete, glossary_entries=()):
    from . import batch_alignment
    if (batch_alignment.is_abnormal_expansion(source, formal, str(target_lang or ""))
            and not batch_alignment.is_abnormal_expansion(source, candidate, str(target_lang or ""))):
        return True
    formal = _without_invented_marker(source, formal, target_lang)
    return (not content_loss(formal, candidate, target_lang)
            or is_incomplete(source, formal)
            or copy_through.is_copy_through_pair(
                {"source": source, "target": formal}, str(target_lang or ""), glossary_entries=glossary_entries))


def apply_repair_candidates(formal_targets, candidates, applied_indexes, pairs, *,
                            findings, sources, is_incomplete, normalise, target_lang,
                            glossary_entries=()):
    """Adopt only alerted, content-preserving candidates; keep blocked text for review."""
    shadow = list(formal_targets)
    hit = {
        item.get("segment_index", item.get("segment_id"))
        for item in findings or [] if isinstance(item, dict)
    }
    decisions = []
    for position, index in enumerate(applied_indexes):
        decision = {"segment_index": index, "status": "rejected", "reason": ""}
        if not 0 <= index < len(shadow):
            continue
        pair = pairs[index] if index < len(pairs) else {}
        raw = candidates[position] if position < len(candidates) else ""
        source = sources[index] if index < len(sources) else ""
        formal = str(formal_targets[index] or "")
        candidate = normalise(str(raw), source) if str(raw or "").strip() else ""
        if pair.get("from_tm"):
            decision["reason"] = "from_tm"
        elif index not in hit:
            decision["reason"] = "not_alerted"
        elif not candidate:
            decision["reason"] = "empty_candidate"
        elif candidate == formal:
            decision["status"] = "unchanged"
        elif is_incomplete(source, candidate) and not is_incomplete(source, formal):
            decision["reason"] = "incomplete_translation"
        else:
            from . import batch_alignment
            if (batch_alignment.control_tag_leaked(source, candidate)
                    or (batch_alignment.is_abnormal_expansion(source, candidate, str(target_lang or ""))
                        and not batch_alignment.is_abnormal_expansion(source, formal, str(target_lang or "")))):
                decision["reason"] = "alignment_regression"
            elif not adoptable_repaired(source, formal, candidate, target_lang,
                                        is_incomplete, glossary_entries):
                decision.update(status="needs_review", reason="content_loss",
                                candidate=candidate)
                shadow[index] = candidate
            else:
                decision["status"] = "accepted"
                shadow[index] = candidate
        decisions.append(decision)
    return shadow, decisions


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


def create_overlay(
    formal_targets: Sequence[str],
    shadow_targets: Sequence[str],
    findings: Sequence[Dict[str, Any]],
    source: str,
    sources: Sequence[str] = (),
    finding_segment_ids: Optional[Sequence[int]] = None,
    repair_decisions: Optional[Sequence[Dict[str, Any]]] = None,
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
    *, groups=(), offset=0,
) -> Dict[str, Any]:
    """Check the whole request before accepting independent sentence groups."""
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
    elif blind_failed:
        overlay["status"] = "rejected"
        overlay["rejection"] = "blind_review_failed"
    elif any(severe(item) for item in (*deterministic_findings, *blind_findings)):
        reason = ("deterministic_qa" if any(map(severe, deterministic_findings))
                  else "blind_review")
        overlay.update(status="rejected", rejection=reason)
        # Localize only after request-wide integrity checks pass.
        ids = {f.get("segment_id") for f in (*deterministic_findings, *blind_findings)
               if severe(f)}
        known = {offset + i for group in groups for i in group}
        if ids <= known:
            blocked = {i for group in groups if any(offset + j in ids for j in group)
                       for i in group}
            for d in overlay["repair_decisions"]:
                if d["segment_index"] in blocked and d["status"] == "accepted":
                    d.update(status="rejected", reason=reason)
            if any(d["status"] == "accepted" for d in overlay["repair_decisions"]):
                overlay.pop("rejection")
                overlay.update(status="needs_review", reason=reason)
    else:
        overlay["status"] = "accepted"
    if any(item.get("status") == "needs_review"
           for item in overlay.get("repair_decisions") or ()
           if isinstance(item, dict)):
        overlay.update(status="needs_review", reason="content_loss")
    overlay["deterministic_findings"] = [dict(item) for item in deterministic_findings]
    overlay["blind_findings"] = [dict(item) for item in blind_findings]
    return overlay


def promoted_targets(overlay: Dict[str, Any]) -> List[str]:
    """Return candidate targets only after explicit overlay acceptance."""
    if overlay.get("status") == "accepted":
        return list(overlay.get("shadow_targets") or [])
    formal = list(overlay.get("formal_targets") or []); shadow = list(overlay.get("shadow_targets") or [])
    accepted = {item.get("segment_index") for item in overlay.get("repair_decisions") or [] if isinstance(item, dict) and item.get("status") == "accepted"}
    if overlay.get("status") == "needs_review" and not overlay.get("rejection") and len(formal) == len(shadow):
        return [shadow[i] if i in accepted else formal[i] for i in range(len(formal))]
    return formal


def blind_followups(overlays, pairs, offset, existing):
    """Surface evidence without granting a candidate a formal review receipt."""
    def issue_key(f):
        return (f.get("segment_id"), f.get("reason") or f.get("summary"),
                str(f.get("source_span") or ""), str(f.get("target_span") or ""))

    seen = {issue_key(f) for f in existing}
    for overlay in overlays:
        if overlay.get("rejection") in {
                "candidate_hash_mismatch", "input_hash_mismatch",
                "blind_review_identity_mismatch", "blind_review_failed"}:
            continue
        for finding in overlay.get("blind_findings", ()):
            sid = finding.get("segment_id")
            if not isinstance(sid, int) or not 0 <= sid - offset < len(pairs):
                continue
            key = issue_key(finding)
            if key in seen or finding.get("severity") not in ("blocking", "actionable"):
                continue
            idx = sid - offset if overlay["source"] == "deterministic" else 0
            candidate = overlay["shadow_targets"][idx]
            target = pairs[sid - offset]["target"]
            row = dict(finding, type="blind_followup", segment_index=sid,
                       detector="Blind review", reviewed_target=candidate)
            if row.get("finding_id"):
                row["finding_id"] = "blind-" + row["finding_id"]
            if candidate != target and isinstance(finding.get("target_span"), str) and (
                    finding["target_span"] in candidate and finding["target_span"] not in target):
                # The specific offending text only exists in the discarded
                # candidate. The original evidence stays in repair_overlays.
                continue
            if candidate != target:
                # A rejected rewrite cannot provide an applicable edit or
                # block the retained draft on its own.
                suggestion = row.pop("suggested_target", None)
                if suggestion:
                    row["recommendation"] = f"候选稿中的建议（需核对）：{suggestion}"
                row["target_span"] = ""
                row.update(severity="informational", requires_human_confirmation=False,
                           summary="候选译文已退回，请核对当前稿",
                           reason="候选译文已退回，请核对当前稿。" + str(finding.get("reason") or ""))
            seen.add(key)
            yield row
