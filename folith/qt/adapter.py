"""Qt-free adapter between the desktop client and the existing business core.

The client owns presentation only.  Everything that can destroy, invent or
falsify user work — job state, the translation worker, drafts, review decisions,
the delivery gate and its immutable snapshots — stays in ``core`` and is called
through this module.  Two rules make that real:

* nothing here imports Qt, so every operation is testable without a display;
* nothing here writes job state by hand, so the UI can never become a second
  source of truth (``core`` owns the format, the locks and the journal).

Errors are surfaced, never swallowed: a failing call returns or raises a message
the window will show, and "nothing happened" is never reported as success.
"""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile  # noqa: F401 - compatibility seam for file-action tests
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from folith.desktop import diagnostics as desktop_diagnostics
from folith.desktop import exit_flow
from folith.desktop import file_actions
from folith.desktop import legacy_import
from folith.desktop import paths as desktop_paths
from folith import role_events as _role_events
from folith import source_languages as _source_languages
from folith.subprocess_bounds import run_bounded as _run_bounded
# Architecture Phase 1/3: the shared, frontend-neutral application layer.  Qt only
# translates `EngineConfig` into it and adapts desktop-specific values back out.
from folith.application import (
    MAX_SOURCE_BYTES,
    GUI_SOURCE_SUFFIXES as SOURCE_SUFFIXES,
    is_supported_gui_source as is_supported_source,
    gui_source_suffix_problem as _source_suffix_problem,
)
from folith.application import commands as _commands
from folith.application import read_models as _read_models
from folith.application import batch_size as _batch_size
from folith.application import task_setup as _task_setup
from folith.application.settings import (
    DEFAULT_STYLE_RULES as _DEFAULT_STYLE_RULES,
    SettingsSources as _SettingsSources,
    resolve_effective_settings as _resolve_settings,
)

import core


# Kept as an alias so the window can ask "is this job still working?" without
# importing a second copy of the product's status vocabulary.
ACTIVE_STATUSES = exit_flow.ACTIVE_STATUSES

from .target_languages import TARGET_LANGUAGES

DEFAULT_STYLE_RULES = _DEFAULT_STYLE_RULES

# A single document larger than this is refused up front instead of being read
# into memory and then failing deep inside the pipeline.  The limit is a guard
# against an accidental pick (a disk image, a video), not a product boundary.
# The accepted formats and the size cap come from the shared application
# contract, so the desktop client can never advertise a format the core engine
# cannot actually ingest.
SUPPORTED_SUFFIXES = SOURCE_SUFFIXES  # compatibility alias for existing callers


# ================= engine configuration =================

from .engine_config import EngineConfig

