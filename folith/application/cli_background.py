"""CLI background run and task lifecycle controls (#1058).

* ``run --detach`` imports the task in the invoking process, spawns a detached
  worker process (new session on POSIX / new process group on Windows), waits
  only for that child's readiness handshake, then returns the queryable job id.
* ``pause`` / ``resume`` / ``cancel`` / ``retry`` reuse the shared application
  commands and the core's worker ownership, checkpoint flags and job locks.
  Invalid actions fail with the stable ``invalid_operation`` error including the
  current status and the actions that are legal right now.
* The detached child reports startup failures through the readiness file and
  runs the normal ``core`` worker, so the terminal can close without stopping
  the task and a second process can query/control it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from folith.application import cli_reuse
from folith.application.cli_run import (
    CliCommandError,
    _apply_usage_caps,
    _busy,
    _complete,
    _conflict_error,
    _connection_view,
    _contract,
    _core,
    _ensure_scan_choice,
    _fail,
    _job_result,
    _ocr_explicit_settings,
    _preset_values,
    _read_source,
    _record_page_range,
    _scan_choice_next_command,
    _resolve_role_targets,
    _run_project_id,
    _select_pdf_pages,
    _source_language,
    _style_rules,
    _validate_ocr_engine_available,
    import_document,
    parse_usage_caps,
)
from folith.application.commands import resume_job as resume_job_command
from folith.application.cli_state import worker_alive
from folith.application.inspection import job_status_view, pin_data_dir
from folith.application.job_config import DEFAULT_TARGET_LANG
from folith.application.read_models import get_job
from folith.application.settings import SettingsSources
from folith.ebook_convert import imported_filename
from folith.job_ids import require_job_id
from folith.command_line import (
    connections_command, doctor_command, jobs_command, status_command,
)

READY_ENV = "FOLITH_CLI_BACKGROUND"
READY_FILE_ENV = "FOLITH_CLI_BACKGROUND_READY"
JOB_ENV = "FOLITH_CLI_BACKGROUND_JOB"
DATA_ENV = "FOLITH_CLI_BACKGROUND_DATA"
CONNECTION_ENV = "FOLITH_CLI_BACKGROUND_CONNECTION"
REVIEWER_CONNECTION_ENV = "FOLITH_CLI_BACKGROUND_REVIEWER_CONNECTION"
AUXILIARY_CONNECTION_ENV = "FOLITH_CLI_BACKGROUND_AUXILIARY_CONNECTION"
VISION_CONNECTION_ENV = "FOLITH_CLI_BACKGROUND_VISION_CONNECTION"
READY_TIMEOUT_SECONDS = 20.0
WORKER_START_TIMEOUT_SECONDS = 5.0
_BUILD_ID_FALLBACK = "cli-background"
_STARTUP_STATUSES = frozenset({"", "idle", "queued", "starting", "resume_requested"})


def _write_ready(path: Path, payload: Mapping[str, Any]) -> None:
    try:
        partial = path.with_name(path.name + f".{os.getpid()}.tmp")
        partial.write_text(json.dumps(dict(payload), ensure_ascii=False),
                           encoding="utf-8")
        os.replace(partial, path)
    except OSError:
        pass


def _read_ready(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _source_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _working_directory() -> str:
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve().parent)
    return str(_source_root())


def _child_command() -> list[str]:
    if getattr(sys, "frozen", False):
        # The frozen executable routes a leading CLI command name to the CLI.
        return [sys.executable, "run"]
    return [sys.executable, "-m", "folith.cli", "run"]


def _popen_kwargs(windows: Optional[bool] = None) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "cwd": _working_directory(),
    }
    if (os.name == "nt") if windows is None else bool(windows):
        flags = 0
        for name in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP"):
            flags |= int(getattr(subprocess, name, 0) or 0)
        if flags:
            kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _child_env(job_id: str, data_dir: Path, connection: Optional[str],
               ready_file: Path, *,
               reviewer_connection: Optional[str] = None,
               auxiliary_connection: Optional[str] = None,
               vision_connection: Optional[str] = None) -> Dict[str, str]:
    env = dict(os.environ)
    if not getattr(sys, "frozen", False):
        existing = env.get("PYTHONPATH", "")
        parts = [str(_source_root())] + ([existing] if existing else [])
        env["PYTHONPATH"] = os.pathsep.join(parts)
    # The detached child owns its worker in-process; an inherited engine-child
    # switch would spawn a second interpreter that also reads the background
    # handshake environment and never starts the pipeline.
    env.pop("FOLITH_ENGINE_PROCESS", None)
    env[READY_ENV] = "1"
    env[READY_FILE_ENV] = str(ready_file)
    env[JOB_ENV] = job_id
    env[DATA_ENV] = str(data_dir)
    env[CONNECTION_ENV] = str(connection or "")
    env[REVIEWER_CONNECTION_ENV] = str(reviewer_connection or "")
    env[AUXILIARY_CONNECTION_ENV] = str(auxiliary_connection or "")
    env[VISION_CONNECTION_ENV] = str(vision_connection or "")
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _error_from_ready(payload: Mapping[str, Any]) -> CliCommandError:
    extra = payload.get("extra")
    return CliCommandError(
        str(payload.get("code") or "execution_failed"),
        str(payload.get("message") or "后台任务未能启动。"),
        hint=str(payload.get("hint") or ""),
        next_command=str(payload.get("next_command") or ""),
        exit_code=payload.get("exit_code"),
        extra=extra if isinstance(extra, Mapping) else None,
    )


def _wait_ready(proc: subprocess.Popen[Any], ready_file: Path) -> Dict[str, Any]:
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        payload = _read_ready(ready_file)
        if payload is not None:
            if payload.get("ok"):
                return payload
            raise _error_from_ready(payload)
        code = proc.poll()
        if code is not None:
            payload = _read_ready(ready_file)
            if payload is not None:
                if payload.get("ok"):
                    return payload
                raise _error_from_ready(payload)
            raise _fail(
                "execution_failed",
                f"后台任务未能启动（子进程退出码 {code}）。",
                hint="检查任务状态与模型连接后重试。",
                next_command="folith status <job> --json")
        time.sleep(0.02)
    try:
        proc.terminate()
        proc.wait(timeout=2)
    except Exception:  # noqa: BLE001 - abandoned startup is best effort
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    raise _fail(
        "execution_failed",
        "后台任务启动超时（未收到 worker 就绪信号）。",
        hint="检查任务状态；如未启动可重新运行 run。",
        next_command="folith status <job> --json")


def _spawn_worker(job_id: str, data_dir: Path,
                  connection: Optional[str], *,
                  reviewer_connection: Optional[str] = None,
                  auxiliary_connection: Optional[str] = None,
                  vision_connection: Optional[str] = None
                  ) -> tuple[subprocess.Popen[Any], Dict[str, Any]]:
    fd, ready_name = tempfile.mkstemp(prefix="folith-detach-", suffix=".json")
    os.close(fd)
    ready_file = Path(ready_name)
    ready_file.unlink(missing_ok=True)
    env = _child_env(
        job_id, data_dir, connection, ready_file,
        reviewer_connection=reviewer_connection,
        auxiliary_connection=auxiliary_connection,
        vision_connection=vision_connection)
    try:
        proc = subprocess.Popen(_child_command(), env=env, **_popen_kwargs())
        try:
            payload = _wait_ready(proc, ready_file)
        except BaseException:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
            raise
        return proc, payload
    finally:
        ready_file.unlink(missing_ok=True)


def _pin_build_identity() -> None:
    from folith.desktop import engine_host  # noqa: PLC0415

    engine_host.pin_build_identity(fallback=_BUILD_ID_FALLBACK)


def _wait_worker_started(job_id: str,
                         timeout: float = WORKER_START_TIMEOUT_SECONDS) -> None:
    """Wait until the queued worker has left its cold-start statuses."""
    core = _core()
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        try:
            status = str((core.load_runtime_state(job_id) or {}).get("status") or "")
        except Exception:  # noqa: BLE001 - an unreadable state is not "started"
            status = ""
        if status not in _STARTUP_STATUSES:
            return
        if not worker_alive(job_id):
            return
        if time.monotonic() >= deadline:
            return
        time.sleep(0.02)


def _start_detached_worker(job_id: str, data_dir: Path,
                           connection: Optional[str], *,
                           reviewer_connection: Optional[str] = None,
                           auxiliary_connection: Optional[str] = None,
                           vision_connection: Optional[str] = None) -> None:
    """Child side: start the already-imported task and keep the worker alive."""
    resolved, core = pin_data_dir(data_dir), _core()
    job_id = str(job_id or "").strip()
    summary = get_job(job_id, output_dir=resolved)
    state = core.load_job_state(job_id) if job_id else None
    if summary is None or not isinstance(state, Mapping):
        raise _fail("job_not_found", f"任务 {job_id} 不存在。",
                    hint="用 folith jobs --json 找回任务 ID。",
                    next_command=jobs_command(resolved), exit_code=2)
    if "xliff" in state:
        raise _fail("invalid_source", "双语文件任务暂不支持启动或续跑整篇翻译。",
                    hint="双语文件请在桌面端按双语工作流处理。",
                    next_command=status_command(job_id, resolved))
    if _busy(job_id, resolved):
        raise _fail("job_busy", f"任务 {job_id} 正在运行（由 GUI 或另一个进程占用）。",
                    hint="等待当前运行结束，或用 folith status 查看进度。",
                    next_command=status_command(job_id, resolved))
    from folith import role_resolution  # noqa: PLC0415
    targets = _resolve_role_targets(
        connection=connection,
        reviewer_connection=reviewer_connection,
        auxiliary_connection=auxiliary_connection,
        vision_connection=vision_connection,
        data_dir=resolved)
    conn = _connection_view(targets)
    explicit = role_resolution.contract_explicit_values(targets)
    sources = SettingsSources(
        explicit=explicit, provider_profile=dict(conn["values"]),
        job_state=dict(state))
    contract = _contract(sources)
    if contract.connection_problem():
        raise _fail("connection_missing", f"连接不可用：{contract.connection_problem()}",
                    hint="在桌面端补全连接后重试。",
                    next_command=connections_command(resolved))
    role_report = role_resolution.build_role_report(
        targets, contract=contract, state=state,
        source_kind=str(state.get("filename") or ""))
    reason = (str(role_report["privacy_reason"])
              if role_report["privacy_blocked"] else "")
    if not state.get("p2_done") and reason:
        raise _fail("privacy_blocked", reason,
                    hint="关闭隐私模式，或改用本机连接后再恢复；先用 doctor 查看隐私与连接状态。",
                    exit_code=3, next_command=doctor_command(resolved))
    try:
        started = resume_job_command(job_id, sources)
    except Exception as exc:  # noqa: BLE001 - mapped to stable CLI code
        if isinstance(exc, CliCommandError):
            raise
        raise _fail("execution_failed", f"任务未能启动（{type(exc).__name__}）。",
                    hint="检查连接与任务状态后重试。",
                    next_command=status_command(job_id, resolved)) from exc
    if not started and not worker_alive(job_id):
        raise _fail("execution_failed", "任务未能启动（worker 未就绪或已有运行占用）。",
                    hint="用 folith status 检查任务状态。",
                    next_command=status_command(job_id, resolved))
    _wait_worker_started(job_id)


def background_worker_main() -> int:
    """Detached child entry (launched through ``FOLITH_CLI_BACKGROUND=1``)."""
    _pin_build_identity()
    ready = Path(os.environ.get(READY_FILE_ENV) or "")
    job_id = os.environ.get(JOB_ENV, "")
    data_text = os.environ.get(DATA_ENV, "")
    connection = os.environ.get(CONNECTION_ENV) or None
    wrote_ready = False
    try:
        if not job_id or not data_text or not str(ready):
            raise RuntimeError("background worker configuration missing")
        resolved = Path(data_text).expanduser().resolve()
        _start_detached_worker(
        job_id, resolved, connection,
        reviewer_connection=(os.environ.get(REVIEWER_CONNECTION_ENV) or None),
        auxiliary_connection=(os.environ.get(AUXILIARY_CONNECTION_ENV) or None),
        vision_connection=(os.environ.get(VISION_CONNECTION_ENV) or None))
        _write_ready(ready, {"ok": True, "job_id": job_id, "pid": os.getpid()})
        wrote_ready = True
        while worker_alive(job_id):
            time.sleep(0.1)
        return 0
    except CliCommandError as exc:
        if not wrote_ready:
            _write_ready(ready, {
                "ok": False, "code": exc.code, "message": str(exc),
                "hint": exc.hint, "next_command": exc.next_command,
                "exit_code": exc.exit_code,
                **({"extra": dict(exc.extra)} if exc.extra else {}),
            })
        return 1
    except Exception as exc:  # noqa: BLE001 - report only the stable class
        if not wrote_ready:
            _write_ready(ready, {
                "ok": False, "code": "internal_error",
                "message": type(exc).__name__, "hint": "",
                "next_command": "folith status <job> --json", "exit_code": 1,
            })
        return 1


def detached_run_job(
    source: str,
    data_dir: Path,
    *,
    target_lang: Optional[str] = None,
    preset: str = "standard",
    project_id: Optional[str] = None,
    connection: Optional[str] = None,
    reviewer_connection: Optional[str] = None,
    auxiliary_connection: Optional[str] = None,
    vision_connection: Optional[str] = None,
    source_lang: Optional[str] = None,
    style: Optional[str] = None,
    dry_run: bool = False,
    pages: Optional[str] = None,
    mapping: Optional[str] = None,
    reuse_existing: bool = False,
    new_task: bool = False,
    max_calls: Any = None,
    max_tokens: Any = None,
    max_usd: Any = None,
    on_started: Optional[Callable[[str, bool], None]] = None,
    ocr_mode: Optional[str] = None,
    ocr_engine: Optional[str] = None,
) -> Dict[str, Any]:
    """Create/open the task, start a detached worker and return its status."""
    if dry_run:
        from folith.application.cli_run import run_job as run_job_command  # noqa: PLC0415

        return run_job_command(
            source, data_dir, target_lang=target_lang, preset=preset,
            project_id=project_id, connection=connection,
            reviewer_connection=reviewer_connection,
            auxiliary_connection=auxiliary_connection,
            vision_connection=vision_connection,
            source_lang=source_lang, style=style, dry_run=True, pages=pages,
            mapping=mapping,
            reuse_existing=reuse_existing, new_task=new_task,
            max_calls=max_calls, max_tokens=max_tokens, max_usd=max_usd,
            on_started=on_started, ocr_mode=ocr_mode, ocr_engine=ocr_engine)
    max_calls, max_tokens = parse_usage_caps(max_calls, max_tokens, max_usd)
    resolved, core = pin_data_dir(data_dir), _core()
    _ocr_explicit_settings(ocr_mode, ocr_engine, None, resolved)
    if reuse_existing and new_task:
        raise _fail("invalid_arguments", "--reuse-existing 与 --new-task 不能同时使用。",
                    hint="只选一个：复用已有结果不调用模型，或另建任务按请求配置运行。",
                    next_command="folith schema run --json")
    proj = _run_project_id(core, project_id)
    path, data = _read_source(source, resolved)
    data, page_scope = _select_pdf_pages(path, data, pages, resolved)
    from folith.application.cli_run import (  # noqa: PLC0415
        _emit_pre_translation_tabular_notices,
        _prepare_tabular_mapping,
        _record_tabular_mapping,
        _tabular_locked_summary,
    )
    tab_opened = _prepare_tabular_mapping(path, data, mapping, resolved)
    from folith import role_resolution  # noqa: PLC0415
    targets = _resolve_role_targets(
        connection=connection, reviewer_connection=reviewer_connection,
        auxiliary_connection=auxiliary_connection,
        vision_connection=vision_connection, data_dir=resolved)
    conn = _connection_view(targets)
    target = str(target_lang).strip() if str(target_lang or "").strip() else DEFAULT_TARGET_LANG
    source_value = _source_language(source_lang)
    from folith import source_languages  # noqa: PLC0415

    effective_source = source_value or source_languages.detect_from_bytes(
        imported_filename(path.name), data)
    style_rules, style_id = _style_rules(style, target, effective_source)
    ocr_extra = _ocr_explicit_settings(ocr_mode, ocr_engine, source_value, resolved)
    explicit = {**_preset_values(preset), "target_lang": target,
                "style_rules": style_rules,
                **role_resolution.contract_explicit_values(targets),
                **ocr_extra}
    if source_value:
        explicit["source_lang"] = source_value
    sources = SettingsSources(explicit=explicit,
                              provider_profile=dict(conn["values"]))
    contract = _contract(sources)
    _validate_ocr_engine_available(ocr_extra.get("ocr_backend"), contract, resolved)
    if contract.connection_problem():
        raise _fail("connection_missing", f"连接不可用：{contract.connection_problem()}",
                    hint="在桌面端补全连接后重试。",
                    next_command=connections_command(resolved))
    role_report = role_resolution.build_role_report(
        targets, contract=contract, source_kind=path.name)
    reason = str(role_report["privacy_reason"]) if role_report["privacy_blocked"] else ""
    decision = cli_reuse.evaluate_run(
        core=core, data=data, data_dir=resolved, project_id=proj,
        target_lang=target, contract=contract, preset=preset, style_id=style_id,
        role_report=role_report, reuse_existing=bool(reuse_existing),
        new_task=bool(new_task), is_complete=lambda jid: _complete(jid, resolved),
        explicit_ocr=ocr_extra)
    job_id = str(decision["target_job_id"])
    resolution = dict(decision["resolution"])
    summary = decision["target_summary"]
    if summary is not None and _busy(job_id, resolved):
        raise _fail("job_busy", f"任务 {job_id} 正在运行（由 GUI 或另一个进程占用）。",
                    hint="等待当前运行结束，或用 folith status 查看进度。",
                    next_command=status_command(job_id, resolved))
    if resolution.get("action") == "new":
        _ensure_scan_choice(
            path, data, source_language=effective_source, ocr_mode=ocr_mode,
            next_command=_scan_choice_next_command(
                path, resolved, target_lang=target_lang, preset=preset,
                source_lang=source_lang, style=style, project_id=project_id,
                connection=connection, reviewer_connection=reviewer_connection,
                auxiliary_connection=auxiliary_connection,
                vision_connection=vision_connection, pages=pages,
                reuse_existing=reuse_existing, new_task=new_task,
                max_calls=max_calls, max_tokens=max_tokens, ocr_engine=ocr_engine, detach=True))
    if reason:
        raise _fail("privacy_blocked", reason,
                    hint="关闭隐私模式，或改用本机连接（127.0.0.1 / ::1 / localhost）后重试；先用 doctor 查看状态。",
                    exit_code=3,
                    next_command=doctor_command(resolved))
    if resolution.get("action") == "conflict":
        raise _conflict_error(resolution, resolved)
    reused = summary is not None
    if not reused:
        imported = import_document(imported_filename(path.name), data, sources, project_id=proj,
                                   source_path=str(path), job_id=job_id)
        job_id, reused = imported.job_id, not imported.created
        if job_id != resolution.get("target_job_id"):
            resolution["target_job_id"] = job_id
        if _busy(job_id, resolved):
            raise _fail("job_busy", f"任务 {job_id} 正在运行（由 GUI 或另一个进程占用）。",
                        hint="等待当前运行结束。",
                        next_command=status_command(job_id, resolved))
    if page_scope:
        _record_page_range(core, job_id, page_scope)
    if tab_opened is not None:
        _record_tabular_mapping(core, job_id, tab_opened)
    _apply_usage_caps(job_id, max_calls, max_tokens, resolved)
    if reused and summary is not None and _complete(job_id, resolved):
        if on_started is not None:
            on_started(job_id, True)
        result = _job_result(job_id, job_status_view(job_id, resolved), reused=True,
                             resolution=resolution)
        result.update({"detached": False, "pid": None, "worker_alive": False})
        return result
    _emit_pre_translation_tabular_notices(tab_opened)
    proc, _ready = _spawn_worker(
        job_id, resolved, connection,
        reviewer_connection=reviewer_connection,
        auxiliary_connection=auxiliary_connection,
        vision_connection=vision_connection)
    if on_started is not None:
        on_started(job_id, reused)
    payload = job_status_view(job_id, resolved)
    result = _job_result(job_id, payload, reused=reused, resolution=resolution)
    result.update({"detached": True, "pid": int(proc.pid),
                   "worker_alive": worker_alive(job_id)})
    if tab_opened is not None:
        result["tabular_mapping"] = dict(tab_opened.get("mapping") or {})
        result["tabular_locked_summary"] = _tabular_locked_summary(tab_opened)
    return result


def _control_result(command: str, data_dir: Path, job_id: str, *,
                    requested: bool, message: str = "") -> Dict[str, Any]:
    resolved = pin_data_dir(data_dir)
    view = job_status_view(job_id, resolved)
    actions = list((view.get("runtime") or {}).get("available_actions") or [])
    payload = {
        "job_id": job_id,
        "status": str(view.get("status") or ""),
        "status_label": str(view.get("status_label") or ""),
        "stage": str(view.get("stage") or ""),
        "progress": view.get("progress") or {"done": None, "total": None, "percent": None},
        "active": bool(view.get("active")),
        "worker_alive": worker_alive(job_id),
        "available_actions": actions,
        "next_action": str(view.get("next_action") or ""),
        "error": str(view.get("error") or ""),
        "requested": bool(requested),
        "message": str(message or ""),
    }
    return payload


def _invalid_operation(job_id: str, view: Mapping[str, Any], *,
                       action: str) -> CliCommandError:
    status = str(view.get("status") or "unknown")
    label = str(view.get("status_label") or status)
    actions = list((view.get("runtime") or {}).get("available_actions") or [])
    live = bool(view.get("worker_alive"))
    action_list = ", ".join(actions) if actions else "无"
    hint = (f"当前状态：{status}（{label}）；工作进程：{'存活' if live else '已退出'}；"
            f"当前可执行操作：{action_list}。")
    return _fail(
        "invalid_operation",
        f"任务 {job_id} 当前状态不允许 {action}。",
        hint=hint,
        next_command=f"folith status {job_id} --json",
        extra={"available_actions": actions, "current_status": status,
               "worker_alive": live},
    )


def _prepare_control(job_id: str, data_dir: Path) -> tuple[str, Path, Dict[str, Any]]:
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    if get_job(job_id, output_dir=resolved) is None:
        raise _fail("job_not_found", f"任务 {job_id} 不存在。",
                    hint="用 folith jobs --json 找回任务 ID。",
                    next_command="folith jobs --json", exit_code=2)
    view = job_status_view(job_id, resolved)
    view["worker_alive"] = worker_alive(job_id)
    return job_id, resolved, view


def pause_job_command(job_id: str, data_dir: Path) -> Dict[str, Any]:
    """Request pause for a running worker; illegal states return a stable error."""
    from folith.application.commands import pause_job as pause_command  # noqa: PLC0415

    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    job_id, resolved, view = _prepare_control(job_id, resolved)
    actions = list((view.get("runtime") or {}).get("available_actions") or [])
    if not view.get("worker_alive") or "pause" not in actions:
        raise _invalid_operation(job_id, view, action="pause")
    if not pause_command(job_id):
        raise _invalid_operation(job_id, view, action="pause")
    payload = _control_result("pause", resolved, job_id, requested=True,
                              message="已请求暂停；当前请求完成后进入暂停。")
    return payload


def cancel_job_command(job_id: str, data_dir: Path) -> Dict[str, Any]:
    """Request cancellation; completed/failed tasks are rejected explicitly."""
    from folith.application.commands import cancel_job as cancel_command  # noqa: PLC0415

    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    job_id, resolved, view = _prepare_control(job_id, resolved)
    actions = list((view.get("runtime") or {}).get("available_actions") or [])
    if "cancel" not in actions:
        raise _invalid_operation(job_id, view, action="cancel")
    if not cancel_command(job_id):
        raise _invalid_operation(job_id, view, action="cancel")
    return _control_result("cancel", resolved, job_id, requested=True,
                           message="已请求取消任务；已完成的进度会保留。")


def retry_job_command(
    job_id: str,
    data_dir: Path,
    *,
    connection: Optional[str] = None,
    max_calls: Any = None,
    max_tokens: Any = None,
    max_usd: Any = None,
    on_started: Optional[Callable[[str, bool], None]] = None,
    on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Invalidate only the failed step and resume the task in the foreground."""
    from folith.application.cli_run import resume_job as resume_command  # noqa: PLC0415
    from folith.application.commands import retry_job as retry_command  # noqa: PLC0415

    max_calls, max_tokens = parse_usage_caps(max_calls, max_tokens, max_usd)
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    job_id, resolved, view = _prepare_control(job_id, resolved)
    core = _core()
    state = core.load_job_state(job_id) or {}
    if "xliff" in state:
        raise _fail("invalid_source", "双语文件任务暂不支持启动或续跑整篇翻译。",
                    hint="双语文件请在桌面端按双语工作流处理。")
    actions = list((view.get("runtime") or {}).get("available_actions") or [])
    if view.get("worker_alive") or "retry" not in actions:
        raise _invalid_operation(job_id, view, action="retry")
    _apply_usage_caps(job_id, max_calls, max_tokens, resolved)
    if not retry_command(job_id):
        raise _invalid_operation(job_id, view, action="retry")
    result = resume_command(job_id, resolved, connection=connection,
                            on_started=on_started, on_progress=on_progress)
    result["worker_alive"] = worker_alive(job_id)
    return result


__all__ = [
    "background_worker_main",
    "cancel_job_command",
    "detached_run_job",
    "pause_job_command",
    "retry_job_command",
    "worker_alive",
]
