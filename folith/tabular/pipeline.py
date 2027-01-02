"""Tabular & key-value pipeline integration glue (#1098).

Keeps extraction routing, atomic 1:1 segmentation, ``state["tabular"]``
schema/recomputation, and load/export alignment verification out of ``core.py``.
"""
from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import document
from .common import EditConflictError

TABULAR_STATE_VERSION = 1
TABULAR_EXTENSIONS: Tuple[str, ...] = tuple(document._EXT_TO_FORMAT.keys())

_RECOMPUTE_CACHE_MAX = 8
_RECOMPUTE_CACHE: "OrderedDict[Tuple[str, str, str, bool], Dict[str, Any]]" = OrderedDict()
_RECOMPUTE_CACHE_LOCK = threading.Lock()


class TabularMappingRequiredError(ValueError):
    """Raised when a tabular file requires explicit column mapping before building segments."""

    def __init__(
        self,
        suggested_mapping: Mapping[str, Any],
        *,
        fmt: str = "",
        source_sha256: str = "",
        message: str = "",
    ) -> None:
        self.suggested_mapping = dict(suggested_mapping or {})
        self.format = str(fmt or "")
        self.source_sha256 = str(source_sha256 or "")
        super().__init__(
            message or "表格文件列映射尚未确认，请先确认各列角色后再开始翻译。"
        )


class TabularAlignmentError(ValueError):
    """Raised when a tabular task's segments/pairs no longer align with its source units."""

    def __init__(self, details: Mapping[str, Any]) -> None:
        self.details = dict(details or {})
        self.first_mismatch_index: Optional[int] = self.details.get("first_mismatch_index")
        self.first_mismatch_unit_id: str = str(self.details.get("first_mismatch_unit_id") or "")
        super().__init__(str(self.details.get("message") or "表格任务段落与源文件单元不一致。"))


def is_tabular_filename(filename: Any) -> bool:
    """Return True when *filename* has one of the 7 supported tabular/KV suffixes."""
    suffix = Path(str(filename or "").strip().lower()).suffix
    return suffix in document._EXT_TO_FORMAT


def is_tabular_state(state: Any) -> bool:
    """Return True when *state* represents a tabular/key-value translation job."""
    if not isinstance(state, Mapping):
        return False
    if isinstance(state.get("tabular"), Mapping):
        return True
    report = state.get("extraction_report")
    if isinstance(report, Mapping) and report.get("tabular_atomic_units"):
        return True
    return False


def is_tabular_locked_pair(pair: Any) -> bool:
    """Return True ONLY for tabular locked rows (never XLIFF/SDLXLIFF readonly rows)."""
    return (
        isinstance(pair, Mapping)
        and str(pair.get("target_provenance") or "") == "tabular_locked"
    )


def extract_tabular_source(
    filename: str,
    file_bytes: bytes,
    *,
    mapping: Optional[Mapping[str, Any]] = None,
    retranslate_existing: bool = False,
) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any]]:
    """Extract raw verbatim units from a tabular/KV file without splitting or cleaning."""
    normalized_mapping = _normalize_mapping_for_open(mapping)
    opened = document.open_document(
        filename,
        file_bytes,
        mapping=normalized_mapping,
        retranslate_existing=retranslate_existing,
    )
    if opened.get("needs_mapping"):
        facts: Dict[str, Any] = {
            "tabular_format": opened["format"],
            "tabular_atomic_units": True,
            "tabular_needs_mapping": True,
            "tabular_mapping_confirmed": False,
            "tabular_bilingual": False,
            "tabular_retranslate_existing": bool(retranslate_existing),
            "source_sha256": opened["source_sha256"],
            "suggested_mapping": opened["suggested_mapping"],
            "tabular_unit_ids": [],
            "tabular_skipped_sheets": [],
        }
        return [], [], facts

    units = list(opened.get("units") or [])
    paragraphs = [u.source for u in units]
    facts = {
        "tabular_format": opened["format"],
        "tabular_atomic_units": True,
        "tabular_needs_mapping": False,
        "tabular_mapping_confirmed": True,
        "tabular_bilingual": bool(opened.get("bilingual")),
        "tabular_retranslate_existing": bool(retranslate_existing),
        "source_sha256": opened["source_sha256"],
        "tabular_mapping": opened["mapping"],
        "tabular_unit_ids": [u.unit_id for u in units],
        "tabular_skipped_sheets": list(opened.get("skipped_sheets") or []),
        "tabular_unit_count": len(units),
        "tabular_locked_count": sum(1 for u in units if u.locked),
        "tabular_locked_by_reason": dict(opened.get("locked_by_reason") or {}),
        "tabular_fully_locked_sheets": list(opened.get("fully_locked_sheets") or []),
        "tabular_existing_target_count": sum(
            1 for u in units if (not u.locked) and bool(u.target.strip())
        ),
    }
    return paragraphs, [], facts


