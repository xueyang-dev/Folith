"""Tabular/key-value deterministic QA checks and lossless original-format export (#1098)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from . import document, mapping as col_mapping, pipeline as tab_pipe, protect
from .common import EditConflictError


class TabularBrokenPlaceholderError(ValueError):
    """Raised when one or more translated tabular units have broken variables/tags."""

    def __init__(self, broken_items: Sequence[Mapping[str, Any]]) -> None:
        self.broken_items: List[Dict[str, Any]] = [dict(item) for item in broken_items]
        listed = "、".join(
            f"第 {int(item['segment_index']) + 1} 条（{item['unit_id']}）"
            for item in self.broken_items
        )
        super().__init__(
            f"存在 {len(self.broken_items)} 条未解决的变量或标签写坏条目，已取消生成文件：{listed}"
        )


def tabular_asset_name(filename: Any) -> str:
    """Return the delivery asset name preserving the source file's extension."""
    ext = Path(str(filename or "").replace("\\", "/").strip()).suffix.lower()
    if ext in document._EXT_TO_FORMAT:
        return f"translation{ext}"
    return "translation.tabular"


def _unit_id_for_pair(
    pair: Mapping[str, Any],
    idx: int,
    unit_ids: Sequence[str],
) -> str:
    ext = pair.get("external_segment")
    if isinstance(ext, Mapping) and ext.get("external_id"):
        return str(ext["external_id"])
    if 0 <= idx < len(unit_ids):
        return str(unit_ids[idx])
    return f"#{idx + 1}"


def _broken_placeholder_finding(
    idx: int,
    uid: str,
    source: str,
    target: str,
    cmp_res: Mapping[str, Any],
) -> Dict[str, Any]:
    missing = list(cmp_res.get("missing") or [])
    extra = list(cmp_res.get("extra") or [])
    malformed = list(cmp_res.get("malformed") or [])
    parts = []
    if missing:
        parts.append(f"缺失={missing}")
    if extra:
        parts.append(f"多出={extra}")
    if malformed:
        parts.append(f"语法异常={malformed}")
    detail = "；".join(parts) or "变量/标签不匹配"
    return {
        "segment_id": idx,
        "segment_index": idx,
        "type": "check",
        "severity": "blocking",
        "category": "placeholder_integrity",
        "summary": "变量或标签写坏",
        "source_span": source,
        "target_span": target,
        "explanation": f"单元 {uid} 的变量或标签与原文不一致（{detail}）。",
        "recommendation": "请修正该单元格译文中的变量或标签，使其与原文完全一致。",
        "confidence": None,
        "detector": "Tabular Protection QA",
        "diagnostic_version": 1,
        "reason": "tabular_broken_placeholders",
        "unit_id": uid,
        "placeholder_diff": {
            "missing": missing,
            "extra": extra,
            "malformed": malformed,
        },
    }


def _over_length_finding(
    idx: int,
    uid: str,
    source: str,
    target: str,
    issue: Mapping[str, Any],
) -> Dict[str, Any]:
    length = int(issue.get("length") or 0)
    limit = int(issue.get("limit") or 0)
    excess = int(issue.get("excess") or max(0, length - limit))
    return {
        "segment_id": idx,
        "segment_index": idx,
        "type": "check",
        "severity": "actionable",
        "category": "length_limit",
        "summary": "译文超过单元格长度上限",
        "source_span": source,
        "target_span": target,
        "explanation": f"单元 {uid} 可见长度为 {length}，超过上限 {limit}（超出 {excess}）。",
        "recommendation": "请精简译文以符合该单元格的长度限制。",
        "confidence": None,
        "detector": "Tabular Length QA",
        "diagnostic_version": 1,
        "reason": "tabular_exceeds_max_length",
        "unit_id": uid,
        "length": length,
        "limit": limit,
        "excess": excess,
    }


