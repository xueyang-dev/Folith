"""Incremental delivery validation for single-segment human edits (#821).

A human rewrite changes one target string, but the delivery gate used to
re-run deterministic QA for every segment and then reconcile the whole
findings list.  This module keeps a per-segment result cache and only
revalidates segments whose ``(source, target, target_is_json)`` signature
changed.  Document-level dependencies are handled explicitly:

* glossary / target language / source links / document profile change → full;
* pair count changes → full (indices may have shifted);
* source text, scan/cleanup metadata, document-IR geometry or source-quality
  confirmations change → re-audit source quality;
* an edit that touches a segment recorded by an entity, or a registry/decision
  change, → recompute entity consistency;
* the final delivery path still calls the full validator.

The cache is **not** stored in state.json.  State keeps only a small reference
(``version``/``ref``/``fingerprint``/``size``); the payload lives in a
same-directory sidecar written atomically, or in memory when no job directory
is available.  Task-list/state loading never reads the sidecar.  A missing,
oversized, malformed or nested-corrupt payload is discarded and the full gate
runs; cache use never raises into the save path.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import tempfile
import time
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from folith import concept_cards

CACHE_KEY = "delivery_validation_cache"
CACHE_VERSION = 2
CACHE_FILENAME = ".delivery-validation-cache.json"
#: A 10k-segment cache measured 15.8 MB; 24 MiB leaves headroom while making
#: 100k-segment books fall back to the full gate instead of carrying >100 MB.
MAX_CACHE_BYTES = 24 * 1024 * 1024
_MEMORY_CACHE: Dict[str, Dict[str, Any]] = {}
_MEMORY_CACHE_LIMIT = 32
#: Small in-process read-through cache for the derived per-job sidecar.  The
#: sidecar remains the only durable copy; entries are keyed by the file stat
#: signature so external rewrites/deletes are noticed immediately.
_SIDECAR_MEMORY_CACHE: Dict[str, tuple[tuple[int, int, int], Dict[str, Any]]] = {}
_SIDECAR_MEMORY_LIMIT = 8

_LAST_RUN: Dict[str, Any] = {}


def last_run_stats() -> Dict[str, Any]:
    """Return counters from the most recent incremental validation."""
    return dict(_LAST_RUN)


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------

@lru_cache(maxsize=16384)
def _sig_text(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=8).hexdigest()


def _sig(value: Any) -> str:
    return _sig_text("" if value is None else str(value))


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


def _tabular_context(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    tab = state.get("tabular")
    if not isinstance(tab, Mapping):
        return None
    return {
        "format": str(tab.get("format") or ""),
        "retranslate_existing": bool(tab.get("retranslate_existing", False)),
        "unit_ids": list(tab.get("unit_ids") or []),
    }


def _pair_signature(pair: Any, *, tabular: bool = False) -> List[Any]:
    if not isinstance(pair, dict):
        return ["invalid", _sig(repr(pair)), False]
    from folith.tabular.pipeline import is_tabular_locked_pair  # noqa: PLC0415

    target_str = str(pair.get("target") or "")
    if tabular or is_tabular_locked_pair(pair):
        ext = pair.get("external_segment")
        ext_id = str(ext.get("external_id") or "") if isinstance(ext, Mapping) else ""
        has_init = "initial_target" in pair
        init_tgt = str(pair.get("initial_target") or "") if has_init else ""
        target_sig = _sig(
            f"{target_str}\x00{int(bool(pair.get('readonly')))}"
            f"\x00{int(bool(pair.get('excluded')))}"
            f"\x00{str(pair.get('target_provenance') or '')}"
            f"\x00{int(bool(pair.get('human_edited')))}"
            f"\x00{int(has_init)}\x00{init_tgt}\x00{ext_id}"
        )
    else:
        target_sig = _sig(target_str)
    return [
        _sig(str(pair.get("source") or "")),
        target_sig,
        bool(pair.get("target_is_json")),
    ]


def _glossary_signature(state: Dict[str, Any]) -> str:
    from folith import models

    normalized = models.normalize_glossary(state.get("glossary") or [])
    return _json_sig(normalized)


def _source_links(state: Dict[str, Any]) -> Any:
    return (state.get("extraction_report") or {}).get("source_links") or None


#: Every module that can change a cached deterministic finding must be listed
#: here.  ``_rules_fingerprint`` hashes the file bytes, so an upgrade invalidates
#: old caches without a manual CACHE_VERSION bump.  The test asserts the modules
#: named by the review stay registered; add new rule modules here.
VALIDATION_RULE_MODULES = (
    "folith.source_quality",
    "folith.engine.source_quality",
    "folith.engine.glossary_checks",
    "folith.engine.quality_tuning",
    "folith.translation_target",
    "folith.entity_registry",
    "folith.consistency",
    "folith.zh_literary_qa",
    "folith.terminology",
    "folith.list_markers",
    "folith.script_leak",
    "folith.engine.delivery_state",
    "folith.delivery",
    "folith.tabular.export",
    "folith.tabular.protect",
    "folith.tabular.pipeline",
)


@lru_cache(maxsize=1)
def _rules_fingerprint() -> str:
    """Fingerprint the deterministic rule modules that produce cached results.

    Includes the explicit source-quality version plus the bytes of the QA /
    target / entity rule modules, so a code upgrade invalidates old caches even
    if a maintainer forgets to bump :data:`CACHE_VERSION`.
    """
    modules = VALIDATION_RULE_MODULES
    parts = [f"cache={CACHE_VERSION}"]
    try:
        from folith import source_quality as _source_quality
        parts.append(f"source-quality-version={_source_quality.VERSION}")
    except Exception:  # pragma: no cover - defensive import fallback
        parts.append("source-quality-version=unknown")
    for name in modules:
        digest = "missing"
        try:
            module = importlib.import_module(name)
            path = getattr(module, "__file__", None)
            if path and os.path.isfile(path):
                with open(path, "rb") as handle:
                    digest = hashlib.blake2b(
                        handle.read(), digest_size=8).hexdigest()
        except Exception:  # pragma: no cover - frozen/partial installs
            digest = "unreadable"
        parts.append(f"{name}:{digest}")
    return hashlib.blake2b(
        "|".join(parts).encode("utf-8"), digest_size=16).hexdigest()


def _concept_signature(raw: Any) -> str:
    # Normalized first: a state that was never loaded and one that carries the
    # empty defaults must share a fingerprint.
    decisions = concept_cards.normalize_concept_decisions(raw)
    return _json_sig([decisions["disabled"], decisions["cards"]])


def _context_signature(state: Dict[str, Any], pair_sigs: Sequence[Sequence[Any]]) -> Dict[str, Any]:
    ctx: Dict[str, Any] = {
        "version": CACHE_VERSION,
        "rules": _rules_fingerprint(),
        "target_lang": str(state.get("target_lang") or "简体中文"),
        "glossary": _glossary_signature(state),
        "source_links": _json_sig(_source_links(state)),
        "document_profile": _json_sig(state.get("document_profile")),
        # keep_variants and segment exceptions change per-segment verdicts.
        "concepts": _concept_signature(state.get("concept_decisions")),
        "pair_count": len(pair_sigs),
    }
    tab_ctx = _tabular_context(state)
    if tab_ctx is not None:
        ctx["tabular"] = _json_sig({
            "format": tab_ctx["format"],
            "retranslate_existing": tab_ctx["retranslate_existing"],
            "unit_ids": _sequence_sig(tab_ctx["unit_ids"]),
        })
    return ctx


def _cache_fingerprint(context: Dict[str, Any]) -> str:
    return _sig(json.dumps(context, ensure_ascii=False, sort_keys=True))


def _source_quality_context(state: Dict[str, Any], pairs: Sequence[Any]) -> Dict[str, Any]:
    extraction = state.get("extraction_report") or {}
    return {
        "filename": str(state.get("filename") or ""),
        "paras": _sequence_sig(state.get("paras") or []),
        "source_paras": _sequence_sig(state.get("source_paras") or []),
        "source_paragraphs": _sequence_sig(state.get("source_paragraphs") or []),
        "source_cleanup": _json_sig(state.get("source_cleanup")),
        "segmentation": _json_sig(state.get("segmentation")),
        "semantic_source": _json_sig(extraction.get("semantic_source")),
        # Admissions read block text/bbox and derive the body column from the
        # whole IR; a geometry-only edit must re-audit even when text is same.
        "document_ir": _json_sig(extraction.get("document_ir")),
        "confirmations": _json_sig(state.get("source_quality_confirmations")),
        "quality_bypass": bool(state.get("quality_bypass")),
        "segment_source_spans": _json_sig(state.get("segment_source_spans")),
        "pair_spans": _json_sig([
            pair.get("source_spans") if isinstance(pair, dict) else None
            for pair in pairs
        ]),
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


# ---------------------------------------------------------------------------
# Per-segment validation
# ---------------------------------------------------------------------------

def _segment_result(
    index: int,
    pair: Dict[str, Any],
    glossary: Sequence[Dict[str, Any]],
    target_lang: str,
    source_links: Any,
    document_profile: Any = None,
    concept_decisions: Any = None,
    tabular_ctx: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    from folith import translation_target
    from folith.tabular.pipeline import is_tabular_locked_pair  # noqa: PLC0415

    source = pair.get("source")
    target = pair.get("target")
    locked_empty = is_tabular_locked_pair(pair) and not str(target or "").strip()
    if locked_empty:
        issues: List[Dict[str, Any]] = []
    else:
        target_report = translation_target.validate_translation_target(
            source, target, segment_index=index,
            allow_json=bool(pair.get("target_is_json")), allow_empty=False,
        )
        issues = list(target_report.get("issues") or [])
    from folith.engine._link import core as _c
    qa_findings = _c.check_translation_batch(
        [str(source or "")], [str(target or "")], glossary or [], target_lang,
        source_links=source_links, document_profile=document_profile,
        concept_decisions=concept_decisions,
    )
    for finding in qa_findings:
        if isinstance(finding, dict):
            finding["segment_index"] = index
            finding["segment_id"] = index
    if tabular_ctx is not None:
        from folith.tabular import export as _tabular_export  # noqa: PLC0415

        qa_findings = _tabular_export.apply_tabular_segment_qa(
            index,
            pair,
            qa_findings,
            fmt=str(tabular_ctx.get("format") or ""),
            unit_ids=tabular_ctx.get("unit_ids") or (),
            retranslate_existing=bool(tabular_ctx.get("retranslate_existing", False)),
        )
    elif locked_empty:
        qa_findings = [
            f for f in qa_findings
            if not (isinstance(f, dict) and f.get("category") == "completeness")
        ]
    result: Dict[str, Any] = {
        "issues": issues,
        "qa": list(qa_findings),
    }
    if locked_empty:
        result["locked_empty"] = True
    return result


def _segment_results_batch(
    indexes: Sequence[int],
    pairs: Sequence[Dict[str, Any]],
    glossary: Sequence[Dict[str, Any]],
    target_lang: str,
    source_links: Any,
    document_profile: Any,
    concept_decisions: Any,
    tabular_ctx: Optional[Mapping[str, Any]] = None,
) -> Dict[int, Dict[str, Any]]:
    """Validate several changed segments with one batched deterministic call.

    ``check_translation_batch`` already loops over batch items internally and
    derives the glossary view once per call; calling it once per changed row
    redoes that setup N times.  Index-dependent contexts (document profile /
    concept section resolution / source links) keep the per-segment path; the
    pure text checks only need findings remapped back to their global indexes.
    Only used when the index-dependent contexts are empty.
    """
    from folith import translation_target
    from folith.engine._link import core as _c
    from folith.tabular.pipeline import is_tabular_locked_pair  # noqa: PLC0415

    ordered = [int(index) for index in indexes]
    sources = [str((pairs[index] or {}).get("source") or "")
               for index in ordered]
    targets = [str((pairs[index] or {}).get("target") or "")
               for index in ordered]
    all_findings = _c.check_translation_batch(
        sources, targets, glossary or [], target_lang,
        source_links=source_links, document_profile=document_profile,
        concept_decisions=concept_decisions,
    )
    qa_by_actual: Dict[int, List[Dict[str, Any]]] = {
        index: [] for index in ordered}
    for finding in all_findings or ():
        if not isinstance(finding, Mapping):
            continue
        item = dict(finding)
        local = item.get("segment_index")
        if local is None:
            local = item.get("segment_id", 0)
        try:
            local_index = int(local)
        except (TypeError, ValueError):
            local_index = 0
        if 0 <= local_index < len(ordered):
            actual = ordered[local_index]
            item["segment_index"] = actual
            item["segment_id"] = actual
            qa_by_actual[actual].append(item)
    tab_export = None
    if tabular_ctx is not None:
        from folith.tabular import export as tab_export  # noqa: PLC0415

    output: Dict[int, Dict[str, Any]] = {}
    for position, index in enumerate(ordered):
        pair = pairs[index] or {}
        locked_empty = is_tabular_locked_pair(pair) and not str(pair.get("target") or "").strip()
        if locked_empty:
            issues: List[Dict[str, Any]] = []
        else:
            report = translation_target.validate_translation_target(
                pair.get("source"), pair.get("target"), segment_index=index,
                allow_json=bool(pair.get("target_is_json")), allow_empty=False,
            )
            issues = list(report.get("issues") or [])
        seg_qa = qa_by_actual.get(index, [])
        if tab_export is not None and tabular_ctx is not None:
            seg_qa = tab_export.apply_tabular_segment_qa(
                index,
                pair,
                seg_qa,
                fmt=str(tabular_ctx.get("format") or ""),
                unit_ids=tabular_ctx.get("unit_ids") or (),
                retranslate_existing=bool(tabular_ctx.get("retranslate_existing", False)),
            )
        elif locked_empty:
            seg_qa = [
                f for f in seg_qa
                if not (isinstance(f, dict) and f.get("category") == "completeness")
            ]
        row: Dict[str, Any] = {
            "issues": issues,
            "qa": seg_qa,
        }
        if locked_empty:
            row["locked_empty"] = True
        output[index] = row
    return output


def _segments_report(segments: Sequence[Dict[str, Any]], count: int) -> Dict[str, Any]:
    issues: List[Dict[str, Any]] = []
    qa_findings: List[Dict[str, Any]] = []
    locked_empty_count = 0
    for segment in segments:
        issues.extend(segment.get("issues") or [])
        qa_findings.extend(segment.get("qa") or [])
        if segment.get("locked_empty"):
            locked_empty_count += 1
    result: Dict[str, Any] = {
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
    if locked_empty_count:
        result["locked_empty_count"] = locked_empty_count
    return result


def _build_full_cache(
    state: Dict[str, Any],
    pairs: Sequence[Any],
    pair_sigs: Sequence[Sequence[Any]],
    report: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Split a full report into per-segment cache rows (None if not splittable)."""
    from folith.tabular.pipeline import is_tabular_locked_pair  # noqa: PLC0415

    issues_by_index: Dict[int, List[Dict[str, Any]]] = {}
    for issue in report.get("issues") or []:
        if not isinstance(issue, dict) or issue.get("code") == "invalid_pair":
            return None
        index = issue.get("segment_index")
        if not isinstance(index, int) or isinstance(index, bool):
            # Document-level issues are re-added by the final validator.
            continue
        issues_by_index.setdefault(index, []).append(issue)
    qa_by_index: Dict[int, List[Dict[str, Any]]] = {}
    for finding in report.get("qa_findings") or []:
        if not isinstance(finding, dict):
            return None
        index = finding.get("segment_index")
        if not isinstance(index, int) or isinstance(index, bool):
            return None
        qa_by_index.setdefault(index, []).append(finding)
    if len(pair_sigs) != len(pairs):
        return None
    segments: List[Dict[str, Any]] = []
    for index in range(len(pairs)):
        row: Dict[str, Any] = {
            "sig": list(pair_sigs[index]),
            "issues": issues_by_index.get(index, []),
            "qa": qa_by_index.get(index, []),
        }
        pair = pairs[index]
        if isinstance(pair, dict) and is_tabular_locked_pair(pair) and not str(pair.get("target") or "").strip():
            row["locked_empty"] = True
        segments.append(row)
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


