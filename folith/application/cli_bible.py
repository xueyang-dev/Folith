"""CLI adapter for read-only Book Bible ripple preview and confirmed apply (#944 §5).

The command never reimplements ripple, protection or commit rules:

* ``preview`` calls the #1137 read-only preview wrapper and prints its
  ``applicable/protected/exception/changed/needs_review/already_ok`` buckets
  with each row's reason;
* ``apply`` without ``--confirm`` only renders that preview (exit non-zero,
  no task write); with ``--confirm`` it passes the preview to the #1139 typed
  operation ``operations.apply_book_bible_ripple`` so model actors, whole-book
  preview confirmation, item-by-item protection conflicts and the single
  transaction save remain owned by the existing application/engine layers.

No task state is written by this module, no model is called, and no new
persisted field is introduced.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence

from folith.application import operations as _operations
from folith.application.cli_review import _state_or_raise
from folith.application.inspection import pin_data_dir
from folith.cli.schema import SCHEMA_VERSION
from folith.command_line import format_cli, schema_command

CATEGORY_NAMES = (
    "applicable", "protected", "exception", "changed", "needs_review",
    "already_ok",
)
CATEGORY_LABELS = {
    "applicable": "可应用",
    "protected": "受保护",
    "exception": "名称/规则例外",
    "changed": "译文已变化",
    "needs_review": "待人工复核",
    "already_ok": "已符合",
}
CONFIRM_EXIT_CODE = 3
CONFIRM_MESSAGE = ("apply 需要显式 --confirm 才会写入任务；"
                   "当前仅返回只读预览，未改动任务状态。")


def _fail(code: str, message: str, *, hint: str = "",
          next_command: str = "", exit_code: Optional[int] = None
          ) -> Any:
    from folith.application.cli_run import CliCommandError

    return CliCommandError(code, message, hint=hint,
                           next_command=next_command, exit_code=exit_code)


def _read_json_arg(value: Any, label: str, *, data_dir: Path) -> Any:
    """Read one JSON option from a file, literal JSON, or ``-`` stdin."""
    if value is None:
        return None
    raw = str(value).strip()
    recovery = schema_command("bible", data_dir)
    if not raw:
        raise _fail(
            "invalid_arguments", f"--{label} 不能为空。",
            hint=f"用 --{label} 指定 JSON 文件，或直接传 JSON 对象/数组。",
            next_command=recovery)
    if raw == "-":
        try:
            text = sys.stdin.read()
        except OSError as exc:
            raise _fail(
                "invalid_arguments", f"无法读取标准输入：{exc}",
                hint="检查 stdin 是否可读，或改用 JSON 文件路径。",
                next_command=recovery) from exc
    elif raw[:1] in "[{":
        text = raw
    else:
        path = Path(raw).expanduser()
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise _fail(
                "invalid_arguments",
                f"无法读取 --{label} 文件：{path}（{type(exc).__name__}）",
                hint="检查路径是否存在且为 UTF-8 JSON 文件。",
                next_command=recovery) from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise _fail(
            "invalid_arguments", f"--{label} 不是有效 JSON：{exc}",
            hint="提供单个 JSON 对象/数组（规则、出现记录、发现项或预览）。",
            next_command=recovery) from exc


def _parsed_options(ns: Any, data_dir: Path) -> Dict[str, Any]:
    """Resolve optional JSON inputs once for preview/apply."""
    fields = (
        ("rule_input", "rule-input"),
        ("old_rules", "old-rules"),
        ("new_rules", "new-rules"),
        ("occurrences", "occurrences"),
        ("findings", "findings"),
    )
    kwargs: Dict[str, Any] = {}
    for attr, label in fields:
        value = getattr(ns, attr, None)
        if value is not None:
            kwargs[attr] = _read_json_arg(value, label, data_dir=data_dir)
    return kwargs


def _parse_selected(value: Any, data_dir: Path) -> Optional[list[Any]]:
    if value is None:
        return None
    raw_items: list[str] = []
    if isinstance(value, str):
        raw_items = [part.strip() for part in value.split(",")]
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        for item in value:
            raw_items.extend(
                part.strip() for part in str(item).split(",")
                if part.strip())
    else:
        raw_items = [str(value).strip()]
    selected: list[Any] = []
    for item in raw_items:
        if not item:
            continue
        try:
            selected.append(int(item))
        except ValueError:
            selected.append(item)
    if not raw_items or any(not item for item in raw_items):
        raise _fail(
            "invalid_arguments", "--segments/--select 需要逗号分隔的段落下标或 UID。",
            hint="例如 --segments 0,2 或 --segments seg-7。",
            next_command=schema_command("bible", data_dir))
    return selected


def _display_preview(job_id: str, state: Mapping[str, Any],
                     kwargs: Mapping[str, Any]) -> Dict[str, Any]:
    """#1137 read-only preview projection with rich per-row classification."""
    from folith.application import workspace  # noqa: PLC0415

    return workspace.preview_book_bible_ripple(
        job_id, state=dict(state), **dict(kwargs))


