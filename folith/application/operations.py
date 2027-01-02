"""Typed, permission-tiered application operation layer (#484).

The catalog in this module is the single frontend-neutral declaration of what
CLI, Qt and future MCP surfaces may ask the application to do.  Every operation
carries one of the three permission tiers:

* ``read_only`` (只读) — queries that never write task state, files or journal;
* ``write_candidate`` (写) — writes that only create pending candidates through
  ``core.commit_candidates`` (existing candidate protection) and append one
  entry to the durable operation journal (the task sidecar
  ``operation_log.jsonl``, with a bounded recent window mirrored in
  ``state["operation_log"]``);
* ``needs_confirmation`` (危险) — worker control and delivery export that must
  pass an explicit ``confirmed=True`` from the caller.

The functions below are thin delegations: they authorize the operation and then
call the existing application/core implementation.  CLI modules and the
Qt-facing workspace functions both call through here, so the two frontends
share one catalog, one permission rule and one journal path.  No persistence
format is redefined: journal entries keep the existing ``operation_log`` schema
and values.  The module imports without Qt or Streamlit.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional, Sequence

from folith import operation_log as _journal
from folith.application.commands import ApplicationError
from folith.job_ids import require_job_id

PERMISSION_READ_ONLY = _journal.PERMISSION_READ_ONLY
PERMISSION_WRITE_CANDIDATE = _journal.PERMISSION_WRITE_CANDIDATE
PERMISSION_NEEDS_CONFIRMATION = _journal.PERMISSION_NEEDS_CONFIRMATION
#: Issue wording aliases: read-only / write / dangerous.
PERMISSION_WRITE = PERMISSION_WRITE_CANDIDATE
PERMISSION_DANGEROUS = PERMISSION_NEEDS_CONFIRMATION

SOURCE_GUI = _journal.SOURCE_GUI
SOURCE_CLI = _journal.SOURCE_CLI
SOURCE_MCP = _journal.SOURCE_MCP
PROPOSE_OPERATION = _journal.PROPOSE_OPERATION
OPERATION_LOG_KEY = _journal.OPERATION_LOG_KEY
OPERATION_LOG_SUMMARY_KEY = _journal.OPERATION_LOG_SUMMARY_KEY
OPERATION_LOG_FILE = _journal.OPERATION_LOG_FILE
OPERATION_LOG_RECENT_LIMIT = _journal.OPERATION_LOG_RECENT_LIMIT
now_iso = _journal.now_iso
append_operation = _journal.append_operation
operation_entries = _journal.operation_entries
operation_log_path = _journal.operation_log_path
read_operation_log = _journal.read_operation_log

_PERMISSION_LABELS = {
    PERMISSION_READ_ONLY: "只读",
    PERMISSION_WRITE_CANDIDATE: "写",
    PERMISSION_NEEDS_CONFIRMATION: "危险",
}


class Permission(str, Enum):
    """The three operation permission tiers (#484)."""

    READ_ONLY = PERMISSION_READ_ONLY
    WRITE = PERMISSION_WRITE_CANDIDATE
    DANGEROUS = PERMISSION_NEEDS_CONFIRMATION

    def __str__(self) -> str:
        return self.value

    @property
    def tier(self) -> str:
        """Short tier name used by issue/ticket wording: read_only/write/dangerous."""
        return self.name.lower()

    @property
    def label(self) -> str:
        return _PERMISSION_LABELS[self.value]


OPERATION_LOOKUP_TERMS = "lookup_terms"
OPERATION_LOOKUP_TM = "lookup_tm"
OPERATION_READ_SEGMENTS = "read_segments"
OPERATION_READ_STATUS = "read_status"
OPERATION_SUBMIT_CANDIDATES = "submit_candidates"
OPERATION_CONSISTENCY_REPAIR_SUGGESTIONS = "consistency_repair_suggestions"
OPERATION_PREVIEW_CONSISTENCY_REPAIR = "preview_consistency_repair"
OPERATION_APPLY_CONSISTENCY_REPAIR = "apply_consistency_repair"
OPERATION_APPLY_BOOK_BIBLE_RIPPLE = "apply_book_bible_ripple"
OPERATION_SUBMIT_BOOK_BIBLE_APPROVAL = "submit_book_bible_approval"
OPERATION_APPROVE_BOOK_BIBLE_APPROVAL = "approve_book_bible_approval"
OPERATION_REJECT_BOOK_BIBLE_APPROVAL = "reject_book_bible_approval"
#: Short aliases used by callers that name the three actions without the
#: Book Bible prefix.
OPERATION_SUBMIT_APPROVAL = OPERATION_SUBMIT_BOOK_BIBLE_APPROVAL
OPERATION_APPROVE_APPROVAL = OPERATION_APPROVE_BOOK_BIBLE_APPROVAL
OPERATION_REJECT_APPROVAL = OPERATION_REJECT_BOOK_BIBLE_APPROVAL
OPERATION_CONSISTENCY_REPORT = "consistency_report"
OPERATION_START_TASK = "start_task"
OPERATION_PAUSE_TASK = "pause_task"
OPERATION_EXPORT_DELIVERY = "export_delivery"
OPERATION_EXPORT_REVIEW_COPY = "export_review_copy"


@dataclass(frozen=True)
class OperationSpec:
    """One typed operation and its permission classification."""

    name: str
    permission: Permission
    summary: str
    journaled: bool = False

    @property
    def requires_confirmation(self) -> bool:
        return self.permission is Permission.DANGEROUS

    def as_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "permission": self.permission.value,
            "tier": self.permission.tier,
            "tier_label": self.permission.label,
            "summary": self.summary,
            "requires_confirmation": self.requires_confirmation,
            "journaled": self.journaled,
        }


