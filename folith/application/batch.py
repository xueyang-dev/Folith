"""Read-only batch planning for folders or explicit file lists.

``folith batch plan`` previews one task per unique content file, reusing the
single-file dry-run plan (``cli_run._plan``) and task-reuse decision
(``cli_reuse.evaluate_run``).  It never sends a request and never writes the
data directory or the output tree.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import tempfile
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from folith.application import cli_reuse, cli_run
from folith.application.cli_run import CliCommandError
from folith.application.inspection import pin_data_dir
from folith.application.job_config import DEFAULT_TARGET_LANG
from folith.application.settings import SettingsSources
from folith.command_line import schema_command
from folith.ebook_convert import EbookConvertError, import_bytes, imported_filename

_ERROR_HINT = "用 folith schema batch --json 查看命令用法。"
EXPORT_LOCK_WAIT_SECONDS = 10.0


def _fail(code: str, message: str, *, hint: str = "", next_command: str = "",
          exit_code: Optional[int] = None) -> CliCommandError:
    return cli_run._fail(code, message, hint=hint,
                         next_command=next_command or schema_command("batch"),
                         exit_code=exit_code)


def _normalize_name(value: str) -> str:
    """Comparison key: case-insensitive and accent-insensitive."""
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.casefold()


def _safe_folder_name(stem: str) -> str:
    text = str(stem or "").strip().rstrip(" .")
    cleaned = "".join("_" if ch in '\\/:*?"<>|' or ord(ch) < 32 else ch for ch in text)
    cleaned = cleaned.strip(" .")
    return cleaned or "book"


def _expand_inputs(targets: Sequence[str], resolved: Path) -> List[Dict[str, Any]]:
    """Expand folders recursively and explicit files in stable input order."""
    if not targets:
        raise _fail(
            "invalid_arguments",
            "缺少文件夹或文件路径。",
            hint="用法：folith batch plan <文件夹或文件...> --target <目标语言> "
                 "--output <输出目录> --json",
        )
    candidates: List[Dict[str, Any]] = []
    seen: set[str] = set()

    def add(path: Path, relative: str, root: Optional[Path]) -> None:
        key = str(path.resolve())
        if key in seen:
            return
        seen.add(key)
        candidates.append({
            "path": path.resolve(),
            "relative_path": relative,
            "input_root": str(root) if root is not None else None,
        })

    for raw in targets:
        text = str(raw or "").strip()
        if not text:
            raise _fail("invalid_arguments", "路径不能为空。", hint=_ERROR_HINT)
        target = Path(text).expanduser()
        try:
            exists = target.exists()
        except OSError as exc:
            raise _fail("invalid_source", f"无法访问路径：{target}（{type(exc).__name__}）",
                        hint=_ERROR_HINT) from exc
        if not exists:
            raise _fail("invalid_source", f"找不到文件或文件夹：{target}",
                        hint=_ERROR_HINT)
        if target.is_dir():
            root = target.resolve()
            try:
                files = sorted((p for p in root.rglob("*") if p.is_file()),
                               key=lambda p: p.relative_to(root).as_posix().casefold())
            except OSError as exc:
                raise _fail("invalid_source",
                            f"无法读取文件夹：{target}（{type(exc).__name__}）",
                            hint=_ERROR_HINT) from exc
            for item in files:
                add(item, item.relative_to(root).as_posix(), root)
        elif target.is_file():
            add(target, target.name, None)
        else:
            raise _fail("invalid_source", f"路径不是普通文件或文件夹：{target}",
                        hint=_ERROR_HINT)
    return candidates


def _base_context(data_dir: Path, *, target_lang: Optional[str],
                  preset: str, project_id: Optional[str],
                  connection: Optional[str], source_lang: Optional[str],
                  style: Optional[str], reviewer_connection: Optional[str],
                  auxiliary_connection: Optional[str],
                  vision_connection: Optional[str]) -> Dict[str, Any]:
    resolved = pin_data_dir(data_dir)
    core = cli_run._core()
    proj = cli_run._run_project_id(core, project_id)
    from folith import role_resolution  # noqa: PLC0415

    targets = cli_run._resolve_role_targets(
        connection=connection, reviewer_connection=reviewer_connection,
        auxiliary_connection=auxiliary_connection,
        vision_connection=vision_connection, data_dir=resolved)
    conn = cli_run._connection_view(targets)
    target = (str(target_lang).strip() if str(target_lang or "").strip()
              else DEFAULT_TARGET_LANG)
    source_value = cli_run._source_language(source_lang)
    return {
        "resolved": resolved, "core": core, "project_id": proj,
        "targets": targets, "conn": conn, "target_lang": target,
        "source_lang": source_value, "preset": preset, "style": style,
        "role_explicit": role_resolution.contract_explicit_values(targets),
    }


def _file_contract(ctx: Mapping[str, Any], path: Path, data: bytes) -> Dict[str, Any]:
    from folith import source_languages  # noqa: PLC0415

    source_value = str(ctx.get("source_lang") or "")
    effective_source = source_value or source_languages.detect_from_bytes(
        imported_filename(path.name), data)
    style_rules, style_id = cli_run._style_rules(
        ctx.get("style"), str(ctx["target_lang"]), effective_source)
    explicit = {
        **cli_run._preset_values(str(ctx.get("preset") or "standard")),
        "target_lang": str(ctx["target_lang"]),
        "style_rules": style_rules,
        **dict(ctx["role_explicit"]),
    }
    if source_value:
        explicit["source_lang"] = source_value
    ocr_language = cli_run._source_ocr_language(source_value)
    if ocr_language:
        explicit["ocr_language"] = ocr_language
    sources = SettingsSources(
        explicit=explicit, provider_profile=dict(ctx["conn"]["values"]))
    contract = cli_run._contract(sources)
    problem = contract.connection_problem()
    if problem:
        raise _fail(
            "connection_missing", f"连接不可用：{problem}",
            hint="在桌面端补全连接后重试。",
            next_command=cli_run.connections_command(ctx["resolved"]))
    return {
        "contract": contract, "style_id": style_id,
        "effective_source": effective_source,
    }


def _bad_entry(candidate: Mapping[str, Any], reason: str) -> Dict[str, Any]:
    path = candidate["path"]
    return {
        "path": str(path),
        "source": str(path),
        "relative_path": candidate.get("relative_path") or path.name,
        "name": path.name,
        "filename": path.name,
        "stem": path.stem,
        "status": "bad",
        "status_label": "坏文件",
        "action": "bad",
        "reason": reason,
        "job_id": None,
        "project_id": None,
        "output_dir": None,
        "output": None,
        "output_subdir": None,
        "will_call_model": False,
        "estimated_usage": {
            "segment_count": 0,
            "estimated_calls": 0,
            "estimated_tokens": 0,
        },
        "segment_count": 0,
        "estimated_calls": 0,
        "estimated_tokens": 0,
        "plan": None,
        "resolution": None,
        "duplicate_of": None,
        "content_sha256": None,
        "note": "",
    }


def _classify(action: str) -> tuple[str, str]:
    if action == "reuse":
        return "completed", "已完成"
    if action == "continue":
        return "continue", "续译"
    if action == "conflict":
        return "conflict", "配置冲突"
    return "new", "新译"


def plan_batch(
    targets: Sequence[str] | str,
    data_dir: Path,
    *,
    target_lang: Optional[str] = None,
    output: Optional[str] = None,
    preset: str = "standard",
    project_id: Optional[str] = None,
    connection: Optional[str] = None,
    source_lang: Optional[str] = None,
    reviewer_connection: Optional[str] = None,
    auxiliary_connection: Optional[str] = None,
    vision_connection: Optional[str] = None,
    style: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a read-only batch plan for *targets* under *data_dir*."""
    if isinstance(targets, (str, Path)):
        target_list = [str(targets)]
    else:
        target_list = [str(item) for item in targets or []]
    output_text = str(output or "").strip()
    if not output_text:
        raise _fail(
            "invalid_arguments", "缺少 --output 输出目录。",
            hint="指定批次的输出根目录；预览不会创建该目录。")
    output_root = Path(output_text).expanduser().resolve()
    if output_root.exists() and not output_root.is_dir():
        raise _fail("invalid_arguments", f"输出位置不是文件夹：{output_root}",
                    hint="换一个目录路径；预览不会写入或覆盖任何文件。")

    ctx = _base_context(
        data_dir, target_lang=target_lang, preset=preset, project_id=project_id,
        connection=connection, source_lang=source_lang, style=style,
        reviewer_connection=reviewer_connection,
        auxiliary_connection=auxiliary_connection,
        vision_connection=vision_connection)
    resolved = ctx["resolved"]
    # Validate the connection once before scanning any source file.
    base_contract = _file_contract(ctx, Path("batch-probe.txt"), b"probe")["contract"]
    from folith import privacy_mode  # noqa: PLC0415
    from folith import role_resolution  # noqa: PLC0415

    candidates = _expand_inputs(target_list, resolved)
    files: List[Dict[str, Any]] = []
    used_folder_keys: set[str] = set()
    folder_bases: Dict[str, str] = {}
    folder_entries: Dict[str, List[Dict[str, Any]]] = {}
    content_primary: Dict[str, Dict[str, Any]] = {}
    content_groups: Dict[str, List[Dict[str, Any]]] = {}

    for candidate in candidates:
        path: Path = candidate["path"]
        try:
            source_path, data = cli_run._read_source(str(path), resolved)
        except CliCommandError as exc:
            files.append(_bad_entry(candidate, str(exc)))
            continue
        except OSError as exc:
            files.append(_bad_entry(candidate,
                                    f"无法读取文件：{path.name}（{type(exc).__name__}）"))
            continue
        try:
            file_ctx = _file_contract(ctx, source_path, data)
        except CliCommandError as exc:
            # Connection/config errors are command-level errors, not bad files.
            if exc.code in ("invalid_arguments", "connection_missing",
                            "config_conflict", "project_not_found"):
                raise
            files.append(_bad_entry(candidate, str(exc)))
            continue
        contract = file_ctx["contract"]
        style_id = file_ctx["style_id"]
        effective_source = file_ctx["effective_source"]
        role_report = role_resolution.build_role_report(
            ctx["targets"], contract=contract, source_kind=source_path.name)
        online = bool(role_report["online"])
        blocked_reason = (str(role_report["privacy_reason"])
                          if role_report["privacy_blocked"] else "")
        privacy_on = bool(privacy_mode.is_enabled())
        figures = cli_run._plan_figures(source_path, data, contract)
        if not figures:
            files.append(_bad_entry(
                candidate,
                "无法读取文件内容或没有可翻译的文本（文件可能损坏或为空）。"))
            continue
        decision = cli_reuse.evaluate_run(
            core=ctx["core"], data=data, data_dir=resolved,
            project_id=ctx["project_id"], target_lang=str(ctx["target_lang"]),
            contract=contract, preset=str(ctx["preset"]), style_id=style_id,
            role_report=role_report, reuse_existing=False, new_task=False,
            is_complete=lambda jid: cli_run._complete(jid, resolved))
        job_id = str(decision["target_job_id"])
        resolution = dict(decision["resolution"])
        action = str(resolution.get("action") or "new")
        status, status_label = _classify(action)
        conflict_fields = list(resolution.get("conflict_fields") or [])
        plan = cli_run._plan(
            source_path, contract, ctx["conn"], str(ctx["preset"]),
            str(ctx["project_id"] or "") or None, online, bool(blocked_reason),
            privacy_on, conflict_fields, figures=figures, egress=role_report,
            source_lang=effective_source, style=style_id, resolution=resolution)

        # Output folder: preserve the user-visible stem; allocate a unique
        # folder comparing case-insensitively and accent-insensitively.
        base_name = _safe_folder_name(source_path.stem)
        folder_key = _normalize_name(base_name)
        canonical_base = folder_bases.get(folder_key)
        if canonical_base is None:
            folder_bases[folder_key] = base_name
            canonical_base = base_name
        folder_name = canonical_base
        suffix = 2
        while _normalize_name(folder_name) in used_folder_keys:
            folder_name = f"{canonical_base}-{suffix}"
            suffix += 1
        used_folder_keys.add(_normalize_name(folder_name))
        output_dir = output_root / folder_name

        sha = hashlib.sha256(data).hexdigest()
        primary = content_primary.get(sha)
        duplicate_of = primary["path"] if primary is not None else None
        usage = {
            "segment_count": figures.get("segment_count"),
            "estimated_calls": figures.get("estimated_calls"),
            "estimated_tokens": figures.get("estimated_tokens"),
        }
        note = ""
        if action == "conflict":
            labels = [str(item.get("label") or item.get("field") or "")
                      for item in resolution.get("differences") or []
                      if isinstance(item, Mapping)]
            note = "已有任务配置不同，需人工选择复用或另建：" + "、".join(
                item for item in labels if item)
        entry: Dict[str, Any] = {
            "path": str(source_path),
            "source": str(source_path),
            "relative_path": candidate.get("relative_path") or source_path.name,
            "name": source_path.name,
            "filename": source_path.name,
            "stem": source_path.stem,
            "status": status,
            "status_label": status_label,
            "action": action,
            "reason": str(role_report.get("privacy_reason") or "") if blocked_reason else "",
            "job_id": job_id,
            "project_id": ctx["project_id"],
            "target_lang": str(ctx["target_lang"]),
            "output_dir": str(output_dir),
            "output": str(output_dir),
            "output_subdir": folder_name,
            "will_call_model": bool(resolution.get("will_call_model")),
            "estimated_usage": usage,
            "segment_count": usage["segment_count"],
            "estimated_calls": usage["estimated_calls"],
            "estimated_tokens": usage["estimated_tokens"],
            "plan": plan,
            "resolution": resolution,
            "duplicate_of": duplicate_of,
            "content_sha256": sha,
            "note": note,
        }
        if primary is None:
            content_primary[sha] = entry
            content_groups[sha] = [entry]
        else:
            entry["duplicate_of"] = primary["path"]
            entry["job_id"] = primary["job_id"]
            content_groups[sha].append(entry)
        folder_entries.setdefault(folder_key, []).append(entry)
        files.append(entry)

    # Mark same-name groups and identical-content groups explicitly.
    same_name_groups = []
    for key, group in folder_entries.items():
        if len(group) > 1:
            for entry in group:
                entry["same_name_group"] = key
            same_name_groups.append({
                "normalized_name": key,
                "files": [entry["path"] for entry in group],
                "output_subdirs": [entry["output_subdir"] for entry in group],
                "output_dirs": [entry["output_dir"] for entry in group],
            })
    duplicate_content_groups = []
    for sha, group in content_groups.items():
        if len(group) <= 1:
            continue
        paths = [entry["path"] for entry in group]
        output_dirs = [entry["output_dir"] for entry in group]
        message = (
            f"内容完全相同：任务 {group[0]['job_id']} 只译一次，"
            f"{len(group)} 处都交付（{len(output_dirs)} 个输出目录）。"
        )
        for entry in group:
            entry["identical_content"] = True
            entry["note"] = (entry["note"] + "；" if entry["note"] else "") + message
        duplicate_content_groups.append({
            "sha256": sha,
            "job_id": group[0]["job_id"],
            "files": paths,
            "paths": paths,
            "output_dirs": output_dirs,
            "outputs": output_dirs,
            "translate_once": True,
            "deliver_to": output_dirs,
            "note": message,
        })

    # Unique translation jobs (identical content shares one job).
    jobs: List[Dict[str, Any]] = []
    by_job: Dict[str, Dict[str, Any]] = {}
    for entry in files:
        if entry["status"] == "bad":
            continue
        job = by_job.get(str(entry["job_id"]))
        if job is None:
            job = {
                "job_id": entry["job_id"],
                "action": entry["action"],
                "status": entry["status"],
                "status_label": entry["status_label"],
                "files": [entry["path"]],
                "output_dirs": [entry["output_dir"]],
                "will_call_model": bool(entry["will_call_model"]),
                "estimated_usage": dict(entry["estimated_usage"]),
                "duplicate_content": entry.get("duplicate_of") is not None,
            }
            by_job[str(entry["job_id"])] = job
            jobs.append(job)
        else:
            job["files"].append(entry["path"])
            job["output_dirs"].append(entry["output_dir"])
            if entry["will_call_model"]:
                job["will_call_model"] = True
            job["duplicate_content"] = True

    counts = {
        "total": len(files),
        "new": sum(1 for entry in files if entry["status"] == "new"),
        "continue": sum(1 for entry in files if entry["status"] == "continue"),
        "completed": sum(1 for entry in files if entry["status"] == "completed"),
        "bad": sum(1 for entry in files if entry["status"] == "bad"),
        "conflict": sum(1 for entry in files if entry["status"] == "conflict"),
        "unique_jobs": len(jobs),
        "duplicate_files": sum(1 for entry in files if entry.get("duplicate_of")),
    }
    totals = {"segment_count": 0, "estimated_calls": 0, "estimated_tokens": 0}
    for job in jobs:
        if not job["will_call_model"]:
            continue
        usage = job.get("estimated_usage") or {}
        for name in totals:
            value = usage.get(name)
            if isinstance(value, int) and not isinstance(value, bool):
                totals[name] += value
    base_role_report = role_resolution.build_role_report(
        ctx["targets"], contract=base_contract, source_kind="")
    return {
        "schema_version": 1,
        "command": "batch",
        "data_dir": str(resolved),
        "action": "plan",
        "dry_run": True,
        "requests_sent": 0,
        "target_lang": str(ctx["target_lang"]),
        "preset": str(ctx["preset"]),
        "source_lang": str(ctx["source_lang"]),
        "style": str(ctx["style"] or ""),
        "project_id": ctx["project_id"],
        "connection": str(ctx["conn"].get("label") or ""),
        "provider": str(base_contract.provider or ""),
        "model": str(base_contract.model or ""),
        "base_url": cli_run._public_url(base_contract.translator_base_url or ""),
        "online": bool(base_role_report.get("online")),
        "privacy_mode": bool(privacy_mode.is_enabled()),
        "privacy_blocked": bool(base_role_report.get("privacy_blocked")),
        "output_root": str(output_root),
        "output": str(output_root),
        "files": files,
        "jobs": jobs,
        "counts": counts,
        "estimated_usage": dict(totals),
        "segment_count": totals["segment_count"],
        "estimated_calls": totals["estimated_calls"],
        "estimated_tokens": totals["estimated_tokens"],
        "same_name_groups": same_name_groups,
        "duplicate_content_groups": duplicate_content_groups,
    }