def _apply_preview(job_id: str, state: Mapping[str, Any],
                   kwargs: Mapping[str, Any]) -> Dict[str, Any]:
    """#1139 apply-compatible preview envelope (fingerprints + occurrences)."""
    from folith.application import workspace  # noqa: PLC0415

    supported = {key: value for key, value in kwargs.items()
                 if key in {"rule_input", "old_rules", "new_rules",
                            "occurrences"}}
    if "findings" not in kwargs:
        return workspace.preview_book_bible_ripple_changes(
            job_id, **supported)
    from folith.engine import book_bible_commit  # noqa: PLC0415

    return book_bible_commit.preview_ripple_changes(
        job_id, state=dict(state), findings=kwargs.get("findings"),
        **supported)


def _categories_from(data: Mapping[str, Any]) -> Dict[str, list[Dict[str, Any]]]:
    """Normalize a workspace preview or commit-preview object's categories."""
    raw_categories = data.get("categories")
    categories: Dict[str, list[Dict[str, Any]]] = {}
    for name in CATEGORY_NAMES:
        rows = None
        if isinstance(raw_categories, Mapping) and name in raw_categories:
            rows = raw_categories.get(name)
        if rows is None and name in data:
            rows = data.get(name)
        if rows is None and name == "applicable":
            rows = data.get("rows")
        output: list[Dict[str, Any]] = []
        for item in rows or ():
            if not isinstance(item, Mapping):
                continue
            row = dict(item)
            row.setdefault("category", name)
            row.setdefault("segment_uid", str(row.get("segment_uid")
                                               or row.get("uid") or ""))
            row.setdefault("reason", str(row.get("reason") or ""))
            row.setdefault("detail", str(row.get("detail") or ""))
            output.append(row)
        categories[name] = output
    return categories


def _rows_from(data: Mapping[str, Any],
               categories: Mapping[str, Sequence[Mapping[str, Any]]]
               ) -> list[Dict[str, Any]]:
    raw_rows = data.get("rows")
    if raw_rows is None:
        raw_rows = data.get("applicable")
    rows: list[Dict[str, Any]] = []
    if isinstance(raw_rows, Sequence) and not isinstance(raw_rows, (str, bytes)):
        for item in raw_rows:
            if not isinstance(item, Mapping):
                continue
            row = dict(item)
            row.setdefault("category", "applicable")
            row.setdefault("segment_uid", str(row.get("segment_uid")
                                               or row.get("uid") or ""))
            row.setdefault("reason", str(row.get("reason") or ""))
            row.setdefault("detail", str(row.get("detail") or ""))
            rows.append(row)
    if not rows:
        for name in CATEGORY_NAMES:
            for item in categories.get(name) or ():
                rows.append(dict(item))
    return rows


