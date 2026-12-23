"""Read-only batch planning for folders or explicit file lists.

``folith batch plan`` previews one task per unique content file, reusing the
single-file dry-run plan (``cli_run._plan``) and task-reuse decision
(``cli_reuse.evaluate_run``).  It never sends a request and never writes the
data directory or the output tree.
"""
from __future__ import annotations

import hashlib
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from folith.application import cli_reuse, cli_run
from folith.application.cli_run import CliCommandError
from folith.application.inspection import pin_data_dir
from folith.application.job_config import DEFAULT_TARGET_LANG
from folith.application.settings import SettingsSources
from folith.command_line import schema_command

_ERROR_HINT = "用 folith schema batch --json 查看命令用法。"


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
    effective_source = source_value or source_languages.detect_from_bytes(path.name, data)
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