_OPERATION_SPECS: tuple[OperationSpec, ...] = (
    OperationSpec(
        OPERATION_LOOKUP_TERMS, Permission.READ_ONLY,
        "Look up glossary terms (project glossary or task/segment terms)"),
    OperationSpec(
        OPERATION_LOOKUP_TM, Permission.READ_ONLY,
        "Look up translation memory (project search or segment suggestions)"),
    OperationSpec(
        OPERATION_READ_SEGMENTS, Permission.READ_ONLY,
        "Read segment rows, source/target text and segment status"),
    OperationSpec(
        OPERATION_READ_STATUS, Permission.READ_ONLY,
        "Read task runtime status and available actions"),
    OperationSpec(
        OPERATION_SUBMIT_CANDIDATES, Permission.WRITE,
        "Submit proposed translations as protected pending candidates",
        journaled=True),
    OperationSpec(
        OPERATION_CONSISTENCY_REPAIR_SUGGESTIONS, Permission.READ_ONLY,
        "Read targeted consistency repair suggestions for detected term/entity conflicts"),
    OperationSpec(
        OPERATION_PREVIEW_CONSISTENCY_REPAIR, Permission.READ_ONLY,
        "Preview one consistency repair suggestion row by row without writing text"),
    OperationSpec(
        OPERATION_CONSISTENCY_REPORT, Permission.READ_ONLY,
        "Build the deterministic whole-book terminology/entity consistency report"),
    OperationSpec(
        OPERATION_APPLY_CONSISTENCY_REPAIR, Permission.DANGEROUS,
        "Apply only the human-selected rows of a reviewed consistency repair preview",
        journaled=True),
    OperationSpec(
        OPERATION_APPLY_BOOK_BIBLE_RIPPLE, Permission.DANGEROUS,
        "Apply only the human-selected rows of a reviewed Book Bible ripple preview",
        journaled=True),
    OperationSpec(
        OPERATION_SUBMIT_BOOK_BIBLE_APPROVAL, Permission.WRITE,
        "Submit Book Bible proposals as a pending chief-editor approval work order",
        journaled=True),
    OperationSpec(
        OPERATION_APPROVE_BOOK_BIBLE_APPROVAL, Permission.DANGEROUS,
        "Approve one pending Book Bible work order, freeze strict terms and claim one start",
        journaled=True),
    OperationSpec(
        OPERATION_REJECT_BOOK_BIBLE_APPROVAL, Permission.DANGEROUS,
        "Reject one pending Book Bible work order without touching terms or translation",
        journaled=True),
    OperationSpec(
        OPERATION_START_TASK, Permission.DANGEROUS,
        "Start or resume a task (launches the worker and may spend model calls)"),
    OperationSpec(
        OPERATION_PAUSE_TASK, Permission.DANGEROUS,
        "Pause a running task"),
    OperationSpec(
        OPERATION_EXPORT_DELIVERY, Permission.DANGEROUS,
        "Write delivery or working-copy files into a destination folder"),
    OperationSpec(
        OPERATION_EXPORT_REVIEW_COPY, Permission.WRITE,
        "Export one working review copy into a fresh subfolder of the user-selected folder"),
)

#: The catalog, keyed by operation name.
OPERATIONS: Mapping[str, OperationSpec] = MappingProxyType(
    {spec.name: spec for spec in _OPERATION_SPECS})


class OperationError(ApplicationError):
    """An operation request violates the typed operation contract."""


class UnknownOperationError(OperationError):
    """The requested name is not in the typed operation catalog."""


class ConfirmationRequiredError(OperationError):
    """A dangerous operation was invoked without explicit confirmation."""


@dataclass(frozen=True)
class OperationContext:
    """Who asked for an operation and whether a human confirmed it."""

    source: str = SOURCE_CLI
    actor: str = ""
    confirmed: bool = False


def operation_specs() -> tuple[OperationSpec, ...]:
    """Every declared operation, in catalog order."""
    return _OPERATION_SPECS


def operation_spec(name: str) -> OperationSpec:
    """Look up one operation descriptor or raise :class:`UnknownOperationError`."""
    spec = OPERATIONS.get(str(name or ""))
    if spec is None:
        raise UnknownOperationError(f"未知操作：{name}")
    return spec