def _tier_for(preview: Mapping[str, Any], rows: Sequence[Mapping[str, Any]],
              state: Mapping[str, Any]) -> str:
    explicit = str(preview.get("tier") or preview.get("impact") or "").strip()
    if explicit in {"segment", "chapter", "book"}:
        return explicit
    try:
        from folith import book_bible_guard as _guard  # noqa: PLC0415
        return _guard.assess_impact(
            list(rows), state=state,
            document_profile=state.get("document_profile") or None).tier
    except Exception:  # noqa: BLE001 - classification display never fails
        return "segment"


def _preview_result(*, action: str, job_id: str, data_dir: Path,
                    state: Mapping[str, Any], preview: Mapping[str, Any],
                    display: Optional[Mapping[str, Any]] = None,
                    status: str = "preview") -> Dict[str, Any]:
    source = display if isinstance(display, Mapping) else preview
    categories = _categories_from(source)
    # The authoritative apply-compatible envelope is always kept nested so a
    # saved preview output can drive ``bible apply --preview ... --confirm``.
    raw_preview = dict(preview)
    for name in CATEGORY_NAMES:
        if name not in raw_preview and name != "applicable":
            raw_preview[name] = list(categories[name])
    rows = _rows_from(source, categories)
    if not rows:
        rows = _rows_from(preview, categories)
    tier = _tier_for(preview, rows, state)
    result: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "command": "bible",
        "data_dir": str(data_dir),
        "action": action,
        "job_id": job_id,
        "status": status,
        "preview_id": str(preview.get("preview_id")
                          or source.get("preview_id") or ""),
        "tier": tier,
        "read_only": action == "preview",
        "saved": False,
        "confirmation_required": False,
        "exit_code": 0,
        "applicable": categories["applicable"],
        "protected": categories["protected"],
        "exception": categories["exception"],
        "changed": categories["changed"],
        "needs_review": categories["needs_review"],
        "already_ok": categories["already_ok"],
        "categories": categories,
        "rows": rows,
        "diffs": list(source.get("diffs") or preview.get("diffs") or []),
        "counts": {name: len(categories[name]) for name in CATEGORY_NAMES},
        "finding_ids": list(source.get("finding_ids")
                            or preview.get("finding_ids") or []),
        "rules_fingerprint": str(preview.get("rules_fingerprint")
                                 or source.get("rules_fingerprint") or ""),
        "evidence_fingerprint": str(preview.get("evidence_fingerprint")
                                    or source.get("evidence_fingerprint") or ""),
        "approval_fingerprint": str(preview.get("approval_fingerprint")
                                    or source.get("approval_fingerprint") or ""),
        "old_rules_fingerprint": str(preview.get("old_rules_fingerprint")
                                     or source.get("old_rules_fingerprint") or ""),
        "new_rules_fingerprint": str(preview.get("new_rules_fingerprint")
                                     or source.get("new_rules_fingerprint") or ""),
        "baselines": dict(preview.get("baselines") or {}),
        "preview": raw_preview,
        "applied": [],
        "skipped": [],
        "changed_indexes": [],
        "operation_id": "",
        "decision_log_ids": [],
        "warnings": [],
    }
    return result


def _compat_workspace_preview(
        preview: Dict[str, Any], state: Mapping[str, Any]) -> Dict[str, Any]:
    """Make a #1137 workspace preview envelope apply-compatible.

    ``workspace.preview_book_bible_ripple(...).to_dict()`` carries the rich
    categories but not the coordinator-only rule/approval fingerprints or
    top-level occurrences.  When the preview's own fingerprints still match
    the live task, mirror the canonical commit fingerprints and occurrences so
    the existing freshness checks stay strict (a changed rule/approval still
    mismatches and is rejected by the coordinator).
    """
    if "current_rules_fingerprint" in preview and "occurrences" in preview:
        return preview
    try:
        from folith import book_bible as _bible  # noqa: PLC0415
        from folith import book_bible_ripple as _ripple  # noqa: PLC0415
        from folith.engine import book_bible_commit as _commit  # noqa: PLC0415

        current_fp = _commit._rule_set_fingerprint(
            _commit._state_rule_set(state))
        preview_rules = str(preview.get("rules_fingerprint")
                            or preview.get("rule_fingerprint") or "")
        if "current_rules_fingerprint" not in preview \
                and preview_rules == str(current_fp):
            preview["current_rules_fingerprint"] = current_fp
        approval = preview.get("approval_fingerprint")
        if approval is not None:
            live_approval_fp = _ripple._approval_fingerprint_value(
                _bible.approval_snapshot(state))
            if str(approval) == live_approval_fp:
                preview["approval_fingerprint"] = _commit._approval_fingerprint(
                    state.get("book_bible_approval"))
            elif not live_approval_fp:
                preview["approval_fingerprint"] = ""
        if "occurrences" not in preview:
            occurrences: list[Dict[str, Any]] = []
            for row in preview.get("rows") or ():
                if not isinstance(row, Mapping):
                    continue
                for item in row.get("occurrences") or ():
                    if isinstance(item, Mapping):
                        occurrences.append(dict(item))
            if occurrences:
                preview["occurrences"] = occurrences
    except Exception:  # noqa: BLE001 - normalization is best effort only
        pass
    return preview