from folith.application.errors import AdapterError
from folith.application.workspace import (
    ACTIONABLE_FILTER_GROUPS as ACTIONABLE_FILTER_GROUPS,
    CANDIDATE_DECISIONS as CANDIDATE_DECISIONS,
    CASE_ARTIFACTS as CASE_ARTIFACTS,
    CONFLICT_KIND_LABELS as CONFLICT_KIND_LABELS,
    DeltaBatch as DeltaBatch,
    DeltaIdle as DeltaIdle,
    DeltaLegacyMode as DeltaLegacyMode,
    DeltaResyncRequired as DeltaResyncRequired,
    DeltaSegment as DeltaSegment,
    DeltaSnapshotChanged as DeltaSnapshotChanged,
    FOLLOWUP_PARTS as FOLLOWUP_PARTS,
    GATE_HINTS as GATE_HINTS,
    GLOSSARY_STATUS_LABELS as GLOSSARY_STATUS_LABELS,
    IMPORT_WIZARD_KINDS as IMPORT_WIZARD_KINDS,
    LITERATURE_SUFFIXES as LITERATURE_SUFFIXES,
    MAX_TERMBASE_BYTES as MAX_TERMBASE_BYTES,
    PROFILE_FIELDS as PROFILE_FIELDS,
    PROFILE_SAMPLE_PAGES as PROFILE_SAMPLE_PAGES,
    REPORT_ARTIFACTS as REPORT_ARTIFACTS,
    REPORT_REPAIR_LABELS as REPORT_REPAIR_LABELS,
    REPORT_REPAIR_SCOPES as REPORT_REPAIR_SCOPES,
    RESOLVE_CONFIRMED as RESOLVE_CONFIRMED,
    RESOLVE_CONFIRMED_OPEN as RESOLVE_CONFIRMED_OPEN,
    RESOLVE_PRESERVED as RESOLVE_PRESERVED,
    SEGMENT_NOTES_FILE as SEGMENT_NOTES_FILE,
    SEGMENT_TERM_LIMIT as SEGMENT_TERM_LIMIT,
    START_WINDOW_SECONDS as START_WINDOW_SECONDS,
    STRUCTURE_OPERATIONS as STRUCTURE_OPERATIONS,
    STYLE_ADJUSTMENTS as STYLE_ADJUSTMENTS,
    SegmentRow as SegmentRow,
    TERMBASE_SUFFIXES as TERMBASE_SUFFIXES,
    THINKING_MODE_LABELS as THINKING_MODE_LABELS,
    VISION_REASONING_LABELS as VISION_REASONING_LABELS,
    WorkbenchNeedResync as WorkbenchNeedResync,
    _EST_CALLS_PER_BATCH as _EST_CALLS_PER_BATCH,
    _EST_CHARS_PER_SCANNED_PAGE as _EST_CHARS_PER_SCANNED_PAGE,
    _EST_FEEDBACK_SHARE as _EST_FEEDBACK_SHARE,
    _EST_FEEDBACK_TOKENS_PER_CALL as _EST_FEEDBACK_TOKENS_PER_CALL,
    _EST_PARAGRAPH_FEEDBACK_SHARE as _EST_PARAGRAPH_FEEDBACK_SHARE,
    _EST_PARAGRAPH_FEEDBACK_TOKENS_PER_CALL as _EST_PARAGRAPH_FEEDBACK_TOKENS_PER_CALL,
    _EST_PARAGRAPH_REPAIR_CALLS as _EST_PARAGRAPH_REPAIR_CALLS,
    _EST_PARAGRAPH_REVIEW_SHARE as _EST_PARAGRAPH_REVIEW_SHARE,
    _EST_PARAGRAPH_REVIEW_TOKENS_PER_CALL as _EST_PARAGRAPH_REVIEW_TOKENS_PER_CALL,
    _EST_PARAGRAPH_TOKENS_PER_CALL as _EST_PARAGRAPH_TOKENS_PER_CALL,
    _EST_PARAGRAPH_TOKENS_PER_CHAR as _EST_PARAGRAPH_TOKENS_PER_CHAR,
    _EST_PARAGRAPH_UNIT_CHARS as _EST_PARAGRAPH_UNIT_CHARS,
    _EST_REVIEW_CALLS_PER_TRANSLATION as _EST_REVIEW_CALLS_PER_TRANSLATION,
    _EST_REVIEW_PER_CHAR as _EST_REVIEW_PER_CHAR,
    _EST_SECONDS as _EST_SECONDS,
    _EST_TOKENS_PER_CALL as _EST_TOKENS_PER_CALL,
    _EST_TOKENS_PER_CHAR as _EST_TOKENS_PER_CHAR,
    _EST_UNDERSTANDING_CHARS_PER_CALL as _EST_UNDERSTANDING_CHARS_PER_CALL,
    _EST_UNDERSTANDING_PER_CHAR as _EST_UNDERSTANDING_PER_CHAR,
    _GLOSSARY_FIELDS as _GLOSSARY_FIELDS,
    _ORIGIN_TEXT as _ORIGIN_TEXT,
    _PROFILE_WARNING as _PROFILE_WARNING,
    _UNDERSTANDING_WARNING as _UNDERSTANDING_WARNING,
    _UNSAFE_NAME as _UNSAFE_NAME,
    _WARNING_DETAIL as _WARNING_DETAIL,
    _accept_task_term as _accept_task_term,
    _against_project_terms as _against_project_terms,
    _cached_candidate_rows as _cached_candidate_rows,
    _case_result as _case_result,
    _checked as _checked,
    _conflict_rows as _conflict_rows,
    _cost_report_group as _cost_report_group,
    _cost_token_text as _cost_token_text,
    _cost_usage_text as _cost_usage_text,
    _decided_keys as _decided_keys,
    _delivery_asset_record as _delivery_asset_record,
    _delivery_snapshot_manifest as _delivery_snapshot_manifest,
    _estimate_batch_strategy as _estimate_batch_strategy,
    _glossary_entries as _glossary_entries,
    _group_entity_conflicts as _group_entity_conflicts,
    _jobs_by_project as _jobs_by_project,
    _launch_in_flight as _launch_in_flight,
    _launch_requested_at as _launch_requested_at,
    _launch_requested_lock as _launch_requested_lock,
    _log_text as _log_text,
    _merge_glossary_rows as _merge_glossary_rows,
    _move_view as _move_view,
    _note_launch_requested as _note_launch_requested,
    _notes_path as _notes_path,
    _pair_status as _pair_status,
    _para_text as _para_text,
    _paragraph_batches as _paragraph_batches,
    _paragraph_estimate as _paragraph_estimate,
    _pending_rows as _pending_rows,
    _pick as _pick,
    _promote_accepted_term as _promote_accepted_term,
    _readonly_error as _readonly_error,
    _reconcile_delivery_gate_for_preview as _reconcile_delivery_gate_for_preview,
    _repetition_key as _repetition_key,
    _review_payload as _review_payload,
    _review_role_problem as _review_role_problem,
    _rough_tokens as _rough_tokens,
    _segment_candidates as _segment_candidates,
    _size_after_plan as _size_after_plan,
    _source_name as _source_name,
    _source_size_cache as _source_size_cache,
    _structure_call as _structure_call,
    _task_entry as _task_entry,
    _term_in as _term_in,
    _term_usage as _term_usage,
    _warning_reason as _warning_reason,
    _wizard_read_bytes as _wizard_read_bytes,
    _wizard_stream as _wizard_stream,
    _wizard_tmx_preview as _wizard_tmx_preview,
    _wizard_write_terms as _wizard_write_terms,
    _write_bytes_atomically as _write_bytes_atomically,
    _yes as _yes,
    accept_candidate_with as accept_candidate_with,
    accept_entity_variants as accept_entity_variants, accept_book_bible_candidates as accept_book_bible_candidates,
    accept_review_item as accept_review_item,
    accept_review_items as accept_review_items,
    activity_events as activity_events,
    activity_signature as activity_signature,
    add_delivery_outputs as add_delivery_outputs,
    add_glossary_entry as add_glossary_entry,
    add_project_term as add_project_term,
    adopt_candidate as adopt_candidate,
    analyze_outline_recovery as analyze_outline_recovery,
    analyze_segment_decisions as analyze_segment_decisions,
    answer_report_question as answer_report_question,
    apply_concept_revision as apply_concept_revision, apply_consistency_repair as apply_consistency_repair,
    apply_entity_repair as apply_entity_repair,
    apply_suggested_translation as apply_suggested_translation,
    apply_terminology_replacement as apply_terminology_replacement,
    apply_workbench_delta as apply_workbench_delta,
    archive_project as archive_project,
    ask_about_segment as ask_about_segment,
    assign_jobs_to_project as assign_jobs_to_project,
    attach_literature as attach_literature,
    attach_report_template as attach_report_template,
    attach_termbase as attach_termbase,
    available_actions as available_actions,
    batch_apply_entity_repair as batch_apply_entity_repair,
    bind_state_hint as bind_state_hint,
    bypass_glossary_freeze as bypass_glossary_freeze,
    cancel_job as cancel_job,
    case_views as case_views,
    clear_draft as clear_draft,
    clear_project_memory as clear_project_memory,
    clear_report_template as clear_report_template,
    clear_vision_connection as clear_vision_connection,
    concept_workflow_view as concept_workflow_view, consistency_repair_suggestions as consistency_repair_suggestions,
    confirm_source_segment as confirm_source_segment,
    copy_delivery_assets as copy_delivery_assets,
    create_project as create_project,
    decide_candidate as decide_candidate,
    decide_candidates as decide_candidates,
    decide_review_item as decide_review_item,
    delete_empty_segment as delete_empty_segment,
    delete_glossary_entry as delete_glossary_entry,
    delete_job as delete_job,
    delete_project as delete_project,
    deliver as deliver,
    delivery_archive_bytes as delivery_archive_bytes,
    delivery_archive_name as delivery_archive_name,
    delivery_asset_info as delivery_asset_info,
    delivery_default_asset_name as delivery_default_asset_name,
    delivery_file_name as delivery_file_name,
    delivery_folder_path as delivery_folder_path,
    delivery_preview as delivery_preview,
    delivery_save_plan as delivery_save_plan,
    delivery_snapshots as delivery_snapshots,
    delivery_supplement_view as delivery_supplement_view,
    delta_enabled as delta_enabled,
    discard_all_drafts as discard_all_drafts,
    discard_candidate as discard_candidate,
    document_counts as document_counts,
    drafts_signature as drafts_signature,
    edit_segment_source as edit_segment_source,
    entity_repair_preview as entity_repair_preview,
    exclude_fragments as exclude_fragments,
    exclude_scope as exclude_scope,
    exclude_segment as exclude_segment,
    excluded_segments as excluded_segments,
    execute_source_update as execute_source_update,
    explain_failure as explain_failure,
    explain_review_item as explain_review_item,
    export_current_assets as export_current_assets,
    export_plan as export_plan,
    export_project_memory_to as export_project_memory_to,
    export_report as export_report, export_book_bible as export_book_bible,
    extraction_report_view as extraction_report_view,
    find_in_targets as find_in_targets,
    findings as findings,
    followup_view as followup_view,
    forget_launch_requested as forget_launch_requested,
    freeze_glossary as freeze_glossary,
    friendly_gate_message as friendly_gate_message,
    glossary_view as glossary_view, book_bible_view as book_bible_view, consistency_report_view as consistency_report_view, export_consistency_report as export_consistency_report,
    import_project_memory_from as import_project_memory_from,
    import_wizard_export_report as import_wizard_export_report,
    import_wizard_preflight as import_wizard_preflight,
    import_wizard_project_choices as import_wizard_project_choices,
    import_wizard_run as import_wizard_run,
    include_segment as include_segment,
    insert_after as insert_after,
    is_actionable_review_item as is_actionable_review_item,
    job_carry_counts as job_carry_counts,
    job_is_active as job_is_active,
    job_is_alive as job_is_alive,
    job_name_for_delete as job_name_for_delete,
    job_start_in_flight as job_start_in_flight,
    job_summaries_for_move as job_summaries_for_move,
    keep_all_local_conflicts as keep_all_local_conflicts,
    load_drafts as load_drafts,
    load_state as load_state,
    load_workbench_state as load_workbench_state,
    merge_glossary_entries as merge_glossary_entries,
    merge_preview as merge_preview,
    merge_uncategorized_memory as merge_uncategorized_memory,
    merge_with_next as merge_with_next,
    migrate_layout_on_open as migrate_layout_on_open,
    move_jobs as move_jobs,
    move_preview as move_preview,
    move_targets as move_targets,
    new_delta_feed as new_delta_feed,
    new_workbench_model as new_workbench_model,
    normalize_ocr_backend as normalize_ocr_backend,
    outline_mapping as outline_mapping,
    outline_revision as outline_revision,
    outline_structure_signature as outline_structure_signature,
    pause_job as pause_job,
    pdf_available as pdf_available,
    pdf_display_rects as pdf_display_rects,
    pdf_page_count as pdf_page_count,
    pdf_page_png as pdf_page_png,
    pdf_page_render as pdf_page_render,
    pdf_source_signature as pdf_source_signature,
    pending_candidate_count as pending_candidate_count,
    pending_draft_count as pending_draft_count,
    pending_total as pending_total,
    prepare_followup_retry as prepare_followup_retry,
    prepare_source_update as prepare_source_update,
    preview_accept as preview_accept,
    preview_concept_revision as preview_concept_revision,
    preview_term_revision as preview_term_revision,
    preview_terminology_replacement as preview_terminology_replacement, preview_consistency_repair as preview_consistency_repair,
    profile_sample_bytes as profile_sample_bytes,
    profile_summary as profile_summary,
    project_backups as project_backups,
    project_detail as project_detail,
    project_knowledge as project_knowledge,
    project_options as project_options,
    project_rows as project_rows,
    project_rows_by_id as project_rows_by_id,
    projects_overview as projects_overview,
    promote_task_memory as promote_task_memory,
    propagate_translation as propagate_translation,
    qa_view as qa_view,
    reasoning_effort_options as reasoning_effort_options,
    record_notice as record_notice,
    remove_literature as remove_literature,
    remove_project_term as remove_project_term,
    remove_termbase as remove_termbase,
    rename_project as rename_project,
    repair_report as repair_report,
    repetitions as repetitions,
    replace_in_targets as replace_in_targets,
    replace_rejected_case as replace_rejected_case,
    replace_term_targets as replace_term_targets,
    report_view as report_view,
    request_source_rescan as request_source_rescan,
    rescan_engine_status as rescan_engine_status,
    rescan_view as rescan_view,
    reset_workbench_model as reset_workbench_model,
    resolve_findings as resolve_findings,
    resolve_project_conflict as resolve_project_conflict,
    restore_original_translation as restore_original_translation,
    restore_scope as restore_scope,
    retranslate_segment as retranslate_segment,
    revalidate_terminology_conflicts as revalidate_terminology_conflicts,
    review_case as review_case,
    review_cost_estimate as review_cost_estimate,
    review_handoff_export as review_handoff_export,
    review_queue as review_queue,
    review_readiness as review_readiness,
    review_segments as review_segments,
    revoke_auto_handling as revoke_auto_handling,
    run_facts as run_facts,
    run_render_qa as run_render_qa,
    runtime_view as runtime_view,
    save_concept_decision as save_concept_decision,
    save_delivery_archive as save_delivery_archive,
    save_delivery_asset_copy as save_delivery_asset_copy,
    save_document_profile as save_document_profile,
    save_draft as save_draft,
    save_glossary_draft as save_glossary_draft,
    save_segment_note as save_segment_note,
    save_style_rule as save_style_rule,
    save_vision_connection as save_vision_connection,
    saved_state_signature as saved_state_signature,
    segment_candidates as segment_candidates,
    segment_context as segment_context,
    segment_decisions as segment_decisions,
    segment_glossary as segment_glossary,
    segment_is_readonly as segment_is_readonly,
    segment_notes as segment_notes,
    segment_pdf_location as segment_pdf_location,
    segment_rows as segment_rows,
    segment_source_context as segment_source_context,
    segment_terms as segment_terms,
    segment_text as segment_text,
    segment_tm_candidates as segment_tm_candidates,
    set_auto_handling as set_auto_handling,
    set_final_qa_fact as set_final_qa_fact,
    set_project_direction as set_project_direction,
    set_terms_status as set_terms_status,
    set_vision_choice as set_vision_choice,
    snapshot_asset_paths as snapshot_asset_paths,
    source_context_available as source_context_available,
    source_document_blocks as source_document_blocks,
    source_path as source_path,
    source_quality_indexes as source_quality_indexes,
    source_review_projection as source_review_projection,
    source_size as source_size,
    source_update_summary_line as source_update_summary_line,
    split_concept as split_concept,
    split_parts as split_parts,
    split_segment as split_segment,
    stage_batch_replacement as stage_batch_replacement,
    state_signature as state_signature,
    stop_job_for_exit as stop_job_for_exit,
    strategy_estimate as strategy_estimate,
    strategy_estimates as strategy_estimates,
    structure_undo_info as structure_undo_info,
    style_profile_choices as style_profile_choices,
    style_rules_from_selection as style_rules_from_selection,
    submit_all_drafts as submit_all_drafts,
    submit_edit as submit_edit,
    suggest_translation as suggest_translation,
    supplementable_outputs as supplementable_outputs,
    sync_structural_qa as sync_structural_qa,
    task_cost_report as task_cost_report,
    task_needs_academic as task_needs_academic,
    task_outline as task_outline,
    task_started as task_started,
    technical_log_path as technical_log_path,
    term_issue_indexes as term_issue_indexes,
    term_target_project as term_target_project,
    thinking_control_options as thinking_control_options,
    translate_source_update as translate_source_update,
    translation_scope as translation_scope,
    translation_truth as translation_truth,
    undo_segment_structure as undo_segment_structure,
    undo_terminology_replacement as undo_terminology_replacement,
    unfreeze_glossary as unfreeze_glossary,
    unlock_source_update_segment as unlock_source_update_segment,
    unresolved_blocking as unresolved_blocking,
    unresolved_findings as unresolved_findings,
    unsorted_detail as unsorted_detail,
    unsorted_jobs as unsorted_jobs,
    update_case_baseline as update_case_baseline,
    update_glossary_entry as update_glossary_entry,
    update_project_description as update_project_description,
    vision_connection_conflict as vision_connection_conflict,
    vision_connection_problem as vision_connection_problem,
    vision_connection_view as vision_connection_view,
    vision_providers as vision_providers,
)