def authorize_operation(name: str, *, source: str = SOURCE_CLI,
                        actor: str = "", confirmed: bool = False,
                        context: Optional[OperationContext] = None) -> OperationSpec:
    """Resolve an operation and enforce its permission tier.

    Read-only and candidate-write operations are allowed to any caller that can
    reach the application layer; dangerous operations require
    ``confirmed=True``, which the human-initiated CLI/GUI entry points pass
    explicitly and an automated caller (future MCP/plugin) must not synthesize.
    An :class:`OperationContext` can be supplied instead of the individual
    keywords.
    """
    if context is not None:
        confirmed = context.confirmed
        actor = actor or context.actor
    spec = operation_spec(name)
    if spec.name in _BOOK_BIBLE_APPROVAL_OPERATIONS:
        from folith import book_bible_guard as _guard  # noqa: PLC0415

        actor_text = str(actor or "").strip()
        model_actor = bool(actor_text) and _guard.is_model_actor(actor_text)
        if actor_text.casefold().startswith("agent:") \
                and _guard.is_model_actor(actor_text[6:]):
            model_actor = True
        if model_actor:
            raise OperationError(
                "模型 actor 不得提交审批、批准或拒绝 Book Bible 开工单。")
        if (spec.name in _HUMAN_ACTOR_APPROVAL_OPERATIONS
                and not str(actor or "").strip()):
            raise OperationError("批准或拒绝 Book Bible 开工单需要人工 actor。")
    from folith import book_bible_guard as _guard
    decision = _guard.authorize_operation(
        spec.name, actor=actor, confirmed=confirmed,
        requires_confirmation=spec.requires_confirmation)
    if not decision.allowed:
        if decision.code == "model_forbidden":
            raise ConfirmationRequiredError(
                f"操作 {spec.name}（{spec.permission.label}）：{decision.reason}")
        raise ConfirmationRequiredError(
            f"操作 {spec.name}（{spec.permission.label}）需要人工确认后才能执行。")
    if spec.name == OPERATION_APPLY_BOOK_BIBLE_RIPPLE and actor:
        from folith import book_bible_guard as _guard  # noqa: PLC0415

        decision = _guard.authorize_operation(
            spec.name, actor=actor, confirmed=confirmed)
        if not decision.allowed:
            raise OperationError(decision.reason or decision.code
                                 or "无权执行全书涟漪应用")
    return spec


def _core():
    import core  # noqa: PLC0415 - same lazy boundary as the rest of application

    return core


# ---------------------------------------------------------------------------
# read-only operations
# ---------------------------------------------------------------------------

def lookup_project_terms(data_dir: Any, *, project: Any = None, query: Any = None,
                         source_lang: Any = None, target_lang: Any = None,
                         limit: Any = None,
                         source: str = SOURCE_CLI) -> Dict[str, Any]:
    """Read-only project glossary lookup (CLI ``glossary list``)."""
    authorize_operation(OPERATION_LOOKUP_TERMS, source=source)
    from folith.application import cli_project_queries as _queries  # noqa: PLC0415

    return _queries.glossary_list_view(
        data_dir, project=project, query=query, source_lang=source_lang,
        target_lang=target_lang, limit=limit)


def lookup_task_terms(job_id: str, state: Optional[Mapping[str, Any]] = None, *,
                      count_occurrences: bool = True,
                      source: str = SOURCE_GUI) -> Dict[str, Any]:
    """Read-only task glossary view (Qt terms panel)."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_LOOKUP_TERMS, source=source)
    from folith.application import workspace as _workspace  # noqa: PLC0415

    return _workspace._glossary_view_impl(
        job_id, state, count_occurrences=count_occurrences)


def lookup_segment_terms(state: Mapping[str, Any], index: int, *,
                         glossary: Any = None,
                         source: str = SOURCE_GUI) -> List[Dict[str, Any]]:
    """Read-only terms attached to / matching one segment."""
    authorize_operation(OPERATION_LOOKUP_TERMS, source=source)
    from folith.application import workspace as _workspace  # noqa: PLC0415

    return _workspace._segment_terms_impl(state, index, glossary=glossary)


def lookup_project_tm(data_dir: Any, *, project: Any = None, query: Any = None,
                      direction: Any = "source", sort: Any = "relevance",
                      source_lang: Any = None, target_lang: Any = None,
                      limit: Any = None,
                      source: str = SOURCE_CLI) -> Dict[str, Any]:
    """Read-only project translation-memory search (CLI ``tm search``)."""
    authorize_operation(OPERATION_LOOKUP_TM, source=source)
    from folith.application import cli_project_queries as _queries  # noqa: PLC0415

    return _queries.tm_search_view(
        data_dir, project=project, query=query, direction=direction,
        sort=sort, source_lang=source_lang, target_lang=target_lang,
        limit=limit)


def lookup_segment_tm(job_id: str, index: int,
                      state: Optional[Mapping[str, Any]] = None, *,
                      source: str = SOURCE_GUI) -> List[Dict[str, Any]]:
    """Read-only translation-memory suggestions for one segment."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_LOOKUP_TM, source=source)
    from folith.application import workspace as _workspace  # noqa: PLC0415

    return _workspace._segment_tm_candidates_impl(job_id, index, state)


def read_segments(job_id: str, data_dir: Any, *, range_spec: Optional[str] = None,
                  fields: Optional[str] = None,
                  source: str = SOURCE_CLI) -> Dict[str, Any]:
    """Read-only segment projection for the CLI (``folith segments``)."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_READ_SEGMENTS, source=source)
    from folith.application import cli_review  # noqa: PLC0415

    return cli_review._segments_view_impl(
        job_id, data_dir, range_spec=range_spec, fields=fields)


def read_segment_rows(job_id: str, state: Optional[Mapping[str, Any]] = None, *,
                      source: str = SOURCE_GUI) -> List[Any]:
    """Read-only workbench segment rows for Qt."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_READ_SEGMENTS, source=source)
    from folith.application import workspace as _workspace  # noqa: PLC0415

    return _workspace._segment_rows_impl(job_id, state)


def read_status(job_id: str, data_dir: Any, *,
                source: str = SOURCE_CLI) -> Dict[str, Any]:
    """Read-only compact task status projection for the CLI."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_READ_STATUS, source=source)
    from folith.application import inspection  # noqa: PLC0415

    return inspection._job_status_view_impl(job_id, data_dir)


def read_task_runtime(job_id: str, state: Optional[Mapping[str, Any]] = None, *,
                      source: str = SOURCE_GUI) -> Dict[str, Any]:
    """Read-only canonical runtime view for Qt."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_READ_STATUS, source=source)
    from folith.application import read_models  # noqa: PLC0415

    return dict(read_models.get_job_runtime(job_id, state).payload)