# Public aliases for callers/tests that prefer the shorter name.
plan = plan_batch
batch_plan = plan_batch


def render_plan(result: Mapping[str, Any]) -> str:
    """Human-readable batch preview (never claims to have run anything)."""
    counts = result.get("counts") or {}
    usage = result.get("estimated_usage") or {}
    lines = [
        "批量预览（计划，未发送任何请求，未写入任何文件）",
        f"目标语言：{result.get('target_lang')}，预设：{result.get('preset')}",
        f"输出根目录：{result.get('output_root')}",
        f"文件数：{counts.get('total', 0)}（新译 {counts.get('new', 0)}，"
        f"续译 {counts.get('continue', 0)}，已完成 {counts.get('completed', 0)}，"
        f"坏文件 {counts.get('bad', 0)}）",
        f"预计用量（仅需翻译的任务）：段数 {usage.get('segment_count', 0)}；"
        f"预计调用次数：{usage.get('estimated_calls', 0)} 次；"
        f"预计输入 token：{usage.get('estimated_tokens', 0)}",
    ]
    for entry in result.get("files") or []:
        status = str(entry.get("status_label") or entry.get("status") or "")
        lines.append(f"[{status}] {entry.get('path')}")
        if entry.get("status") == "bad":
            lines.append(f"  原因：{entry.get('reason') or '无法处理'}")
            continue
        if entry.get("job_id"):
            lines.append(f"  任务 ID：{entry.get('job_id')}")
        if entry.get("output_dir"):
            lines.append(f"  输出目录：{entry.get('output_dir')}")
        item_usage = entry.get("estimated_usage") or {}
        lines.append(
            f"  预计用量：段数 {item_usage.get('segment_count')}；"
            f"预计调用次数：{item_usage.get('estimated_calls')} 次；"
            f"预计输入 token：{item_usage.get('estimated_tokens')}")
        if entry.get("note"):
            lines.append(f"  说明：{entry.get('note')}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Batch execution, resume, retry, status and batch-level caps
# ---------------------------------------------------------------------------

_ITEM_STATUS_LABELS = {
    "pending": "等待执行",
    "running": "执行中",
    "completed": "已完成",
    "failed": "失败",
    "needs_human": "需人工处理",
}

_BATCH_STATUS_LABELS = {
    "running": "执行中",
    "completed": "已完成",
    "partial": "部分失败",
    "failed": "失败",
    "needs_human": "需人工处理",
    "cap_reached": "整批到上限",
    "pending": "等待执行",
    "interrupted": "已中断，可续跑",
    "corrupt": "记录损坏",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_batch_id(data_dir: Path) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    for _ in range(20):
        candidate = f"batch-{stamp}-{uuid.uuid4().hex[:8]}"
        if not (Path(data_dir) / "batches" / f"{candidate}.json").exists():
            return candidate
    return f"batch-{stamp}-{uuid.uuid4().hex}"


def _record_path(data_dir: Path, batch_id: str) -> Path:
    text = str(batch_id or "").strip()
    if (not text or text in (".", "..")
            or any(mark in text for mark in ("/", "\\", "\x00"))):
        raise _fail("batch_not_found", f"批次编号无效：{batch_id!r}。",
                    hint="用批次编号调用 folith batch status <编号> --json。",
                    exit_code=2)
    return Path(data_dir) / "batches" / f"{text}.json"


def _lock_path(data_dir: Path, batch_id: str) -> Path:
    return Path(data_dir) / "batches" / ".locks" / f"{batch_id}.lock"


@contextmanager
def _hold_batch_lock(data_dir: Path, batch_id: str):
    from folith import store_lock  # noqa: PLC0415

    manager = store_lock.mutation_lock(
        _lock_path(data_dir, batch_id), timeout=0,
        purpose=f"批次 {batch_id}")
    try:
        manager.__enter__()
    except store_lock.StoreLockTimeout as exc:
        raise _fail(
            "batch_busy",
            f"批次 {batch_id} 正由另一个进程执行；本次未改动批次记录。",
            hint="等待当前执行结束后，用 folith batch status <批次编号> --json 查看进度。",
            next_command=f"folith batch status {batch_id} --json",
            exit_code=1) from exc
    try:
        yield
    finally:
        manager.__exit__(None, None, None)


def _batch_lock_held(data_dir: Path, batch_id: str) -> bool:
    path = _lock_path(data_dir, batch_id)
    if not path.is_file():
        return False
    from folith import job_lock  # noqa: PLC0415

    stream = job_lock.acquire(path, blocking=False, create_parent=False)
    if stream is None:
        return True
    try:
        stream.close()
    except OSError:
        pass
    return False


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}-", suffix=".tmp")
    temporary_path = Path(temporary)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            try:
                os.fsync(stream.fileno())
            except OSError:
                pass
        from folith.storage.atomic_file import replace_file  # noqa: PLC0415

        replace_file(temporary_path, path)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


def _load_record(data_dir: Path, batch_id: str) -> Dict[str, Any]:
    path = _record_path(data_dir, batch_id)
    from folith.storage.atomic_file import read_shared_text  # noqa: PLC0415

    try:
        text = read_shared_text(path)
    except FileNotFoundError as exc:
        raise _fail("batch_not_found", f"找不到批次：{batch_id}。",
                    hint="用 folith batch status <批次编号> --json 查看已有批次。",
                    exit_code=2) from exc
    except OSError as exc:
        raise _fail(
            "batch_corrupt",
            f"批次记录无法读取：{batch_id}（{type(exc).__name__}）。",
            hint="批次文件未被改写；检查该文件权限或改用新的批次。",
            exit_code=2) from exc
    try:
        record = json.loads(text)
    except ValueError as exc:
        raise _fail(
            "batch_corrupt", f"批次记录已损坏：{batch_id}。",
            hint="批次文件未被改写；检查 batches 目录中的记录或改用新的批次。",
            exit_code=2) from exc
    if (not isinstance(record, Mapping)
            or str(record.get("batch_id") or "") != str(batch_id)
            or not isinstance(record.get("items"), list)):
        raise _fail(
            "batch_corrupt", f"批次记录格式无效：{batch_id}。",
            hint="批次文件未被改写；检查 batches 目录中的记录或改用新的批次。",
            exit_code=2)
    return dict(record)


def _item_from_plan(entry: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "path": str(entry.get("path") or ""),
        "source": str(entry.get("source") or entry.get("path") or ""),
        "relative_path": str(entry.get("relative_path") or ""),
        "name": str(entry.get("name") or ""),
        "filename": str(entry.get("filename") or entry.get("name") or ""),
        "stem": str(entry.get("stem") or ""),
        "job_id": entry.get("job_id"),
        "project_id": entry.get("project_id"),
        "action": str(entry.get("action") or ""),
        "planned_status": str(entry.get("status") or ""),
        "status": "pending",
        "status_label": _ITEM_STATUS_LABELS["pending"],
        "output_dir": entry.get("output_dir"),
        "output_subdir": entry.get("output_subdir"),
        "duplicate_of": entry.get("duplicate_of"),
        "content_sha256": entry.get("content_sha256"),
        "will_call_model": bool(entry.get("will_call_model")),
        "note": str(entry.get("note") or ""),
        "reason": str(entry.get("reason") or ""),
        "attempts": 0,
        "started_at": None,
        "finished_at": None,
        "error": None,
        "task_status": "",
        "task_status_label": "",
        "blocking_count": 0,
        "can_deliver": False,
        "missing_review_segments": None,
        "review_hint": "",
        "deferred_reason": "",
        "exported_files": [],
        "export_output_dir": "",
        "usage_baseline": None,
        "original_caps": None,
        "caps_applied": False,
        "caps_restore_pending": False,
        "caps_written": None,
    }


def _item_status(item: Dict[str, Any], status: str,
                 error: Optional[Mapping[str, Any]] = None) -> None:
    item["status"] = status
    item["status_label"] = _ITEM_STATUS_LABELS.get(status, status)
    item["error"] = dict(error) if isinstance(error, Mapping) else None


def _error_payload(exc: Any) -> Dict[str, Any]:
    return {
        "code": str(getattr(exc, "code", "") or ""),
        "message": str(exc),
        "hint": str(getattr(exc, "hint", "") or ""),
    }


def _task_fields_from_payload(payload: Mapping[str, Any]) -> Dict[str, Any]:
    fields: Dict[str, Any] = {}
    if not isinstance(payload, Mapping):
        return fields
    if "status" in payload:
        fields["status"] = str(payload.get("status") or "")
    if "status_label" in payload:
        fields["status_label"] = str(payload.get("status_label") or "")
    if "blocking_count" in payload:
        try:
            fields["blocking_count"] = int(payload.get("blocking_count") or 0)
        except (TypeError, ValueError):
            fields["blocking_count"] = 0
    if "can_deliver" in payload:
        fields["can_deliver"] = bool(payload.get("can_deliver"))
    missing = payload.get("missing_review_segments")
    fields["missing_review_segments"] = (
        missing if isinstance(missing, int) and not isinstance(missing, bool)
        else None)
    fields["review_hint"] = str(payload.get("review_hint") or "")
    return fields


def _task_view_fields(job_id: Optional[str], data_dir: Path) -> Dict[str, Any]:
    if not job_id:
        return {}
    try:
        view = cli_run.job_status_view(str(job_id), data_dir)
    except Exception:  # noqa: BLE001 - status projection must not fail the batch
        return {}
    return _task_fields_from_payload(view) if isinstance(view, Mapping) else {}


def _apply_task_fields(item: Dict[str, Any], fields: Mapping[str, Any]) -> None:
    if not fields:
        return
    item["task_status"] = str(fields.get("status") or item.get("task_status") or "")
    item["task_status_label"] = str(
        fields.get("status_label") or item.get("task_status_label") or "")
    try:
        item["blocking_count"] = int(fields.get("blocking_count") or 0)
    except (TypeError, ValueError):
        item["blocking_count"] = 0
    item["can_deliver"] = bool(fields.get("can_deliver"))
    missing = fields.get("missing_review_segments")
    item["missing_review_segments"] = (
        missing if isinstance(missing, int) and not isinstance(missing, bool)
        else None)
    item["review_hint"] = str(fields.get("review_hint") or "")


def _refresh_task_fields(item: Dict[str, Any], data_dir: Path) -> None:
    fields = _task_view_fields(item.get("job_id"), data_dir)
    if fields:
        _apply_task_fields(item, fields)


def _count_items(items: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
    counts = {
        "total": len(items),
        "completed": 0,
        "failed": 0,
        "needs_human": 0,
        "pending": 0,
        "running": 0,
        "bad": 0,
    }
    for item in items:
        status = str(item.get("status") or "pending")
        if status not in counts:
            status = "pending"
        counts[status] += 1
        if str(item.get("action") or "") == "bad":
            counts["bad"] += 1
    return counts


def _write_record(data_dir: Path, record: Dict[str, Any], *,
                  status: Optional[str] = None) -> None:
    if status is not None:
        record["status"] = status
        record["status_label"] = _BATCH_STATUS_LABELS.get(status, status)
    record["counts"] = _count_items(record.get("items") or [])
    record["updated_at"] = _utc_now()
    _atomic_write_json(_record_path(data_dir, str(record["batch_id"])), record)


def _task_usage(job_id: str, data_dir: Path) -> Dict[str, int]:
    calls = 0
    tokens = 0
    try:
        from folith import usage_caps  # noqa: PLC0415

        data = usage_caps.read_counter(job_id)
        if isinstance(data, Mapping):
            calls = max(calls, int(data.get("calls") or 0))
            tokens = max(tokens, int(data.get("tokens") or 0))
    except Exception:  # noqa: BLE001 - accounting must not block batch status
        pass
    try:
        from folith.storage import job_repository  # noqa: PLC0415

        state = job_repository.load_job_state_view(
            str(job_id), output_dir=data_dir, include_layout=False)
    except Exception:  # noqa: BLE001
        state = None
    if isinstance(state, Mapping):
        ledger = state.get("llm_usage")
        if isinstance(ledger, Mapping):
            calls = max(calls, int(ledger.get("calls") or 0))
            tokens = max(tokens, int(ledger.get("total_tokens") or 0))
    return {"calls": max(0, calls), "tokens": max(0, tokens)}


def _zero_usage() -> Dict[str, int]:
    return {"calls": 0, "tokens": 0}


def _usage_mapping(value: Any) -> Dict[str, int]:
    if not isinstance(value, Mapping):
        return _zero_usage()
    try:
        calls = max(0, int(value.get("calls") or 0))
    except (TypeError, ValueError):
        calls = 0
    try:
        tokens = max(0, int(value.get("tokens") or 0))
    except (TypeError, ValueError):
        tokens = 0
    return {"calls": calls, "tokens": tokens}


def _batch_usage(record: Mapping[str, Any], data_dir: Path) -> Dict[str, int]:
    calls = 0
    tokens = 0
    seen: set[str] = set()
    for item in record.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        job_id = str(item.get("job_id") or "")
        if not job_id or job_id in seen:
            continue
        seen.add(job_id)
        usage = _task_usage(job_id, data_dir)
        baseline = _usage_mapping(item.get("usage_baseline"))
        calls += max(0, usage["calls"] - baseline["calls"])
        tokens += max(0, usage["tokens"] - baseline["tokens"])
    return {"calls": calls, "tokens": tokens}


def _cap_value(value: Any) -> Optional[int]:
    if value in (None, "", 0) or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _min_cap(*values: Optional[int]) -> Optional[int]:
    present = [value for value in values if value is not None]
    return min(present) if present else None


def _current_task_caps(job_id: str, data_dir: Path) -> Dict[str, Optional[int]]:
    caps: Dict[str, Optional[int]] = {"max_calls": None, "max_tokens": None}
    if not job_id or not _job_exists(job_id, data_dir):
        return caps
    try:
        from folith import usage_caps  # noqa: PLC0415

        counter = usage_caps.read_counter(job_id)
    except Exception:  # noqa: BLE001
        counter = None
    if isinstance(counter, Mapping):
        caps["max_calls"] = _cap_value(counter.get("max_calls"))
        caps["max_tokens"] = _cap_value(counter.get("max_tokens"))
        return caps
    try:
        from folith.storage import job_repository  # noqa: PLC0415

        state = job_repository.load_job_state_view(
            str(job_id), output_dir=data_dir, include_layout=False)
    except Exception:  # noqa: BLE001
        state = None
    if isinstance(state, Mapping):
        saved = state.get("usage_caps")
        if isinstance(saved, Mapping):
            caps["max_calls"] = _cap_value(saved.get("max_calls"))
            caps["max_tokens"] = _cap_value(saved.get("max_tokens"))
    return caps


def _caps_pair(value: Any) -> Dict[str, Optional[int]]:
    if not isinstance(value, Mapping):
        return {"max_calls": None, "max_tokens": None}
    return {
        "max_calls": _cap_value(value.get("max_calls")),
        "max_tokens": _cap_value(value.get("max_tokens")),
    }


def _sync_item_original_caps(item: Dict[str, Any], data_dir: Path) -> bool:
    """Adopt a user-edited task cap as the baseline when it differs from ours."""
    job_id = str(item.get("job_id") or "")
    if not job_id or not _job_exists(job_id, data_dir):
        return False
    current = _current_task_caps(job_id, data_dir)
    written = item.get("caps_written")
    baseline = (_caps_pair(written) if isinstance(written, Mapping)
                else _caps_pair(item.get("original_caps")))
    if current == baseline:
        return False
    item["original_caps"] = dict(current)
    return True


def _written_caps(job_id: str, data_dir: Path, max_calls: Optional[int],
                  max_tokens: Optional[int]) -> Dict[str, Optional[int]]:
    current = (_current_task_caps(job_id, data_dir)
               if job_id and _job_exists(job_id, data_dir)
               else {"max_calls": None, "max_tokens": None})
    return {
        "max_calls": max_calls if max_calls is not None else current["max_calls"],
        "max_tokens": max_tokens if max_tokens is not None else current["max_tokens"],
    }


def _ensure_item_tracking(items: Sequence[Any], data_dir: Path) -> bool:
    changed = False
    for item in items:
        if not isinstance(item, dict):
            continue
        job_id = str(item.get("job_id") or "")
        exists = bool(job_id) and _job_exists(job_id, data_dir)
        if not isinstance(item.get("usage_baseline"), Mapping):
            item["usage_baseline"] = (
                _task_usage(job_id, data_dir) if exists else _zero_usage())
            changed = True
        if not isinstance(item.get("original_caps"), Mapping):
            item["original_caps"] = (
                _current_task_caps(job_id, data_dir)
                if exists else {"max_calls": None, "max_tokens": None})
            changed = True
        if not isinstance(item.get("caps_applied"), bool):
            item["caps_applied"] = False
            changed = True
        if not isinstance(item.get("caps_restore_pending"), bool):
            item["caps_restore_pending"] = False
            changed = True
        if "caps_written" not in item or (
                item.get("caps_written") is not None
                and not isinstance(item.get("caps_written"), Mapping)):
            item["caps_written"] = None
            changed = True
        if exists and _sync_item_original_caps(item, data_dir):
            changed = True
    return changed


def _item_caps_plan(record: Mapping[str, Any], item: Mapping[str, Any],
                    data_dir: Path) -> Dict[str, Any]:
    config = record.get("config") if isinstance(record.get("config"), Mapping) else {}
    caps = config.get("caps") if isinstance(config.get("caps"), Mapping) else {}
    batch_caps = config.get("batch_caps") if isinstance(
        config.get("batch_caps"), Mapping) else {}
    job_id = str(item.get("job_id") or "")
    exists = bool(job_id) and _job_exists(job_id, data_dir)
    if exists and isinstance(item, dict):
        _sync_item_original_caps(item, data_dir)
    current = _task_usage(job_id, data_dir) if exists else _zero_usage()
    used_batch = _batch_usage(record, data_dir)
    original = item.get("original_caps")
    if not isinstance(original, Mapping):
        original = {"max_calls": None, "max_tokens": None}
    original_calls = _cap_value(original.get("max_calls"))
    original_tokens = _cap_value(original.get("max_tokens"))
    wanted_calls = _cap_value(caps.get("max_calls"))
    wanted_tokens = _cap_value(caps.get("max_tokens"))
    blocked = False
    batch_max_calls = _cap_value(batch_caps.get("max_calls"))
    batch_max_tokens = _cap_value(batch_caps.get("max_tokens"))
    if batch_max_calls is not None:
        remaining = batch_max_calls - used_batch["calls"]
        if remaining <= 0:
            blocked = True
        else:
            limit = current["calls"] + remaining
            wanted_calls = _min_cap(wanted_calls, limit)
    if batch_max_tokens is not None:
        remaining = batch_max_tokens - used_batch["tokens"]
        if remaining <= 0:
            blocked = True
        else:
            limit = current["tokens"] + remaining
            wanted_tokens = _min_cap(wanted_tokens, limit)
    if blocked:
        return {"blocked": True, "apply": False, "calls": None, "tokens": None}
    effective_calls = (_min_cap(wanted_calls, original_calls)
                       if wanted_calls is not None else None)
    effective_tokens = (_min_cap(wanted_tokens, original_tokens)
                        if wanted_tokens is not None else None)
    apply = effective_calls is not None or effective_tokens is not None
    return {
        "blocked": False,
        "apply": apply,
        "calls": effective_calls,
        "tokens": effective_tokens,
    }


def _restore_item_caps(record: Mapping[str, Any], item: Dict[str, Any],
                       data_dir: Path, *, only_original: bool = False) -> bool:
    if not item.get("caps_restore_pending"):
        return False
    job_id = str(item.get("job_id") or "")
    if not job_id or not _job_exists(job_id, data_dir):
        item["caps_restore_pending"] = False
        return True
    _sync_item_original_caps(item, data_dir)
    original = item.get("original_caps")
    if not isinstance(original, Mapping):
        original = _current_task_caps(job_id, data_dir)
    original_calls = _cap_value(original.get("max_calls"))
    original_tokens = _cap_value(original.get("max_tokens"))
    if only_original:
        desired_calls, desired_tokens = original_calls, original_tokens
    else:
        config = record.get("config") if isinstance(
            record.get("config"), Mapping) else {}
        caps = config.get("caps") if isinstance(config.get("caps"), Mapping) else {}
        desired_calls = _min_cap(_cap_value(caps.get("max_calls")), original_calls)
        desired_tokens = _min_cap(_cap_value(caps.get("max_tokens")), original_tokens)
    try:
        from folith import usage_caps  # noqa: PLC0415

        saved = usage_caps.set_caps(
            job_id, max_calls=desired_calls, max_tokens=desired_tokens)
    except Exception:  # noqa: BLE001 - restoration is best effort; record keeps marker
        return False
    if saved:
        item["caps_restore_pending"] = False
        item["caps_written"] = {
            "max_calls": desired_calls,
            "max_tokens": desired_tokens,
        }
    return bool(saved)


def _cap_reached(used: Mapping[str, Any],
                 caps: Mapping[str, Any]) -> Dict[str, bool]:
    max_calls = caps.get("max_calls")
    max_tokens = caps.get("max_tokens")
    return {
        "calls": bool(max_calls and int(used.get("calls") or 0) >= int(max_calls)),
        "tokens": bool(max_tokens and int(used.get("tokens") or 0) >= int(max_tokens)),
    }


def _merge_caps(existing: Mapping[str, Any], max_calls: Optional[int],
                max_tokens: Optional[int]) -> Dict[str, Optional[int]]:
    return {
        "max_calls": existing.get("max_calls") if max_calls is None else max_calls,
        "max_tokens": existing.get("max_tokens") if max_tokens is None else max_tokens,
    }


def _parse_caps(max_calls: Any, max_tokens: Any, max_usd: Any,
                *, batch_max_calls: Any = None,
                batch_max_tokens: Any = None) -> tuple[Dict[str, Optional[int]],
                                                         Dict[str, Optional[int]]]:
    calls, tokens = cli_run.parse_usage_caps(max_calls, max_tokens, max_usd)
    book_caps = {"max_calls": calls, "max_tokens": tokens}
    batch_caps = {
        "max_calls": cli_run._positive_cap("--batch-max-calls", batch_max_calls),
        "max_tokens": cli_run._positive_cap("--batch-max-tokens", batch_max_tokens),
    }
    return book_caps, batch_caps


def _finalize_record(data_dir: Path, record: Dict[str, Any]) -> None:
    items = record.get("items") or []
    counts = _count_items(items)
    config = record.get("config") if isinstance(record.get("config"), Mapping) else {}
    batch_caps = config.get("batch_caps") if isinstance(
        config.get("batch_caps"), Mapping) else {}
    used = _batch_usage(record, data_dir)
    reached = _cap_reached(used, batch_caps)
    stop_reason = str(record.get("stop_reason") or "")
    if stop_reason != "interrupted":
        if counts["pending"] and (reached["calls"] or reached["tokens"]):
            stop_reason = "batch_cap_reached"
        elif not counts["pending"]:
            stop_reason = ""
    if stop_reason == "interrupted":
        status = "interrupted"
        exit_code = 4
    elif counts["running"]:
        status = "running"
        exit_code = 3
    elif counts["failed"]:
        status = ("partial" if (counts["completed"] or counts["needs_human"]
                                or counts["pending"]) else "failed")
        exit_code = 6
    elif counts["needs_human"]:
        status = "needs_human"
        exit_code = 3
    elif counts["pending"]:
        status = "cap_reached" if stop_reason == "batch_cap_reached" else "pending"
        exit_code = 3
    else:
        status = "completed"
        exit_code = 0
    record["counts"] = counts
    record["status"] = status
    record["status_label"] = _BATCH_STATUS_LABELS.get(status, status)
    record["exit_code"] = exit_code
    record["stop_reason"] = stop_reason
    record["used"] = used
    record["cap_reached"] = reached
    record["updated_at"] = _utc_now()
    _atomic_write_json(_record_path(data_dir, str(record["batch_id"])), record)


def _build_result(record: Mapping[str, Any], data_dir: Path, action: str,
                  *, refresh_live: bool = False) -> Dict[str, Any]:
    copied = copy.deepcopy(dict(record))
    items = list(copied.get("items") or [])
    if refresh_live:
        for item in items:
            if isinstance(item, dict) and item.get("job_id"):
                _refresh_task_fields(item, data_dir)
    config = copied.get("config") if isinstance(copied.get("config"), Mapping) else {}
    book_caps = config.get("caps") if isinstance(config.get("caps"), Mapping) else {}
    batch_caps = config.get("batch_caps") if isinstance(
        config.get("batch_caps"), Mapping) else {}
    used = _batch_usage(copied, data_dir)
    reached = _cap_reached(used, batch_caps)
    missing_total = 0
    hints: List[str] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        value = item.get("missing_review_segments")
        if isinstance(value, int) and not isinstance(value, bool):
            missing_total += max(0, value)
        hint = str(item.get("review_hint") or "").strip()
        if hint and hint not in hints:
            hints.append(hint)
    counts = copied.get("counts") if isinstance(copied.get("counts"), Mapping) else (
        _count_items(items))
    status = str(copied.get("status") or "")
    if not status:
        status = "running"
    exit_code = copied.get("exit_code")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        exit_code = 6 if counts.get("failed") else (
            3 if counts.get("pending") or counts.get("needs_human") else 0)
    payload: Dict[str, Any] = {
        "action": action,
        "dry_run": False,
        "batch_id": str(copied.get("batch_id") or ""),
        "created_at": str(copied.get("created_at") or ""),
        "updated_at": str(copied.get("updated_at") or ""),
        "status": status,
        "status_label": str(copied.get("status_label")
                            or _BATCH_STATUS_LABELS.get(status, status)),
        "exit_code": int(exit_code),
        "stop_reason": str(copied.get("stop_reason") or ""),
        "output_root": str(config.get("output_root") or ""),
        "config": dict(config),
        "caps": {
            "max_calls": book_caps.get("max_calls"),
            "max_tokens": book_caps.get("max_tokens"),
        },
        "batch_caps": {
            "max_calls": batch_caps.get("max_calls"),
            "max_tokens": batch_caps.get("max_tokens"),
        },
        "used": used,
        "cap_reached": reached,
        "counts": dict(counts),
        "items": items,
        "missing_review_segments": missing_total,
        "review_hint": "；".join(hints),
    }
    return payload


def _interrupt_result(item: Dict[str, Any], exc: Any) -> None:
    _item_status(item, "pending", _error_payload(exc))
    item["finished_at"] = _utc_now()


def _job_exists(job_id: str, data_dir: Path) -> bool:
    if not job_id:
        return False
    try:
        return cli_run.get_job(job_id, output_dir=data_dir) is not None
    except Exception:  # noqa: BLE001 - a status probe must not fail the batch
        return False


def _job_runtime_status(job_id: str, data_dir: Path) -> str:
    if not job_id:
        return ""
    try:
        view = cli_run.job_status_view(job_id, data_dir)
    except Exception:  # noqa: BLE001
        return ""
    return str(view.get("status") or "") if isinstance(view, Mapping) else ""


def _item_needs_model(item: Mapping[str, Any], data_dir: Path) -> bool:
    action = str(item.get("action") or "")
    if action in {"reuse", "bad"} or str(item.get("planned_status") or "") == "completed":
        return False
    job_id = str(item.get("job_id") or "")
    if job_id and _job_runtime_status(job_id, data_dir) == "completed":
        return False
    return bool(item.get("will_call_model"))


def _item_is_cancelled(item: Mapping[str, Any]) -> bool:
    error = item.get("error")
    return isinstance(error, Mapping) and str(error.get("code") or "") == "cancelled"


def _replan_item(record: Mapping[str, Any], item: Dict[str, Any],
                 data_dir: Path) -> None:
    config = record.get("config") if isinstance(record.get("config"), Mapping) else {}
    output_root = str(config.get("output_root") or "")
    item_path = str(item.get("path") or "")
    plan = plan_batch(
        [item_path], data_dir,
        target_lang=str(config.get("target_lang") or "") or None,
        output=output_root or None,
        preset=str(config.get("preset") or "standard"),
        project_id=config.get("project_id"),
        connection=config.get("connection"),
        source_lang=str(config.get("source_lang") or "") or None,
        reviewer_connection=config.get("reviewer_connection"),
        auxiliary_connection=config.get("auxiliary_connection"),
        vision_connection=config.get("vision_connection"),
        style=str(config.get("style") or "") or None)
    entries = plan.get("files") or []
    if not entries:
        return
    refreshed = _item_from_plan(entries[0])
    old_job = str(item.get("job_id") or "")
    new_job = str(refreshed.get("job_id") or "")
    old_subdir = str(item.get("output_subdir") or "")
    old_output = str(item.get("output_dir") or "")
    for key in ("path", "source", "relative_path", "name", "filename", "stem",
                "job_id", "project_id", "action", "planned_status",
                "will_call_model", "note", "reason", "content_sha256",
                "duplicate_of"):
        item[key] = refreshed.get(key)
    if old_subdir:
        item["output_subdir"] = old_subdir
        item["output_dir"] = old_output or (
            str(Path(output_root) / old_subdir) if output_root else None)
    elif refreshed.get("output_subdir"):
        taken = {
            _normalize_name(str(other.get("output_subdir") or ""))
            for other in record.get("items") or []
            if isinstance(other, Mapping) and other is not item
            and str(other.get("output_subdir") or "")
        }
        base = _safe_folder_name(str(
            refreshed.get("output_subdir") or refreshed.get("stem") or "book"))
        candidate, suffix = base, 2
        while _normalize_name(candidate) in taken:
            candidate = f"{base}-{suffix}"
            suffix += 1
        item["output_subdir"] = candidate
        item["output_dir"] = (str(Path(output_root) / candidate)
                              if output_root else refreshed.get("output_dir"))
    else:
        item["output_subdir"] = refreshed.get("output_subdir")
        item["output_dir"] = refreshed.get("output_dir")
    if new_job != old_job:
        exists = bool(new_job) and _job_exists(new_job, data_dir)
        item["usage_baseline"] = (_task_usage(new_job, data_dir)
                                  if exists else _zero_usage())
        item["original_caps"] = (_current_task_caps(new_job, data_dir)
                                 if exists else {
                                     "max_calls": None, "max_tokens": None})
        item["caps_applied"] = False
        item["caps_restore_pending"] = False
        item["caps_written"] = None
    item["deferred_reason"] = ""


def _export_when_unlocked(item: Mapping[str, Any],
                          data_dir: Path) -> Dict[str, Any]:
    """Export one book, waiting out a briefly held task lock (batch only)."""
    deadline = time.monotonic() + EXPORT_LOCK_WAIT_SECONDS
    while True:
        try:
            return cli_run.export_job(
                str(item.get("job_id") or ""), data_dir,
                working=True, output_dir=str(item.get("output_dir") or ""))
        except cli_run.CliCommandError as exc:
            if exc.code != "lock_timeout" or time.monotonic() >= deadline:
                raise
        try:
            time.sleep(0.2)
        except KeyboardInterrupt:
            error = _fail("interrupted", "运行已中断，进度已保存。")
            error.ctrl_c = True  # type: ignore[attr-defined]
            raise error from None


def _export_and_complete(record: Dict[str, Any], item: Dict[str, Any],
                         data_dir: Path, job_id_text: str,
                         finish: Callable[..., str]) -> str:
    try:
        exported = _export_when_unlocked(item, data_dir)
    except cli_run.CliCommandError as exc:
        _refresh_task_fields(item, data_dir)
        if exc.code == "interrupted":
            if getattr(exc, "ctrl_c", False):
                _interrupt_result(item, exc)
                return finish("interrupted")
            if _job_runtime_status(job_id_text, data_dir) == "cancelled":
                _item_status(item, "needs_human", {
                    "code": "cancelled",
                    "message": str(exc) or "任务已取消。",
                    "hint": "在桌面端打开该任务确认；本批次继续下一本。",
                })
            else:
                _item_status(item, "failed", _error_payload(exc))
            item["finished_at"] = _utc_now()
            return finish("continue")
        _item_status(item, "failed", _error_payload(exc))
        item["finished_at"] = _utc_now()
        return finish("continue")
    except Exception as exc:  # noqa: BLE001
        _item_status(item, "failed", {
            "code": "export_failed",
            "message": type(exc).__name__,
            "hint": "检查输出目录权限或冲突后重试；其余书籍不受影响。",
        })
        item["finished_at"] = _utc_now()
        return finish("continue")
    item["exported_files"] = list(exported.get("files") or [])
    item["export_output_dir"] = str(exported.get("output_dir")
                                    or item.get("output_dir") or "")
    _item_status(item, "completed")
    item["finished_at"] = _utc_now()
    return finish("continue")


def _recorded_source(item: Mapping[str, Any]) -> Optional[bytes]:
    """The item's original file, only while it is still what the batch planned."""
    try:
        path = Path(str(item.get("path") or ""))
        data = import_bytes(path.name, path.read_bytes())
    except (OSError, EbookConvertError):
        return None
    digest = hashlib.sha256(data).hexdigest()
    return data if digest == item.get("content_sha256") else None


def _process_item(record: Dict[str, Any], item: Dict[str, Any],
                  data_dir: Path, mode: str = "run",
                  explicit_book_caps: bool = False,
                  caps_plan: Optional[Mapping[str, Any]] = None) -> str:
    action = str(item.get("action") or "")
    if (mode == "retry" and action == "bad") or (
            mode == "resume" and action == "conflict"):
        try:
            _replan_item(record, item, data_dir)
        except cli_run.CliCommandError as exc:
            _item_status(item, "failed", _error_payload(exc))
            item["finished_at"] = _utc_now()
            _write_record(data_dir, record)
            return "continue"
        action = str(item.get("action") or "")

    def finish(outcome: str, *, only_original: bool = False) -> str:
        _restore_item_caps(record, item, data_dir, only_original=only_original)
        _write_record(data_dir, record)
        return outcome

    if action == "bad":
        _item_status(item, "failed", {
            "code": "invalid_source",
            "message": str(item.get("reason") or "源文件无法读取或不是支持的文档。"),
            "hint": "修正或移除该文件后重试；其余书籍不受影响。",
        })
        item["finished_at"] = _utc_now()
        return finish("continue")
    if action == "conflict":
        _refresh_task_fields(item, data_dir)
        _item_status(item, "needs_human", {
            "code": "config_conflict",
            "message": str(item.get("reason") or "已有任务配置不同，需人工选择复用或另建。"),
            "hint": "不会自动覆盖或另建任务；在桌面端或 folith run 中显式选择后重试。",
        })
        item["finished_at"] = _utc_now()
        return finish("continue")

    config = record.get("config") if isinstance(record.get("config"), Mapping) else {}
    batch_caps = config.get("batch_caps") if isinstance(
        config.get("batch_caps"), Mapping) else {}
    job_id_text = str(item.get("job_id") or "")
    already_attempted = int(item.get("attempts") or 0) > 0
    job_exists = _job_exists(job_id_text, data_dir)
    if mode == "resume" and _item_is_cancelled(item):
        live_fields = _task_view_fields(job_id_text, data_dir)
        if live_fields:
            _apply_task_fields(item, live_fields)
        if not (job_exists
                and _job_runtime_status(job_id_text, data_dir) == "completed"):
            return finish("continue")
        # Finished elsewhere: the ordinary path below also checks for blockers.
        item["error"] = None
    use_retry_command = (
        job_exists and mode == "retry"
        and _job_runtime_status(job_id_text, data_dir) == "failed")
    use_resume = (
        job_exists and not use_retry_command
        and (mode in {"resume", "retry"} or already_attempted))
    already_complete = (
        str(item.get("action") or "") == "reuse"
        or str(item.get("planned_status") or "") == "completed")
    apply_calls: Optional[int] = None
    apply_tokens: Optional[int] = None
    if not already_complete:
        plan = (caps_plan if isinstance(caps_plan, Mapping)
                else _item_caps_plan(record, item, data_dir))
        if plan.get("blocked"):
            _item_status(item, "pending")
            item["deferred_reason"] = "batch_cap_reached"
            item["finished_at"] = None
            return finish("continue")
        if plan.get("apply"):
            if not isinstance(item.get("usage_baseline"), Mapping):
                item["usage_baseline"] = (
                    _task_usage(job_id_text, data_dir)
                    if job_exists else _zero_usage())
            if not isinstance(item.get("original_caps"), Mapping):
                item["original_caps"] = (
                    _current_task_caps(job_id_text, data_dir)
                    if job_exists else {"max_calls": None, "max_tokens": None})
            item["caps_applied"] = True
            item["caps_restore_pending"] = True
            apply_calls = plan.get("calls")
            apply_tokens = plan.get("tokens")
            item["caps_written"] = _written_caps(
                job_id_text, data_dir, apply_calls, apply_tokens)
    _item_status(item, "running")
    item["attempts"] = int(item.get("attempts") or 0) + 1
    if not item.get("started_at"):
        item["started_at"] = _utc_now()
    item["finished_at"] = None
    item["deferred_reason"] = ""
    _write_record(data_dir, record)
    try:
        if use_retry_command:
            from folith.application import cli_background  # noqa: PLC0415

            result = cli_background.retry_job_command(
                job_id_text, data_dir,
                connection=config.get("connection"),
                max_calls=apply_calls,
                max_tokens=apply_tokens,
            )
        elif use_resume:
            result = cli_run.resume_job(
                job_id_text, data_dir,
                connection=config.get("connection"),
                reviewer_connection=config.get("reviewer_connection"),
                auxiliary_connection=config.get("auxiliary_connection"),
                vision_connection=config.get("vision_connection"),
                max_calls=apply_calls,
                max_tokens=apply_tokens,
                source_bytes=_recorded_source(item),
            )
        else:
            result = cli_run.run_job(
                str(item.get("path") or ""),
                data_dir,
                target_lang=str(config.get("target_lang") or "") or None,
                preset=str(config.get("preset") or "standard"),
                project_id=config.get("project_id"),
                connection=config.get("connection"),
                source_lang=str(config.get("source_lang") or "") or None,
                reviewer_connection=config.get("reviewer_connection"),
                auxiliary_connection=config.get("auxiliary_connection"),
                vision_connection=config.get("vision_connection"),
                style=str(config.get("style") or "") or None,
                max_calls=apply_calls,
                max_tokens=apply_tokens,
            )
    except cli_run.CliCommandError as exc:
        _refresh_task_fields(item, data_dir)
        if exc.code == "job_busy":
            _item_status(item, "pending", _error_payload(exc))
            item["deferred_reason"] = "job_busy"
            item["finished_at"] = None
            return finish("continue", only_original=True)
        if exc.code == "interrupted":
            if getattr(exc, "ctrl_c", False):
                _interrupt_result(item, exc)
                return finish("interrupted")
            if _job_runtime_status(job_id_text, data_dir) == "cancelled":
                _item_status(item, "needs_human", {
                    "code": "cancelled",
                    "message": str(exc) or "任务已取消。",
                    "hint": "在桌面端打开该任务确认；本批次继续下一本，不会自动重试已取消任务。",
                })
            else:
                _item_status(item, "failed", _error_payload(exc))
            item["finished_at"] = _utc_now()
            return finish("continue")
        if exc.code == "usage_cap_reached":
            used = _batch_usage(record, data_dir)
            reached = _cap_reached(used, batch_caps)
            if (batch_caps.get("max_calls") or batch_caps.get("max_tokens")) and (
                    reached["calls"] or reached["tokens"]):
                _item_status(item, "pending", _error_payload(exc))
                item["deferred_reason"] = "batch_cap_reached"
                item["finished_at"] = None
                return finish("continue")
            _item_status(item, "needs_human", _error_payload(exc))
            item["finished_at"] = _utc_now()
            return finish("continue")
        if exc.code in {"needs_human", "privacy_blocked", "config_conflict"}:
            _item_status(item, "needs_human", _error_payload(exc))
        else:
            _item_status(item, "failed", _error_payload(exc))
        item["finished_at"] = _utc_now()
        return finish("continue")
    except Exception as exc:  # noqa: BLE001 - one book must not stop the batch
        _refresh_task_fields(item, data_dir)
        _item_status(item, "failed", {
            "code": "execution_failed",
            "message": type(exc).__name__,
            "hint": "查看该任务状态后在桌面端处理；其余书籍不受影响。",
        })
        item["finished_at"] = _utc_now()
        return finish("continue")

    _apply_task_fields(item, _task_fields_from_payload(result))
    live_fields = _task_view_fields(item.get("job_id"), data_dir)
    if live_fields:
        _apply_task_fields(item, live_fields)
    _write_record(data_dir, record)
    status = str(result.get("status") or "")
    blocking = int(result.get("blocking_count") or 0)
    if status == "completed" and blocking == 0:
        return _export_and_complete(
            record, item, data_dir, job_id_text, finish)
    if status == "completed":
        _item_status(item, "needs_human", {
            "code": "needs_human",
            "message": str(item.get("review_hint")
                           or "任务已完成但仍有待人工处理项；未自动确认、未冻结。"),
            "hint": "在桌面端审阅后继续；本批次不会自动确认或冻结该任务。",
        })
    else:
        _item_status(item, "needs_human", {
            "code": "needs_human",
            "message": str(result.get("error") or item.get("status_label")
                           or "任务等待人工处理。"),
            "hint": "在桌面端处理该任务后用 folith batch resume 继续；不会自动确认或冻结。",
        })
    item["finished_at"] = _utc_now()
    return finish("continue")


def _execute_record(record: Dict[str, Any], data_dir: Path, *, action: str,
                    indices: Sequence[int],
                    explicit_book_caps: bool = False,
                    on_event: Optional[Callable[[Mapping[str, Any]], None]] = None,
                    on_batch_started: Optional[Callable[[str], None]] = None,
                    ) -> Dict[str, Any]:
    items = record.get("items") or []
    if action in {"run", "resume"}:
        record["stop_reason"] = ""
    batch_id = str(record.get("batch_id") or "")
    if callable(on_batch_started):
        on_batch_started(batch_id)
    else:
        sys.stderr.write(f"批次编号：{batch_id}\n")
        sys.stderr.flush()
    _ensure_item_tracking(items, data_dir)
    _write_record(data_dir, record, status="running")
    selected = {index for index in indices if isinstance(index, int)}
    restored = False
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not item.get("caps_restore_pending"):
            continue
        if index not in selected or str(item.get("status") or "") in {
                "completed", "failed"}:
            if _restore_item_caps(record, item, data_dir):
                restored = True
    if restored:
        _write_record(data_dir, record)
    for index in indices:
        if not isinstance(index, int) or index < 0 or index >= len(items):
            continue
        item = items[index]
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "pending")
        if status in {"completed", "failed"}:
            if _restore_item_caps(record, item, data_dir):
                _write_record(data_dir, record)
            continue
        item_plan: Dict[str, Any] = {
            "blocked": False, "apply": False, "calls": None, "tokens": None}
        if _item_needs_model(item, data_dir):
            item_plan = _item_caps_plan(record, item, data_dir)
            if item_plan.get("blocked"):
                if _restore_item_caps(record, item, data_dir):
                    _write_record(data_dir, record)
                _item_status(item, "pending")
                item["deferred_reason"] = "batch_cap_reached"
                item["finished_at"] = None
                _write_record(data_dir, record)
                continue
        if str(item.get("deferred_reason") or "") == "batch_cap_reached":
            item["deferred_reason"] = ""
        job_id_text = str(item.get("job_id") or "")
        item_name = str(item.get("name") or "")
        if callable(on_event):
            on_event({
                "type": "started",
                "job_id": job_id_text,
                "batch_id": batch_id,
                "name": item_name,
                "status": "running",
            })
        outcome = _process_item(
            record, item, data_dir, mode=action,
            explicit_book_caps=explicit_book_caps, caps_plan=item_plan)
        if callable(on_event):
            on_event({
                "type": "finished",
                "job_id": job_id_text,
                "batch_id": batch_id,
                "name": item_name,
                "status": str(item.get("status") or ""),
                "deferred_reason": str(item.get("deferred_reason") or ""),
            })
        if outcome == "interrupted":
            record["stop_reason"] = "interrupted"
            break
    _finalize_record(data_dir, record)
    return _build_result(record, data_dir, action)


def run_batch(
    targets: Sequence[str] | str,
    data_dir: Path,
    *,
    target_lang: Optional[str] = None,
    output: Optional[str] = None,
    preset: str = "standard",
    project_id: Optional[str] = None,
    connection: Optional[str] = None,
    source_lang: Optional[str] = None,
    reviewer_connection: Optional[str] = None,
    auxiliary_connection: Optional[str] = None,
    vision_connection: Optional[str] = None,
    style: Optional[str] = None,
    max_calls: Any = None,
    max_tokens: Any = None,
    max_usd: Any = None,
    batch_max_calls: Any = None,
    batch_max_tokens: Any = None,
    on_event: Optional[Callable[[Mapping[str, Any]], None]] = None,
    on_batch_started: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Plan a batch and execute its books one by one, then export each."""
    book_caps, batch_caps = _parse_caps(
        max_calls, max_tokens, max_usd,
        batch_max_calls=batch_max_calls,
        batch_max_tokens=batch_max_tokens)
    plan = plan_batch(
        targets, data_dir, target_lang=target_lang, output=output,
        preset=preset, project_id=project_id, connection=connection,
        source_lang=source_lang, reviewer_connection=reviewer_connection,
        auxiliary_connection=auxiliary_connection,
        vision_connection=vision_connection, style=style)
    resolved = pin_data_dir(data_dir)
    batch_id = _new_batch_id(resolved)
    now = _utc_now()
    with _hold_batch_lock(resolved, batch_id):
        items = [_item_from_plan(entry) for entry in plan.get("files") or []]
        _ensure_item_tracking(items, resolved)
        configured = {
            "target_lang": str(plan.get("target_lang") or ""),
            "preset": str(plan.get("preset") or preset),
            "source_lang": str(plan.get("source_lang") or ""),
            "style": str(plan.get("style") or ""),
            "project_id": plan.get("project_id"),
            "connection": connection or None,
            "reviewer_connection": reviewer_connection or None,
            "auxiliary_connection": auxiliary_connection or None,
            "vision_connection": vision_connection or None,
            "output_root": str(plan.get("output_root") or ""),
            "caps": book_caps,
            "batch_caps": batch_caps,
        }
        record = {
            "schema_version": 1,
            "batch_id": batch_id,
            "created_at": now,
            "updated_at": now,
            "status": "running",
            "status_label": _BATCH_STATUS_LABELS["running"],
            "exit_code": 3,
            "stop_reason": "",
            "config": configured,
            "items": items,
            "counts": _count_items(items),
            "used": {"calls": 0, "tokens": 0},
            "cap_reached": {"calls": False, "tokens": False},
        }
        _atomic_write_json(_record_path(resolved, batch_id), record)
        return _execute_record(record, resolved, action="run",
                               indices=list(range(len(items))),
                               explicit_book_caps=True,
                               on_event=on_event,
                               on_batch_started=on_batch_started)


def resume_batch(
    batch_id: str,
    data_dir: Path,
    *,
    max_calls: Any = None,
    max_tokens: Any = None,
    max_usd: Any = None,
    batch_max_calls: Any = None,
    batch_max_tokens: Any = None,
    on_event: Optional[Callable[[Mapping[str, Any]], None]] = None,
    on_batch_started: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Continue pending/running/human-blocked books without redoing completed ones."""
    book_caps, batch_caps = _parse_caps(
        max_calls, max_tokens, max_usd,
        batch_max_calls=batch_max_calls,
        batch_max_tokens=batch_max_tokens)
    resolved = pin_data_dir(data_dir)
    _record_path(resolved, batch_id)
    with _hold_batch_lock(resolved, batch_id):
        record = _load_record(resolved, batch_id)
        config = record.get("config") if isinstance(
            record.get("config"), Mapping) else {}
        config = dict(config)
        if any(value is not None for value in (max_calls, max_tokens)):
            config["caps"] = _merge_caps(
                config.get("caps") if isinstance(config.get("caps"), Mapping) else {},
                book_caps["max_calls"], book_caps["max_tokens"])
        if any(value is not None for value in (batch_max_calls, batch_max_tokens)):
            config["batch_caps"] = _merge_caps(
                config.get("batch_caps")
                if isinstance(config.get("batch_caps"), Mapping) else {},
                batch_caps["max_calls"], batch_caps["max_tokens"])
        record["config"] = config
        indices: List[int] = []
        for index, item in enumerate(record.get("items") or []):
            if not isinstance(item, Mapping):
                continue
            if str(item.get("status") or "pending") not in {
                    "pending", "running", "needs_human"}:
                continue
            if _item_is_cancelled(item):
                job_id = str(item.get("job_id") or "")
                if not job_id or _job_runtime_status(job_id, resolved) != "completed":
                    continue
            indices.append(index)
        return _execute_record(
            record, resolved, action="resume", indices=indices,
            explicit_book_caps=any(
                value is not None for value in (max_calls, max_tokens)),
            on_event=on_event, on_batch_started=on_batch_started)


def retry_batch(
    batch_id: str,
    data_dir: Path,
    *,
    max_calls: Any = None,
    max_tokens: Any = None,
    max_usd: Any = None,
    batch_max_calls: Any = None,
    batch_max_tokens: Any = None,
    on_event: Optional[Callable[[Mapping[str, Any]], None]] = None,
    on_batch_started: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Retry only failed books of a batch; completed books are never re-run."""
    book_caps, batch_caps = _parse_caps(
        max_calls, max_tokens, max_usd,
        batch_max_calls=batch_max_calls,
        batch_max_tokens=batch_max_tokens)
    resolved = pin_data_dir(data_dir)
    _record_path(resolved, batch_id)
    with _hold_batch_lock(resolved, batch_id):
        record = _load_record(resolved, batch_id)
        config = record.get("config") if isinstance(
            record.get("config"), Mapping) else {}
        config = dict(config)
        if any(value is not None for value in (max_calls, max_tokens)):
            config["caps"] = _merge_caps(
                config.get("caps") if isinstance(config.get("caps"), Mapping) else {},
                book_caps["max_calls"], book_caps["max_tokens"])
        if any(value is not None for value in (batch_max_calls, batch_max_tokens)):
            config["batch_caps"] = _merge_caps(
                config.get("batch_caps")
                if isinstance(config.get("batch_caps"), Mapping) else {},
                batch_caps["max_calls"], batch_caps["max_tokens"])
        record["config"] = config
        indices: List[int] = []
        for index, item in enumerate(record.get("items") or []):
            if not isinstance(item, dict):
                continue
            if str(item.get("status") or "") != "failed":
                continue
            _item_status(item, "pending")
            item["finished_at"] = None
            item["deferred_reason"] = ""
            indices.append(index)
        return _execute_record(
            record, resolved, action="retry", indices=indices,
            explicit_book_caps=any(
                value is not None for value in (max_calls, max_tokens)),
            on_event=on_event, on_batch_started=on_batch_started)


def status_batch(batch_id: str, data_dir: Path) -> Dict[str, Any]:
    """Read-only batch record plus live task status fields."""
    resolved = pin_data_dir(data_dir)
    record = _load_record(resolved, batch_id)
    result = _build_result(record, resolved, "status", refresh_live=True)
    if (str(result.get("status") or "") == "running"
            and not _batch_lock_held(resolved, batch_id)):
        result["status"] = "interrupted"
        result["status_label"] = _BATCH_STATUS_LABELS["interrupted"]
        result["stop_reason"] = result.get("stop_reason") or "interrupted"
        result["exit_code"] = 4
    return result


def list_batches(data_dir: Path) -> Dict[str, Any]:
    """Read-only list of existing batch records, marking damaged ones."""
    resolved = pin_data_dir(data_dir)
    batches_dir = resolved / "batches"
    rows: List[Dict[str, Any]] = []
    if batches_dir.is_dir():
        for path in sorted(batches_dir.glob("*.json")):
            if not path.is_file():
                continue
            batch_id = path.stem
            try:
                record = _load_record(resolved, batch_id)
            except CliCommandError as exc:
                rows.append({
                    "batch_id": batch_id,
                    "created_at": "",
                    "updated_at": "",
                    "status": "corrupt",
                    "status_label": _BATCH_STATUS_LABELS["corrupt"],
                    "corrupt": True,
                    "total": 0,
                    "count": 0,
                    "counts": {},
                    "error": {"code": exc.code, "message": str(exc)},
                })
                continue
            counts = _count_items(record.get("items") or [])
            status = str(record.get("status") or "")
            status_label = str(record.get("status_label")
                               or _BATCH_STATUS_LABELS.get(status, status))
            if status == "running" and not _batch_lock_held(resolved, batch_id):
                status = "interrupted"
                status_label = _BATCH_STATUS_LABELS["interrupted"]
            rows.append({
                "batch_id": str(record.get("batch_id") or batch_id),
                "created_at": str(record.get("created_at") or ""),
                "updated_at": str(record.get("updated_at") or ""),
                "status": status,
                "status_label": status_label,
                "corrupt": False,
                "total": counts["total"],
                "count": counts["total"],
                "counts": counts,
            })
    rows.sort(key=lambda row: (
        str(row.get("created_at") or ""), str(row.get("batch_id") or "")),
        reverse=True)
    return {
        "action": "status",
        "batch_id": "",
        "status": "ok",
        "status_label": "批次列表",
        "batches": rows,
        "count": len(rows),
    }


def render_batch_list(result: Mapping[str, Any]) -> str:
    """Human-readable list of batch records."""
    rows = [row for row in result.get("batches") or []
            if isinstance(row, Mapping)]
    lines = [f"批次列表：共 {len(rows)} 个"]
    if not rows:
        lines.append("（没有批次记录）")
    for row in rows:
        if row.get("corrupt"):
            error = row.get("error") if isinstance(row.get("error"), Mapping) else {}
            lines.append(
                f"{row.get('batch_id')}  {row.get('created_at') or '-'}  "
                f"记录损坏（{error.get('code') or 'batch_corrupt'}）  "
                f"{row.get('total', 0)} 本")
        else:
            lines.append(
                f"{row.get('batch_id')}  {row.get('created_at') or '-'}  "
                f"{row.get('status_label') or row.get('status')}  "
                f"{row.get('total', 0)} 本")
    return "\n".join(lines)


def render_batch(result: Mapping[str, Any]) -> str:
    """Human-readable execution/status report for one batch."""
    counts = result.get("counts") or {}
    caps = result.get("caps") or {}
    batch_caps = result.get("batch_caps") or {}
    used = result.get("used") or {}
    lines = [
        f"批次：{result.get('batch_id')}（{result.get('status_label') or result.get('status')}）",
        f"动作：{result.get('action')}；退出码：{result.get('exit_code')}",
        f"输出根目录：{result.get('output_root')}",
        f"整批上限：调用 {batch_caps.get('max_calls') or '不限'} 次，"
        f"token {batch_caps.get('max_tokens') or '不限'}；"
        f"已用调用 {used.get('calls', 0)} 次，"
        f"token {used.get('tokens', 0)}",
        f"单本上限：调用 {caps.get('max_calls') or '不限'} 次，"
        f"token {caps.get('max_tokens') or '不限'}",
        f"书籍：共 {counts.get('total', 0)}（已完成 {counts.get('completed', 0)}，"
        f"失败 {counts.get('failed', 0)}，需人工 {counts.get('needs_human', 0)}，"
        f"等待 {counts.get('pending', 0)}，执行中 {counts.get('running', 0)}）",
    ]
    if result.get("missing_review_segments"):
        lines.append(
            f"待审校段落：{result.get('missing_review_segments')}；"
            f"{result.get('review_hint') or ''}")
    if result.get("stop_reason"):
        lines.append(f"停止原因：{result.get('stop_reason')}")
    for item in result.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        label = item.get("status_label") or item.get("status") or ""
        lines.append(f"[{label}] {item.get('path')}")
        if item.get("job_id"):
            lines.append(f"  任务：{item.get('job_id')}")
        if item.get("export_output_dir") or item.get("output_dir"):
            lines.append(f"  输出：{item.get('export_output_dir') or item.get('output_dir')}")
        error = item.get("error")
        if isinstance(error, Mapping) and error.get("message"):
            lines.append(f"  原因：{error.get('message')}")
        if item.get("missing_review_segments"):
            lines.append(
                f"  待审校段落：{item.get('missing_review_segments')}；"
                f"{item.get('review_hint') or ''}")
        if item.get("note"):
            lines.append(f"  说明：{item.get('note')}")
    return "\n".join(lines)