# ================= job listing =================


@dataclass
class JobRow:
    """One row of the home list: derived, never authoritative."""

    job_id: str
    filename: str
    project_id: str | None
    target_lang: str
    status_label: str
    progress_label: str
    runtime_status: str
    segment_count: int
    updated_at: str
    active: bool
    snapshot_version: int | None = None
    diverged: bool = False
    error: str = ""
    progress_percent: int | None = None
    attention_count: int = 0
    attention_tone: str = ""
    runtime: dict = field(default_factory=dict)

    @property
    def title(self) -> str:
        return self.filename or self.job_id


#: Status label shown for a task directory whose state cannot be parsed.  The
#: canonical value comes from the application read model; the alias is kept for
#: existing desktop callers and tests.
UNREADABLE_STATUS = _read_models.UNREADABLE_LABEL


def _row_from_summary(summary) -> JobRow:
    """Adapt one canonical application summary into the desktop list row."""
    return JobRow(
        job_id=summary.job_id,
        filename=summary.filename,
        project_id=summary.project_id,
        target_lang=summary.target_lang,
        status_label=summary.status_label,
        progress_label=summary.progress_label,
        runtime_status=summary.status,
        segment_count=summary.segment_count,
        updated_at=summary.updated_at,
        active=summary.active,
        snapshot_version=summary.snapshot_version,
        diverged=summary.diverged,
        error=summary.error,
        progress_percent=summary.progress_percent,
        attention_count=summary.attention_count,
        attention_tone=summary.attention_tone,
        runtime=dict(summary.runtime),
    )


def list_jobs() -> list[JobRow]:
    """Home list from the canonical application read model.

    The desktop client no longer scans the data directory or reinterprets
    persisted state: identity (directory name), the summary-cache trust rule,
    unreadable-task visibility, status labels and the canonical ordering all
    live in ``folith.application.read_models`` and are shared with every other
    surface.
    """
    return [_row_from_summary(summary) for summary in _read_models.list_jobs()]

def active_job_ids() -> list[str]:
    return exit_flow.active_job_ids(desktop_paths.resolve_paths().data_dir)


# ================= importing documents =================


@dataclass
class ImportedFile:
    job_id: str
    filename: str
    path: str
    size: int
    created: bool
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


def read_source_file(path: str | os.PathLike[str]) -> tuple[str, bytes]:
    """Read a document the user picked, with a readable failure for each case."""
    target = Path(path).expanduser()
    if not target.is_file():
        raise AdapterError(f"找不到文件：{target}")
    if not is_supported_source(target.suffix or target.name):
        raise AdapterError(_source_suffix_problem(target.suffix or target.name))
    size = target.stat().st_size
    if size == 0:
        raise AdapterError(f"{target.name} 是空文件，没有可翻译的内容。")
    if size > MAX_SOURCE_BYTES:
        raise AdapterError(
            f"{target.name} 超过 {MAX_SOURCE_BYTES // (1024 * 1024)} MB，"
            "请拆分后再导入。")
    try:
        return target.name, target.read_bytes()
    except OSError as exc:
        raise AdapterError(f"读取 {target.name} 失败：{exc}") from exc


def import_documents(
    paths: Sequence[str | os.PathLike[str]],
    config: EngineConfig,
    *,
    project_id: str | None = None,
    user_defaults: dict | None = None,
) -> list[ImportedFile]:
    """Create (or re-open) one task per picked file.

    Desktop glue only: read the picked files (a Qt-side file-access concern) and
    adapt the result.  Admission, task identity, project assignment, the initial
    task state and the whole read-modify-write transaction live in
    ``folith.application.commands.import_document``.
    """
    results: list[ImportedFile] = []
    for raw_path in paths:
        name, payload = read_source_file(raw_path)
        # The settings layer must be resolved **with the filename**: the
        # original-layout PDF gate reads the source type, and resolving the
        # layer with an empty state made that gate answer "not applicable" for
        # every new task — a ticked 原排版译文 PDF（Beta）was dropped right here,
        # so the artifact could never be produced for a fresh PDF task.
        sources = settings_sources(config, {"filename": name},
                                   user_defaults=user_defaults)
        imported = _commands.import_document(
            name, payload, sources, project_id=project_id,
            source_path=str(Path(raw_path)))
        results.append(ImportedFile(
            job_id=imported.job_id, filename=imported.filename,
            path=imported.path, size=imported.size, created=imported.created))
    return results

def legacy_data_dirs() -> list[Path]:
    """Existing data directories we can offer to import from."""
    candidates = [
        desktop_paths.default_data_dir(),
        Path.home() / "Library" / "Application Support" / "Folith" / "data",
        Path.cwd() / "outputs",
    ]
    seen: list[Path] = []
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved not in seen:
            seen.append(resolved)
    return seen


def import_legacy_directory(source: str | os.PathLike[str]) -> dict:
    """接入旧数据目录里的任务（既有任务跳过，绝不覆盖）。

    领域异常统一转成 :class:`AdapterError`：调用方（界面/脚本）只需要处理一种
    错误类型，用户也不会看到 `LegacyImportError:` 这类类型名。
    """
    destination = desktop_paths.resolve_paths().data_dir
    try:
        plan = legacy_import.plan_import(source, destination)
        report = legacy_import.import_legacy_data(source, destination)
    except Exception as exc:  # noqa: BLE001 - 原因原样给用户
        if isinstance(exc, AdapterError):
            raise
        raise AdapterError(str(exc) or type(exc).__name__) from exc
    return {"plan": plan.as_dict() if hasattr(plan, "as_dict") else str(plan),
            "report": report.as_dict() if hasattr(report, "as_dict") else str(report)}


# ================= running a task =================