def read_available_actions(job_id: str,
                           state: Optional[Mapping[str, Any]] = None, *,
                           source: str = SOURCE_GUI) -> tuple[str, ...]:
    """Read-only canonical action policy for one task."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_READ_STATUS, source=source)
    from folith.application import read_models  # noqa: PLC0415

    return read_models.get_available_actions(job_id, state)


def consistency_repair_suggestions(job_id: Any = "",
                                    state: Optional[Mapping[str, Any]] = None, *,
                                    source: str = SOURCE_GUI) -> List[Dict[str, Any]]:
    """Read-only targeted consistency repair suggestions (#794)."""
    if not isinstance(job_id, Mapping):
        job_id = require_job_id(job_id)
    authorize_operation(OPERATION_CONSISTENCY_REPAIR_SUGGESTIONS, source=source)
    current = state
    if isinstance(job_id, Mapping) and current is None:
        current = job_id
        job_id = ""
    if current is None and job_id:
        current = _core().load_job_state(job_id)
    return list(_core().consistency_repair_suggestions(current or {}))


def preview_consistency_repair(job_id: Any, repair_id: str = "", *,
                               state: Optional[Mapping[str, Any]] = None,
                               source: str = SOURCE_GUI) -> Dict[str, Any]:
    """Read-only live preview of one suggestion; stale ids raise ``ValueError``."""
    if not isinstance(job_id, Mapping):
        job_id = require_job_id(job_id)
    authorize_operation(OPERATION_PREVIEW_CONSISTENCY_REPAIR, source=source)
    current = state
    if isinstance(job_id, Mapping) and current is None:
        current = job_id
    elif current is None:
        current = _core().load_job_state(job_id)
    if current is None:
        raise ValueError("找不到任务")
    return dict(_core().preview_consistency_repair(current, repair_id))


def consistency_report(job_id: Any = "",
                       state: Optional[Mapping[str, Any]] = None, *,
                       source: str = SOURCE_GUI) -> Dict[str, Any]:
    """Read-only whole-book consistency report (#479)."""
    if not isinstance(job_id, Mapping):
        job_id = require_job_id(job_id)
    authorize_operation(OPERATION_CONSISTENCY_REPORT, source=source)
    current = state
    resolved_job = str(job_id or "") if not isinstance(job_id, Mapping) else ""
    if isinstance(job_id, Mapping) and current is None:
        current = job_id
    if current is None and resolved_job:
        current = _core().load_job_state(resolved_job)
    from folith import consistency_report as _report  # noqa: PLC0415

    return _report.build_report(current or {}, job_id=resolved_job)


# ---------------------------------------------------------------------------
# write-candidate operation
# ---------------------------------------------------------------------------

def propose_operation_metadata(*, rejected_count: int = 0,
                               duplicate_count: int = 0,
                               segment_ids: Optional[Mapping[str, str]] = None,
                               source: str = SOURCE_CLI) -> Dict[str, Any]:
    """Typed metadata for one changeset proposal write."""
    return {
        "operation": PROPOSE_OPERATION,
        "permission": Permission.WRITE.value,
        "source": str(source or SOURCE_CLI),
        "origin": "changeset_import",
        "rejected_count": int(rejected_count or 0),
        "duplicate_count": int(duplicate_count or 0),
        "segment_ids": dict(segment_ids or {}),
    }


def record_candidate_operation(state: Dict[str, Any], *, job_id: str,
                               operation: str, actor: str = "",
                               source: str = SOURCE_GUI,
                               created: Sequence[Mapping[str, Any]] = (),
                               rejected_count: int = 0, duplicate_count: int = 0,
                               origin: str = "",
                               segment_ids: Optional[Mapping[str, str]] = None,
                               permission: str = PERMISSION_WRITE_CANDIDATE,
                               output_dir: Any = None,
                               ) -> Dict[str, Any]:
    """Append one journal entry using the existing ``operation_log`` shape.

    The caller owns the state snapshot; this helper only writes the journal
    entry into the bounded state window so core paths that commit candidates in
    one transaction share the exact same journal format as
    ``submit_candidates``.  ``core.save_job_state`` flushes it to the sidecar
    after the snapshot commits.
    """
    job_id = require_job_id(job_id)
    return _journal.append_operation(
        state,
        operation=operation,
        permission=permission,
        source=source,
        author=actor,
        job_id=job_id,
        created=created,
        rejected_count=rejected_count,
        duplicate_count=duplicate_count,
        origin=origin,
        segment_ids=segment_ids,
        output_dir=output_dir,
    )


def submit_candidates(job_id: str, drafts: Sequence[Mapping[str, Any]], *,
                      source: str = SOURCE_GUI, actor: str = "user",
                      operation: str = "stage_candidates",
                      origin: str = "", audit_candidates: bool = False,
                      rejected_count: int = 0, duplicate_count: int = 0,
                      segment_ids: Optional[Mapping[str, str]] = None,
                      ) -> Dict[str, Any]:
    """Submit generated/proposed texts as pending candidates.

    Delegates to ``core.commit_candidates`` so candidate identity, baseline,
    lock and human-edit protection all apply unchanged.  One
    ``write_candidate`` journal entry is written in the same atomic snapshot
    when at least one candidate was created; rejected-only or empty batches
    leave the journal untouched.
    """
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_SUBMIT_CANDIDATES, source=source)
    metadata = {
        "operation": str(operation or "stage_candidates"),
        "permission": Permission.WRITE.value,
        "source": str(source or SOURCE_GUI),
        "author": str(actor or ""),
        "origin": str(origin or ""),
        "rejected_count": int(rejected_count or 0),
        "duplicate_count": int(duplicate_count or 0),
        "segment_ids": dict(segment_ids or {}),
    }
    return _core().commit_candidates(
        job_id, drafts, actor=actor,
        audit_candidates=bool(audit_candidates),
        audit_source=str(source or SOURCE_GUI) if audit_candidates else "",
        operation=metadata)


