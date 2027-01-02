"""Frontend-neutral application commands.

A command answers **what the product wants to do**; the core still answers *how*
it is executed.  Every command here is a thin delegation: it validates the
application-level request, resolves the job contract, and calls the existing
core/runtime function.  No command re-implements runtime semantics, owns a
worker, or touches storage directly — persistence goes through ``core`` and, for
anything that mutates authoritative state, through the Phase 2 transaction locks.

Commands accept plain Python values (never Streamlit/Qt objects), never read
``st.session_state`` or ``QSettings``, never render, and never open a dialog.
"""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from folith.application.job_config import (
    MAX_SOURCE_BYTES,
    JobConfig,
    is_supported_source,
    source_suffix_problem,
)
from folith.application.settings import (
    EffectiveSettings,
    SettingsSources,
    resolve_effective_settings,
)
from folith.application.task_setup import (
    PANEL_STATE_KEYS,
    USAGE_CAP_DEFAULT_KEY,
    apply_approval_switch,
    apply_new_task_usage_cap_default,
    normalize_usage_caps,
)
from folith import book_bible_proposal_producer as _proposal_producer
from folith import working_draft


class ApplicationError(RuntimeError):
    """A command could not be carried out, with a user-readable reason."""


class JobNotFoundError(ApplicationError):
    """The requested task does not exist."""


class CommandRejected(ApplicationError):
    """The request is refused by an existing product rule."""


@dataclass(frozen=True)
class ImportedDocument:
    """The result of importing one document as a task."""

    job_id: str
    filename: str
    size: int
    created: bool
    path: str = ""

    @property
    def opened_existing(self) -> bool:
        return not self.created