def job_config_values(config: EngineConfig, state: dict | None = None) -> dict:
    """Translate the desktop client's `EngineConfig` into shared contract values.

    Presentation-only mapping: no defaults, resume precedence, normalization or
    validation is decided here — ``folith.application.JobConfig`` owns those and
    is the same code the Streamlit app uses.
    """
    state = state if isinstance(state, dict) else {}
    # Original-format outputs only apply when the source file matches the format.
    fname = state.get("filename")
    deliver_original_pdf = bool(config.deliver_original_pdf) and core.original_layout_pdf_applicable(fname)
    deliver_original_docx = bool(config.deliver_original_docx) and core.original_format_docx_applicable(fname)
    deliver_markdown = bool(config.deliver_markdown) and _task_setup.is_markdown_source(fname)
    try:
        base_url = config.translator_base_url()
    except ValueError:
        # An incomplete connection is *reported*, never raised, at the mapping
        # step: importing a document does not need a usable endpoint, and
        # starting a task reports the reason through the shared command's
        # `connection_problem()` (the same readable message as before).
        base_url = None
    from folith.engine import effort_settings
    # #540 PR-2：翻译档位在客户端映射成核心认识的两个标量，运行时路径不变。
    return {
        "provider": config.provider,
        "model": config.model,
        "api_key": config.api_key,
        "translator_base_url": base_url,
        "reasoning_effort": effort_settings.translation_effort(config),
        "reviewer_mode": config.reviewer_mode,
        "reviewer_provider": config.reviewer_provider,
        "reviewer_model": config.reviewer_model,
        "reviewer_api_key": config.reviewer_api_key,
        "reviewer_base_url": config.reviewer_base_url,
        "target_lang": config.target_lang,
        "usage_cap_default_mode": str(getattr(config, "usage_cap_default_mode", "off") or "off"),
        "usage_cap_default_fixed": int(getattr(config, "usage_cap_default_fixed", 50) or 50),
        "auto_term": config.auto_term,
        "translation_theory": config.translation_theory,
        "user_glossary": state.get("glossary") or [],
        "style_rules": config.style_rules,
        "enable_review": config.enable_review,
        "enable_annotate": config.enable_annotate,
        "enable_report": config.enable_report,
        "use_tm": config.use_tm,
        "enable_understanding": config.enable_understanding,
        "enable_source_cleanup": config.enable_source_cleanup,
        "segmentation_mode": config.segmentation_mode,
        "translation_concurrency": config.translation_concurrency,
        "ocr_language": config.ocr_language,
        "ocr_mode": config.ocr_mode,
        "ocr_backend": config.ocr_backend,
        # The raw dialog selection: whether a saved task keeps its own delivery
        # choice is decided by the shared settings resolver, not here.
        "delivery_config": {
            "deliver_plain_docx": config.deliver_plain_docx,
            "deliver_bilingual_docx": config.deliver_bilingual_docx,
            "deliver_pdf": config.deliver_pdf,
            "deliver_original_pdf": deliver_original_pdf,
            "deliver_original_docx": deliver_original_docx,
            "deliver_epub": config.deliver_epub, "deliver_bilingual_epub": config.deliver_bilingual_epub,
            "deliver_markdown": deliver_markdown,
            "deliver_terms_xlsx": config.deliver_terms_xlsx,
            "deliver_evidence": config.deliver_evidence,
            "deliver_review_report": config.deliver_review_report,
        },
        "filename": state.get("filename"),
    }


def _role_profile(config: EngineConfig) -> dict:
    """Saved-profile shape for the shared role resolver (GUI config)."""
    from folith.model_connections import connection_may_forward
    profile = {
        "provider": config.provider, "model": config.model,
        "api_key": config.api_key, "base_url": config.base_url,
        "may_forward": bool(config.may_forward),
        "connections": [
            {**row, "may_forward": connection_may_forward(row)}
            for row in (config.connections or []) if isinstance(row, dict)],
        "connection_roles": dict(config.connection_roles or {}),
        "connection_models": dict(config.connection_models or {}),
    }
    if config.reviewer_mode == "separate" and config.reviewer_provider:
        profile["reviewer"] = {
            "provider": config.reviewer_provider,
            "model": config.reviewer_model,
            "api_key": config.reviewer_api_key,
            "base_url": config.reviewer_base_url,
            "may_forward": bool(config.reviewer_may_forward),
        }
    return profile


def _role_privacy_problem(config: EngineConfig, state: dict | None) -> str:
    """Shared role-privacy preflight reason, or "" when no enabled role is blocked."""
    from folith import role_resolution
    from . import i18n
    state = state if isinstance(state, dict) else {}
    try:
        targets = role_resolution.resolve_targets(
            _role_profile(config), ocr_profile=core.load_ocr_online_config() or {})
        role_report = role_resolution.build_role_report(
            targets, state=state,
            features={
                "enable_review": bool(
                    config.enable_review
                    or state.get("translation_core_review_required")),
                "auto_term": bool(getattr(config, "auto_term", True)),
                "enable_understanding": bool(
                    getattr(config, "enable_understanding", False)),
                "knowledge_feedback": bool(
                    getattr(config, "knowledge_feedback", True)),
                "strict_terminology_governance": bool(
                    getattr(config, "strict_terminology_governance", False)),
                "ocr_backend": str(config.ocr_backend or "online"),
                "ocr_mode": str(config.ocr_mode or "auto"),
            })
        if not role_report["privacy_blocked"]:
            return ""
        reasons = [
            i18n.tr_dynamic(role_report["roles"][role]["privacy_reason"])
            for role in role_report["blocked_roles"]
            if role_report["roles"][role].get("privacy_reason")]
        return "；".join(dict.fromkeys(reasons))
    except Exception:  # noqa: BLE001 - incomplete/new config falls back to the
        # translation-role preflight; actual egress is still guarded.
        from folith import privacy_mode
        blocked = privacy_mode.privacy_mode_blocks(
            "translation", provider=config.provider, base_url=config.base_url,
            may_forward=bool(config.may_forward))
        return i18n.tr_dynamic(blocked) if blocked else ""


def settings_sources(config: EngineConfig, state: dict | None = None, *,
                     user_defaults: dict | None = None):
    """The named settings layers behind one desktop action.

    ``EngineConfig`` is the user's current choice (the explicit layer) and is
    itself already a projection of ``provider_config.json``; passing the profile
    as its own layer keeps *where the connection came from* visible and gives
    the resolver a documented fallback when the frontend supplies nothing.

    ``user_defaults`` are the client's *stored* task defaults (QSettings, read by
    the window at startup).  A value that still equals the stored default is that
    default, not a live edit, so it is reported from the ``user_defaults`` layer:
    the winning value is identical either way, and provenance stays honest.
    """
    state = state if isinstance(state, dict) else {}
    profile = core.load_provider_config() or {}
    reviewer = profile.get("reviewer")
    reviewer = reviewer if isinstance(reviewer, dict) else {}
    provider_layer = {
        "provider": profile.get("provider") or "",
        "model": profile.get("model") or "",
        "api_key": profile.get("api_key") or "",
        "translator_base_url": profile.get("base_url") or None,
        "reasoning_effort": profile.get("reasoning_effort") or "",
        "reviewer_mode": "separate" if reviewer.get("provider") else "same",
        "reviewer_provider": reviewer.get("provider") or "",
        "reviewer_model": reviewer.get("model") or "",
        "reviewer_api_key": reviewer.get("api_key") or "",
        "reviewer_base_url": reviewer.get("base_url") or "",
    }
    explicit = job_config_values(config, state)
    from folith.model_connections import auxiliary_pipeline_kwargs
    explicit.update(auxiliary_pipeline_kwargs(config))
    try:
        from folith import role_resolution
        targets = role_resolution.resolve_targets(
            _role_profile(config), ocr_profile=core.load_ocr_online_config() or {})
        vision = targets.get("vision") or {}
        if vision.get("configured") and (
                vision.get("resolved_base_url") or vision.get("base_url")):
            explicit["ocr_online"] = {
                "provider": vision["provider"],
                "model": vision["model"],
                "base_url": vision["resolved_base_url"] or vision["base_url"],
            }
    except Exception:  # noqa: BLE001 - an incomplete/new config still maps at import time
        pass
    stored = {key: value for key, value in (user_defaults or {}).items()
              if value is not None}
    for key, value in stored.items():
        if key in explicit and explicit[key] == value:
            explicit.pop(key)
    return _SettingsSources(
        explicit=explicit,
        user_defaults=stored,
        provider_profile=provider_layer,
        job_state=state,
    )


def pipeline_kwargs(config: EngineConfig, state: dict | None = None) -> dict:
    """Build the worker configuration, resuming saved choices when present.

    Architecture Phase 1: this is a thin adapter over the shared application job
    contract (``folith.application.JobConfig``), which is now the single
    authority for the effective configuration of a task.
    """
    state = state if isinstance(state, dict) else {}
    kwargs = _resolve_settings(settings_sources(config, state)).to_job_config() \
        .to_pipeline_kwargs()
    from folith.model_connections import auxiliary_pipeline_kwargs
    kwargs.update(auxiliary_pipeline_kwargs(config))
    return kwargs