def submit_changeset(job_id: str, data_dir: Any, changes_path: Any = None, *,
                     dry_run: bool = False,
                     source: str = SOURCE_CLI,
                     content: Any = None,
                     changes: Any = None) -> Dict[str, Any]:
    """Validate and import one changeset as pending candidates.

    ``changes_path`` keeps the CLI file-path contract; callers such as the MCP
    suggestion tool may instead pass direct content via ``content`` (or alias
    ``changes``): a list of change objects, a JSON array/object string, JSON
    Lines text, or a single change mapping.
    """
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_SUBMIT_CANDIDATES, source=source)
    from folith.application import cli_propose as _propose  # noqa: PLC0415

    if content is None and changes is not None:
        content = changes
    return _propose._propose_changes_impl(
        job_id, data_dir, changes_path, dry_run=dry_run,
        source=source, content=content)


def apply_consistency_repair(job_id: str, preview: Mapping[str, Any],
                             selected: Optional[Sequence[int]] = None, *,
                             actor: str = "user", confirmed: bool = False,
                             source: str = SOURCE_GUI) -> Dict[str, Any]:
    """Apply only confirmed rows of a reviewed consistency repair preview.

    This rewrites working translations, so it is a dangerous operation: the
    caller must carry explicit human confirmation.  The core re-derives and
    compares the whole preview under the task lock before writing anything.
    """
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_APPLY_CONSISTENCY_REPAIR, source=source,
                        confirmed=confirmed)
    repair_id = str((preview or {}).get("repair_id") or "")
    metadata = {
        "operation": "consistency_repair",
        "permission": Permission.DANGEROUS.value,
        "source": str(source or SOURCE_GUI),
        "author": str(actor or "user"),
        "origin": repair_id,
        "rejected_count": 0,
        "duplicate_count": 0,
        "segment_ids": {},
    }
    return _core().apply_consistency_repair(
        job_id, preview, selected, actor=actor, operation=metadata)


def apply_book_bible_ripple(
    job_id: str,
    preview: Mapping[str, Any],
    selected: Optional[Sequence[int]] = None,
    *,
    actor: str = "user",
    confirmed: bool = False,
    operation: Optional[Mapping[str, Any]] = None,
    source: str = SOURCE_GUI,
) -> Dict[str, Any]:
    """Apply selected rows of a reviewed Book Bible ripple preview.

    This commits working translation text, so it is a dangerous operation:
    explicit human confirmation is required and model actors are rejected
    through the shared Book Bible guard before the engine transaction runs.
    """
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_APPLY_BOOK_BIBLE_RIPPLE, source=source,
                        actor=actor, confirmed=confirmed)
    from folith import book_bible_guard as _guard
    from folith.engine import book_bible_commit as _commit

    decision = _guard.authorize_operation(
        OPERATION_APPLY_BOOK_BIBLE_RIPPLE, actor=actor, confirmed=confirmed)
    if not decision.allowed:
        raise OperationError(decision.reason or decision.code
                             or "无权执行全书涟漪应用")
    metadata = {
        "operation": OPERATION_APPLY_BOOK_BIBLE_RIPPLE,
        "permission": Permission.DANGEROUS.value,
        "source": str(source or SOURCE_GUI),
        "author": str(actor or "user"),
        "origin": str((preview or {}).get("preview_id") or ""),
        "rejected_count": 0,
        "duplicate_count": 0,
        "segment_ids": {},
    }
    if isinstance(operation, Mapping):
        metadata.update(dict(operation))
    return _commit.apply_book_bible_ripple(
        job_id, preview, selected, actor=actor, confirmed=confirmed,
        operation=metadata)


# ---------------------------------------------------------------------------
# dangerous operations (needs explicit human confirmation)
# ---------------------------------------------------------------------------

_BOOK_BIBLE_APPROVAL_OPERATIONS = frozenset({
    OPERATION_SUBMIT_BOOK_BIBLE_APPROVAL,
    OPERATION_APPROVE_BOOK_BIBLE_APPROVAL,
    OPERATION_REJECT_BOOK_BIBLE_APPROVAL,
})
_HUMAN_ACTOR_APPROVAL_OPERATIONS = frozenset({
    OPERATION_APPROVE_BOOK_BIBLE_APPROVAL,
    OPERATION_REJECT_BOOK_BIBLE_APPROVAL,
})


# ---------------------------------------------------------------------------
# Book Bible approval write operations (#944 §4)
# ---------------------------------------------------------------------------