def _resolve_preview_file(job_id: str, data_dir: Path, preview_arg: Any,
                          state: Mapping[str, Any]) -> Mapping[str, Any]:
    loaded = _read_json_arg(preview_arg, "preview", data_dir=data_dir)
    if not isinstance(loaded, Mapping):
        raise _fail(
            "invalid_arguments", "预览文件必须是 JSON 对象。",
            hint="使用 folith bible preview JOB --json 的输出，或有效的预览对象。",
            next_command=schema_command("bible", data_dir))
    # Our own preview/apply output wraps the apply-compatible commit preview
    # under ``preview``; accept it directly so the two CLI steps compose.
    nested = loaded.get("preview")
    if isinstance(nested, Mapping) and (
            "rows" in nested or "applicable" in nested
            or "preview_id" in nested or "categories" in nested):
        preview = dict(nested)
        if "preview_id" not in preview and loaded.get("preview_id"):
            preview["preview_id"] = loaded.get("preview_id")
        if "tier" not in preview and loaded.get("tier"):
            preview["tier"] = loaded.get("tier")
        return _compat_workspace_preview(preview, state)
    return _compat_workspace_preview(dict(loaded), state)


def _error_from_operation(exc: Exception, *, job_id: str,
                          data_dir: Path) -> Any:
    message = str(exc) or type(exc).__name__
    recovery = format_cli("bible", "preview", job_id, "--json",
                          data_dir=data_dir)
    lowered = message.casefold()
    if "模型" in message or "model" in lowered:
        return _fail(
            "invalid_operation", message,
            hint="模型 actor 不得提交正文、批准开工或冻结交付；请用人工 --actor 并显式 --confirm。",
            next_command=schema_command("bible", data_dir), exit_code=2)
    if "任务仍在执行" in message or "后台处理" in message or "正在运行" in message:
        return _fail(
            "job_busy", message,
            hint="等待当前任务运行结束后再应用；预览保持只读可用。",
            next_command=format_cli("status", job_id, "--json",
                                    data_dir=data_dir), exit_code=1)
    if "确认" in message or "confirm" in lowered:
        return _fail(
            "invalid_operation", message,
            hint="预览在提交前可能失效；重新运行 folith bible preview 并用 --confirm 提交。",
            next_command=recovery, exit_code=2)
    return _fail(
        "invalid_operation", message,
        hint="预览或任务状态已变化；请重新运行 preview 后再确认提交。",
        next_command=recovery, exit_code=2)