def attach_report_facts(report: Dict[str, Any], facts: Mapping[str, Any] | None) -> None:
    """Copy tabular extraction metadata from *facts* onto *report*."""
    if not isinstance(facts, Mapping) or not facts.get("tabular_atomic_units"):
        return
    report["tabular_atomic_units"] = True
    report["tabular_format"] = str(facts.get("tabular_format") or "")
    report["tabular_needs_mapping"] = bool(facts.get("tabular_needs_mapping"))
    report["tabular_mapping_confirmed"] = bool(facts.get("tabular_mapping_confirmed"))
    report["tabular_bilingual"] = bool(facts.get("tabular_bilingual"))
    report["tabular_retranslate_existing"] = bool(facts.get("tabular_retranslate_existing"))
    report["source_sha256"] = str(facts.get("source_sha256") or "")
    if facts.get("suggested_mapping") is not None:
        report["suggested_mapping"] = facts["suggested_mapping"]
    if facts.get("tabular_mapping") is not None:
        report["tabular_mapping"] = facts["tabular_mapping"]
    if facts.get("tabular_unit_ids") is not None:
        report["tabular_unit_ids"] = list(facts["tabular_unit_ids"])
    if facts.get("tabular_skipped_sheets"):
        report["tabular_skipped_sheets"] = list(facts["tabular_skipped_sheets"])
    if facts.get("tabular_needs_mapping"):
        report["status"] = "needs_mapping"
    report["notes"] = [
        "表格/键值文件按单元格一对一进入翻译，导出时无损写回原格式文件。"
    ]