def submit_book_bible_approval(
    job_id: str,
    proposals: Any = None,
    *,
    payload: Optional[Mapping[str, Any]] = None,
    strict_terms: Optional[Mapping[str, Any]] = None,
    order_id: str = "",
    version: Optional[int] = None,
    expected_version: Optional[int] = None,
    proposal_hash: str = "",
    source_signature: str = "",
    actor: str = "user",
    confirmed: bool = False,
    source: str = SOURCE_GUI,
    note: str = "",
    actor_type: str = "",
) -> Dict[str, Any]:
    """Submit proposals as a pending Book Bible approval work order."""
    job_id = require_job_id(job_id)
    if actor_type:
        from folith import book_bible_guard as _guard  # noqa: PLC0415
        if _guard.is_model_actor(actor, actor_type) or (
                str(actor or "").strip().casefold().startswith("agent:")
                and _guard.is_model_actor(str(actor).strip()[6:], actor_type)):
            raise OperationError(
                "模型 actor 不得提交审批、批准或拒绝 Book Bible 开工单。")
    authorize_operation(OPERATION_SUBMIT_BOOK_BIBLE_APPROVAL, source=source,
                        actor=actor, confirmed=confirmed)
    from folith.application import book_bible_approval_ops as _impl  # noqa: PLC0415

    return _impl.submit_book_bible_approval(
        job_id, proposals, payload=payload, strict_terms=strict_terms,
        order_id=order_id, version=version, expected_version=expected_version,
        proposal_hash_value=proposal_hash, source_signature_value=source_signature,
        actor=actor, source=source, note=note, actor_type=actor_type)


def approve_book_bible_approval(
    job_id: str,
    *,
    order_id: str = "",
    expected_version: Optional[int] = None,
    proposal_hash: str = "",
    source_signature: str = "",
    actor: str = "user",
    note: str = "",
    confirmed: bool = False,
    source: str = SOURCE_GUI,
    actor_type: str = "",
) -> Dict[str, Any]:
    """Approve a pending Book Bible work order (human confirmation required)."""
    job_id = require_job_id(job_id)
    if actor_type:
        from folith import book_bible_guard as _guard  # noqa: PLC0415
        if _guard.is_model_actor(actor, actor_type) or (
                str(actor or "").strip().casefold().startswith("agent:")
                and _guard.is_model_actor(str(actor).strip()[6:], actor_type)):
            raise OperationError(
                "模型 actor 不得提交审批、批准或拒绝 Book Bible 开工单。")
    authorize_operation(OPERATION_APPROVE_BOOK_BIBLE_APPROVAL, source=source,
                        actor=actor, confirmed=confirmed)
    from folith.application import book_bible_approval_ops as _impl  # noqa: PLC0415

    return _impl.approve_book_bible_approval(
        job_id, order_id=order_id, expected_version=expected_version,
        proposal_hash=proposal_hash, source_signature=source_signature,
        actor=actor, note=note, source=source, actor_type=actor_type)


def reject_book_bible_approval(
    job_id: str,
    *,
    order_id: str = "",
    expected_version: Optional[int] = None,
    proposal_hash: str = "",
    source_signature: str = "",
    actor: str = "user",
    note: str = "",
    confirmed: bool = False,
    source: str = SOURCE_GUI,
    actor_type: str = "",
) -> Dict[str, Any]:
    """Reject a pending Book Bible work order (human confirmation required)."""
    job_id = require_job_id(job_id)
    if actor_type:
        from folith import book_bible_guard as _guard  # noqa: PLC0415
        if _guard.is_model_actor(actor, actor_type) or (
                str(actor or "").strip().casefold().startswith("agent:")
                and _guard.is_model_actor(str(actor).strip()[6:], actor_type)):
            raise OperationError(
                "模型 actor 不得提交审批、批准或拒绝 Book Bible 开工单。")
    authorize_operation(OPERATION_REJECT_BOOK_BIBLE_APPROVAL, source=source,
                        actor=actor, confirmed=confirmed)
    from folith.application import book_bible_approval_ops as _impl  # noqa: PLC0415

    return _impl.reject_book_bible_approval(
        job_id, order_id=order_id, expected_version=expected_version,
        proposal_hash=proposal_hash, source_signature=source_signature,
        actor=actor, note=note, source=source, actor_type=actor_type)


# Short aliases for the three action names.
submit_approval = submit_book_bible_approval
approve_approval = approve_book_bible_approval
reject_approval = reject_book_bible_approval

def start_task(job_id: str, values: Any, *, filename: Optional[str] = None,
               file_bytes: Optional[bytes] = None,
               project_id: Optional[str] = None,
               target_lang: Optional[str] = None,
               confirmed: bool = False,
               source: str = SOURCE_GUI) -> bool:
    """Start a new task or resume one from its saved source."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_START_TASK, source=source, confirmed=confirmed)
    from folith.application import commands as _commands  # noqa: PLC0415

    return _commands._start_job_impl(
        job_id, values, filename=filename, file_bytes=file_bytes,
        project_id=project_id, target_lang=target_lang)


def continue_task(job_id: str, values: Any = None, *, confirmed: bool = False,
                  source: str = SOURCE_GUI) -> bool:
    """Continue a paused task (possibly restarting its worker connection)."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_START_TASK, source=source, confirmed=confirmed)
    from folith.application import commands as _commands  # noqa: PLC0415

    return _commands._continue_job_impl(job_id, values)