def bible_command(ns: Any, data_dir: Path) -> Dict[str, Any]:
    """Dispatch ``folith bible preview|apply`` to the shared application APIs."""
    resolved = pin_data_dir(data_dir)
    action = str(getattr(ns, "action", "") or "").strip().lower()
    job_id = str(getattr(ns, "job", "") or "").strip()
    if action not in {"preview", "apply"}:
        raise _fail(
            "invalid_arguments", "bible 只支持 preview 或 apply。",
            hint="用法：folith bible preview JOB --json 或 folith bible apply JOB --confirm --json。",
            next_command=schema_command("bible", resolved))
    if not job_id:
        raise _fail(
            "invalid_arguments", "bible 缺少任务 ID。",
            hint="传入 JOB：folith bible preview <job> --json。",
            next_command=schema_command("bible", resolved))
    job_id, state = _state_or_raise(job_id, resolved)
    options = _parsed_options(ns, resolved)
    selected = _parse_selected(getattr(ns, "selected", None), resolved)
    actor = str(getattr(ns, "actor", None) or "user").strip() or "user"
    confirmed = bool(getattr(ns, "confirm", False))
    preview_arg = getattr(ns, "preview", None)

    if action == "preview":
        display = _display_preview(job_id, state, options)
        try:
            apply_preview = _apply_preview(job_id, state, options)
        except Exception:  # noqa: BLE001 - display preview remains authoritative
            apply_preview = dict(display)
        return _preview_result(
            action="preview", job_id=job_id, data_dir=resolved, state=state,
            preview=apply_preview, display=display, status="preview")

    if not confirmed:
        if preview_arg is not None:
            preview = _resolve_preview_file(
                job_id, resolved, preview_arg, state)
            result = _preview_result(
                action="apply", job_id=job_id, data_dir=resolved,
                state=state, preview=preview, display=preview,
                status="confirmation_required")
        else:
            display = _display_preview(job_id, state, options)
            try:
                apply_preview = _apply_preview(job_id, state, options)
            except Exception:  # noqa: BLE001 - preview-only path
                apply_preview = dict(display)
            result = _preview_result(
                action="apply", job_id=job_id, data_dir=resolved,
                state=state, preview=apply_preview, display=display,
                status="confirmation_required")
        result.update({
            "read_only": True,
            "saved": False,
            "confirmation_required": True,
            "confirm_required": True,
            "needs_human": True,
            "reason": "confirmation_required",
            "message": CONFIRM_MESSAGE,
            "hint": "确认预览无误后重新执行 folith bible apply <job> --confirm（可配合 --preview 文件）。",
            "exit_code": CONFIRM_EXIT_CODE,
        })
        return result

    # Confirmed apply: reject model actors before any task-state work; human
    # confirmation is forwarded to the typed dangerous operation so whole-book
    # preview confirmation and per-item protection checks stay in the guard.
    from folith import book_bible_guard as _guard  # noqa: PLC0415

    if _guard.is_model_actor(actor):
        raise _fail(
            "invalid_operation", "模型 actor 不得提交正文、批准开工或冻结交付。",
            hint="请使用人工 actor（默认 user）并显式带 --confirm。",
            next_command=schema_command("bible", resolved), exit_code=2)
    if preview_arg is not None:
        preview = _resolve_preview_file(job_id, resolved, preview_arg, state)
        display = _preview_result(
            action="apply", job_id=job_id, data_dir=resolved, state=state,
            preview=preview, display=preview, status="preview")
    else:
        preview = _apply_preview(job_id, state, options)
        display = _preview_result(
            action="apply", job_id=job_id, data_dir=resolved, state=state,
            preview=preview, display=preview, status="preview")
    try:
        commit_result = _operations.apply_book_bible_ripple(
            job_id, preview, selected, actor=actor, confirmed=True,
            source=_operations.SOURCE_CLI)
    except Exception as exc:  # noqa: BLE001 - mapped to stable CLI errors
        raise _error_from_operation(
            exc, job_id=job_id, data_dir=resolved) from exc
    status = str(commit_result.get("status") or "applied")
    result = dict(display)
    result.update(dict(commit_result))
    result.update({
        "schema_version": SCHEMA_VERSION,
        "command": "bible",
        "data_dir": str(resolved),
        "action": "apply",
        "job_id": job_id,
        "status": status,
        "actor": actor,
        "confirmed": True,
        "read_only": False,
        "confirmation_required": False,
        "confirm_required": False,
        "needs_human": False,
        "exit_code": 0,
        "preview_id": str(commit_result.get("preview_id")
                          or display.get("preview_id") or ""),
        "preview": dict(preview),
        "applied": list(commit_result.get("applied") or []),
        "skipped": list(commit_result.get("skipped") or []),
        "changed_indexes": list(commit_result.get("changed_indexes") or []),
        "warnings": list(commit_result.get("warnings") or []),
        "operation_id": str(commit_result.get("operation_id") or ""),
        "decision_log_ids": list(commit_result.get("decision_log_ids") or []),
    })
    if "tier" not in commit_result or not commit_result.get("tier"):
        result["tier"] = display.get("tier") or "segment"
    if "settings_changed" in commit_result:
        result["settings_changed"] = bool(commit_result.get("settings_changed"))
    return result