# ---------------------------------------------------------------------------
# Sidecar persistence (state keeps only a reference/fingerprint)
# ---------------------------------------------------------------------------

def cache_path(job_id: str):
    """Return the sidecar path for *job_id* (used by the benchmark/tests)."""
    from folith.engine._link import core as _c

    return _c.job_dir(job_id) / CACHE_FILENAME


def _drop_cache(state: Dict[str, Any], job_id: Optional[str]) -> None:
    ref = state.pop(CACHE_KEY, None)
    token = ref.get("ref") if isinstance(ref, dict) else None
    if isinstance(token, str):
        _MEMORY_CACHE.pop(token, None)
    if job_id:
        _SIDECAR_MEMORY_CACHE.pop(str(job_id), None)
        try:
            cache_path(job_id).unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - job dir may be gone
            pass


def _read_cache_payload(state: Dict[str, Any], job_id: Optional[str]) -> Optional[Dict[str, Any]]:
    ref = state.get(CACHE_KEY)
    if not isinstance(ref, dict) or "segments" in ref:
        return None
    if ref.get("version") != CACHE_VERSION:
        return None
    token = ref.get("ref")
    if not isinstance(token, str) or not token:
        return None
    if job_id:
        return _read_sidecar_payload(job_id)
    return _MEMORY_CACHE.get(token)