def pause_task(job_id: str, *, confirmed: bool = False,
               source: str = SOURCE_GUI) -> bool:
    """Ask a running task's worker to pause after the current operation."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_PAUSE_TASK, source=source, confirmed=confirmed)
    from folith.application import commands as _commands  # noqa: PLC0415

    return _commands._pause_job_impl(job_id)


def export_delivery(job_id: str, data_dir: Any, *, working: bool = False,
                    snapshot: Optional[int] = None, output_dir: str = "",
                    dry_run: bool = False, formats: Any = None,
                    confirmed: bool = False,
                    source: str = SOURCE_CLI) -> Dict[str, Any]:
    """CLI export of a working copy or frozen delivery snapshot."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_EXPORT_DELIVERY, source=source,
                        confirmed=confirmed)
    from folith.application import cli_run as _cli_run  # noqa: PLC0415

    return _cli_run._export_job_impl(
        job_id, data_dir, working=working, snapshot=snapshot,
        output_dir=output_dir, dry_run=dry_run, formats=formats)


def export_review_copy(job_id: str, data_dir: Any, *, export_dir: Any,
                       source: str = SOURCE_MCP) -> Dict[str, Any]:
    """Export one working review copy into a fresh subfolder (no freeze).

    The destination base folder comes from the user's saved access setting,
    never from tool arguments.  Files are built in a hidden staging folder and
    renamed into a new unique subfolder only after every file is complete, so
    failures or an interrupted caller never leave a half-written folder.
    """
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_EXPORT_REVIEW_COPY, source=source)
    from folith.application import cli_run as _cli_run  # noqa: PLC0415

    def fail(message: str, *, hint: str = "") -> Exception:
        return _cli_run.CliCommandError(
            "export_not_ready", message, hint=hint or "请在设置中选择可写的导出文件夹后重试。")

    base_text = str(export_dir or "").strip()
    if not base_text:
        raise _cli_run.CliCommandError(
            "export_disabled", "AI Agent 导出文件夹未设置。",
            hint="请在设置中选择导出文件夹。")
    base = Path(base_text).expanduser()
    try:
        data_real = Path(data_dir).expanduser().resolve()
        base_real = base.resolve()
    except (OSError, RuntimeError) as exc:
        raise fail("导出文件夹不可用：无法解析真实路径。") from exc
    if (base_real == data_real or base_real.is_relative_to(data_real)
            or data_real.is_relative_to(base_real)):
        raise fail("导出文件夹不能是 Folith 数据目录本身、不能位于数据目录内，"
                   "也不能是数据目录的上级。")
    try:
        if base.is_symlink():
            raise fail("导出文件夹不可用：不能使用符号链接。")
        if not base.exists():
            raise fail("导出文件夹不可用：文件夹不存在或已被删除。")
        if not base.is_dir():
            raise fail("导出文件夹不可用：路径不是文件夹。")
        stat = base.stat()
        if (not os.access(base, os.W_OK | os.X_OK)
                or (os.name != "nt" and not (stat.st_mode & 0o222))):
            raise fail("导出文件夹不可用：没有写入权限。")
    except OSError as exc:
        raise fail("导出文件夹不可用：无法访问。") from exc

    stage_dir: Optional[Path] = None
    try:
        try:
            stage_dir = Path(tempfile.mkdtemp(
                prefix=".review-export-", dir=str(base)))
        except OSError as exc:
            raise fail("导出文件夹不可用：无法创建导出目录。") from exc
        try:
            exported = _cli_run._export_job_impl(
                str(job_id), Path(data_dir), working=True, snapshot=None,
                output_dir=str(stage_dir), dry_run=False, formats=None)
        except OSError as exc:  # e.g. the folder refused a write part-way
            raise fail("导出文件夹不可用：无法写入导出文件。") from exc
        except _cli_run.CliCommandError as exc:
            if exc.code == "execution_failed" and isinstance(exc.__cause__, OSError):
                raise fail("导出文件夹不可用：无法写入导出文件。") from exc
            raise
        if os.name != "nt":
            try:
                # A fixed mode: os.umask is process-wide and MCP runs threads.
                os.chmod(stage_dir, 0o755)
            except OSError as exc:
                raise fail("导出文件夹不可用：无法调整导出目录权限。") from exc
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        safe_job = re.sub(r"[^A-Za-z0-9._-]+", "_", str(job_id)).strip("._")
        safe_job = safe_job[:40] or "task"
        final_dir: Optional[Path] = None
        for _ in range(20):
            candidate = base / f"review_{safe_job}_{stamp}_{uuid.uuid4().hex[:8]}"
            try:
                os.rename(stage_dir, candidate)
            except FileExistsError:
                continue
            except OSError as exc:
                raise fail("导出文件夹不可用：无法写入导出目录。") from exc
            final_dir = candidate
            stage_dir = None
            break
        if final_dir is None:
            raise fail("导出文件夹不可用：无法创建唯一的导出子文件夹。")
        files: List[Dict[str, Any]] = []
        for item in exported.get("files") or []:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or "")
            if not name:
                continue
            size = item.get("size")
            if not isinstance(size, int) or isinstance(size, bool):
                try:
                    size = (final_dir / name).stat().st_size
                except OSError:
                    size = 0
            files.append({"name": name, "size": int(size)})
        return {
            "job_id": str(job_id),
            "folder": final_dir.name,
            "frozen": False,
            "count": len(files),
            "files": files,
        }
    finally:
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)