def check_tabular_pairs(
    state: Mapping[str, Any],
    file_bytes: Optional[bytes] = None,
    *,
    pairs: Optional[Sequence[Mapping[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Run deterministic tabular QA: broken vars/tags -> blocking, over-length -> actionable."""
    if not isinstance(state, Mapping) or not isinstance(state.get("tabular"), Mapping):
        return []
    tab = state["tabular"]
    fmt = str(tab.get("format") or "")
    unit_ids = list(tab.get("unit_ids") or [])
    target_pairs = list(pairs if pairs is not None else (state.get("pairs") or []))
    if not target_pairs:
        return []

    unit_by_id: Dict[str, document.DocumentUnit] = {}
    if file_bytes is not None and tab.get("mapping_confirmed"):
        try:
            recomputed = tab_pipe.recompute_units(state, file_bytes)
            unit_by_id = recomputed["unit_by_id"]
            fmt = recomputed["format"] or fmt
        except Exception:  # noqa: BLE001 - still run placeholder checks from state
            unit_by_id = {}

    findings: List[Dict[str, Any]] = []
    for idx, pair in enumerate(target_pairs):
        if not isinstance(pair, Mapping) or pair.get("readonly") or pair.get("excluded"):
            continue
        tgt = str(pair.get("target") or "")
        if not tgt.strip():
            continue
        uid = _unit_id_for_pair(pair, idx, unit_ids)
        unit = unit_by_id.get(uid)
        src = unit.source if unit is not None else str(pair.get("source") or "")

        cmp_res = protect.compare(src, tgt, fmt)
        if not cmp_res["ok"]:
            findings.append(_broken_placeholder_finding(idx, uid, src, tgt, cmp_res))

        if unit is not None and unit.max_length is not None:
            len_issues = col_mapping.length_issues(
                [{"entry_id": uid, "target": tgt}],
                {uid: unit.max_length},
                fmt=fmt,
            )
            if len_issues:
                findings.append(_over_length_finding(idx, uid, src, tgt, len_issues[0]))
    return findings


def export_tabular_bytes(
    state: Mapping[str, Any],
    file_bytes: bytes,
) -> Tuple[bytes, Dict[str, Any], str]:
    """Verify alignment & placeholders, then write translations back losslessly by external_id."""
    recomputed = tab_pipe.validate_tabular_export_readiness(state, file_bytes)
    tab = state["tabular"]
    fmt = recomputed["format"]
    filename = str(state.get("filename") or f"document.{fmt}")
    asset_name = tabular_asset_name(filename)
    unit_by_id: Dict[str, document.DocumentUnit] = recomputed["unit_by_id"]
    is_bilingual = bool(recomputed["bilingual"])
    retranslate = bool(tab.get("retranslate_existing", False))
    pairs = list(state.get("pairs") or [])

    translations: Dict[str, str] = {}
    overwrite_unit_ids: Set[str] = set()
    locked_empty_count = 0
    broken_items: List[Dict[str, Any]] = []

    for idx, pair in enumerate(pairs):
        if not isinstance(pair, Mapping):
            continue
        if pair.get("readonly"):
            if not str(pair.get("target") or "").strip():
                locked_empty_count += 1
            continue
        ext = pair.get("external_segment")
        if not isinstance(ext, Mapping) or not ext.get("external_id"):
            raise tab_pipe.TabularAlignmentError({
                "ok": False,
                "code": "pair_id_mismatch",
                "first_mismatch_index": idx,
                "first_mismatch_unit_id": "",
                "message": f"第 {idx + 1} 条译文缺少 external_segment.external_id，拒绝按位置猜测导出。",
            })
        uid = str(ext["external_id"])
        unit = unit_by_id.get(uid)
        if unit is None:
            raise tab_pipe.TabularAlignmentError({
                "ok": False,
                "code": "pair_id_mismatch",
                "first_mismatch_index": idx,
                "first_mismatch_unit_id": uid,
                "message": f"第 {idx + 1} 条译文编号 {uid!r} 在源文件中不存在，拒绝导出。",
            })
        if unit.locked:
            if not str(pair.get("target") or "").strip():
                locked_empty_count += 1
            continue

        tgt = str(pair.get("target") or "")
        if not tgt.strip():
            continue

        unit_bilingual = bool(unit.meta.get("bilingual", is_bilingual))
        has_existing_in_file = unit_bilingual and bool(unit.target.strip())
        if has_existing_in_file:
            if tgt != unit.target or pair.get("human_edited") or retranslate:
                translations[uid] = tgt
                overwrite_unit_ids.add(uid)
            else:
                # Untouched existing translation stays byte-for-byte in the file
                continue
        else:
            translations[uid] = tgt

        cmp_res = protect.compare(unit.source, tgt, fmt)
        if not cmp_res["ok"]:
            broken_items.append({
                "segment_index": idx,
                "unit_id": uid,
                "missing": list(cmp_res.get("missing") or []),
                "extra": list(cmp_res.get("extra") or []),
                "malformed": list(cmp_res.get("malformed") or []),
            })

    if broken_items:
        raise TabularBrokenPlaceholderError(broken_items)

    out_bytes, report = document.write_document(
        file_bytes,
        recomputed["mapping"],
        translations,
        filename=filename,
        retranslate_existing=retranslate,
        overwrite_unit_ids=sorted(overwrite_unit_ids) if overwrite_unit_ids else None,
        allow_broken_placeholders=False,
        expected_sha256=recomputed["source_sha256"],
    )
    report["asset_name"] = asset_name
    report["locked_empty_count"] = locked_empty_count
    report["overwritten_existing_ids"] = sorted(overwrite_unit_ids)
    return out_bytes, report, asset_name


def append_delivery_assets(
    bundle: Dict[str, bytes],
    skipped_assets: Dict[str, str],
    config: Mapping[str, Any],
    state: Mapping[str, Any],
    source: Optional[bytes],
    renderer_notes: Optional[List[str]] = None,
) -> None:
    """Attach the lossless tabular translation file when ``deliver_original_tabular`` is enabled."""
    if not config.get("deliver_original_tabular"):
        return
    filename = str((state or {}).get("filename") or "")
    asset_name = tabular_asset_name(filename)
    if not tab_pipe.is_tabular_filename(filename):
        skipped_assets[asset_name] = "原格式表格导出需要表格或键值源文件。"
        return
    if not source:
        skipped_assets[asset_name] = "缺少原始表格文件，无法按原格式写回。"
        return
    try:
        out_bytes, report, asset_name = export_tabular_bytes(state, source)
    except (TabularBrokenPlaceholderError, tab_pipe.TabularAlignmentError, EditConflictError) as exc:
        skipped_assets[asset_name] = str(exc)
        return
    except Exception as exc:  # noqa: BLE001
        skipped_assets[asset_name] = f"原格式表格导出失败：{type(exc).__name__}: {exc}"
        return

    bundle[asset_name] = out_bytes
    bundle["tabular_export_report.json"] = (
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    if renderer_notes is not None:
        if report.get("locked_empty_count"):
            renderer_notes.append(
                f"原格式表格导出：{int(report['locked_empty_count'])} 条锁定单元格保持空白未改写。"
            )
        if report.get("skipped_sheets"):
            sheets = "、".join(str(s) for s in report["skipped_sheets"])
            renderer_notes.append(f"原格式表格导出：已跳过工作表（{sheets}），内容原样保留。")
        if report.get("formula_risks"):
            renderer_notes.append(
                f"原格式表格导出：发现 {len(report['formula_risks'])} 处 CSV/TSV 公式前导字符风险（详见 tabular_export_report.json）。"
            )


__all__ = [
    "TabularBrokenPlaceholderError",
    "append_delivery_assets",
    "check_tabular_pairs",
    "export_tabular_bytes",
    "tabular_asset_name",
]
