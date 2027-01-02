"""Read-only CLI projections for review results, book-wide names and validation (#940).

All commands compose existing core/application read models and never take the
job mutation lock or write task state.  They stay usable while a worker runs.
"""
from __future__ import annotations
from folith.page_scope import add_scope_fields, page_scope_for_state

import hashlib
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from folith.application.cli_run import CliCommandError
from folith.application.commands import JobNotFoundError
from folith.application.inspection import _load_state, _next_action, pin_data_dir
from folith.application.read_models import get_job, get_job_runtime
from folith.command_line import findings_command, segments_command
from folith.job_ids import require_job_id

SEGMENT_FIELDS = (
    "segment_id", "segment_index", "segment_number", "source", "target",
    "status", "review_status", "reviewed", "target_provenance", "provenance",
    "from_tm", "human_edited", "human_accepted", "locked", "lock_kind",
    "unlockable", "excluded", "readonly", "retranslation_required",
    "glossary_entry_ids", "initial_target", "target_hash",
)
SEVERITIES = ("blocking", "actionable", "informational")


def _fail(code: str, message: str, **kw: Any) -> CliCommandError:
    return CliCommandError(code, message, **kw)


def _state_or_raise(job_id: str, resolved: Path) -> tuple[str, Dict[str, Any]]:
    job_id = require_job_id(job_id)
    if get_job(job_id, output_dir=resolved) is None:
        raise JobNotFoundError(f"任务 {job_id} 不存在。")
    state = _load_state(job_id, resolved)
    if not isinstance(state, Mapping):
        raise JobNotFoundError(f"任务 {job_id} 的状态文件不可读。")
    return job_id, dict(state)


def _segment_id(job_id: str, index: int, pair: Mapping[str, Any]) -> str:
    from folith import finalization  # noqa: PLC0415

    return str(finalization.segment_id(job_id, index, pair))


def _target_hash(target: Any) -> str:
    return hashlib.sha256(str(target or "").encode("utf-8")).hexdigest()


def _segment_status(pair: Mapping[str, Any]) -> str:
    if pair.get("excluded"):
        return "excluded"
    if pair.get("retranslation_required"):
        return "source_changed"
    if not str(pair.get("target") or "").strip():
        return "untranslated"
    if pair.get("reviewed"):
        return "reviewed"
    return "translated"


def _segment_row(job_id: str, index: int, pair: Mapping[str, Any]) -> Dict[str, Any]:
    from folith import segment_locks  # noqa: PLC0415

    target = str(pair.get("target") or "")
    provenance = str(pair.get("target_provenance") or (
        "human_edit" if pair.get("human_edited") else
        "tm" if pair.get("from_tm") else "generated"))
    reviewed = bool(pair.get("reviewed"))
    return {
        "segment_id": _segment_id(job_id, index, pair),
        "segment_index": index,
        "segment_number": index + 1,
        "source": str(pair.get("source") or ""),
        "target": target,
        "status": _segment_status(pair),
        "review_status": str(pair.get("review_status") or (
            "approved" if reviewed else "not_reviewed")),
        "reviewed": reviewed,
        "target_provenance": provenance,
        "provenance": provenance,
        "from_tm": bool(pair.get("from_tm")),
        "human_edited": bool(pair.get("human_edited")),
        "human_accepted": bool(pair.get("human_accepted")),
        "locked": bool(segment_locks.is_locked(pair)),
        "lock_kind": segment_locks.lock_kind(pair),
        "unlockable": bool(segment_locks.unlockable(pair)),
        "excluded": bool(pair.get("excluded")),
        "readonly": bool(pair.get("readonly")),
        "retranslation_required": bool(pair.get("retranslation_required")),
        "glossary_entry_ids": [str(item) for item in pair.get("glossary_entry_ids") or []],
        "initial_target": str(pair.get("initial_target") or ""),
        "target_hash": _target_hash(target),
    }