def start_job(
    job_id: str,
    filename: str,
    file_bytes: bytes | None,
    config: EngineConfig,
    *,
    project_id: str | None = None,
    target_lang: str | None = None,
    user_defaults: dict | None = None,
) -> bool:
    """Start (or resume) the core worker for this task.

    Returns True when the worker started or was already running; raises
    :class:`AdapterError` with the concrete reason otherwise.
    """
    from . import i18n

    # Imported bilingual pairs cannot be passed through the translation pipeline,
    # which rebuilds batches without preserving their readonly flags or identities.
    state = load_state(job_id)
    if "xliff" in state:
        raise AdapterError(i18n.tr("双语文件任务暂不支持启动或续跑整篇翻译。"))
    # Desktop pre-flight: the client refuses to start with an incomplete model
    # connection and says exactly what is missing (a desktop-dialog policy, not
    # part of the shared command).
    if problem := config.connection_problem():
        raise AdapterError(problem)
    if not state.get("p2_done"):
        if problem := _role_privacy_problem(config, state):
            raise AdapterError(problem)
    saved_pipeline = state.get("pipeline_config") or {}
    requested = (state.get("ocr_backend_requested") or saved_pipeline.get("ocr_backend")
                 or state.get("ocr_backend") or config.ocr_backend)
    fallback = requested == "tesseract" and not core._find_tesseract()
    notice = "本机 OCR 不可用，本次改用视觉理解"
    if fallback:
        def use_vision(latest):
            latest["ocr_backend_requested"] = "tesseract"
            latest["ocr_backend"] = "online"
            if latest.get("pipeline_config"):
                latest["pipeline_config"]["ocr_backend"] = "online"
            latest["ocr_fallback_notice"] = notice
        core.mutate_job_state(job_id, use_vision)
        config = dataclasses.replace(config, ocr_backend="online")
    elif state.get("ocr_backend_requested"):
        def restore_local(latest):
            latest["ocr_backend"] = latest.pop("ocr_backend_requested")
            if latest.get("pipeline_config"):
                latest["pipeline_config"]["ocr_backend"] = latest["ocr_backend"]
            latest.pop("ocr_fallback_notice", None)
        core.mutate_job_state(job_id, restore_local)
    try:
        started = _commands.start_job(
            job_id, settings_sources(config, {}, user_defaults=user_defaults),
            filename=filename, file_bytes=file_bytes,
            project_id=project_id, target_lang=target_lang)
        if started:
            # The worker may not be visible in state yet; see the launch window.
            _note_launch_requested(job_id)
        if fallback:
            core._append_runtime_event(job_id, {"event": "ocr_backend_fallback", "message": notice},
                                       visibility="user", category="extraction")
        return started
    except _commands.ApplicationError as exc:
        # The desktop client keeps its own error type and message; the decision
        # itself belongs to the shared application command.
        raise AdapterError(i18n.tr_dynamic(str(exc))) from exc


def continue_job(job_id: str, config: "EngineConfig | None" = None, *,
                 user_defaults: dict | None = None) -> bool:
    """Continue a paused task, restarting it if the connection changed.

    Passing ``config`` (the user's current connection in the desktop client)
    lets the shared command resolve the effective connection against the task
    state and restart a paused worker when it differs (issue #222).
    """
    state = load_state(job_id)
    if "xliff" in state:
        from . import i18n
        raise AdapterError(i18n.tr("双语文件任务暂不支持启动或续跑整篇翻译。"))
    if config is None:
        started = _commands.continue_job(job_id)
    else:
        if not state.get("p2_done"):
            problem = _role_privacy_problem(config, state)
            if problem:
                raise AdapterError(problem)
        started = _commands.continue_job(
            job_id, settings_sources(config, {}, user_defaults=user_defaults))
    if started:
        _note_launch_requested(job_id)
    return started


def retry_job(job_id: str) -> bool:
    if "xliff" in load_state(job_id):
        from . import i18n
        raise AdapterError(i18n.tr("双语文件任务暂不支持启动或续跑整篇翻译。"))
    retried = _commands.retry_job(job_id)
    if retried:
        _note_launch_requested(job_id)
    return retried


def quick_style_profile(job_id: str, config: EngineConfig) -> dict:
    """抽样读原文并给出风格推荐（一次模型调用；失败降级为通用风格，不伪造成功）。"""
    from folith import style_profile as _style_profile

    problem = config.connection_problem()
    if problem:
        raise AdapterError(problem)
    state = load_state(job_id)
    filename = str(state.get("filename") or "")
    data = core.load_source(job_id)
    if not data:
        raise AdapterError("找不到这个任务的原文文件，无法做智能画像。")
    # 画像只看样本：长 PDF 先抽出分布在全书的代表页，再走完整的读取流程。
    # 以前整本书（300 多页）都要先读一遍才开始抽样，进入「准备」页后后台要算几十秒，
    # 还占着解释器，界面因此发卡。
    data = profile_sample_bytes(filename, data)
    try:
        paragraphs, warnings, _report = core.extract_document_paragraphs_with_report(
            filename, data,
            checkpoint_dir=core.ocr_profile_cache_dir(data),
            ocr_language=config.ocr_language or None,
            ocr_backend=config.ocr_backend or "online",
            # None：只有真的走到视觉理解（扫描页）时，核心才解析视觉连接并给出明确错误
            ocr_online_config=None,
            ocr_mode=core.normalize_ocr_mode(config.ocr_mode),
            source_language=config.ocr_language or None)
    except (RuntimeError, ValueError, OSError) as exc:
        raise AdapterError(f"无法读取原文做画像：{exc}") from exc
    document_profile, recommendation, llm_warnings = _style_profile.quick_profile(
        paragraphs, config.provider, config.api_key, config.model,
        str(state.get("target_lang") or config.target_lang),
        base_url=config.translator_base_url())
    return {"recommendation": dict(recommendation),
            "source_language": str(dict(recommendation).get("source_language") or ""),
            "document_profile": dict(document_profile),
            "warnings": list(warnings) + list(llm_warnings),
            "failed": bool(llm_warnings)}


def reveal_in_finder(path: str | os.PathLike[str]) -> dict:
    result = file_actions.reveal_in_file_manager(path)
    return {"ok": bool(getattr(result, "ok", False)),
            "detail": str(getattr(result, "detail", "") or "")}


def open_with_default_app(path: str | os.PathLike[str]) -> dict:
    result = file_actions.open_with_default_app(path)
    return {"ok": bool(getattr(result, "ok", False)),
            "detail": str(getattr(result, "detail", "") or "")}


def open_delivery_folder(job_id: str, version: int, *, opener=None) -> dict:
    """在系统文件管理器里打开冻结交付目录。

    返回 ``{"ok", "path", "detail"}``；失败时 ``ok=False`` 并给出原因，不抛异常。
    ``opener`` 供测试注入，默认走 ``file_actions.open_directory``——测试因此永远
    不会真的打开 Finder/Explorer。
    """
    try:
        folder = delivery_folder_path(job_id, version)
    except AdapterError as exc:
        return {"ok": False, "path": "", "detail": str(exc)}
    action = opener if opener is not None else file_actions.open_directory
    try:
        result = action(folder)
    except Exception as exc:  # noqa: BLE001 - 打开文件夹失败不能让界面崩掉
        return {"ok": False, "path": str(folder),
                "detail": f"{type(exc).__name__}: {exc}"}
    return {"ok": bool(getattr(result, "ok", False)), "path": str(folder),
            "detail": str(getattr(result, "detail", "") or "")}

# ================= exit / recovery =================


def exit_report(job_id: str | None) -> dict:
    """What a safe quit needs to know, read from the existing artifacts.

    Reuses the same inspection the old shell used (drafts file, runtime status,
    the job's real OS lock) so both clients agree on what "stopped" means.

    Contract for the Qt client: a *persisted* draft is recoverable — reopening
    the task restores it — so it does not block exit; a running task or a held
    worker lock does.  Losing text is prevented one layer up, where the window
    flushes the focused editor first and keeps the app open if that write
    fails.  A job with nothing pending is always safe: that is the MAC-01 class
    of defect and it must not be repeated here.
    """
    data_dir = desktop_paths.resolve_paths().data_dir
    report: dict[str, Any] = {"job_id": job_id, "active_jobs": active_job_ids()}
    if not job_id:
        report.update(safe_to_exit=not report["active_jobs"],
                      action="nothing-to-save", draft_count=0,
                      draft_segments=[], worker_lock_held=False,
                      task_running=False, active_status=None,
                      drafts_recoverable=True)
        return report
    snapshot = exit_flow.snapshot(data_dir, job_id)
    report.update(snapshot.as_dict())
    report["drafts_recoverable"] = True
    report["safe_to_exit"] = not snapshot.worker_lock_held \
        and not snapshot.task_running
    report["action"] = "saved-and-stopped" if report["safe_to_exit"] \
        else "incomplete"
    return report