def build_tabular_state(
    facts: Mapping[str, Any],
    *,
    existing_tabular: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Construct the compact ``state['tabular']`` payload (no per-unit comments/context/limits)."""
    retranslate = (
        bool(existing_tabular["retranslate_existing"])
        if isinstance(existing_tabular, Mapping) and "retranslate_existing" in existing_tabular
        else bool(facts.get("tabular_retranslate_existing", False))
    )
    confirmed = bool(facts.get("tabular_mapping_confirmed", False))
    mapping = facts.get("tabular_mapping")
    return {
        "version": TABULAR_STATE_VERSION,
        "format": str(facts.get("tabular_format") or ""),
        "source_sha256": str(facts.get("source_sha256") or ""),
        "mapping": dict(mapping) if isinstance(mapping, Mapping) and confirmed else None,
        "retranslate_existing": retranslate,
        "unit_ids": list(facts.get("tabular_unit_ids") or []) if confirmed else [],
        "mapping_confirmed": confirmed,
    }


def apply_extraction_to_state(
    state: Dict[str, Any],
    extraction_report: Mapping[str, Any],
    *,
    save_cb: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """Persist ``state['tabular']`` from *extraction_report* and stop if mapping is unconfirmed."""
    existing = state.get("tabular") if isinstance(state.get("tabular"), Mapping) else None
    tab = build_tabular_state(extraction_report, existing_tabular=existing)
    state["tabular"] = tab
    # Keep unit_ids and mapping only in state["tabular"] to avoid duplicating them in state.json
    if isinstance(state.get("extraction_report"), dict):
        state["extraction_report"].pop("tabular_unit_ids", None)
        state["extraction_report"].pop("tabular_mapping", None)
    if save_cb is not None:
        save_cb()
    if extraction_report.get("tabular_needs_mapping"):
        raise TabularMappingRequiredError(
            extraction_report.get("suggested_mapping") or {},
            fmt=tab["format"],
            source_sha256=tab["source_sha256"],
        )
    return tab


def tabular_atomic_segmentation(paragraphs: Sequence[Any]) -> Tuple[List[str], Dict[str, Any]]:
    """Build strict 1:1 atomic segments preserving every character, whitespace, and line break."""
    from folith import segmentation as _segmentation

    segments = [str(item or "") for item in paragraphs]
    ranges = [
        {
            "paragraph_index": idx,
            "start": idx,
            "end": idx + 1,
            "separators": [],
        }
        for idx in range(len(segments))
    ]
    metadata = {
        "version": _segmentation.MIGRATION_VERSION,
        "mode": "tabular_atomic",
        "locked": True,
        "input_paragraph_count": len(segments),
        "output_segment_count": len(segments),
        "split_paragraph_count": 0,
        "preserved_paragraph_count": len(segments),
        "paragraph_ranges": ranges,
        "gate": {
            "version": _segmentation.MIGRATION_VERSION,
            "status": "passed",
            "checked_paragraph_count": len(segments),
            "blocked_paragraphs": [],
        },
    }
    return segments, metadata


def _normalize_mapping_for_open(mapping: Any) -> Optional[Dict[str, Any]]:
    """Convert JSON-serialized string column keys back to int keys where needed."""
    if not isinstance(mapping, Mapping):
        return None
    out: Dict[str, Any] = dict(mapping)

    def _fix_columns(cols: Any) -> Any:
        if isinstance(cols, Mapping):
            keys = list(cols.keys())
            if keys and all(isinstance(k, str) and k.isdigit() for k in keys):
                return {int(k): v for k, v in cols.items()}
        return cols

    if "columns" in out:
        out["columns"] = _fix_columns(out["columns"])
    if isinstance(out.get("sheets"), Mapping):
        fixed_sheets: Dict[str, Any] = {}
        for s_name, s_cfg in out["sheets"].items():
            if isinstance(s_cfg, Mapping):
                s_copy = dict(s_cfg)
                if "columns" in s_copy:
                    s_copy["columns"] = _fix_columns(s_copy["columns"])
                fixed_sheets[s_name] = s_copy
            else:
                fixed_sheets[s_name] = s_cfg
        out["sheets"] = fixed_sheets
    return out


def recompute_units(
    state: Mapping[str, Any],
    file_bytes: bytes,
) -> Dict[str, Any]:
    """Recompute per-unit metadata (comment/context/max_length/locked/target) on demand."""
    tab = state.get("tabular")
    if not isinstance(tab, Mapping):
        raise EditConflictError("Task state does not contain tabular metadata.")
    if not tab.get("mapping_confirmed"):
        raise TabularMappingRequiredError(
            ((state.get("extraction_report") or {}).get("suggested_mapping") or {}),
            fmt=str(tab.get("format") or ""),
            source_sha256=str(tab.get("source_sha256") or ""),
        )
    raw = bytes(file_bytes)
    actual_sha = hashlib.sha256(raw).hexdigest()
    expected_sha = str(tab.get("source_sha256") or "")
    if expected_sha and actual_sha != expected_sha:
        raise TabularAlignmentError({
            "ok": False,
            "code": "source_sha256_mismatch",
            "first_mismatch_index": 0,
            "first_mismatch_unit_id": (tab.get("unit_ids") or [""])[0] if tab.get("unit_ids") else "",
            "expected_sha256": expected_sha,
            "actual_sha256": actual_sha,
            "message": "源文件摘要与任务记录不一致，源文件已被替换或修改。",
        })

    filename = str(state.get("filename") or f"document.{tab.get('format') or 'csv'}")
    fmt = str(tab.get("format") or "")
    mapping = _normalize_mapping_for_open(tab.get("mapping"))
    retranslate = bool(tab.get("retranslate_existing", False))
    cache_key = (
        filename,
        actual_sha,
        json.dumps(mapping, sort_keys=True, ensure_ascii=False) if mapping is not None else "",
        retranslate,
    )
    with _RECOMPUTE_CACHE_LOCK:
        cached = _RECOMPUTE_CACHE.get(cache_key)
        if cached is not None:
            _RECOMPUTE_CACHE.move_to_end(cache_key)
            return cached

    opened = document.open_document(
        filename,
        raw,
        mapping=mapping if fmt in ("csv", "tsv", "xlsx") else None,
        retranslate_existing=retranslate,
    )
    if opened.get("needs_mapping"):
        raise TabularMappingRequiredError(
            opened.get("suggested_mapping") or {},
            fmt=opened.get("format") or fmt,
            source_sha256=actual_sha,
        )
    units = list(opened.get("units") or [])
    result = {
        "opened": opened,
        "format": opened["format"],
        "bilingual": bool(opened.get("bilingual")),
        "source_sha256": actual_sha,
        "mapping": opened["mapping"],
        "skipped_sheets": list(opened.get("skipped_sheets") or []),
        "units": units,
        "unit_by_id": {u.unit_id: u for u in units},
    }
    with _RECOMPUTE_CACHE_LOCK:
        _RECOMPUTE_CACHE[cache_key] = result
        while len(_RECOMPUTE_CACHE) > _RECOMPUTE_CACHE_MAX:
            _RECOMPUTE_CACHE.popitem(last=False)
    return result


def check_tabular_alignment(
    state: Mapping[str, Any],
    file_bytes: Optional[bytes] = None,
    *,
    require_pairs_complete: bool = False,
) -> Dict[str, Any]:
    """Verify ``unit_ids`` count and every segment's source text; report first mismatch."""
    if not isinstance(state, Mapping) or not isinstance(state.get("tabular"), Mapping):
        return {"ok": True}

    tab = state["tabular"]
    unit_ids = list(tab.get("unit_ids") or [])
    paras = list(state.get("paras") or [])
    pairs = list(state.get("pairs") or [])

    if not tab.get("mapping_confirmed"):
        if not paras and not pairs and not unit_ids and not require_pairs_complete:
            return {"ok": True, "mapping_confirmed": False}
        return {
            "ok": False,
            "code": "mapping_unconfirmed",
            "first_mismatch_index": 0,
            "first_mismatch_unit_id": "",
            "expected_count": 0,
            "actual_count": len(paras),
            "message": "表格任务列映射尚未确认，无法导出。",
        }

    expected_ids: List[str] = list(unit_ids)
    expected_sources: Optional[List[str]] = None

    if file_bytes is not None:
        raw = bytes(file_bytes)
        actual_sha = hashlib.sha256(raw).hexdigest()
        expected_sha = str(tab.get("source_sha256") or "")
        if expected_sha and actual_sha != expected_sha:
            return {
                "ok": False,
                "code": "source_sha256_mismatch",
                "first_mismatch_index": 0,
                "first_mismatch_unit_id": unit_ids[0] if unit_ids else "",
                "expected_count": len(unit_ids),
                "actual_count": len(paras),
                "message": "源文件摘要与任务记录不一致，拒绝导出。",
            }
        try:
            recomputed = recompute_units(state, raw)
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "code": "source_recompute_failed",
                "first_mismatch_index": 0,
                "first_mismatch_unit_id": unit_ids[0] if unit_ids else "",
                "expected_count": len(unit_ids),
                "actual_count": len(paras),
                "message": f"重新读取表格源文件失败：{exc}",
            }
        expected_units = recomputed["units"]
        expected_ids = [u.unit_id for u in expected_units]
        expected_sources = [u.source for u in expected_units]

        # Compare saved unit_ids against recomputed expected_ids
        for idx in range(min(len(unit_ids), len(expected_ids))):
            if unit_ids[idx] != expected_ids[idx]:
                return {
                    "ok": False,
                    "code": "unit_id_mismatch",
                    "first_mismatch_index": idx,
                    "first_mismatch_unit_id": expected_ids[idx],
                    "expected_count": len(expected_ids),
                    "actual_count": len(unit_ids),
                    "message": (
                        f"第 {idx + 1} 条单元编号不一致（任务记录 {unit_ids[idx]!r}，"
                        f"源文件预期 {expected_ids[idx]!r}）。"
                    ),
                }
        if len(unit_ids) != len(expected_ids):
            idx = min(len(unit_ids), len(expected_ids))
            uid = expected_ids[idx] if idx < len(expected_ids) else (
                unit_ids[idx] if idx < len(unit_ids) else ""
            )
            return {
                "ok": False,
                "code": "count_mismatch",
                "first_mismatch_index": idx,
                "first_mismatch_unit_id": uid,
                "expected_count": len(expected_ids),
                "actual_count": len(unit_ids),
                "message": (
                    f"单元编号数量不一致（任务记录 {len(unit_ids)} 条，源文件预期 {len(expected_ids)} 条），"
                    f"从第 {idx + 1} 条（编号 {uid or '无'}）开始不一致。"
                ),
            }
    else:
        raw_sources = state.get("source_paragraphs") or state.get("source_paras") or []
        if isinstance(raw_sources, list) and len(raw_sources) == len(unit_ids):
            expected_sources = [str(x or "") for x in raw_sources]

    # Compare paras against expected_sources / expected_ids
    if expected_sources is not None:
        for idx in range(min(len(paras), len(expected_sources))):
            if str(paras[idx] or "") != expected_sources[idx]:
                uid = expected_ids[idx] if idx < len(expected_ids) else ""
                return {
                    "ok": False,
                    "code": "source_mismatch",
                    "first_mismatch_index": idx,
                    "first_mismatch_unit_id": uid,
                    "expected_count": len(expected_sources),
                    "actual_count": len(paras),
                    "message": (
                        f"第 {idx + 1} 条（编号 {uid}）原文与源文件不一致"
                        f"（当前共 {len(paras)} 段，预期 {len(expected_sources)} 条），"
                        "可能曾被旧版本拆分或改动，请勿导出。"
                    ),
                }
        if len(paras) != len(expected_sources):
            idx = min(len(paras), len(expected_sources))
            uid = expected_ids[idx] if idx < len(expected_ids) else ""
            return {
                "ok": False,
                "code": "count_mismatch",
                "first_mismatch_index": idx,
                "first_mismatch_unit_id": uid,
                "expected_count": len(expected_sources),
                "actual_count": len(paras),
                "message": (
                    f"段落数量与单元编号数量不一致（当前 {len(paras)} 段，预期 {len(expected_sources)} 条），"
                    f"从第 {idx + 1} 条（编号 {uid or '无'}）开始不一致。"
                ),
            }
    elif len(paras) != len(expected_ids):
        idx = min(len(paras), len(expected_ids))
        uid = expected_ids[idx] if idx < len(expected_ids) else ""
        return {
            "ok": False,
            "code": "count_mismatch",
            "first_mismatch_index": idx,
            "first_mismatch_unit_id": uid,
            "expected_count": len(expected_ids),
            "actual_count": len(paras),
            "message": (
                f"段落数量与单元编号数量不一致（当前 {len(paras)} 段，预期 {len(expected_ids)} 条），"
                f"从第 {idx + 1} 条（编号 {uid or '无'}）开始不一致。"
            ),
        }

    # Check pairs alignment when pairs exist or export requires full coverage
    if pairs or require_pairs_complete:
        for idx in range(min(len(pairs), len(expected_ids))):
            pair = pairs[idx] if isinstance(pairs[idx], Mapping) else {}
            ext_seg = pair.get("external_segment")
            if isinstance(ext_seg, Mapping) and ext_seg.get("external_id"):
                if str(ext_seg["external_id"]) != expected_ids[idx]:
                    return {
                        "ok": False,
                        "code": "pair_id_mismatch",
                        "first_mismatch_index": idx,
                        "first_mismatch_unit_id": expected_ids[idx],
                        "expected_count": len(expected_ids),
                        "actual_count": len(pairs),
                        "message": (
                            f"第 {idx + 1} 条译文编号（{ext_seg['external_id']!r}）与"
                            f"预期编号（{expected_ids[idx]!r}）不一致。"
                        ),
                    }
            ref_src = expected_sources[idx] if expected_sources is not None else str(paras[idx] or "")
            if "source" in pair and str(pair.get("source") or "") != ref_src:
                return {
                    "ok": False,
                    "code": "pair_source_mismatch",
                    "first_mismatch_index": idx,
                    "first_mismatch_unit_id": expected_ids[idx],
                    "expected_count": len(expected_ids),
                    "actual_count": len(pairs),
                    "message": (
                        f"第 {idx + 1} 条（编号 {expected_ids[idx]}）译文条目原文与源文件不一致。"
                    ),
                }
        if len(pairs) > len(expected_ids) or (require_pairs_complete and len(pairs) != len(expected_ids)):
            idx = min(len(pairs), len(expected_ids))
            uid = expected_ids[idx] if idx < len(expected_ids) else ""
            return {
                "ok": False,
                "code": "count_mismatch",
                "first_mismatch_index": idx,
                "first_mismatch_unit_id": uid,
                "expected_count": len(expected_ids),
                "actual_count": len(pairs),
                "message": (
                    f"译文条目数量与单元编号数量不一致（当前 {len(pairs)} 条，预期 {len(expected_ids)} 条），"
                    f"从第 {idx + 1} 条（编号 {uid or '无'}）开始不一致。"
                ),
            }

    return {"ok": True, "unit_count": len(expected_ids)}