def _parse_range(value: Optional[str], total: int, *,
                 recovery: str = "folith schema segments --json") -> Optional[tuple[int, int]]:
    if value is None:
        return None
    text = str(value).strip()
    if text.count(":") != 1:
        raise _fail("invalid_arguments", f"--range 格式无效：{value!r}（需要 A:B）。",
                    hint="使用 0 起始的 A:B 半开区间，例如 --range 0:20。",
                    next_command=recovery)
    raw_a, raw_b = (part.strip() for part in text.split(":", 1))
    try:
        start = int(raw_a) if raw_a else 0
        end = int(raw_b) if raw_b else total
    except ValueError as exc:
        raise _fail("invalid_arguments", f"--range 需要整数：{value!r}。",
                    hint="使用 0 起始的 A:B 半开区间，例如 --range 0:20。",
                    next_command=recovery) from exc
    if start < 0 or end < 0 or start > end:
        raise _fail("invalid_arguments", f"--range 无效：{value!r}（需要 0 <= A <= B）。",
                    hint="使用 0 起始的 A:B 半开区间，例如 --range 0:20。",
                    next_command=recovery)
    return start, end


def _parse_fields(value: Optional[str], *,
                  recovery: str = "folith schema segments --json") -> Optional[List[str]]:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        raise _fail("invalid_arguments", "--fields 不能为空。",
                    hint="用逗号列字段，例如 --fields segment_id,target_hash。",
                    next_command=recovery)
    names = [part.strip() for part in raw.split(",") if part.strip()]
    unknown = [name for name in names if name not in SEGMENT_FIELDS]
    if not names or unknown:
        raise _fail("invalid_arguments", "未知 segment 字段：" + ("、".join(unknown) or "（空）"),
                    hint="可用字段：" + ", ".join(SEGMENT_FIELDS),
                    next_command=recovery)
    return list(dict.fromkeys(names))


def segments_view(job_id: str, data_dir: Path, *, range_spec: Optional[str] = None,
                  fields: Optional[str] = None) -> Dict[str, Any]:
    """Per-segment read projection, routed through the typed operation layer."""
    from folith.application import operations as _operations  # noqa: PLC0415

    return _operations.read_segments(
        job_id, data_dir, range_spec=range_spec, fields=fields,
        source=_operations.SOURCE_CLI)


def _segments_view_impl(job_id: str, data_dir: Path, *,
                        range_spec: Optional[str] = None,
                        fields: Optional[str] = None) -> Dict[str, Any]:
    """Per-segment source/target/status/lock/provenance read projection."""
    resolved = pin_data_dir(data_dir)
    job_id, state = _state_or_raise(job_id, resolved)
    pairs = [pair if isinstance(pair, Mapping) else {}
             for pair in state.get("pairs") or []]
    if not pairs:
        # Before translation the workbench still lists source paragraphs.
        pairs = [{"source": (item if isinstance(item, str) else str(
            (item.get("text") or item.get("source") or "") if isinstance(item, Mapping) else "")),
            "target": ""} for item in state.get("paras") or []]
    recovery = segments_command(job_id, resolved)
    fields_list = _parse_fields(fields, recovery=recovery)
    selected = _parse_range(range_spec, len(pairs), recovery=recovery)
    indexes = range(len(pairs))
    if selected is not None:
        start, end = selected
        indexes = range(min(start, len(pairs)), min(end, len(pairs)))
    rows = [_segment_row(job_id, index, pairs[index]) for index in indexes]
    if fields_list is not None:
        rows = [{name: row[name] for name in fields_list} for row in rows]
    return {
        "job_id": job_id,
        "segment_count": len(pairs),
        "total": len(pairs),
        "range": ({"start": selected[0], "end": selected[1]} if selected else None),
        "fields": fields_list,
        "count": len(rows),
        "segments": rows,
    }