def stop_job_and_wait(job_id: str, *, timeout: float = 45.0) -> dict:
    """Stop a task to quit, then wait for its lock to be free.

    Uses the exit stop (resumable ``interrupted``), not a user cancel, so the
    contract "quitting keeps committed batches and reopening offers resume"
    holds for both running and paused tasks.
    """
    data_dir = desktop_paths.resolve_paths().data_dir
    started = time.monotonic()
    if exit_flow.read_runtime_status(data_dir, job_id) in ACTIVE_STATUSES:
        stop_job_for_exit(job_id)
    deadline = started + max(0.0, timeout)
    while time.monotonic() < deadline:
        status = exit_flow.read_runtime_status(data_dir, job_id)
        if status not in ACTIVE_STATUSES and not exit_flow.worker_lock_held(
                data_dir, job_id):
            break
        time.sleep(0.25)
    final = exit_flow.snapshot(data_dir, job_id)
    return {
        "status": final.active_status,
        "worker_lock_held": final.worker_lock_held,
        "drafts": len(final.drafts),
        "waited": round(time.monotonic() - started, 2),
        "stopped": (final.active_status not in ACTIVE_STATUSES
                    and not final.worker_lock_held),
    }


# ================= diagnostics / tools =================


def diagnostics_report(*, qt_version: str = "", pyside_version: str = "") -> dict:
    """Facts about the artifact that is actually running (roadmap §3.5 / §6.D).

    The Qt client reports its own runtime: the shell identity here is the Qt
    desktop app, not the retired WebView shell, and the GUI toolkit versions are
    read from the running interpreter rather than from a build record.
    """
    paths = desktop_paths.resolve_paths()
    record = desktop_paths.build_info() or {}
    facts = dict(desktop_diagnostics.collect(paths=paths))
    app = dict(facts.get("app") or {})
    app["shell"] = "qt-widgets"
    # A frozen bundle cannot ask git anything, but it ships the build record it
    # was built from — report the truth from there rather than "unknown".
    frozen = bool(app.get("frozen"))
    app["dirty"] = str(record.get("worktree_dirty")).lower() if frozen and \
        record.get("worktree_dirty") is not None else _git_dirty()
    facts["app"] = app
    facts["runtime"] = {
        "python_version": os.sys.version.split()[0],
        "pyside6_version": pyside_version or _distribution_version("PySide6")
        or str(record.get("pyside6_version") or ""),
        "qt_version": qt_version or str(record.get("qt_version") or ""),
        "pyinstaller_version": _distribution_version("pyinstaller")
        or str(record.get("pyinstaller_version") or ""),
    }
    # The support boundary the artifact actually declares, from its own build
    # record: diagnostics must be able to answer "what is this built for?".
    facts["support"] = {
        "minimum_system_version": record.get("minimum_system_version", ""),
        "minimum_system_version_source": record.get(
            "minimum_system_version_source", ""),
        "target_platform": record.get("target_platform", ""),
        "target_arch": record.get("target_arch", ""),
        "shell": record.get("shell", "qt"),
        "verified_on": record.get("os_version", ""),
    }
    facts["qt"] = {"platform_plugin": os.environ.get("QT_QPA_PLATFORM") or "default"}
    # Report this shell's own locations: the retired shell's service log does not
    # exist here, and listing it would describe an artifact we do not ship.
    locations = dict(facts.get("locations") or {})
    locations.pop("service_log", None)
    locations["client_log"] = desktop_diagnostics.redact_path(
        paths.log_dir / "qt-client.log")
    facts["locations"] = locations
    return facts


def _distribution_version(name: str) -> str:
    try:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version(name)
        except PackageNotFoundError:
            return ""
    except Exception:  # pragma: no cover - defensive
        return ""


def _git_dirty() -> str:
    root = desktop_paths.repo_root()
    if root is None:
        return "unknown"
    if desktop_paths.is_frozen():
        return "unknown"
    try:
        from folith.desktop.process import hidden_console_kwargs
        # Bounded (E-2d): exactly the ``build_id()`` shape -- a ``git`` launcher
        # that leaves a grandchild holding the pipes froze this call for good on
        # Windows, inside the GUI thread's diagnostics path.  Same argv, same 5 s
        # bound, same "unknown" fallback on a non-zero exit or a timeout.
        result = _run_bounded(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True, text=True, timeout=5, check=False,
            **hidden_console_kwargs())
        if result.returncode != 0:
            return "unknown"
        return "true" if result.stdout.strip() else "false"
    except Exception:  # pragma: no cover - defensive
        return "unknown"


def write_diagnostics(paths: Path | None = None) -> Path:
    target = desktop_paths.resolve_paths()
    return Path(desktop_diagnostics.write_diagnostics(target))


#: 导出诊断包时必须与屏幕上的报告**同源**的字段。`export_bundle` 自己收集的
#: facts 缺 `support`/`qt`（支持边界与 Qt 版本），而这两项正是排查"能不能跑在
#: 这台机器上"最先要看的；少了它们，用户发来的诊断包回答不了这个问题。
DIAGNOSTICS_REQUIRED_KEYS = ("app", "runtime", "locations", "data_schema",
                             "system", "support", "qt", "tools")


def export_diagnostics(destination: str | os.PathLike[str]) -> Path:
    """写出诊断包（报告 + 最近错误摘要 + 版本），字段与屏幕上的报告一致。"""
    paths = desktop_paths.resolve_paths()
    written = Path(desktop_diagnostics.export_bundle(destination, paths=paths))
    payload = json.loads(written.read_text(encoding="utf-8"))
    report = diagnostics_report()
    facts = payload.setdefault("diagnostics", {})
    for key in DIAGNOSTICS_REQUIRED_KEYS:
        value = report.get(key)
        if value is None and key == "tools":
            value = tools_report()
        if value is not None:
            facts[key] = value
    written.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                                 sort_keys=True) + "\n", encoding="utf-8")
    return written


def tools_report() -> dict:
    return desktop_diagnostics.collect_tools()


#: 界面标签 -> 核心认识的 OCR 模式取值。
#: 核心只接受 auto / force / off；此前对话框直接写 "always"/"never"，核心把它们
#: **静默归一成 auto**——选"从不识别"的扫描件照样被 OCR（与用户明确要求相反），
#: 选"总是识别"也不会强制识别。
OCR_MODE_CHOICES = (("自动判断", "auto"),
                    ("总是识别（强制 OCR）", "force"),
                    ("从不识别（仅用文本层）", "off"))


#: 「扫描件的页面怎么读成文字」。取值仍是核心认识的那三个，**但 `online` 的含义在
#: 2026-10-07 的 VLM 迁移之后变了**：
#:
#: * `online` —— 走 `VLMDocumentProvider` 的**结构化视觉理解**（`core.py:2304` 用
#:   `normalize_backend(ocr_backend) == "online"` 触发它），不是"线上 OCR 转写"；
#: * `tesseract` / `paddle` —— 本机 OCR，迁移报告明确为"显式选择才用"的遗留路径
#:   （`docs/vlm-migration.md` 的 KEEP TEMPORARILY）。
#:
#: 旧标签「联网识别（默认）」是 10-06 本地化提交 `ecc46cc` 留下的，比 VLM 路径早一天，
#: 于是成了最容易被误读的一处文案：用户以为自己还在用 OCR。**别再按标签字面理解。**
OCR_BACKEND_CHOICES = (("视觉理解（VLM，默认）", "online"),
                       ("本机 OCR · Tesseract", "tesseract"),
                       ("本机 OCR · PaddleOCR", "paddle"))


#: 本机 OCR 的扫描精度（只对本机识别有效；视觉理解固定 150 DPI）。
OCR_QUALITY_CHOICES = (("标准 · 220 DPI", "standard"),
                       ("高质量 · 300 DPI", "high"),
                       ("历史/难认扫描 · 350 DPI", "historical"))


#: 「自动判断」在配置里用空串表示（核心按文档自动判断语言）。
OCR_LANGUAGE_AUTO = "自动判断"


def ocr_language_choices() -> list[tuple[str, str]]:
    """(界面标签, 配置值) 列表，直接来自核心的 OCR 语言注册表。

    此前对话框手写了 6 个原始代码（`chi_sim` 之类），既与核心那份 30 项注册表
    重复，又把大多数语言藏起来、还用代码当标签。这里改为从核心生成：
    `自动判断`（配置值空串）+ 注册表里每一项的 label/engine_code。
    """
    choices: list[tuple[str, str]] = [(OCR_LANGUAGE_AUTO, "")]
    for option in core.ocr_language_options():
        label = str(option.get("label") or option.get("value") or "").strip()
        value = str(option.get("value") or "").strip()
        if label and value:
            choices.append((label, value))
    return choices


def normalize_ocr_mode(value: str) -> str:
    """把任意历史值/标签归一成核心认识的模式（未知值回退 auto）。"""
    return core.normalize_ocr_mode(value)


def ocr_mode_label(value: str) -> str:
    """模式取值 -> 界面标签（历史值先归一）。"""
    normalized = normalize_ocr_mode(value)
    for label, mode in OCR_MODE_CHOICES:
        if mode == normalized:
            return label
    return OCR_MODE_CHOICES[0][0]


def ocr_status() -> dict:
    """Report the OCR engine and the three Beta languages honestly."""
    try:
        return {"report": core.ocr_backend_report(),
                "languages": core.installed_ocr_languages()}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def provider_models(provider: str, api_key: str,
                    base_url: str = "") -> tuple[bool, list[str], str, dict[str, list[str]]]:
    """模型目录 + 服务商声明过的输入模态（未声明的模型不在 dict 里 = 未知）。"""
    try:
        return core.fetch_provider_models(provider, api_key, base_url or None)
    except Exception as exc:
        return False, [], f"{type(exc).__name__}: {exc}", {}