def build_working_delivery_bundle(
    job_id: str, state: Optional[Mapping[str, Any]] = None, *,
    target_lang: str = "", provider: str = "", model: str = "",
    delivery_config: Optional[Mapping[str, Any]] = None,
) -> dict[str, bytes]:
    """Build delivery assets for a working-copy export (#486/#1004/#1061).

    The bundle is built with ``delivery_status="draft"`` and its manifest is
    stamped ``export_kind="working"`` / ``frozen=False``.  The caller's state
    and any frozen snapshots are never modified.  When ``state`` is omitted the
    authoritative state is read inside the task's state transaction lock.
    ``delivery_config`` (used by ``export --working --format``) overrides the
    selected products for this build only and is never persisted.
    """
    core = _core()
    with core.job_state_mutation_lock(job_id):
        source_state = (dict(state) if state is not None
                        else (core.load_job_state(job_id) or {}))
        working_state = dict(source_state, delivery_status="draft")
        if delivery_config is not None:
            config = dict(delivery_config)
            working_state["delivery_config"] = config
            working_state["report_enabled"] = bool(config.get("enable_report", False))
            working_state["enable_annotate"] = bool(config.get("enable_annotate", False))
        if any(working_draft.remaining_blockers(
                source_state, core.validate_delivery_translation_state(dict(source_state)))):
            # Preserve the existing blocked-export failure path (core persists
            # validation findings) without ever persisting the draft/format
            # override into the task's own state.
            working_state = dict(source_state)
        bundle = core.build_delivery_assets(
            job_id, state=working_state, target_lang=str(target_lang or ""),
            provider=str(provider or ""), model=str(model or ""))
    if "delivery_manifest.json" in bundle:
        try:
            manifest = json.loads(bundle["delivery_manifest.json"].decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            manifest = None
        if isinstance(manifest, dict):
            manifest.update(delivery_status="draft", export_kind="working", frozen=False)
            bundle["delivery_manifest.json"] = (
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return bundle


def _core():
    import core

    return core


def _load_state_for_write(core, job_id, filename):
    try:
        return core.load_job_state_for_write(job_id) or core.new_job_state(filename)
    except ValueError as exc:
        raise CommandRejected(str(exc)) from exc


def _engine_supervisor():
    """The GUI-side engine supervisor (only imported when the switch is on)."""
    from folith.desktop import engine_supervisor

    return engine_supervisor


def as_settings_sources(values: Any) -> SettingsSources:
    """Accept either the named layers or a bare mapping of live values.

    Phase 4 frontends hand in :class:`SettingsSources` so *where* a value came
    from is preserved; the pre-Phase-4 call shape (a flat mapping of live
    values) keeps working and is treated as the explicit layer.
    """
    if isinstance(values, SettingsSources):
        return values
    return SettingsSources(explicit=dict(values or {}) if isinstance(values, Mapping) else {})


def resolve_settings(values: Any, *, state: Optional[Mapping[str, Any]] = None) -> EffectiveSettings:
    """Resolve effective settings for one action, against the given job state."""
    sources = as_settings_sources(values)
    if state is not None:
        sources = sources.with_state(state)
    return resolve_effective_settings(sources)


def _require_text(value: Any, message: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise CommandRejected(message)
    return text


# ---------------------------------------------------------------------------
# import / create
# ---------------------------------------------------------------------------

def import_document(
    filename: str,
    data: bytes,
    values: "SettingsSources | Mapping[str, Any]",
    *,
    project_id: Optional[str] = None,
    source_path: str = "",
    job_id: Optional[str] = None,
) -> ImportedDocument:
    """Create or re-open the task for one document.

    Owns the application-level part of an import — admission, task identity,
    initial task state, source persistence — and delegates the rest:

    * ``core.resolve_task_id``            → identity (content + project + language)
    * ``core.task_project_id_for_new_job``→ project assignment (stale → cleared)
    * ``core.new_job_state`` / ``save_job_state`` / ``save_source`` → persistence
    * ``core.job_state_mutation_lock``    → one safe transaction (Phase 2)

    Re-importing the same document re-opens the existing task instead of forking
    a duplicate, and an existing task keeps the choices it saved.
    """
    core = _core()
    text = str(filename or "").strip()
    problem = source_suffix_problem(text)
    if problem:
        raise CommandRejected(problem)
    if not data:
        raise CommandRejected(f"{text} 是空文件，没有可翻译的内容。")
    if len(data) > MAX_SOURCE_BYTES:
        raise CommandRejected(
            f"{text} 超过 {MAX_SOURCE_BYTES // (1024 * 1024)} MB，请拆分后再导入。")

    sources = as_settings_sources(values)
    target_lang = str((sources.explicit or {}).get("target_lang")
                      or (sources.user_defaults or {}).get("target_lang")
                      or core.DEFAULT_TARGET_LANG)
    resolved_project, stale = core.task_project_id_for_new_job(project_id)
    requested_job_id = str(job_id or "").strip()
    selected_job_id = requested_job_id or core.resolve_task_id(
        data, project_id=resolved_project, target_lang=target_lang)

    with core.job_state_mutation_lock(selected_job_id):
        existing = core.load_job_state(selected_job_id)
        state = existing or core.new_job_state(text)
        created = existing is None
        if created:
            state["project_id"] = resolved_project
            state["target_lang"] = target_lang
        if stale:
            state["project_id"] = None
        # Resolve the contract against the job's *previous* state: a freshly
        # created state carries `new_job_state` defaults (e.g.
        # `report_enabled=False`) that must not shadow the choices the user just
        # made — the old desktop import wrote those defaults explicitly for the
        # same reason.
        contract = JobConfig.from_settings(
            resolve_effective_settings(sources.with_state(existing or {})))
        state["delivery_config"] = dict(contract.delivery_config)
        if created:
            _apply_task_defaults(state, contract)
            apply_new_task_usage_cap_default(
                state, dict(sources.explicit or {}))
            from folith import source_languages as _source_languages
            explicit_source = str(
                (sources.explicit or {}).get("source_lang") or "").strip()
            if explicit_source:
                state["source_lang"] = (
                    _source_languages.match(explicit_source) or explicit_source)
                state["source_lang_source"] = "explicit"
        # A new task stores its source first: state.json without source.bin
        # (death between the two) could never be started again.
        if created:
            core.save_source(selected_job_id, data)
        core.save_job_state(selected_job_id, state)
        if not created:
            # A re-import may replace the source bytes; the persisted outline
            # belongs to the previous source (#186).
            from folith import outline_anchor
            outline_anchor.delete_outline_sidecar(selected_job_id)
            core.save_source(selected_job_id, data)

    if created and isinstance(state.get("usage_caps"), dict):
        from folith import usage_caps  # noqa: PLC0415

        usage_caps.set_caps(
            selected_job_id,
            max_calls=state["usage_caps"].get("max_calls"),
            max_tokens=state["usage_caps"].get("max_tokens"))
    return ImportedDocument(
        job_id=selected_job_id, filename=text, size=len(data), created=created,
        path=str(source_path or ""))


def _apply_task_defaults(state: dict, contract: JobConfig, *,
                         include_delivery: bool = True,
                         include_ocr: bool = True) -> None:
    """Persist the task defaults a *new* task was created with.

    Without this the runtime would take the state as authoritative and silently
    ignore the settings the user just chose.  An existing task is never
    overwritten — it keeps the choices it saved.

    ``enable_understanding`` / ``enable_source_cleanup`` are tri-state in the
    contract: ``None`` means "let the core apply its documented rule", so it is
    deliberately not persisted (persisting it would freeze a frontend's absence
    of a choice into the task).
    """
    if include_delivery:
        state["report_enabled"] = bool(contract.enable_report)
        state["enable_annotate"] = bool(contract.enable_annotate)
    state["auto_term"] = bool(contract.auto_term)
    state["use_tm"] = bool(contract.use_tm)
    if contract.enable_understanding is not None:
        state["enable_understanding"] = bool(contract.enable_understanding)
    if contract.enable_source_cleanup is not None:
        state["enable_source_cleanup"] = bool(contract.enable_source_cleanup)
    state["style_rules"] = contract.style_rules
    state["translation_theory"] = contract.translation_theory
    state["segmentation_mode"] = contract.segmentation_mode
    if include_ocr:
        state["ocr_mode"] = contract.ocr_mode
        state["ocr_backend"] = contract.ocr_backend
        state["ocr_language"] = contract.ocr_language
        ocr_config = state.get("ocr_config")
        ocr_config = dict(ocr_config) if isinstance(ocr_config, Mapping) else {}
        ocr_config.update({
            "ocr_mode": contract.ocr_mode,
            "ocr_backend": contract.ocr_backend,
            "ocr_language": contract.ocr_language,
        })
        state["ocr_config"] = ocr_config


def apply_task_setup(
    job_id: str,
    values: "SettingsSources | Mapping[str, Any]",
    *,
    target_lang: Optional[str] = None,
    project_id: Optional[str] = None,
    persist_delivery: bool = True,
    persist_strategy: bool = True,
) -> bool:
    """Persist the pre-translation choices for a task that has not started.

    Why this exists: :func:`resolve_effective_settings` makes a task's *saved*
    decision authoritative, and :func:`import_document` already freezes several
    of those keys into the state when the task is created (the delivery config,
    target language, understanding / source-cleanup, the report / annotate
    flags).  A preparation surface that only changed the caller's live values
    would therefore be ignored by the very task it was configuring — the user
    would pick a product and get the imported default.  Writing the choices
    back here keeps exactly one saved decision per task, the same shape the
    import path produces.

    Refuses once the task has started (``p1_done`` / ``p2_done`` / persisted
    segments / a saved ``pipeline_config``): the preparation panel must never
    silently rewrite a task that is running or has already produced segments.
    """
    core = _core()
    job_id = _require_text(job_id, "缺少任务标识")
    with core.job_state_mutation_lock(job_id):
        state = core.load_job_state(job_id)
        if not state:
            raise JobNotFoundError(f"任务 {job_id} 不存在。")
        if (state.get("p1_done") or state.get("p2_done")
                or state.get("pipeline_config") or state.get("source_paras")):
            raise CommandRejected("任务已经开始，译前设置不能再修改。")
        # Resolve against an EMPTY state: preparing a task means the panel's
        # choice *becomes* the task's decision, so the values the import saved
        # must not win over the ones the user just picked.  (Letting a saved
        # decision win is right for resume and exactly wrong for preparation.)
        contract = JobConfig.from_settings(resolve_effective_settings(
            as_settings_sources(values).with_state({})))
        explicit = dict(as_settings_sources(values).explicit or {})
        if "book_bible_approval_enabled" in explicit:
            apply_approval_switch(state, explicit["book_bible_approval_enabled"])
        cap_change = "usage_caps" in explicit
        had_caps = bool(state.get("usage_caps"))
        new_caps = None
        if cap_change:
            try:
                new_caps = normalize_usage_caps(explicit.pop("usage_caps"))
            except ValueError as exc:
                raise CommandRejected(str(exc)) from exc
            if new_caps is None:
                state.pop("usage_caps", None)
            else:
                state["usage_caps"] = new_caps
            state.pop(USAGE_CAP_DEFAULT_KEY, None)
        if persist_delivery:
            state["delivery_config"] = dict(contract.delivery_config)
        if persist_strategy:
            _apply_task_defaults(
                state, contract, include_delivery=persist_delivery,
                include_ocr=False)
            # The panel's own round-trip keys: the resolver reads some of them back,
            # the rest only let the panel reopen with the user's choices intact.
            if "ocr_backend" in explicit:
                state.pop("ocr_backend_requested", None)
                state.pop("ocr_fallback_notice", None)
            for key in PANEL_STATE_KEYS:
                if key in explicit and explicit[key] is not None:
                    state[key] = explicit[key]
                    if key == "source_lang" and str(explicit[key]).strip():
                        state["source_lang_source"] = "explicit"
            explicit_ocr = [key for key in ("ocr_language", "ocr_mode", "ocr_backend")
                            if key in explicit and explicit[key] is not None]
            if explicit_ocr:
                ocr_config = state.get("ocr_config")
                ocr_config = dict(ocr_config) if isinstance(ocr_config, Mapping) else {}
                contract_ocr = {
                    "ocr_language": contract.ocr_language,
                    "ocr_mode": contract.ocr_mode,
                    "ocr_backend": contract.ocr_backend,
                }
                for key in explicit_ocr:
                    state[key] = contract_ocr[key]
                    ocr_config[key] = contract_ocr[key]
                state["ocr_config"] = ocr_config
            if target_lang is not None:
                text = str(target_lang).strip()
                if text:
                    state["target_lang"] = text
        if project_id is not None:
            resolved, _stale = core.task_project_id_for_new_job(project_id)
            state["project_id"] = resolved
        core.save_job_state(job_id, state)
    if cap_change and (new_caps is not None or had_caps):
        from folith import usage_caps  # noqa: PLC0415

        if not usage_caps.set_caps(
                job_id,
                max_calls=(new_caps or {}).get("max_calls"),
                max_tokens=(new_caps or {}).get("max_tokens")):
            raise CommandRejected("用量上限未能保存；请稍后重试。")
        return True
    return True


# ---------------------------------------------------------------------------
# adding delivery files after the translation is done
# ---------------------------------------------------------------------------

def _supplementable_keys() -> dict:
    from folith.application.task_setup import (
        DELIVERY_ASSET_ITEMS, DELIVERY_TRANSLATION_ITEMS)

    return {str(item["key"]): item
            for item in (*DELIVERY_TRANSLATION_ITEMS, *DELIVERY_ASSET_ITEMS)}


def enable_delivery_outputs(job_id: str, keys) -> dict:
    """Turn on more delivery files for a task whose translation is finished.

    Why this exists: :func:`apply_task_setup` refuses once a task has started,
    so a user who later needs, say, the EPUB would otherwise have to translate
    the whole document again.  Every file in the translation and asset groups
    is rendered from the saved segments, so switching its flag on and freezing
    a new delivery version is enough.  Research items (the practice report and
    its workspace) depend on the run itself and are not offered here.

    Only flags are switched *on*; nothing already delivered is removed.
    Saving the new choice withdraws the current approval (the saved state no
    longer matches the frozen snapshot), so the return value holds the previous
    choice *and* approval: a caller whose delivery then fails puts both back
    with :func:`restore_delivery_config` and the task is "delivered" again.
    """
    core = _core()
    job_id = _require_text(job_id, "缺少任务标识")
    allowed = _supplementable_keys()
    wanted = [str(key) for key in (keys or [])]
    unknown = [key for key in wanted if key not in allowed]
    if unknown or not wanted:
        raise CommandRejected("这些文件不能在翻译完成后补生成：" + "、".join(unknown or ["（未选择）"]))
    with core.job_state_mutation_lock(job_id):
        state = core.load_job_state(job_id)
        if not state:
            raise JobNotFoundError(f"任务 {job_id} 不存在。")
        if not state.get("p2_done"):
            raise CommandRejected("翻译完成后才能补生成交付文件。")
        configured = state.get("delivery_config")
        if not isinstance(configured, dict) or not configured:
            # 旧任务没有保存交付选择，走的是历史交付包；在这里补一个开关会把整个
            # 交付包换成另一套文件，不是用户要的"补一个"。
            raise CommandRejected("这个任务创建于交付选择之前，不能补生成单个文件。")
        if any(allowed[key].get("pdf_only") for key in wanted) and \
                not core.original_layout_pdf_applicable(
                    state.get("filename", ""), core.load_source(job_id)):
            raise CommandRejected("原排版译文只适用于 PDF 原文。")
        if any(allowed[key].get("docx_only") for key in wanted) and \
                not core.original_format_docx_applicable(
                    state.get("filename", ""), core.load_source(job_id)):
            raise CommandRejected("原格式译文只适用于 DOCX 原文。")
        previous = {key: deepcopy(state.get(key)) for key in _DELIVERY_CHOICE_KEYS}
        updated = dict(configured)
        for key in wanted:
            updated[key] = True
        if updated != configured:
            state["delivery_config"] = updated
            core.save_job_state(job_id, state)
    return previous


#: What :func:`enable_delivery_outputs` changes, directly or through the save.
_DELIVERY_CHOICE_KEYS = ("delivery_config", "delivery_status",
                         "delivery_approved_by_human", "delivery_approval", "stage")


def restore_delivery_config(job_id: str, previous: Mapping[str, Any]) -> None:
    """Put back what :func:`enable_delivery_outputs` returned."""
    core = _core()
    job_id = _require_text(job_id, "缺少任务标识")
    with core.job_state_mutation_lock(job_id):
        state = core.load_job_state(job_id)
        if not state:
            return
        for key in _DELIVERY_CHOICE_KEYS:
            if key in previous:
                state[key] = deepcopy(previous[key])
        core.save_job_state(job_id, state)


# ---------------------------------------------------------------------------
# starting / resuming a task
# ---------------------------------------------------------------------------

def start_job(
    job_id: str,
    values: "SettingsSources | Mapping[str, Any]",
    *,
    filename: Optional[str] = None,
    file_bytes: Optional[bytes] = None,
    project_id: Optional[str] = None,
    target_lang: Optional[str] = None,
) -> bool:
    """Start or resume a task through the typed operation layer (#484)."""
    from folith.application import operations as _operations  # noqa: PLC0415

    return _operations.start_task(
        job_id, values, filename=filename, file_bytes=file_bytes,
        project_id=project_id, target_lang=target_lang, confirmed=True)


def _start_job_impl(
    job_id: str,
    values: "SettingsSources | Mapping[str, Any]",
    *,
    filename: Optional[str] = None,
    file_bytes: Optional[bytes] = None,
    project_id: Optional[str] = None,
    target_lang: Optional[str] = None,
) -> bool:
    """Start a task, or resume one that is not running.

    ``file_bytes`` present means "start this new task"; ``None`` means "resume
    the task from its saved source".  The worker ownership stays entirely in the
    core (``start_job_worker`` / ``resume_job``); this command only prepares the
    authoritative state under the Phase 2 transaction lock and converts the
    resolved contract into the core keyword API.

    Connection readiness is deliberately *not* validated here: the desktop
    client reports it before calling (its own dialog-level pre-flight), while
    the web surface historically let the runtime report it — moving that rule
    into the shared command would change one frontend's behaviour.
    """
    core = _core()
    job_id = _require_text(job_id, "缺少任务标识")
    name = str(filename or "").strip()

    with core.job_state_mutation_lock(job_id):
        state = _load_state_for_write(core, job_id, name or "当前任务")
        if target_lang and not state.get("target_lang"):
            state["target_lang"] = target_lang
        if project_id is not None and not state.get("p2_done"):
            resolved, _stale = core.task_project_id_for_new_job(project_id)
            state["project_id"] = resolved
        contract = JobConfig.from_settings(
            resolve_effective_settings(as_settings_sources(values).with_state(state)))
        state["delivery_config"] = dict(contract.delivery_config)
        if not state.get("p1_done") and not state.get("source_paras"):
            available = file_bytes if file_bytes else core.load_source(job_id)
            if not available:
                raise CommandRejected(
                    "源文件尚未保存完成（或为空），无法开始翻译；请稍后重试，"
                    "或重新导入这份文档。")
        core.save_job_state(job_id, state)
        # This command is only reached by the user's own Start / Continue
        # (desktop and CLI); engine relaunches go to the core directly.
        if _proposal_producer.enabled(state):
            _proposal_producer.resubmit_rejected(job_id)
        kwargs = contract.to_pipeline_kwargs()
        from folith.model_connections import auxiliary_pipeline_kwargs
        from folith.role_resolution import auxiliary_kwargs_from_explicit
        sources = as_settings_sources(values)
        aux_kwargs = auxiliary_kwargs_from_explicit(sources.explicit)
        if not aux_kwargs:
            aux_kwargs = auxiliary_pipeline_kwargs(core.load_provider_config())
        if aux_kwargs:
            kwargs.update(aux_kwargs)
        resolved_name = str(state.get("filename") or name or "当前任务")

    base_url = kwargs.get("translator_base_url") or None
    supervisor = _engine_supervisor()
    if supervisor.engine_process_enabled():
        return _start_in_engine(job_id, resolved_name, kwargs,
                                file_bytes=file_bytes)
    if file_bytes is None:
        started = core.resume_job(job_id, resolved_name, kwargs, base_url=base_url)
    else:
        started = core.start_job_worker(
            job_id, resolved_name, file_bytes, kwargs, base_url=base_url)
    if not started and not core.is_job_worker_alive(job_id):
        raise CommandRejected(
            "任务未能启动（worker 未就绪或已有同一任务的执行在运行）。")
    return True


def _start_in_engine(job_id: str, filename: str, kwargs: Mapping[str, Any], *,
                     file_bytes: Optional[bytes]) -> bool:
    """Run this task in an engine subprocess instead of this process.

    The GUI keeps only what it actually owns: the resolved contract (to build
    the wire connection), the source bytes (which are written here, because the
    pipe deliberately carries no file content), and the child's handle.  Every
    other decision — resume bookkeeping, ``resume_request_id``, the academic
    report flag, taking ``.worker.lock`` — stays in ``core``, executed by the
    child, so the two paths cannot drift.

    Never waits for the child: ``start_engine`` returns as soon as the start
    line is written, and readiness is observed through ``runtime_state``.
    """
    core = _core()
    supervisor = _engine_supervisor()
    runtime = core.get_job_runtime_status(job_id) or {}
    paused = str(runtime.get("status") or "") in {"paused", "pausing"}
    alive = core.is_job_worker_alive(job_id) or core._job_execution_alive(job_id)
    if paused and alive:
        # A paused worker is alive: continue it instead of asking for a second
        # run (the child would refuse, and the user would see "could not start").
        return _continue_engine(job_id, filename, kwargs)
    if alive:
        # Repeat click / already executing (here or in a child): the in-process
        # path answers True for this, so the surface keeps the same behaviour.
        return True
    if file_bytes is not None:
        try:
            core.save_source(job_id, file_bytes)
        except OSError as exc:  # noqa: BLE001 - surfaced as a rejected command
            raise CommandRejected(
                f"源文件保存失败（{type(exc).__name__}），任务没有开始。") from exc
    mode = "start" if file_bytes is not None else "resume"
    outcome = supervisor.start_engine(
        job_id, mode=mode,
        connection=supervisor.connection_from_kwargs(kwargs), filename=filename)
    if not outcome.started:
        raise CommandRejected(outcome.reason or
                              "任务未能启动（后台引擎进程不可用）。")
    return True


def _continue_engine(job_id: str, filename: str,
                     kwargs: Optional[Mapping[str, Any]]) -> bool:
    """Resume a paused task whose worker may live in an engine child.

    When this process supervises the child, the connection goes over the pipe:
    the child owns ``runtime_state.worker_connection``, so it decides whether
    the connection really changed and only then restarts the pipeline.  When it
    does not (nothing running, or a child left over from a previous GUI run),
    the plain file channel is used — ``core.continue_job`` writes the pause/
    restart flags that any owner honours.
    """
    core = _core()
    supervisor = _engine_supervisor()
    if supervisor.owns(job_id) and kwargs is not None:
        connection = supervisor.connection_from_kwargs(kwargs)
        if supervisor.send_continue(job_id, connection):
            return True
        # The pipe died between the check and the write; the file channel below
        # is still correct for whatever owns the task now.
    return bool(core.continue_job(job_id))



def resume_job(job_id: str, values: "SettingsSources | Mapping[str, Any]") -> bool:
    """Resume a stopped task without a new source document."""
    return start_job(job_id, values)


# ---------------------------------------------------------------------------
# runtime actions
# ---------------------------------------------------------------------------

def pause_job(job_id: str) -> bool:
    """Ask the running worker to pause, through the typed operation layer."""
    from folith.application import operations as _operations  # noqa: PLC0415

    return _operations.pause_task(job_id, confirmed=True)


def _pause_job_impl(job_id: str) -> bool:
    """Ask the running worker to pause after the current operation."""
    return bool(_core().request_job_pause(str(job_id or "")))


def continue_job(
    job_id: str, values: "SettingsSources | Mapping[str, Any] | None" = None
) -> bool:
    """Continue a paused task through the typed operation layer (#484)."""
    from folith.application import operations as _operations  # noqa: PLC0415

    return _operations.continue_task(job_id, values, confirmed=True)


def _continue_job_impl(
    job_id: str, values: "SettingsSources | Mapping[str, Any] | None" = None
) -> bool:
    """Continue a paused task whose worker is still alive.

    When the caller supplies the settings layers that describe "the connection
    the user has now", the command resolves them against the task and hands the
    result to the core, which restarts a live worker transparently if the
    connection changed while the task was paused (issue #222).  With no
    ``values`` (legacy callers) it keeps the old plain-continue behaviour.
    """
    core = _core()
    job_id = _require_text(job_id, "缺少任务标识")
    supervisor = _engine_supervisor()
    supervised = supervisor.owns(job_id)
    if values is None:
        return _continue_engine(job_id, "", None) if supervised \
            else bool(core.continue_job(job_id))
    state = _load_state_for_write(core, job_id, "当前任务")
    sources = as_settings_sources(values)
    try:
        contract = JobConfig.from_settings(
            resolve_effective_settings(sources.with_state(state)))
    except Exception:  # noqa: BLE001 - a bad new selection must not block Continue
        return _continue_engine(job_id, "", None) if supervised \
            else bool(core.continue_job(job_id))
    if contract.connection_problem():
        # The newly selected connection is not usable; keep the existing worker
        # rather than restarting it into a connection that cannot run.
        return _continue_engine(job_id, "", None) if supervised \
            else bool(core.continue_job(job_id))
    kwargs = contract.to_pipeline_kwargs()
    from folith.role_resolution import auxiliary_kwargs_from_explicit
    aux_kwargs = auxiliary_kwargs_from_explicit(sources.explicit)
    if aux_kwargs:
        kwargs.update(aux_kwargs)
    if supervised:
        # Out-of-process: the payload must reach the process that owns the
        # worker, so it goes over the child's stdin.  Writing it into this
        # process's memory (what ``core.continue_job`` does) would be silently
        # lost, and with it the user's new connection.
        return _continue_engine(
            job_id, str(state.get("filename") or "当前任务"), kwargs)
    return bool(core.continue_job(
        job_id, restart_kwargs=kwargs,
        base_url=kwargs.get("translator_base_url") or None,
        filename=str(state.get("filename") or "当前任务")))


def cancel_job(job_id: str, *, force: bool = False) -> bool:
    """Request cancellation (``force`` marks it cancelled immediately).

    Out-of-process this is the same call: ``core.request_job_cancel`` writes
    ``cancel_requested`` and the owner — whichever process it is — sees it at
    its next batch boundary.  Nothing is sent over the pipe, because nothing
    about cancelling needs a live handle.
    """
    return bool(_core().request_job_cancel(str(job_id or ""), force=force))


def stop_job_for_exit(job_id: str) -> bool:
    """Stop a task to quit the app, publishing a resumable ``interrupted`` state.

    Both channels are used, in this order: the durable exit flag (which any
    owner honours and which is what makes the state *interrupted* rather than
    *cancelled*), then stdin EOF as the supervisor's backstop.  Neither waits.
    """
    core = _core()
    job_id = str(job_id or "")
    stopped = bool(core.request_job_exit(job_id))
    try:
        _engine_supervisor().request_stop(job_id)
    except Exception:  # noqa: BLE001 - exit must never fail on the supervisor
        pass
    return stopped


def retry_job(job_id: str) -> bool:
    """Retry the failed pipeline step of a task."""
    return bool(_core().retry_job_step(str(job_id or "")))


def delete_job(job_id: str, *, allow_active: bool = False) -> bool:
    """Permanently delete a task and its output directory."""
    return bool(_core().delete_job(str(job_id or ""), allow_active=allow_active))


__all__ = [
    "ApplicationError",
    "CommandRejected",
    "ImportedDocument",
    "JobNotFoundError",
    "cancel_job",
    "continue_job",
    "delete_job",
    "enable_delivery_outputs",
    "import_document",
    "pause_job",
    "restore_delivery_config",
    "resume_job",
    "retry_job",
    "start_job",
    "stop_job_for_exit",
]