def _format_category_item(item: Mapping[str, Any]) -> str:
    uid = str(item.get("segment_uid") or item.get("uid") or "?")
    index = item.get("segment_index")
    where = uid if index is None else f"{uid}#{index}"
    old = str(item.get("old_decision") or item.get("before") or "")
    new = str(item.get("new_decision") or item.get("after") or "")
    reason = str(item.get("reason") or "")
    detail = str(item.get("detail") or "")
    transition = f"{old} → {new}" if (old or new) else ""
    suffix = " · ".join(part for part in (reason, detail) if part)
    return f"  [{item.get('category') or '?'}] {where}" + (
        f" {transition}" if transition else "") + (
        f" — {suffix}" if suffix else "")


def render_bible(result: Mapping[str, Any]) -> str:
    """Human-readable rendering for ``bible preview`` and ``bible apply``."""
    action = str(result.get("action") or "")
    lines = [
        f"任务：{result.get('job_id')}",
        f"动作：{action}（{'只读预览' if result.get('read_only') else '显式确认应用'}）",
        f"预览 ID：{result.get('preview_id') or '-'}",
        f"影响面：{result.get('tier') or 'segment'}",
    ]
    categories = result.get("categories") or {}
    counts = result.get("counts") or {}
    lines.append("分类：" + " / ".join(
        f"{name}={counts.get(name, len(categories.get(name) or []))}"
        for name in CATEGORY_NAMES))
    for name in CATEGORY_NAMES:
        rows = categories.get(name) or []
        if rows:
            lines.append(f"{name}（{CATEGORY_LABELS.get(name, name)}）：")
            lines.extend(_format_category_item(item) for item in rows
                         if isinstance(item, Mapping))
    if action == "apply":
        lines.append(f"结果：{result.get('status')}（已保存：{'是' if result.get('saved') else '否'}）")
        applied = result.get("applied") or []
        skipped = result.get("skipped") or []
        lines.append(f"已应用：{len(applied)}；已跳过：{len(skipped)}")
        for row in applied:
            lines.append(
                f"  [applied] {row.get('segment_uid') or row.get('uid') or '?'}"
                f" — {row.get('before') or ''} → {row.get('after') or ''}")
        for row in skipped:
            reason = str(row.get("reason") or "")
            detail = str(row.get("detail") or "")
            lines.append(
                f"  [skipped] {row.get('segment_uid') or row.get('uid') or '?'}"
                f" — {reason}" + (f"（{detail}）" if detail else ""))
    if result.get("confirmation_required"):
        lines.append(str(result.get("message") or CONFIRM_MESSAGE))
        if result.get("hint"):
            lines.append(f"提示：{result.get('hint')}")
    for warning in result.get("warnings") or []:
        lines.append(f"警告：{warning}")
    return "\n".join(lines)


def stderr_hint(result: Mapping[str, Any]) -> str:
    """One stderr guidance line for the non-zero confirmation-required path."""
    if not result.get("confirmation_required"):
        return ""
    return ("warning[confirmation_required]: `folith bible apply` 需要 --confirm "
            "（人工确认）才会写入；当前只显示只读预览，未改动任务。 "
            "Use --confirm to write.")


__all__ = [
    "CATEGORY_LABELS", "CATEGORY_NAMES", "CONFIRM_EXIT_CODE",
    "bible_command", "render_bible", "stderr_hint",
]