def test_vision_model(provider: str, api_key: str, model: str,
                      base_url: str = "") -> tuple[bool, str]:
    """「测试视觉」：用户点按钮才发的一次小图请求（core.test_provider_vision）。"""
    try:
        return core.test_provider_vision(provider, api_key, model, base_url or None)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def test_connection(config: EngineConfig) -> tuple[bool, str]:
    problem = config.connection_problem()
    if problem:
        return False, problem
    try:
        return core.test_provider(config.provider, config.api_key, config.model,
                                  config.translator_base_url() or None)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def app_identity() -> dict:
    return {
        "app_version": desktop_paths.app_version(),
        "build_id": desktop_paths.build_id(),
        "frozen": desktop_paths.is_frozen(),
        "data_dir": str(desktop_paths.resolve_paths().data_dir),
        "log_dir": str(desktop_paths.resolve_paths().log_dir),
        "python": os.sys.version.split()[0],
        "platform": os.sys.platform,
    }


def task_details(config: EngineConfig, job_id: str,
                 state: dict | None = None) -> list[dict]:
    """任务开始以后，"这个任务用的是什么设置"：分组的（标签, 值）。

    开始翻译后准备页就收起了；这里把当时的选择、识别出的画像、项目记忆、
    原文整理的结果如实列出来。没有值的行不写（不编造）。
    """
    if state is None:
        state = load_state(job_id)
    setup = task_setup_view(config, job_id, state)
    strategy = setup.get("strategy") or {}

    def group(title: str, rows: list[tuple[str, object]]) -> dict:
        return {"title": title,
                "rows": [(label, str(value)) for label, value in rows
                         if value not in (None, "", [])]}

    project = None
    try:
        project = core.project_for_job(job_id, state)
    except Exception:  # noqa: BLE001 - 项目读不出只是少一行
        project = None
    project_row = "未分类（不注入项目记忆）"
    if project is not None and not core.is_system_project(project):
        try:
            view = core.project_memory_view(project)
            project_row = (f"{project.get('name')} · 锁定术语 {view.get('glossary_count', 0)} 条"
                           f" · 风格 {view.get('style_rule_count', 0)} 条")
        except Exception:  # noqa: BLE001
            project_row = str(project.get("name") or "")
    from folith import source_languages as _languages

    segmentation = state.get("segmentation") or {}
    document = group("文档", [
        ("文件", state.get("filename")),
        ("原文语言", _languages.display_name(state.get("source_lang") or "") or "自动识别"),
        ("目标语言", setup.get("target_lang")),
        ("翻译单元", f"{len(state.get('paras') or [])} 段 · "
                    + ("按自然句" if segmentation.get("mode", "sentence") == "sentence"
                       else "按自然段")),
        ("所属项目", project_row),
    ])
    preset = str(setup.get("strategy_preset") or "")
    strategy_group = group("翻译设置", [
        ("翻译模式", _task_setup.STRATEGY_PRESET_LABELS.get(preset, preset)),
        ("文档画像", _yes(strategy.get("enable_understanding"))),
        ("自动识别术语", _yes(strategy.get("auto_term"))),
        ("翻译记忆", _yes(strategy.get("use_tm"))),
        ("译后自动审校", _yes(strategy.get("enable_review"))),
        ("严格术语治理", _yes(strategy.get("strict_terminology_governance"))),
        ("并发", strategy.get("translation_concurrency")),
        ("批次", _batch_size.custom_chars(strategy.get("batch_profile")) or strategy.get("batch_profile")),
        ("翻译理论", setup.get("translation_theory")),
        ("补充风格约束", setup.get("style_rules")),
    ])
    reviewer = state.get("reviewer_config") or {}
    translator = state.get("translator_config") or {}
    from folith import privacy_mode as _privacy_mode
    engine_rows = [
        ("翻译", " · ".join(str(item) for item in (
            translator.get("provider") or state.get("provider"),
            translator.get("model") or state.get("model")) if item)),
        ("审校", " · ".join(str(item) for item in (
            reviewer.get("provider"), reviewer.get("model")) if item) or "与翻译相同"),
    ]
    if _privacy_mode.evaluate_job_fully_local(state):
        engine_rows.append(("隐私模式", "fully local（全程仅本机）"))
    engine = group("模型", engine_rows)
    ocr = setup.get("ocr") or {}
    cleanup = state.get("source_cleanup") or {}
    gate = state.get("source_quality_gate") or {}
    source = group("原文读取与整理", [
        ("识别方式", {"online": "按版面理解（视觉模型）"}.get(str(ocr.get("backend")),
                                                         str(ocr.get("backend") or ""))),
        ("识别语言", ocr.get("language")),
        ("原文整理", (f"{'已完成' if cleanup.get('status') == 'completed' else '部分完成'}"
                     f" · 修复 {len(cleanup.get('changed_segments') or [])} 项"
                     f" · 整理 {len(cleanup.get('paragraph_merges') or [])} 处断行")
         if cleanup.get("status") in ("completed", "partial") else ""),
        ("疑似碎片", f"{int(gate.get('flagged_count') or 0)} 段"
         if gate.get("flagged_count") else ""),
    ])
    names = [str(item.get("title") or "") + (f"（{item.get('format')}）" if item.get("format") else "")
             for item in (*_task_setup.DELIVERY_TRANSLATION_ITEMS, *_task_setup.DELIVERY_ASSET_ITEMS,
                          *_task_setup.DELIVERY_RESEARCH_ITEMS)
             if (setup.get("delivery") or {}).get(item["key"])]
    delivery = group("交付内容", [("文件", "、".join(names))])
    items = [document, strategy_group, engine, source, delivery]
    cost_group = _cost_report_group(task_cost_report(job_id))
    if cost_group:
        items.append(cost_group)
    return [item for item in items if item["rows"]]


def task_setup_view(config: EngineConfig, job_id: str,
                    state: dict | None = None) -> dict:
    """「译前准备」面板的当前值（用于回填）。纯值，无 Qt 对象。"""
    if state is None:
        state = load_state(job_id)
    filename = str(state.get("filename") or "")
    started = task_started(job_id, state)
    # A not-yet-started task that never recorded a choice is a *decision not yet
    # made*, not "the import's accidental defaults": the import path freezes the
    # EngineConfig values (``enable_review`` on, ``enable_understanding`` off,
    # evidence on), which match no preset.  The Streamlit wizard opens such a
    # task on 标准 + 标准交付 (app.py: ``_PRESET_CONFIGS[preset_label]`` with
    # the default label 标准); the Qt panel must agree, otherwise "和之前一致"
    # would be false and the user's first look would be a custom-looking task.
    saved_preset = str(state.get("strategy_preset") or "")
    pending = not started and not saved_preset
    if pending:
        preset = config.default_translation_mode if config.default_translation_mode in (
            "快速", "标准", "学术增强") else "标准"
        strategy = dict(_task_setup.STRATEGY_PRESETS[preset])
        delivery = dict(_task_setup.default_new_task_delivery())
    else:
        strategy = {
            "auto_term": bool(_pick(state, "auto_term", config.auto_term)),
            "use_tm": bool(_pick(state, "use_tm", config.use_tm)),
            "enable_understanding": bool(_pick(
                state, "enable_understanding", config.enable_understanding)),
            "enable_review": bool(_pick(state, "enable_review", config.enable_review)),
            # #650: only an explicitly recorded "always" turns the switch on; an
            # old task (no recorded mode) opens with it off.
            "full_review": str(state.get("review_mode") or "").lower() == "always",
            "strict_terminology_governance": bool(_pick(
                state, "strict_terminology_governance", False)),
            "segmentation_mode": str(_pick(
                state, "segmentation_mode", config.segmentation_mode) or "sentence"),
            "translation_concurrency": int(_pick(
                state, "translation_concurrency", config.translation_concurrency) or 4),
            "batch_profile": str(_pick(state, "batch_profile", "保守") or "保守"),
            "knowledge_feedback": bool(_pick(state, "knowledge_feedback", True)),
        }
        preset = saved_preset or _task_setup.strategy_preset_for(strategy)
        delivery = dict(state.get("delivery_config") or {})
        if not delivery:
            delivery = _task_setup.default_delivery_config()
    return {
        "job_id": job_id,
        "filename": filename,
        "usage_caps": _task_setup.usage_caps_from_state(state),
        "usage_cap_default": _task_setup.usage_cap_default_rule_from_state(state),
        "started": started,
        # #759: the panel needs to know a task is brand new so a remembered
        # delivery selection can seed it (a started task keeps its saved config).
        "pending": pending,
        "book_bible_approval_enabled": _task_setup.approval_switch_enabled(state),
        "is_pdf": filename.lower().endswith(".pdf"), "is_markdown": _task_setup.is_markdown_source(filename),
        "is_docx": core.original_format_docx_applicable(filename),
        "target_lang": str(_pick(state, "target_lang", config.target_lang)),
        # 原文语言在导入时确定（它是任务身份的一部分）；准备页只显示，不改。
        "source_lang": str(state.get("source_lang") or ""),
        "project_id": state.get("project_id"),
        "strategy": strategy,
        "strategy_preset": preset,
        "delivery": delivery,
        "delivery_preset": _task_setup.delivery_preset_for(delivery),
        "translation_theory": str(_pick(
            state, "translation_theory", config.translation_theory)),
        "style_rules": str(_pick(state, "style_rules", config.style_rules)),
        "ocr": {
            "mode": normalize_ocr_mode(_pick(state, "ocr_mode", config.ocr_mode)),
            "backend": str(_pick(state, "ocr_backend", config.ocr_backend) or "online"),
            "language": str(_pick(state, "ocr_language", config.ocr_language) or ""),
            "quality": str(_pick(state, "ocr_quality", "standard") or "standard"),
        },
        "glossary_count": len(state.get("glossary") or []),
        "glossary_name": str(state.get("glossary_name") or ""),
        "literature_count": len(state.get("literature_sources") or []),
        "literature_names": [str(n) for n in state.get("literature_names") or []],
        # 已保存的文档画像（用户改过 / 运行中生成过）；智能画像的建议不在这里。
        "document_profile": dict(state.get("document_profile") or {}),
    }