def _read_sidecar_payload(job_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Read the derived sidecar without requiring an in-state reference (#1009).

    A background warm-up writes the sidecar before the next save has had a
    chance to persist the small reference in state.json; a save can still use
    that cache because :func:`_cache_usable` re-checks the context and every
    segment signature against the state being validated.
    """
    if not job_id:
        return None
    try:
        path = cache_path(job_id)
    except Exception:  # noqa: BLE001 - no job dir => no sidecar
        return None
    try:
        stat = path.stat()
        token = (int(getattr(stat, "st_ino", 0)),
                 int(stat.st_mtime_ns), int(stat.st_size))
        cached = _SIDECAR_MEMORY_CACHE.get(str(job_id))
        if cached is not None and cached[0] == token:
            return cached[1]
        if stat.st_size > MAX_CACHE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        _SIDECAR_MEMORY_CACHE.pop(str(job_id), None)
        return None
    if len(raw) > MAX_CACHE_BYTES:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    _SIDECAR_MEMORY_CACHE[str(job_id)] = (token, data)
    while len(_SIDECAR_MEMORY_CACHE) > _SIDECAR_MEMORY_LIMIT:
        _SIDECAR_MEMORY_CACHE.pop(next(iter(_SIDECAR_MEMORY_CACHE)))
    return data


def _write_cache(state: Dict[str, Any], cache: Dict[str, Any],
                 job_id: Optional[str]) -> bool:
    try:
        payload = json.dumps(
            cache, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError):
        _drop_cache(state, job_id)
        return False
    if len(payload) > MAX_CACHE_BYTES:
        _drop_cache(state, job_id)
        return False
    if job_id:
        try:
            path = cache_path(job_id)
        except Exception:  # noqa: BLE001 - no job dir => no sidecar
            _drop_cache(state, None)
            return False
        if not path.parent.is_dir():
            # Preview on a deleted/never-persisted task is read-only: never
            # recreate its directory just to spill a derived cache.
            _drop_cache(state, None)
            return False
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(
                prefix=CACHE_FILENAME + ".", suffix=".tmp", dir=str(path.parent))
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
            os.replace(tmp, path)
            tmp = None
            try:
                stat = path.stat()
                file_token = (int(getattr(stat, "st_ino", 0)),
                              int(stat.st_mtime_ns), int(stat.st_size))
                _SIDECAR_MEMORY_CACHE[str(job_id)] = (file_token, cache)
                while len(_SIDECAR_MEMORY_CACHE) > _SIDECAR_MEMORY_LIMIT:
                    _SIDECAR_MEMORY_CACHE.pop(
                        next(iter(_SIDECAR_MEMORY_CACHE)))
            except OSError:
                _SIDECAR_MEMORY_CACHE.pop(str(job_id), None)
        except OSError:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            _drop_cache(state, job_id)
            return False
        token = CACHE_FILENAME
    else:
        token = "memory:" + hashlib.blake2b(
            payload, digest_size=8).hexdigest()
        _MEMORY_CACHE[token] = cache
        while len(_MEMORY_CACHE) > _MEMORY_CACHE_LIMIT:
            _MEMORY_CACHE.pop(next(iter(_MEMORY_CACHE)))
    state[CACHE_KEY] = {
        "version": CACHE_VERSION,
        "ref": token,
        "size": len(payload),
        "fingerprint": _cache_fingerprint(cache["context"]),
    }
    return True


# ---------------------------------------------------------------------------
# Deep shape validation: any malformed nesting discards the whole cache
# ---------------------------------------------------------------------------

def _all_dicts(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def _valid_entity_findings(value: Any) -> bool:
    """Entity findings are re-fed to reconciliation; require their key fields."""
    if not isinstance(value, list):
        return False
    for item in value:
        if not isinstance(item, dict):
            return False
        source = item.get("source")
        if not isinstance(source, str) or not source.strip():
            return False
        for key in ("type", "severity", "category", "reason", "detector"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                return False
        if not isinstance(item.get("segment_index"), int) or isinstance(
                item.get("segment_index"), bool):
            return False
        for key in ("preferred_target",):
            if key in item and item[key] is not None and not isinstance(item[key], str):
                return False
        observed = item.get("observed_targets")
        if observed is not None and (
                not isinstance(observed, list)
                or any(not isinstance(entry, str) for entry in observed)):
            return False
        indexes = item.get("segment_indexes")
        if indexes is not None and (
                not isinstance(indexes, list)
                or any(not isinstance(entry, int) or isinstance(entry, bool)
                       for entry in indexes)):
            return False
        for key in ("segment_index", "segment_id"):
            entry = item.get(key)
            if entry is not None and (not isinstance(entry, int)
                                      or isinstance(entry, bool)):
                return False
        occurrences = item.get("occurrences")
        if occurrences is not None and (
                not isinstance(occurrences, list)
                or any(not isinstance(entry, dict) for entry in occurrences)):
            return False
    return True


def _valid_source_gate(gate: Any) -> bool:
    if not isinstance(gate, dict):
        return False
    flags = gate.get("flags", [])
    if not _all_dicts(flags):
        return False
    clusters = gate.get("clusters", [])
    if not isinstance(clusters, list):
        return False
    for cluster in clusters:
        if not isinstance(cluster, list):
            return False
        if any(not isinstance(index, int) or isinstance(index, bool)
               for index in cluster):
            return False
    return True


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
        sig = row.get("sig")
        if not isinstance(sig, list) or len(sig) != 3:
            return False
        if not isinstance(sig[0], str) or not isinstance(sig[1], str):
            return False
        if not isinstance(sig[2], bool):
            return False
        if not _all_dicts(row.get("issues")):
            return False
        if not _all_dicts(row.get("qa")):
            return False
        if "locked_empty" in row and not isinstance(row["locked_empty"], bool):
            return False
    if not _valid_source_gate(cache.get("source_quality_gate")):
        return False
    if not isinstance(cache.get("source_context"), dict):
        return False
    if not isinstance(cache.get("entity_context"), dict):
        return False
    if not _valid_entity_findings(cache.get("entity_findings")):
        return False
    return True


def _entity_involvement(
    state: Dict[str, Any], changed_indexes: Iterable[int],
) -> bool:
    """Whether a changed index can affect any entity-consistency finding."""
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


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def validate_delivery_translation_state_incremental(
    state: Dict[str, Any], indexes: Optional[Iterable[int]] = None,
    *, job_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate after a working-text edit, reusing unchanged segment results.

    ``indexes`` documents which edits triggered the pass, but correctness does
    not depend on it: every changed pair signature is revalidated.  A missing,
    oversized, malformed or nested-corrupt cache is discarded and the full gate
    runs; cache use never raises into the save path.
    """
    global _LAST_RUN
    from folith.engine import delivery_state

    state = state if isinstance(state, dict) else {}
    pairs = state.get("pairs") or []
    tabular_ctx = _tabular_context(state)
    pair_sigs = [_pair_signature(pair, tabular=tabular_ctx is not None) for pair in pairs]
    context = _context_signature(state, pair_sigs)
    current_fingerprint = _cache_fingerprint(context)

    ref = state.get(CACHE_KEY)
    cache = None
    if (isinstance(ref, dict) and ref.get("version") == CACHE_VERSION
            and ref.get("fingerprint") == current_fingerprint
            and "segments" not in ref):
        try:
            cache = _read_cache_payload(state, job_id)
        except Exception:  # noqa: BLE001 - corrupted derived data falls back
            cache = None
    if cache is None and job_id:
        try:
            cache = _read_sidecar_payload(job_id)
        except Exception:  # noqa: BLE001 - corrupted derived data falls back
            cache = None
    if (not isinstance(cache, dict)
            or any(row[0] == "invalid" for row in pair_sigs)
            or not _cache_usable(cache, context, pair_sigs)):
        _drop_cache(state, job_id)
        report = _full_report(state)
        built = _build_full_cache(state, pairs, pair_sigs, report)
        if built is not None:
            _write_cache(state, built, job_id)
        _LAST_RUN = {
            "cache_hit": False, "full_fallback": True,
            "segments_revalidated": len(pairs), "segments_reused": 0,
            "entity_recomputed": True, "source_quality_recomputed": True,
            "cache_bytes": int((state.get(CACHE_KEY) or {}).get("size") or 0),
        }
        return report

    previous = cache["segments"]
    changed: List[int] = []
    for index, row in enumerate(previous):
        if row.get("sig") != pair_sigs[index]:
            changed.append(index)
    glossary = state.get("glossary") or []
    target_lang = str(state.get("target_lang") or "简体中文")
    source_links = _source_links(state)
    document_profile = state.get("document_profile")
    segments = [dict(row) for row in previous]
    concept_decisions = state.get("concept_decisions")
    concept_cards = None
    if isinstance(concept_decisions, Mapping):
        concept_cards = concept_decisions.get("cards")
        if concept_cards is None and isinstance(
                concept_decisions.get("concept_decisions"), Mapping):
            concept_cards = concept_decisions["concept_decisions"].get("cards")
    elif concept_decisions is not None:
        decisions = getattr(concept_decisions, "decisions", None)
        if isinstance(decisions, Mapping):
            concept_cards = decisions.get("cards")
    if isinstance(concept_decisions, Mapping):
        concept_empty = not (
            isinstance(concept_cards, Mapping) and concept_cards)
    elif concept_decisions is None:
        concept_empty = True
    else:
        concept_empty = not (
            isinstance(concept_cards, Mapping) and concept_cards)
    use_batch = (
        len(changed) > 1
        and not document_profile
        and concept_empty
        and source_links is None
    )
    if use_batch:
        batch_results = _segment_results_batch(
            changed, pairs, glossary, target_lang, source_links,
            document_profile, concept_decisions, tabular_ctx=tabular_ctx)
        for index in changed:
            segments[index] = {
                "sig": list(pair_sigs[index]),
                **batch_results.get(index, {"issues": [], "qa": []}),
            }
    else:
        for index in changed:
            segments[index] = {
                "sig": list(pair_sigs[index]),
                **_segment_result(index, pairs[index], glossary, target_lang,
                                  source_links, document_profile,
                                  concept_decisions, tabular_ctx=tabular_ctx),
            }

    source_context = _source_quality_context(state, pairs)
    source_quality_gate = cache.get("source_quality_gate") or {}
    source_quality_recomputed = source_context != cache.get("source_context")
    if source_quality_recomputed:
        from folith.engine._link import core as _c
        source_quality_gate = _c._audit_source_quality_for_state(state)

    entity_context = _entity_context(state)
    entity_findings = list(cache.get("entity_findings") or [])
    entity_recomputed = entity_context != cache.get("entity_context")
    if not entity_recomputed and _entity_involvement(state, changed):
        entity_recomputed = True
    if entity_recomputed:
        from folith.engine.glossary_ops import entity_consistency_queue
        entity_findings = entity_consistency_queue(state)

    report = delivery_state.validate_delivery_translation_state(
        state,
        pairs_report=_segments_report(segments, len(pairs)),
        source_quality_gate=source_quality_gate,
        entity_findings=entity_findings,
    )
    updated = {
        "version": CACHE_VERSION,
        "context": context,
        "segments": segments,
        "source_context": source_context,
        "source_quality_gate": source_quality_gate,
        "entity_context": entity_context,
        "entity_findings": entity_findings,
    }
    ref = state.get(CACHE_KEY)
    unchanged = (not changed and not source_quality_recomputed
                 and not entity_recomputed and isinstance(ref, dict)
                 and ref.get("fingerprint") == current_fingerprint
                 and ref.get("version") == CACHE_VERSION)
    wrote = True if unchanged else _write_cache(state, updated, job_id)
    if wrote:
        _LAST_RUN = {
            "cache_hit": True,
            "full_fallback": False,
            "segments_revalidated": len(changed),
            "segments_reused": len(pairs) - len(changed),
            "entity_recomputed": entity_recomputed,
            "source_quality_recomputed": source_quality_recomputed,
            "changed_indexes": changed,
            "cache_bytes": int((state.get(CACHE_KEY) or {}).get("size") or 0),
        }
    else:
        _LAST_RUN = {
            "cache_hit": True,
            "full_fallback": False,
            "segments_revalidated": len(changed),
            "segments_reused": len(pairs) - len(changed),
            "entity_recomputed": entity_recomputed,
            "source_quality_recomputed": source_quality_recomputed,
            "changed_indexes": changed,
            "cache_bytes": 0,
            "cache_dropped": True,
        }
    return report


# ---------------------------------------------------------------------------
# Cancellable background warm-up (#1009)
# ---------------------------------------------------------------------------

def warm_delivery_validation_cache(
    state: Dict[str, Any],
    *,
    job_id: Optional[str] = None,
    should_cancel: Optional[Any] = None,
    chunk_size: int = 32,
    yield_seconds: float = 0.001,
) -> Optional[Dict[str, Any]]:
    """Build the per-segment validation cache off the GUI thread in chunks.

    Returns the same delivery report as
    :func:`validate_delivery_translation_state_incremental`, or ``None`` when
    ``should_cancel()`` becomes true (nothing is written after cancellation).
    The caller owns the *state* snapshot: only its derived ``CACHE_KEY``
    reference and the sidecar file may change; persisted task fields are not
    touched.  Chunks yield the GIL briefly so a long warm-up cannot cause a
    half-second UI stall on a large task (#1009, Windows frozen build).
    """
    global _LAST_RUN
    from folith.engine import delivery_state

    def cancelled() -> bool:
        return should_cancel is not None and bool(should_cancel())

    state = state if isinstance(state, dict) else {}
    pairs = state.get("pairs") or []
    tabular_ctx = _tabular_context(state)
    pair_sigs = [_pair_signature(pair, tabular=tabular_ctx is not None) for pair in pairs]
    context = _context_signature(state, pair_sigs)
    current_fingerprint = _cache_fingerprint(context)
    if any(row[0] == "invalid" for row in pair_sigs):
        if cancelled():
            return None
        _drop_cache(state, job_id)
        report = _full_report(state)
        if cancelled():
            return None
        built = _build_full_cache(state, pairs, pair_sigs, report)
        if built is not None:
            _write_cache(state, built, job_id)
        _LAST_RUN = {
            "cache_hit": False, "full_fallback": True,
            "segments_revalidated": len(pairs), "segments_reused": 0,
            "entity_recomputed": True, "source_quality_recomputed": True,
            "cache_bytes": int((state.get(CACHE_KEY) or {}).get("size") or 0),
        }
        return report

    ref = state.get(CACHE_KEY)
    cache = None
    if (isinstance(ref, dict) and ref.get("version") == CACHE_VERSION
            and ref.get("fingerprint") == current_fingerprint
            and "segments" not in ref):
        try:
            cache = _read_cache_payload(state, job_id)
        except Exception:  # noqa: BLE001 - derived data falls back
            cache = None
    if cache is None and job_id:
        try:
            cache = _read_sidecar_payload(job_id)
        except Exception:  # noqa: BLE001 - derived data falls back
            cache = None
    if not isinstance(cache, dict) or not _cache_usable(cache, context, pair_sigs):
        cache = None
        changed = list(range(len(pairs)))
        segments: List[Optional[Dict[str, Any]]] = [None] * len(pairs)
    else:
        previous = cache["segments"]
        changed = [index for index, row in enumerate(previous)
                   if row.get("sig") != pair_sigs[index]]
        segments = [dict(row) for row in previous]

    glossary = state.get("glossary") or []
    target_lang = str(state.get("target_lang") or "简体中文")
    source_links = _source_links(state)
    document_profile = state.get("document_profile")
    step = max(1, int(chunk_size or 1))
    for start in range(0, len(changed), step):
        if cancelled():
            return None
        for index in changed[start:start + step]:
            segments[index] = {
                "sig": list(pair_sigs[index]),
                **_segment_result(index, pairs[index], glossary, target_lang,
                                  source_links, document_profile,
                                  state.get("concept_decisions"),
                                  tabular_ctx=tabular_ctx),
            }
        if yield_seconds:
            time.sleep(yield_seconds)
    if cancelled():
        return None

    source_context = _source_quality_context(state, pairs)
    if cache is not None and source_context == cache.get("source_context"):
        source_quality_gate = cache.get("source_quality_gate") or {}
        source_quality_recomputed = False
    else:
        from folith.engine._link import core as _c
        source_quality_gate = _c._audit_source_quality_for_state(state)
        source_quality_recomputed = True
    if cancelled():
        return None

    entity_context = _entity_context(state)
    if (cache is not None and entity_context == cache.get("entity_context")
            and not _entity_involvement(state, changed)):
        entity_findings = list(cache.get("entity_findings") or [])
        entity_recomputed = False
    else:
        from folith.engine.glossary_ops import entity_consistency_queue
        entity_findings = entity_consistency_queue(state)
        entity_recomputed = True
    if cancelled():
        return None

    report = delivery_state.validate_delivery_translation_state(
        state,
        pairs_report=_segments_report(segments, len(pairs)),
        source_quality_gate=source_quality_gate,
        entity_findings=entity_findings,
    )
    updated = {
        "version": CACHE_VERSION,
        "context": context,
        "segments": segments,
        "source_context": source_context,
        "source_quality_gate": source_quality_gate,
        "entity_context": entity_context,
        "entity_findings": entity_findings,
    }
    unchanged = (cache is not None and not changed
                 and not source_quality_recomputed and not entity_recomputed)
    if unchanged:
        wrote = True
    else:
        if cancelled():
            return None
        wrote = _write_cache(state, updated, job_id)
    cache_bytes = int((state.get(CACHE_KEY) or {}).get("size") or 0) if wrote else 0
    if cache is None:
        _LAST_RUN = {
            "cache_hit": False, "full_fallback": True,
            "segments_revalidated": len(changed),
            "segments_reused": len(pairs) - len(changed),
            "entity_recomputed": True, "source_quality_recomputed": True,
            "cache_bytes": cache_bytes,
        }
    else:
        _LAST_RUN = {
            "cache_hit": True, "full_fallback": False,
            "segments_revalidated": len(changed),
            "segments_reused": len(pairs) - len(changed),
            "entity_recomputed": entity_recomputed,
            "source_quality_recomputed": source_quality_recomputed,
            "changed_indexes": changed,
            "cache_bytes": cache_bytes,
        }
    return report