def verify_tabular_alignment(
    state: Mapping[str, Any],
    file_bytes: Optional[bytes] = None,
    *,
    require_pairs_complete: bool = False,
) -> Dict[str, Any]:
    """Check tabular alignment and raise :class:`TabularAlignmentError` on any discrepancy."""
    result = check_tabular_alignment(
        state, file_bytes=file_bytes, require_pairs_complete=require_pairs_complete
    )
    if not result.get("ok"):
        raise TabularAlignmentError(result)
    return result


def annotate_loaded_state_integrity(
    state: Dict[str, Any],
    *,
    file_bytes: Optional[bytes] = None,
) -> None:
    """Attach ``state['tabular']['integrity_error']`` on load when alignment is broken."""
    if not isinstance(state, dict) or not isinstance(state.get("tabular"), dict):
        return
    result = check_tabular_alignment(state, file_bytes=file_bytes, require_pairs_complete=False)
    if result.get("ok"):
        state["tabular"].pop("integrity_error", None)
    else:
        state["tabular"]["integrity_error"] = result


def validate_tabular_export_readiness(
    state: Mapping[str, Any],
    file_bytes: bytes,
) -> Dict[str, Any]:
    """Strictly verify alignment and source digest before writing back a tabular file."""
    verify_tabular_alignment(state, file_bytes=file_bytes, require_pairs_complete=True)
    return recompute_units(state, file_bytes)


__all__ = [
    "TABULAR_EXTENSIONS",
    "TABULAR_STATE_VERSION",
    "TabularAlignmentError",
    "TabularMappingRequiredError",
    "annotate_loaded_state_integrity",
    "apply_extraction_to_state",
    "attach_report_facts",
    "build_tabular_state",
    "check_tabular_alignment",
    "extract_tabular_source",
    "is_tabular_filename",
    "is_tabular_locked_pair",
    "is_tabular_state",
    "recompute_units",
    "tabular_atomic_segmentation",
    "validate_tabular_export_readiness",
    "verify_tabular_alignment",
]