def apply_task_setup(config: EngineConfig, job_id: str, setup: dict, *,
                     persist_delivery: bool = True,
                     persist_strategy: bool = True) -> None:
    """把面板选择写回任务；已开始的任务由核心拒绝（转成 AdapterError）。

    ``persist_delivery=False`` is used by the top-start path when the user
    edited project/strategy only: the imported delivery declaration must not
    be replaced by panel defaults.
    """
    strategy = dict(setup.get("strategy") or {})
    # `enable_report` / `enable_annotate` 在契约里是**顶层**设置：核心的
    # `normalize_delivery_config(..., enable_report=, enable_annotate=)` 会用顶层
    # 取值覆盖交付包里的同名字段。所以面板勾的"翻译实践报告"和"标记术语"必须同时
    # 写进顶层，否则用户勾了报告、交付包里却是关的（交付包里的那个值会被丢掉）。
    delivery = dict(setup.get("delivery") or {})
    if not delivery.get("deliver_bilingual_docx"):
        delivery["enable_annotate"] = False
    explicit = {
        "filename": setup.get("filename"),
        "target_lang": setup.get("target_lang") or config.target_lang,
        "auto_term": bool(strategy.get("auto_term")),
        "use_tm": bool(strategy.get("use_tm")),
        "enable_understanding": bool(strategy.get("enable_understanding")),
        "enable_review": bool(strategy.get("enable_review")),
        # #650: the switch is a routing decision, so it is saved as one.  With
        # the review pass off (or the switch off) the task routes by risk, which
        # is exactly what an unset task did before the switch existed.
        "review_mode": ("always" if (strategy.get("enable_review")
                                     and strategy.get("full_review"))
                        else "risk_selective"),
        "strict_terminology_governance": bool(
            strategy.get("strict_terminology_governance")),
        "segmentation_mode": str(strategy.get("segmentation_mode") or "sentence"),
        "translation_concurrency": int(strategy.get("translation_concurrency") or 4),
        "batch_profile": str(strategy.get("batch_profile") or "保守"),
        "knowledge_feedback": bool(strategy.get("knowledge_feedback", True)),
        "strategy_preset": str(setup.get("strategy_preset") or ""),
        "translation_theory": str(
            setup.get("translation_theory") or config.translation_theory),
        "style_rules": str(setup.get("style_rules") or config.style_rules),
        "enable_report": bool(delivery.get("enable_report")),
        "enable_annotate": bool(delivery.get("enable_annotate")),
        "delivery_config": delivery,
        # 空串 = 自动识别（不给视觉模型语言提示）。
        "source_lang": str(setup.get("source_lang") or ""),
        **{key: setup[key] for key in (_task_setup.APPROVAL_SWITCH_KEY, "usage_caps")
           if key in setup},
    }
    if setup.get("is_pdf"):
        ocr = dict(setup.get("ocr") or {})
        explicit.update({
            "ocr_language": str(ocr.get("language") or ""),
            "ocr_mode": str(ocr.get("mode") or "auto"),
            "ocr_backend": str(ocr.get("backend") or "online"),
            "ocr_quality": str(ocr.get("quality") or "standard"),
        })
    try:
        _commands.apply_task_setup(
            job_id, _SettingsSources(explicit=explicit),
            target_lang=explicit["target_lang"],
            project_id=setup.get("project_id"),
            persist_delivery=persist_delivery,
            persist_strategy=persist_strategy)
    except _commands.ApplicationError as exc:
        raise AdapterError(str(exc)) from exc


def workbench_models(job_id: str, state: dict, *,
                     count_occurrences: bool = False,
                     rows: list[SegmentRow] | None = None) -> dict:
    """The derived, read-only projections the workbench renders.

    Every one of these walks the whole document: the word count, the follow-up
    facts, the review queue, the delivery gate.  The workbench re-reads them
    whenever the task state changes -- which, during a translation run, is
    once per committed batch -- so computing them on the GUI thread turned
    every background batch commit into a visible freeze (measured: up to
    270 ms of uninterrupted GUI-thread work per refresh).

    They are pure functions of the task state, so the poll reads them on a
    worker thread and hands the results to the view.  The view still owns
    every widget; only the *data* moves off the GUI thread.  A projection that
    fails is left out, so the view computes it (and handles the failure)
    itself.

    The delivery gate is deliberately *not* part of this bundle: it is the
    most expensive projection and is refreshed on its own, slower cadence
    (see ``MainWindow._poll_workbench``).
    """
    from folith import word_count as _word_count

    rows = segment_rows(job_id, state) if rows is None else rows
    models: dict = {"rows": rows, "activity_signature": activity_signature(job_id)}
    for name, build in (
            ("word_count", lambda: _word_count.document_count(rows)),
            ("runtime", lambda: runtime_view(job_id, state)),
            ("snapshots", lambda: delivery_snapshots(job_id)),
            ("blocking_items", lambda: unresolved_blocking(job_id, state)),
            ("followup", lambda: followup_view(job_id, state)),
            ("review", lambda: review_queue(job_id, state)),
            ("terms", lambda: glossary_view(
                job_id, state, count_occurrences=count_occurrences)),
            ("activity", lambda: activity_events(job_id, state=state)),
            ("role_events", lambda: _role_events.load_role_events(job_id, state=state))):
        try:
            models[name] = build()
        except Exception:  # noqa: BLE001 - one failed projection must not hide the rest
            continue
    return models



def delivery_output_choices() -> dict:
    """Shared catalogue for the two desktop output selectors."""
    return {
        "delivery_presets": [
            {"key": key, "label": str(value["label"]),
             "description": str(value["description"])}
            for key, value in _task_setup.DELIVERY_PRESETS.items()],
        "translation_items": [dict(item) for item in _task_setup.DELIVERY_TRANSLATION_ITEMS],
        "asset_items": [dict(item) for item in _task_setup.DELIVERY_ASSET_ITEMS],
        "research_items": [dict(item) for item in _task_setup.DELIVERY_RESEARCH_ITEMS],
        "delivery_preset_configs": {
            key: dict(value) for key, value in _task_setup.DELIVERY_PRESET_CONFIGS.items()},
    }


def setup_choices() -> dict:
    """译前准备面板需要的目录（预设 / 交付项 / OCR / 项目 / 目标语言）。"""
    return {
        "strategy_presets": [
            {"key": key,
             "label": _task_setup.STRATEGY_PRESET_LABELS.get(key, key),
             # 一行摘要给紧凑的桌面面板；Web 端的卡片另有更长的文案。
             "description": _task_setup.STRATEGY_PRESET_SUMMARIES.get(key, ""),
             "config": dict(value)}
            for key, value in _task_setup.STRATEGY_PRESETS.items()],
        "batch_profiles": [
            {"key": key,
             "label": _task_setup.BATCH_PROFILE_LABELS.get(key, key),
             "hint": str(value.get("hint") or "")}
            for key, value in _task_setup.BATCH_PROFILES.items()],
        **delivery_output_choices(),
        "research_strategy_presets": sorted(_task_setup.RESEARCH_STRATEGY_PRESETS),
        "default_delivery": _task_setup.default_delivery_config(),
        "stemming_unit_options": [("按句", "sentence"), ("按段", "paragraph")],
        "ocr_languages": ocr_language_choices(),
        "ocr_modes": [dict(label=label, value=value) for label, value in OCR_MODE_CHOICES],
        "ocr_backends": [dict(label=label, value=value)
                         for label, value in OCR_BACKEND_CHOICES],
        "ocr_quality": [dict(label=label, value=value)
                        for label, value in OCR_QUALITY_CHOICES],
        "target_languages": list(TARGET_LANGUAGES),
        # 原文语言目录（保存值即显示名）；空值"自动识别"由面板自己放在第一项。
        "source_languages": [value for value, _english, _code in
                             _source_languages.SOURCE_LANGUAGES],
        "projects": project_options(),
    }