def _parse_severities(values: Optional[str | Sequence[str]], *,
                      recovery: str = "folith schema findings --json") -> Optional[List[str]]:
    if values is None:
        return None
    if isinstance(values, str):
        raw_parts = [values]
    else:
        raw_parts = list(values)
    parts: List[str] = []
    for part in raw_parts:
        parts.extend(piece.strip() for piece in str(part).split(","))
    wanted = [part for part in parts if part]
    if not wanted:
        raise _fail("invalid_arguments", "--severity 不能为空。",
                    hint="可用值：blocking, actionable, informational。",
                    next_command=recovery)
    unknown = [part for part in wanted if part not in SEVERITIES]
    if unknown:
        raise _fail("invalid_arguments", "未知 severity：" + "、".join(unknown),
                    hint="可用值：blocking, actionable, informational。",
                    next_command=recovery)
    return list(dict.fromkeys(wanted))


def _finding_row(job_id: str, state: Mapping[str, Any], finding: Mapping[str, Any],
                 index: int) -> Dict[str, Any]:
    from folith import delivery  # noqa: PLC0415

    context = delivery.finding_context(dict(state), dict(finding))
    segment_index = context.get("segment_index")
    pairs = state.get("pairs") or []
    pair = (pairs[segment_index]
            if isinstance(segment_index, int) and not isinstance(segment_index, bool)
            and 0 <= segment_index < len(pairs) and isinstance(pairs[segment_index], Mapping)
            else {})
    evidence_ids = list(context.get("evidence_ids") or [])
    refs = list(context.get("evidence_refs") or [])
    review_evidence = list(context.get("review_evidence") or [])
    evidence = {
        "evidence_refs": refs,
        "evidence_ids": evidence_ids,
        "review_evidence": review_evidence,
        "source_span": context.get("source_span") or "",
        "target_span": context.get("target_span") or "",
        "detected_text": context.get("detected_text") or "",
        "duplicate_count": int(context.get("duplicate_count") or 1),
        "stale_reason": context.get("stale_reason"),
        "review_event_id": context.get("review_event_id"),
    }
    resolved = bool(finding.get("resolved"))
    status = str(finding.get("status") or ("resolved" if resolved else "open"))
    return {
        "id": str(context.get("finding_id") or delivery.finding_id(dict(finding), index)),
        "finding_id": str(context.get("finding_id") or delivery.finding_id(dict(finding), index)),
        "core_finding_id": str(context.get("translation_core_finding_id") or ""),
        "type": str(context.get("finding_type") or ""),
        "category": str(context.get("category") or ""),
        "severity": str(context.get("severity") or ""),
        "status": status,
        "resolved": resolved,
        "segment_index": segment_index,
        "segment_number": context.get("segment_number"),
        "segment_id": (_segment_id(job_id, segment_index, pair)
                       if isinstance(segment_index, int) and not isinstance(segment_index, bool)
                       else None),
        "reason": str(context.get("reason") or ""),
        "summary": str(context.get("summary") or ""),
        "source": str(context.get("source") or ""),
        "target": str(context.get("target") or ""),
        "source_span": str(context.get("source_span") or ""),
        "target_span": str(context.get("target_span") or ""),
        "detected_text": str(context.get("detected_text") or ""),
        "explanation": str(context.get("explanation") or ""),
        "recommendation": str(context.get("recommendation") or ""),
        "confidence": context.get("confidence"),
        "detector": str(context.get("detector") or ""),
        "preferred_target": str(finding.get("preferred_target") or "").strip(),
        "suggested_target": str(finding.get("suggested_target") or "").strip(),
        "requires_human_confirmation": bool(context.get("requires_human_confirmation")),
        "stale_reason": context.get("stale_reason"),
        "review_event_id": context.get("review_event_id"),
        "evidence_refs": refs,
        "evidence_ids": evidence_ids,
        "evidence": evidence,
    }


