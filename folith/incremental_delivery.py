"""Incremental delivery validation for single-segment human edits (#821).

A human rewrite changes one target string, but the delivery gate used to
re-run deterministic QA for every segment and then reconcile the whole
findings list.  This module keeps a per-segment result cache in state and only
revalidates segments whose ``(source, target, target_is_json)`` signature
changed.  Document-level dependencies are handled explicitly:

* glossary / target language / source links change → full validation;
* pair count changes → full validation (indices may have shifted);
* source text or scan metadata changes → re-audit source quality;
* an edit that touches a segment recorded by an entity, or a registry/decision
  change, → recompute entity consistency;
* the final delivery path still calls the full validator.

The public entry point returns exactly the report shape of
:func:`folith.engine.delivery_state.validate_delivery_translation_state`; the
equivalence tests compare it to the full result after random edits.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional, Sequence

CACHE_KEY = "delivery_validation_cache"
CACHE_VERSION = 1

_LAST_RUN: Dict[str, Any] = {}


def last_run_stats() -> Dict[str, Any]:
    """Return counters from the most recent incremental validation."""
    return dict(_LAST_RUN)


def _sig(value: Any) -> str:
    text = "" if value is None else str(value)
    return hashlib.blake2b(text.encode("utf-8"), digest_size=8).hexdigest()


def _json_sig(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    return _sig(text)


def _sequence_sig(values: Iterable[Any]) -> str:
    digest = hashlib.blake2b(digest_size=16)
    for value in values:
        digest.update(("" if value is None else str(value)).encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def _pair_signature(pair: Any) -> List[Any]:
    if not isinstance(pair, dict):
        return ["invalid", _sig(repr(pair)), False]
    return [
        _sig(str(pair.get("source") or "")),
        _sig(str(pair.get("target") or "")),
        bool(pair.get("target_is_json")),
    ]


def _glossary_signature(state: Dict[str, Any]) -> str:
    from folith import models

    normalized = models.normalize_glossary(state.get("glossary") or [])
    return _json_sig(normalized)


def _source_links(state: Dict[str, Any]) -> Any:
    return (state.get("extraction_report") or {}).get("source_links") or None


def _context_signature(state: Dict[str, Any], pair_sigs: Sequence[Sequence[Any]]) -> Dict[str, Any]:
    return {
        "version": CACHE_VERSION,
        "target_lang": str(state.get("target_lang") or "简体中文"),
        "glossary": _glossary_signature(state),
        "source_links": _json_sig(_source_links(state)),
        "document_profile": _json_sig(state.get("document_profile")),
        "pair_count": len(pair_sigs),
    }


def _source_quality_context(state: Dict[str, Any], pairs: Sequence[Any]) -> Dict[str, Any]:
    return {
        "filename": str(state.get("filename") or ""),
        "paras": _sequence_sig(state.get("paras") or []),
        "source_paras": _sequence_sig(state.get("source_paras") or []),
        "source_paragraphs": _sequence_sig(state.get("source_paragraphs") or []),
        "source_cleanup": _json_sig(state.get("source_cleanup")),
        "segmentation": _json_sig(state.get("segmentation")),
        "semantic_source": _json_sig(
            (state.get("extraction_report") or {}).get("semantic_source")),
        "confirmations": _json_sig(state.get("source_quality_confirmations")),
        "quality_bypass": bool(state.get("quality_bypass")),
        "uids": _sequence_sig(
            pair.get("segment_uid") if isinstance(pair, dict) else None
            for pair in pairs),
        "sources": _sequence_sig(
            pair.get("source") if isinstance(pair, dict) else None
            for pair in pairs),
    }


def _entity_context(state: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "registry": _json_sig(state.get("entity_registry") or []),
        "decisions": _json_sig(state.get("concept_decisions")),
    }


def _segment_result(
    index: int,
    pair: Dict[str, Any],
    glossary: Sequence[Dict[str, Any]],
    target_lang: str,
    source_links: Any,
    document_profile: Any = None,
) -> Dict[str, Any]:
    from folith import translation_target

    source = pair.get("source")
    target = pair.get("target")
    target_report = translation_target.validate_translation_target(
        source, target, segment_index=index,
        allow_json=bool(pair.get("target_is_json")), allow_empty=True,
    )
    from folith.engine._link import core as _c
    qa_findings = _c.check_translation_batch(
        [str(source or "")], [str(target or "")], glossary or [], target_lang,
        source_links=source_links, document_profile=document_profile,
    )
    if not str(target or "").strip():
        # Mirrors validate_translation_pairs(..., allow_empty=True): an empty
        # target is a notice, not a blocking completeness finding.
        for finding in qa_findings:
            if isinstance(finding, dict) and finding.get("category") == "completeness":
                finding["severity"] = "actionable"
    for finding in qa_findings:
        if isinstance(finding, dict):
            finding["segment_index"] = index
            finding["segment_id"] = index
    return {
        "issues": list(target_report.get("issues") or []),
        "qa": list(qa_findings),
    }


def _segments_report(segments: Sequence[Dict[str, Any]], count: int) -> Dict[str, Any]:
    issues: List[Dict[str, Any]] = []
    qa_findings: List[Dict[str, Any]] = []
    for segment in segments:
        issues.extend(segment.get("issues") or [])
        qa_findings.extend(segment.get("qa") or [])
    return {
        "ok": not any(issue.get("severity") == "blocking" for issue in issues),
        "blocking": any(issue.get("severity") == "blocking" for issue in issues),
        "issues": issues,
        "checked_pairs": count,
        "qa_findings": qa_findings,
        "blocking_findings": [
            finding for finding in qa_findings
            if finding.get("severity") == "blocking"
        ],
    }


def _build_full_cache(
    state: Dict[str, Any],
    pairs: Sequence[Any],
    pair_sigs: Sequence[Sequence[Any]],
    report: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Split a full report into per-segment cache rows (None if not splittable)."""
    issues_by_index: Dict[int, List[Dict[str, Any]]] = {}
    for issue in report.get("issues") or []:
        if not isinstance(issue, dict) or issue.get("code") == "invalid_pair":
            return None
        index = issue.get("segment_index")
        if not isinstance(index, int) or isinstance(index, bool):
            # Document-level issues (pair count / missing source pages) are
            # re-added by the final validator on every pass.
            continue
        issues_by_index.setdefault(index, []).append(issue)
    qa_by_index: Dict[int, List[Dict[str, Any]]] = {}
    for finding in report.get("qa_findings") or []:
        index = finding.get("segment_index")
        if not isinstance(index, int) or isinstance(index, bool):
            return None
        qa_by_index.setdefault(index, []).append(finding)
    if len(pair_sigs) != len(pairs):
        return None
    segments = [
        {
            "sig": list(pair_sigs[index]),
            "issues": issues_by_index.get(index, []),
            "qa": qa_by_index.get(index, []),
        }
        for index in range(len(pairs))
    ]
    return {
        "version": CACHE_VERSION,
        "context": _context_signature(state, pair_sigs),
        "segments": segments,
        "source_context": _source_quality_context(state, pairs),
        "source_quality_gate": report.get("source_quality_gate") or {},
        "entity_context": _entity_context(state),
        "entity_findings": list(report.get("entity_findings") or []),
    }


