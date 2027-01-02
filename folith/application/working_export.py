"""Working-copy export plan and shared delivery validation (#1053).

The CLI dry-run and the real ``export --working`` run both consume this plan:
one asset inventory (including conditional and impossible artifacts), one
delivery validation, and one list of blocker reasons.  It is pure: it never
writes task state, snapshots or output files.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping


def _core():
    import core  # noqa: PLC0415

    return core


def _as_list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _blocker(code: str, message: str, *, severity: str = "blocking",
             source: str = "validation") -> Dict[str, Any]:
    return {"code": str(code or ""), "message": str(message or ""),
            "severity": severity, "source": source}


def validation_summary(state: Mapping[str, Any],
                       validation: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    """Normalise the shared delivery validation for export and wait views.

    ``blockers`` holds only what stops a *working* draft.  Paragraphs without a
    translation are listed under ``untranslated`` instead: the draft keeps their
    source text, and only the formal delivery waits for them (#1229).
    """
    from folith import working_draft
    from folith.delivery import is_untranslated_target_blocker
    from folith.engine import delivery_state

    if validation is None:
        validation = delivery_state.validate_delivery_translation_state(dict(state))
    validation = validation if isinstance(validation, Mapping) else {}
    untranslated = working_draft.untranslated_segments(state)
    state = dict(state)
    skipped = 0
    reason_codes: List[str] = []
    blockers: List[Dict[str, Any]] = []

    def add_code(code: Any) -> None:
        text = str(code or "").strip()
        if text and text not in reason_codes:
            reason_codes.append(text)

    def add_blocker(code: Any, message: Any, *, severity: str = "blocking",
                    segment: Any = None) -> None:
        text = str(message or "").strip()
        if not text:
            return
        add_code(code)
        blocker = _blocker(str(code or ""), text, severity=severity)
        if isinstance(segment, int) and not isinstance(segment, bool):
            blocker["segment"] = segment + 1
        blockers.append(blocker)

    for issue in _as_list(validation.get("issues")):
        if not isinstance(issue, Mapping):
            add_blocker("validation_issue", issue, severity="blocking")
            continue
        if is_untranslated_target_blocker(state, issue):
            skipped += 1
            continue
        severity = str(issue.get("severity") or "blocking")
        if severity != "blocking":
            add_code(issue.get("code") or issue.get("invariant_code"))
            continue
        add_blocker(issue.get("code") or issue.get("invariant_code"),
                    issue.get("message") or issue.get("reason")
                    or issue.get("summary") or "译文未通过交付检查",
                    severity=severity, segment=issue.get("segment_index"))
    for finding in _as_list(validation.get("blocking_findings")):
        if not isinstance(finding, Mapping):
            continue
        if is_untranslated_target_blocker(state, finding):
            skipped += 1
            continue
        add_blocker(finding.get("invariant_code") or finding.get("code")
                    or finding.get("type") or "blocking_finding",
                    finding.get("summary") or finding.get("reason")
                    or finding.get("message") or "译文未通过交付检查",
                    segment=finding.get("segment_index"))
    blocking = bool(blockers) or (bool(validation.get("blocking")) and not skipped)
    if blocking and not blockers:
        add_blocker("validation_blocked", "译文未通过交付检查")
    if blocking:
        add_code("validation_blocked")
    if not state.get("p2_done"):
        add_code("translation_incomplete")
        if not blockers:
            blockers.append(_blocker("translation_incomplete",
                                     "这个任务还没有可导出的译文。",
                                     source="translation"))
    exportable = bool(state.get("p2_done")) and not blocking
    summary = {
        "exportable": exportable,
        "blocking": blocking,
        "blockers": blockers,
        "reason_codes": reason_codes,
        "validation_status": str(validation.get("status") or ""),
    }
    if untranslated and state.get("p2_done"):
        summary["untranslated"] = {
            "count": len(untranslated), "segments": untranslated,
            "summary": f"{len(untranslated)} 段没有译文，工作稿保留原文并标注："
                       f"第 {working_draft.format_segments(untranslated)} 段",
        }
    return summary


def business_status(job_id: str, state: Mapping[str, Any], *,
                    precheck: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    """Separate execution/translation/review/export/freeze business goals.

    Status, wait and the review board all need the same answers.  The basis is
    the shared :func:`delivery_precheck` projection plus
    ``next_step.translation_complete``; CLI wait targets only read these fields.
    """
    from folith.application.next_step import translation_complete
    from folith.application.delivery_precheck import delivery_precheck

    if precheck is None:
        precheck = delivery_precheck(job_id, state, project_gate=True)
    precheck = precheck if isinstance(precheck, Mapping) else {}
    validation = precheck.get("validation") if isinstance(
        precheck.get("validation"), Mapping) else {}
    working = validation_summary(state, validation)
    translated = bool(translation_complete(state))
    review = precheck.get("review") if isinstance(precheck.get("review"), Mapping) else {}
    review_required = bool(review.get("required"))
    review_ready = bool(review.get("ready"))
    review_status = str(review.get("status") or "").strip()
    reviewed = bool(translated and (not review_required or review_ready))
    delivery = precheck.get("delivery") if isinstance(precheck.get("delivery"), Mapping) else {}
    snapshot = delivery.get("snapshot") if isinstance(delivery.get("snapshot"), Mapping) else {}
    snapshot_current = bool(snapshot.get("current"))
    snapshot_diverged = bool(snapshot.get("diverged"))
    can_freeze = bool(precheck.get("can_deliver"))
    deliverable = bool(can_freeze or snapshot_current)
    deliverable_blockers = list(precheck.get("blockers") or [])
    seen_blockers = {(str(item.get("code") or ""), str(item.get("message") or ""))
                     for item in deliverable_blockers if isinstance(item, Mapping)}
    for item in working["blockers"]:
        key = (str(item.get("code") or ""), str(item.get("message") or ""))
        if key not in seen_blockers:
            deliverable_blockers.append(item)
            seen_blockers.add(key)
    if working.get("untranslated"):
        deliverable_blockers.append(
            _blocker("empty_target", working["untranslated"]["summary"]))
    from folith import task_usage  # noqa: PLC0415

    review_view = task_usage.review_view(
        state.get("review_stats") if isinstance(state.get("review_stats"), Mapping) else {})
    review_payload = {"required": review_required, "ready": review_ready,
                      "status": review_status, "complete": reviewed}
    if (review_view["batches_reviewed"]
            or review_view["batches_skipped_low_risk"]
            or review_view["review_trigger_counts"]):
        review_payload.update({
            "batches_reviewed": review_view["batches_reviewed"],
            "batches_skipped_low_risk": review_view["batches_skipped_low_risk"],
            "review_trigger_counts": review_view["review_trigger_counts"],
        })
    return {
        "translated": translated,
        "reviewed": reviewed,
        "deliverable": deliverable,
        "working_exportable": bool(working["exportable"]),
        "can_freeze": can_freeze,
        "review_status": review_status,
        "review_required": review_required,
        "review_ready": review_ready,
        "snapshot_current": snapshot_current,
        "snapshot_diverged": snapshot_diverged,
        "working_export": working,
        "deliverable_status": {
            "ready": deliverable,
            "can_freeze": can_freeze,
            "snapshot_current": snapshot_current,
            "snapshot_diverged": snapshot_diverged,
            "reason_codes": list(delivery.get("reason_codes") or []),
            "blockers": deliverable_blockers,
        },
        "translation": {"complete": translated,
                         "status": "complete" if translated else "incomplete"},
        "review": review_payload,
    }


def _asset_entry(name: str, status: str, reason: str = "") -> Dict[str, str]:
    return {"name": name, "status": status, "reason": str(reason or "")}


def _plan_entries(job_id: str, state: Mapping[str, Any]) -> list[Dict[str, str]]:
    """Mirror the conditional asset branches in ``core._delivery_asset_bundle``.

    Statuses: ``definite`` is produced whenever the bundle builds; ``conditional``
    may be skipped by a documented renderer/reader condition; ``impossible``
    cannot exist for this source and carries the skip reason.
    """
    core = _core()
    from folith import verbatim_blocks as _verbatim
    from folith.engine import delivery_state
    from folith.engine.segments import excluded_segments_manifest
    from folith import academic_writer

    entries: Dict[str, Dict[str, str]] = {}

    def add(name: str, status: str, reason: str = "") -> None:
        current = entries.get(name)
        if current is None:
            entries[name] = _asset_entry(name, status, reason)
        elif current["status"] != "definite" and status == "definite":
            entries[name] = _asset_entry(name, status)
        elif current["status"] == "impossible" and status != "impossible":
            entries[name] = _asset_entry(name, status, reason)

    filename = str(state.get("filename") or "")
    try:
        source = core.load_source(job_id)
    except Exception:  # noqa: BLE001 - a missing source is reported on the asset
        source = None
    configured = state.get("delivery_config")
    if isinstance(configured, Mapping) and configured:
        config = core.normalize_delivery_config(
            dict(configured), enable_report=state.get("report_enabled", False),
            enable_annotate=state.get("enable_annotate", False))
        pairs = _verbatim.delivery_pairs(dict(state))
        if state.get("source_cleanup_done"):
            add("source_cleanup.json", "definite")
        if state.get("p2_done") and pairs:
            if config.get("deliver_plain_docx"):
                add("translation.docx", "definite")
                add("docx_export_report.json", "definite")
            if config.get("deliver_original_docx"):
                if delivery_state.original_format_docx_applicable(filename, source):
                    add("original_format.docx", "definite")
                    add("original_format_report.json", "definite")
                else:
                    add("original_format.docx", "impossible",
                        "original-format DOCX requires a DOCX source")
            if config.get("deliver_bilingual_docx"):
                add("bilingual.docx", "definite")
            if config.get("deliver_pdf"):
                add("translation.pdf", "definite")
            if config.get("deliver_original_pdf"):
                if delivery_state.original_layout_pdf_applicable(filename, source):
                    reason = ("requires a readable PDF source and deliverable "
                              "page geometry; skipped if the renderer reports "
                              "unmapped or unfinished pages")
                    add("original_layout.pdf", "conditional", reason)
                    add("original_layout_report.json", "conditional", reason)
                else:
                    add("original_layout.pdf", "impossible",
                        "original-layout rendering requires a PDF source")
            suffix = Path(filename).suffix.lower()
            for flag, primary, report in (
                    ("deliver_epub", "translation.epub", "epub_export_report.json"),
                    ("deliver_bilingual_epub", "bilingual.epub",
                     "bilingual_epub_export_report.json")):
                if not config.get(flag):
                    continue
                if suffix in {".docx", ".pdf", ".epub", ".txt", ".md", ".markdown"}:
                    reason = ("requires a readable source in a supported format; "
                              "skipped if the EPUB builder reports an error")
                    add(primary, "conditional", reason)
                    add(report, "conditional", reason)
                else:
                    add(primary, "impossible",
                        "EPUB export does not support this source format")
            if config.get("deliver_markdown"):
                if suffix in {".md", ".markdown"} and source:
                    add("translation.md", "definite")
                    add("markdown_export_report.json", "definite")
                else:
                    add("translation.md", "impossible",
                        "original-format Markdown requires a .md source")
            if config.get("deliver_original_tabular"):
                from folith.tabular.export import tabular_asset_name  # noqa: PLC0415
                from folith.tabular.pipeline import is_tabular_filename  # noqa: PLC0415
                if is_tabular_filename(filename) and source:
                    add(tabular_asset_name(filename), "definite")
                    add("tabular_export_report.json", "definite")
                else:
                    add("translation.tabular", "impossible",
                        "original-tabular export requires a tabular/KV source")
            if config.get("enable_annotate"):
                add("annotated_bilingual.docx", "definite")
            for flag, name in (
                    ("deliver_terms_xlsx", "terms.xlsx"),
                    ("deliver_tbx", "terms.tbx"),
                    ("deliver_tmx", "memory.tmx"),
                    ("deliver_jsonl", "bilingual.jsonl"),
                    ("deliver_evidence", "segment_evidence.jsonl"),
                    ("deliver_review_report", "review_report.md")):
                if config.get(flag):
                    add(name, "definite")
        excluded = excluded_segments_manifest(dict(state))
        if excluded.get("count") or excluded.get("verbatim_blocks"):
            add("excluded_segments.md", "definite")
            add("excluded_segments.json", "definite")
        if config.get("deliver_cases"):
            try:
                selected = core.load_academic_artifact(job_id, "selected_cases")
            except Exception:  # noqa: BLE001
                selected = None
            if selected:
                add("selected_cases.json", "definite")
            else:
                add("selected_cases.json", "impossible",
                    "no selected_cases artifact is available")
        if config.get("deliver_academic_workspace"):
            try:
                artifact_dir = Path(core.job_dir(job_id))
                names = ("research_model", "argument_plan", "selected_cases",
                         "outline", "case_analysis_plans",
                         "human_evidence_questions")
                found = any(
                    (artifact_dir / str(academic_writer.ARTIFACT_FILES[name])).is_file()
                    for name in names)
            except Exception:  # noqa: BLE001
                found = False
            if found:
                add("academic_workspace.zip", "conditional",
                    "written when academic workspace artifacts are present")
            else:
                add("academic_workspace.zip", "impossible",
                    "no academic workspace artifacts are available")
        if config.get("enable_report") and state.get("p3_md"):
            add("report.docx", "conditional",
                "requires a renderable report DOCX")
            add("report.md", "definite")
        add("delivery_manifest.json", "definite")
        return list(entries.values())

    # Legacy jobs without a saved delivery selection retain their historical
    # bundle; mirror that branch too so dry-run is honest for old tasks.
    add("delivery_manifest.json", "definite")
    if state.get("p1_done") and state.get("paras"):
        add("stage1_cleaned.docx", "definite")
    if state.get("source_cleanup_done"):
        add("source_cleanup.json", "definite")
    if state.get("auto_terms"):
        add("auto_terms.xlsx", "definite")
    if state.get("p2_done") and state.get("pairs"):
        add("stage2_bilingual.docx", "definite")
    if state.get("p3_md"):
        add("stage3_report.docx", "conditional",
            "requires a renderable report DOCX")
    for name in ("terms.tbx", "memory.tmx", "bilingual.jsonl"):
        add(name, "definite")
    excluded = excluded_segments_manifest(dict(state))
    if excluded.get("count") or excluded.get("verbatim_blocks"):
        add("excluded_segments.md", "definite")
        add("excluded_segments.json", "definite")
    if state.get("p2_done"):
        add("segment_evidence.jsonl", "definite")
        if state.get("findings"):
            add("review_report.md", "definite")
    return list(entries.values())


def working_export_plan(job_id: str, state: Mapping[str, Any], *,
                        validation: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    """One pure plan for dry-run and real ``export --working``."""
    summary = validation_summary(state, validation)
    entries = _plan_entries(job_id, state)
    definite = [item["name"] for item in entries if item["status"] == "definite"]
    conditional = [item for item in entries if item["status"] == "conditional"]
    impossible = [item for item in entries if item["status"] == "impossible"]
    return {
        **summary,
        "files": entries,
        "definite_files": definite,
        "conditional_files": conditional,
        "impossible_files": impossible,
    }