def findings_view(job_id: str, data_dir: Path, *,
                  severities: Optional[str | Sequence[str]] = None) -> Dict[str, Any]:
    """Review findings with their source/review evidence."""
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    job_id, state = _state_or_raise(job_id, resolved)
    wanted = _parse_severities(severities, recovery=findings_command(job_id, resolved))
    findings = [item for item in state.get("findings") or []
                if isinstance(item, Mapping)]
    if wanted is not None:
        findings = [item for item in findings
                    if str(item.get("severity") or "") in wanted]
    rows = [_finding_row(job_id, state, finding, index)
            for index, finding in enumerate(findings)]
    from folith.application import operations as _operations  # noqa: PLC0415

    suggestions = list(_operations.consistency_repair_suggestions(
        job_id, state, source=_operations.SOURCE_CLI))
    return {
        "job_id": job_id,
        "severity": wanted,
        "count": len(rows),
        "findings": rows,
        "suggestion_count": len(suggestions),
        "repair_suggestions": suggestions,
    }


def consistency_view(job_id: str, data_dir: Path, *,
                     output: Optional[str] = None,
                     output_format: Optional[str] = None) -> Dict[str, Any]:
    """Read-only whole-book consistency report; optional explicit file export."""
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    job_id, state = _state_or_raise(job_id, resolved)
    from folith.application import operations as _operations  # noqa: PLC0415

    report = _operations.consistency_report(
        job_id, state, source=_operations.SOURCE_CLI)
    exported_path = ""
    used_format = ""
    if output is not None and str(output).strip():
        from folith import consistency_report as _report  # noqa: PLC0415

        target = Path(str(output)).expanduser()
        wanted = str(output_format or "").strip().lower()
        if not wanted:
            wanted = "json" if target.suffix.lower() == ".json" else "md"
        if wanted not in {"md", "markdown", "json"}:
            raise _fail(
                "invalid_arguments",
                f"不支持的导出格式：{output_format!r}（可用 markdown / json）。",
                hint="使用 --format md 或 --format json，或按 --output 后缀选择。",
                next_command=findings_command(job_id, resolved))
        try:
            exported_path = _report.export_report(report, target, format=wanted)
        except OSError as exc:
            raise _fail(
                "invalid_arguments",
                f"无法写入报告：{exc}",
                hint="请选择可写目录下的 --output 路径；不会改写数据目录或任务状态。",
                next_command=findings_command(job_id, resolved)) from exc
        used_format = "json" if wanted == "json" else "md"
        exported_path = str(Path(exported_path).resolve())
    return {
        "job_id": job_id,
        "count": int((report.get("summary") or {}).get("total_conflicts") or 0),
        "summary": report.get("summary") or {},
        "report": report,
        "exported_path": exported_path,
        "export_format": used_format,
    }