def export_working_assets(job_id: str, destination: Any, config: Any = None, *,
                          overwrite: bool = False, confirmed: bool = False,
                          source: str = SOURCE_GUI) -> List[Any]:
    """Qt export of the currently configured working deliverables."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_EXPORT_DELIVERY, source=source,
                        confirmed=confirmed)
    from folith.application import workspace as _workspace  # noqa: PLC0415

    return _workspace._export_current_assets_impl(
        job_id, destination, config, overwrite=overwrite)


def save_delivery_assets(job_id: str, version: int, destination: Any, *,
                         overwrite: bool = False, confirmed: bool = False,
                         source: str = SOURCE_GUI) -> List[Any]:
    """Qt save of all files in one frozen delivery snapshot."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_EXPORT_DELIVERY, source=source,
                        confirmed=confirmed)
    from folith.application import workspace as _workspace  # noqa: PLC0415

    return _workspace._copy_delivery_assets_impl(
        job_id, version, destination, overwrite=overwrite)


def save_delivery_archive(job_id: str, version: int, destination: Any, *,
                          confirmed: bool = False,
                          source: str = SOURCE_GUI) -> Any:
    """Qt save of one frozen delivery snapshot as a ZIP archive."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_EXPORT_DELIVERY, source=source,
                        confirmed=confirmed)
    from folith.application import workspace as _workspace  # noqa: PLC0415

    return _workspace._save_delivery_archive_impl(job_id, version, destination)


def save_delivery_asset_copy(job_id: str, version: int, name: str,
                             destination: Any, *, overwrite: bool = False,
                             confirmed: bool = False,
                             source: str = SOURCE_GUI) -> Any:
    """Qt save-as of one file from a frozen delivery snapshot."""
    job_id = require_job_id(job_id)
    authorize_operation(OPERATION_EXPORT_DELIVERY, source=source,
                        confirmed=confirmed)
    from folith.application import workspace as _workspace  # noqa: PLC0415

    return _workspace._save_delivery_asset_copy_impl(
        job_id, version, name, destination, overwrite=overwrite)


# ---------------------------------------------------------------------------
# read-only journal projection
# ---------------------------------------------------------------------------

def operation_log_entries(state: Any, *, source: str = "",
                          operation: str = "", job_id: Any = "",
                          output_dir: Any = None) -> List[Dict[str, Any]]:
    """Read-only view of a task's operation log (future ``folith log`` base)."""
    if job_id not in ("", None):
        job_id = require_job_id(job_id)
    return _journal.operation_entries(
        state, source=source, operation=operation, job_id=job_id,
        output_dir=output_dir)


__all__ = [
    "ConfirmationRequiredError",
    "OPERATIONS",
    "OPERATION_APPLY_BOOK_BIBLE_RIPPLE",
    "OPERATION_APPROVE_APPROVAL",
    "OPERATION_APPROVE_BOOK_BIBLE_APPROVAL",
    "OPERATION_APPLY_CONSISTENCY_REPAIR",
    "OPERATION_CONSISTENCY_REPORT",
    "OPERATION_CONSISTENCY_REPAIR_SUGGESTIONS",
    "OPERATION_EXPORT_DELIVERY",
    "OPERATION_EXPORT_REVIEW_COPY",
    "OPERATION_LOG_FILE",
    "OPERATION_LOG_KEY",
    "OPERATION_LOG_RECENT_LIMIT",
    "OPERATION_LOG_SUMMARY_KEY",
    "OPERATION_LOOKUP_TM",
    "OPERATION_LOOKUP_TERMS",
    "OPERATION_PAUSE_TASK",
    "OPERATION_REJECT_APPROVAL",
    "OPERATION_REJECT_BOOK_BIBLE_APPROVAL",
    "OPERATION_PREVIEW_CONSISTENCY_REPAIR",
    "OPERATION_READ_SEGMENTS",
    "OPERATION_READ_STATUS",
    "OPERATION_START_TASK",
    "OPERATION_SUBMIT_CANDIDATES",
    "OPERATION_SUBMIT_APPROVAL",
    "OPERATION_SUBMIT_BOOK_BIBLE_APPROVAL",
    "OperationContext",
    "OperationError",
    "OperationSpec",
    "PERMISSION_DANGEROUS",
    "PERMISSION_NEEDS_CONFIRMATION",
    "PERMISSION_READ_ONLY",
    "PERMISSION_WRITE",
    "PERMISSION_WRITE_CANDIDATE",
    "PROPOSE_OPERATION",
    "Permission",
    "SOURCE_CLI",
    "SOURCE_GUI",
    "SOURCE_MCP",
    "UnknownOperationError",
    "append_operation",
    "apply_book_bible_ripple",
    "approve_approval",
    "approve_book_bible_approval",
    "apply_consistency_repair",
    "authorize_operation",
    "consistency_report",
    "consistency_repair_suggestions",
    "continue_task",
    "export_delivery",
    "export_review_copy",
    "export_working_assets",
    "lookup_project_tm",
    "lookup_project_terms",
    "lookup_segment_tm",
    "lookup_segment_terms",
    "lookup_task_terms",
    "now_iso",
    "operation_entries",
    "preview_consistency_repair",
    "operation_log_entries",
    "operation_log_path",
    "operation_spec",
    "operation_specs",
    "pause_task",
    "propose_operation_metadata",
    "read_available_actions",
    "read_segment_rows",
    "read_segments",
    "read_status",
    "read_operation_log",
    "read_task_runtime",
    "record_candidate_operation",
    "reject_approval",
    "reject_book_bible_approval",
    "save_delivery_archive",
    "save_delivery_assets",
    "save_delivery_asset_copy",
    "start_task",
    "submit_candidates",
    "submit_approval",
    "submit_book_bible_approval",
    "submit_changeset",
]