def _full_report(state: Dict[str, Any]) -> Dict[str, Any]:
    from folith.engine import delivery_state

    return delivery_state.validate_delivery_translation_state(state)


def _entity_involvement(
    state: Dict[str, Any], changed_indexes: Iterable[int],
) -> bool:
    """Whether a changed index can affect any entity-consistency finding.

    ``consistency.current_occurrences`` only reads recorded indexes
    (occurrences / observation segment_ids / first_seen_segment), or scans the
    whole document for a record with no recorded index.  Therefore an edit
    outside those indexes cannot change entity findings.
    """
    changed = {int(index) for index in changed_indexes}
    if not changed:
        return False
    for record in state.get("entity_registry") or []:
        if not isinstance(record, dict):
            continue
        recorded = set()
        for index in record.get("occurrences") or []:
            if isinstance(index, int) and not isinstance(index, bool):
                recorded.add(index)
        for observation in record.get("observations") or []:
            if isinstance(observation, dict):
                for key in ("segment_id", "segment_index"):
                    index = observation.get(key)
                    if isinstance(index, int) and not isinstance(index, bool):
                        recorded.add(index)
        first = record.get("first_seen_segment")
        if isinstance(first, int) and not isinstance(first, bool):
            recorded.add(first)
        if not recorded or changed & recorded:
            return True
    return False


def _cache_usable(
    cache: Any,
    context: Dict[str, Any],
    pair_sigs: Sequence[Sequence[Any]],
) -> bool:
    if not isinstance(cache, dict):
        return False
    if cache.get("version") != CACHE_VERSION:
        return False
    if cache.get("context") != context:
        return False
    segments = cache.get("segments")
    if not isinstance(segments, list) or len(segments) != len(pair_sigs):
        return False
    for index, row in enumerate(segments):
        if not isinstance(row, dict):
            return False
        if not isinstance(row.get("issues"), list) or not isinstance(row.get("qa"), list):
            return False
        if not isinstance(row.get("sig"), list) or len(row["sig"]) != 3:
            return False
    return True