def names_view(job_id: str, data_dir: Path) -> Dict[str, Any]:
    """Book-wide entity/name check results with source evidence."""
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    job_id, state = _state_or_raise(job_id, resolved)
    from folith import consistency  # noqa: PLC0415
    from folith import entity_registry  # noqa: PLC0415
    from folith.engine import glossary_ops  # noqa: PLC0415

    pairs = [pair if isinstance(pair, Mapping) else {}
             for pair in state.get("pairs") or []]
    known_forms = list(consistency.collect_known_forms(state))
    registry = entity_registry.EntityRegistry(state.get("entity_registry") or [])
    names: List[Dict[str, Any]] = []
    for record in registry.records:
        occurrences = consistency.current_occurrences(
            record, pairs, known_forms=known_forms)
        evidence = []
        segment_ids = []
        for row in occurrences:
            index = row.get("index")
            stable = (_segment_id(job_id, index, pairs[index])
                      if isinstance(index, int) and 0 <= index < len(pairs) else None)
            if stable:
                segment_ids.append(stable)
            evidence.append({
                "segment_index": index,
                "segment_id": stable,
                "source": str(row.get("source") or ""),
                "target": str(row.get("target") or ""),
                "variants": list(row.get("variants") or []),
                "readonly": bool(row.get("readonly")),
            })
        names.append({
            "id": str(record.get("id") or ""),
            "source_form": str(record.get("source_form") or ""),
            "preferred_target": str(record.get("preferred_target") or ""),
            "observed_target": str(record.get("observed_target") or ""),
            "entity_type": str(record.get("entity_type") or ""),
            "behavior": str(record.get("behavior") or ""),
            "status": str(record.get("status") or ""),
            "provenance": str(record.get("provenance") or ""),
            "confidence": record.get("confidence"),
            "scope": str(record.get("scope") or ""),
            "aliases": list(record.get("aliases") or []),
            "accepted_variants": list(record.get("accepted_variants") or []),
            "notes": str(record.get("notes") or ""),
            "first_seen_segment": record.get("first_seen_segment"),
            "occurrences": list(record.get("occurrences") or []),
            "segment_ids": list(dict.fromkeys(segment_ids)),
            "evidence": evidence,
            "source_evidence": evidence,
        })
    raw_conflicts = glossary_ops.entity_consistency_queue(state)
    conflicts: List[Dict[str, Any]] = []
    for conflict_index, conflict in enumerate(raw_conflicts or []):
        if not isinstance(conflict, Mapping):
            continue
        rows = []
        for row in conflict.get("occurrences") or []:
            if not isinstance(row, Mapping):
                continue
            index = row.get("index")
            stable = (_segment_id(job_id, index, pairs[index])
                      if isinstance(index, int) and 0 <= index < len(pairs) else None)
            rows.append({**dict(row), "segment_id": stable})
        from folith import delivery  # noqa: PLC0415
        try:
            conflict_id = delivery.finding_id(dict(conflict), conflict_index)
        except Exception:  # noqa: BLE001
            conflict_id = str(conflict.get("id") or conflict.get("finding_id") or conflict_index)
        conflicts.append({
            "id": str(conflict.get("id") or conflict.get("finding_id") or conflict_id),
            "type": "entity_conflict",
            "severity": str(conflict.get("severity") or "actionable"),
            "source_form": str(conflict.get("source") or ""),
            "reason": str(conflict.get("reason") or ""),
            "preferred_target": str(conflict.get("preferred_target") or ""),
            "observed_targets": list(conflict.get("observed_targets") or []),
            "segment_index": conflict.get("segment_index"),
            "segment_indexes": list(conflict.get("segment_indexes") or []),
            "detector": str(conflict.get("detector") or ""),
            "occurrences": rows,
        })
    return {
        "job_id": job_id,
        "count": len(names),
        "names": names,
        "unresolved_count": len(conflicts),
        "conflicts": conflicts,
    }


def _validation_findings(job_id: str, state: Mapping[str, Any],
                         validation: Mapping[str, Any]) -> List[Dict[str, Any]]:
    from folith import delivery  # noqa: PLC0415

    findings: List[Dict[str, Any]] = []
    for issue in validation.get("issues") or []:
        if isinstance(issue, Mapping):
            findings.append({
                "source": "delivery_validation",
                "kind": "issue",
                "code": str(issue.get("code") or ""),
                "severity": str(issue.get("severity") or "blocking"),
                "type": "invariant",
                "segment_index": (issue.get("segment_index")
                                  if isinstance(issue.get("segment_index"), int) else None),
                "message": str(issue.get("message") or ""),
            })
    for item in validation.get("blocking_findings") or []:
        if not isinstance(item, Mapping):
            continue
        findings.append({
            "source": "deterministic_qa",
            "kind": "finding",
            "code": str(item.get("code") or item.get("invariant_code") or ""),
            "severity": "blocking",
            "type": str(item.get("type") or "check"),
            "category": str(item.get("category") or ""),
            "detector": str(item.get("detector") or ""),
            "segment_index": (item.get("segment_index")
                              if isinstance(item.get("segment_index"), int) else None),
            "message": str(item.get("summary") or item.get("reason")
                           or item.get("message") or ""),
        })
    for item in validation.get("entity_findings") or []:
        if not isinstance(item, Mapping):
            continue
        findings.append({
            "source": "entity_consistency",
            "kind": "entity_conflict",
            "code": "",
            "severity": str(item.get("severity") or "actionable"),
            "type": "entity_conflict",
            "category": str(item.get("category") or "terminology_consistency"),
            "detector": str(item.get("detector") or ""),
            "segment_index": (item.get("segment_index")
                              if isinstance(item.get("segment_index"), int) else None),
            "message": str(item.get("reason") or item.get("summary") or ""),
            "source_form": str(item.get("source") or ""),
            "preferred_target": str(item.get("preferred_target") or ""),
            "observed_targets": list(item.get("observed_targets") or []),
        })
    for index, item in enumerate(delivery.unresolved_blocking(state_dict(state))):
        if not isinstance(item, Mapping):
            continue
        try:
            identifier = delivery.finding_id(dict(item), index)
        except Exception:  # noqa: BLE001
            identifier = str(item.get("finding_id") or item.get("id") or index)
        findings.append({
            "source": "persisted_finding",
            "kind": "finding",
            "code": "",
            "severity": str(item.get("severity") or "blocking"),
            "type": str(item.get("type") or "check"),
            "category": str(item.get("category") or ""),
            "detector": str(item.get("detector") or ""),
            "segment_index": (item.get("segment_index")
                              if isinstance(item.get("segment_index"), int) else None),
            "message": str(item.get("summary") or item.get("reason")
                           or item.get("message") or ""),
            "id": identifier,
        })
    deduped: List[Dict[str, Any]] = []
    seen = set()
    for item in findings:
        key = (item.get("source"), item.get("code"), item.get("type"),
               item.get("segment_index"), item.get("message"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def state_dict(state: Mapping[str, Any]) -> Dict[str, Any]:
    return dict(state)


def _inspect_job_fidelity(
    job_id: str,
    state: Dict[str, Any],
    *,
    artifact_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Read-only structural fidelity check for a job's latest exported artifact."""
    import json
    import core  # noqa: PLC0415
    from folith.fidelity import detect_format, inspect_delivery_fidelity  # noqa: PLC0415

    filename = str(state.get("filename") or "")
    source_bytes = core.load_source(job_id)
    src_fmt = detect_format(filename, source_bytes)

    exported_bytes: Optional[bytes] = None
    exported_name = ""
    exporter_report: Optional[Dict[str, Any]] = None

    if artifact_path:
        path_obj = Path(str(artifact_path)).expanduser()
        exported_name = path_obj.name
        if path_obj.is_file():
            try:
                exported_bytes = path_obj.read_bytes()
            except OSError:
                exported_bytes = None
    else:
        snapshots = core.list_delivery_snapshots(job_id)
        if snapshots:
            latest = max(snapshots, key=lambda item: int(item.get("snapshot_version") or 0))
            ver = int(latest.get("snapshot_version") or 0)
            asset_names = [
                str(item.get("name") or "")
                for item in (latest.get("assets") or [])
                if isinstance(item, dict) and item.get("name")
            ]
            preferred: Dict[str, tuple[tuple[str, str], ...]] = {
                "docx": (
                    ("original_format.docx", "original_format_report.json"),
                    ("translation.docx", "docx_export_report.json"),
                ),
                "epub": (("translation.epub", "epub_export_report.json"),),
                "markdown": (("translation.md", "markdown_export_report.json"),),
                "txt": (
                    ("translation.docx", "docx_export_report.json"),
                    ("translation.epub", "epub_export_report.json"),
                ),
                "pdf": (
                    ("original_layout.pdf", "original_layout_report.json"),
                    ("translation.pdf", ""),
                ),
                "csv": (("translation.csv", "tabular_export_report.json"),),
                "tsv": (("translation.tsv", "tabular_export_report.json"),),
                "json": (("translation.json", "tabular_export_report.json"),),
                "po": (("translation.po", "tabular_export_report.json"),),
                "rpy": (("translation.rpy", "tabular_export_report.json"),),
                "yaml": (
                    ("translation.yaml", "tabular_export_report.json"),
                    ("translation.yml", "tabular_export_report.json"),
                ),
                "xlsx": (("translation.xlsx", "tabular_export_report.json"),),
            }
            for asset_candidate, report_candidate in preferred.get(src_fmt, ()):
                if asset_candidate in asset_names:
                    apath = core.delivery_snapshot_asset_path(job_id, ver, asset_candidate)
                    if apath.is_file():
                        exported_bytes = apath.read_bytes()
                        exported_name = asset_candidate
                        if report_candidate and report_candidate in asset_names:
                            rpath = core.delivery_snapshot_asset_path(job_id, ver, report_candidate)
                            if rpath.is_file():
                                try:
                                    parsed = json.loads(rpath.read_text(encoding="utf-8"))
                                    if isinstance(parsed, dict):
                                        exporter_report = parsed
                                except (OSError, ValueError):
                                    exporter_report = None
                        break

    return inspect_delivery_fidelity(
        state,
        source_bytes,
        exported_bytes,
        source_filename=filename,
        exported_filename=exported_name,
        exporter_report=exporter_report,
    )


def validate_view(
    job_id: str,
    data_dir: Path,
    *,
    fidelity: bool = False,
    artifact_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Run deterministic checks + delivery pre-check; same blockers as GUI."""
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    job_id, state = _state_or_raise(job_id, resolved)
    from folith.application.delivery_precheck import (  # noqa: PLC0415
        delivery_precheck, issue_messages as render_issue_messages,
    )

    precheck = delivery_precheck(job_id, state, project_gate=True)
    state = precheck["state"]
    validation = precheck["validation"]
    delivery = precheck["delivery"]
    findings = _validation_findings(job_id, state, validation)
    runtime = get_job_runtime(job_id, state)
    can_deliver = bool(precheck["can_deliver"])
    issue_messages = render_issue_messages(precheck)
    scope = page_scope_for_state(state)
    if scope and scope.get("partial"):
        issue_messages = [*issue_messages, str(scope.get("note") or "")]
        issue_messages = [message for message in issue_messages if message]
    blocking = bool(precheck["blocking"])
    has_blockers = bool(blocking
                        or precheck["blocking_count"] > 0
                        or (delivery.get("review_gate_required")
                            and not delivery.get("review_gate_ready"))
                        or delivery.get("review_required"))
    status = "pass" if can_deliver else ("fail" if has_blockers else "not_ready")
    payload = {
        "job_id": job_id,
        "status": status,
        "validation_status": str(validation.get("status") or ""),
        "blocking": blocking,
        "has_blockers": has_blockers,
        "blocking_count": int(precheck["blocking_count"]),
        "can_deliver": can_deliver,
        "issues": issue_messages,
        "validation_issues": list(validation.get("issues") or []),
        "review_issues": issue_messages,
        "blockers": list(precheck.get("blockers") or []),
        "findings": findings,
        "entity_conflicts": len(validation.get("entity_findings") or []),
        "review_required": bool(delivery.get("review_required")),
        "review_gate_required": bool(delivery.get("review_gate_required")),
        "review_gate_ready": bool(delivery.get("review_gate_ready")),
        "delivery": delivery,
        "next_action": _next_action(job_id, runtime.status, delivery, state=state),
    }
    add_scope_fields(payload, scope)
    if fidelity:
        payload["fidelity"] = _inspect_job_fidelity(
            job_id, state, artifact_path=artifact_path,
        )
    return payload