def validate_delivery_translation_state_incremental(
    state: Dict[str, Any], indexes: Optional[Iterable[int]] = None,
) -> Dict[str, Any]:
    """Validate after a working-text edit, reusing unchanged segment results.

    ``indexes`` documents which edits triggered the pass, but correctness does
    not depend on it: every changed pair signature is revalidated.  A cache
    that cannot be trusted falls back to the full gate.
    """
    global _LAST_RUN
    from folith.engine import delivery_state

    state = state if isinstance(state, dict) else {}
    pairs = state.get("pairs") or []
    pair_sigs = [_pair_signature(pair) for pair in pairs]
    context = _context_signature(state, pair_sigs)
    cache = state.get(CACHE_KEY)

    if (not isinstance(cache, dict)
            or cache.get("version") != CACHE_VERSION
            or cache.get("context") != context
            or any(row[0] == "invalid" for row in pair_sigs)
            or not _cache_usable(cache, context, pair_sigs)
            or len(cache.get("segments") or []) != len(pairs)):
        report = _full_report(state)
        built = _build_full_cache(state, pairs, pair_sigs, report)
        if built is not None:
            state[CACHE_KEY] = built
        _LAST_RUN = {
            "cache_hit": False, "full_fallback": True,
            "segments_revalidated": len(pairs), "segments_reused": 0,
            "entity_recomputed": True, "source_quality_recomputed": True,
        }
        return report

    previous = cache["segments"]
    changed: List[int] = []
    for index, row in enumerate(previous):
        if row.get("sig") != pair_sigs[index]:
            changed.append(index)
    if not changed:
        # Nothing textual changed: reuse the whole cached report but still
        # rebuild the final shape (cheap and keeps status/issues current).
        _LAST_RUN = {
            "cache_hit": True, "full_fallback": False,
            "segments_revalidated": 0, "segments_reused": len(pairs),
            "entity_recomputed": False, "source_quality_recomputed": False,
        }
        return delivery_state.validate_delivery_translation_state(
            state,
            pairs_report=_segments_report(previous, len(pairs)),
            source_quality_gate=cache.get("source_quality_gate") or {},
            entity_findings=cache.get("entity_findings") or [],
        )

    glossary = state.get("glossary") or []
    target_lang = str(state.get("target_lang") or "简体中文")
    source_links = _source_links(state)
    document_profile = state.get("document_profile")
    segments = [dict(row) for row in previous]
    for index in changed:
        segments[index] = {
            "sig": list(pair_sigs[index]),
            **_segment_result(index, pairs[index], glossary, target_lang,
                              source_links, document_profile),
        }

    source_context = _source_quality_context(state, pairs)
    source_quality_gate = cache.get("source_quality_gate") or {}
    source_quality_recomputed = source_context != cache.get("source_context")
    if source_quality_recomputed:
        # Source text / scan metadata changed: the source audit is document-wide
        # by nature.  This is the same call the full gate makes.
        from folith.engine._link import core as _c
        source_quality_gate = _c._audit_source_quality_for_state(state)
        source_quality_recomputed = True

    entity_context = _entity_context(state)
    entity_findings = list(cache.get("entity_findings") or [])
    entity_recomputed = entity_context != cache.get("entity_context")
    if not entity_recomputed and _entity_involvement(state, changed):
        entity_recomputed = True
    if entity_recomputed:
        from folith.entity_registry import EntityRegistry
        entity_findings = EntityRegistry(
            state.get("entity_registry") or []
        ).consistency_findings(pairs, state.get("concept_decisions"))

    report = delivery_state.validate_delivery_translation_state(
        state,
        pairs_report=_segments_report(segments, len(pairs)),
        source_quality_gate=source_quality_gate,
        entity_findings=entity_findings,
    )
    state[CACHE_KEY] = {
        "version": CACHE_VERSION,
        "context": context,
        "segments": segments,
        "source_context": source_context,
        "source_quality_gate": source_quality_gate,
        "entity_context": entity_context,
        "entity_findings": entity_findings,
    }
    _LAST_RUN = {
        "cache_hit": True,
        "full_fallback": False,
        "segments_revalidated": len(changed),
        "segments_reused": len(pairs) - len(changed),
        "entity_recomputed": entity_recomputed,
        "source_quality_recomputed": source_quality_recomputed,
        "changed_indexes": changed,
    }
    return report
