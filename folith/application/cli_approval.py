"""CLI entry points for the typed Book Bible approval write operations (#944).

The CLI only parses files/arguments and delegates to
``folith.application.operations`` so permission tiers, model-actor rejection,
locking, validation and one-save semantics stay identical to every frontend.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from folith.application import operations as _operations
from folith.application.cli_run import CliCommandError
from folith.application.inspection import pin_data_dir
from folith.job_ids import require_job_id


def _read_json_file(path_value: Any, *, label: str) -> Any:
    raw_path = str(path_value or "").strip()
    if not raw_path:
        raise CliCommandError(
            "invalid_arguments", f"缺少 {label} 文件。",
            hint=f"用 --{label} 指定 JSON 文件。",
            next_command="folith schema approval --json")
    path = Path(raw_path).expanduser()
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise CliCommandError(
            "invalid_arguments", f"无法读取 {label} 文件：{path}（{type(exc).__name__}）",
            hint="检查路径与 UTF-8 编码。",
            next_command="folith schema approval --json") from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise CliCommandError(
            "invalid_arguments", f"{label} 不是有效 JSON：{exc}",
            hint="提交 --proposals 可为 JSON 数组、对象或 JSON Lines。",
            next_command="folith schema approval --json") from exc


def _read_proposal_file(path_value: Any) -> tuple[Any, Optional[Mapping[str, Any]]]:
    raw_path = str(path_value or "").strip()
    if not raw_path:
        raise CliCommandError(
            "invalid_arguments", "缺少 --proposals 提议文件。",
            hint="用 --proposals 指定 JSON 数组/对象或 JSON Lines 文件。",
            next_command="folith schema approval --json")
    path = Path(raw_path).expanduser()
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise CliCommandError(
            "invalid_arguments", f"无法读取提议文件：{path}（{type(exc).__name__}）",
            hint="确认文件存在且为 UTF-8。",
            next_command="folith schema approval --json") from exc
    try:
        value = json.loads(text)
    except ValueError:
        rows = []
        for line_number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise CliCommandError(
                    "invalid_arguments",
                    f"提议文件第 {line_number} 行不是有效 JSON：{exc}",
                    hint="每行写一个 JSON 对象，或整个文件写 JSON 数组。",
                    next_command="folith schema approval --json") from exc
            rows.append(item)
        if not rows:
            raise CliCommandError(
                "invalid_arguments", "提议文件为空。",
                hint="至少提交一条提议。",
                next_command="folith schema approval --json") from None
        return rows, None
    if isinstance(value, Mapping) and (
            "proposals" in value or "work_order" in value
            or "strict_terms" in value):
        return value.get("proposals"), dict(value)
    if isinstance(value, Mapping):
        return [value], None
    if isinstance(value, list):
        return value, None
    raise CliCommandError(
        "invalid_arguments", "提议文件必须是 JSON 对象/数组或 JSON Lines。",
        hint="每条提议需带 proposal_id、kind、source、target 等字段。",
        next_command="folith schema approval --json")


def _operation_error(exc: Exception) -> CliCommandError:
    return CliCommandError(
        "invalid_operation", str(exc),
        hint="检查 actor/确认参数与任务审批状态；批准和拒绝需要 --confirm。",
        next_command="folith schema approval --json", exit_code=2)


def approval_command(ns: Any, data_dir: Path) -> Dict[str, Any]:
    """Dispatch one ``folith approval`` action to the typed operations."""
    job_id = require_job_id(getattr(ns, "job", ""))
    resolved = pin_data_dir(data_dir)
    action = str(getattr(ns, "action", "") or "").strip().lower()
    actor = str(getattr(ns, "actor", None) or "user").strip()
    note = str(getattr(ns, "note", "") or "")
    try:
        if action == "submit":
            raw_proposals, payload = _read_proposal_file(
                getattr(ns, "proposals", None))
            strict_terms = None
            strict_path = str(getattr(ns, "strict_terms", "") or "").strip()
            if strict_path:
                strict_terms = _read_json_file(strict_path, label="strict-terms")
                if not isinstance(strict_terms, Mapping):
                    raise CliCommandError(
                        "invalid_arguments", "--strict-terms 必须是 JSON 对象。",
                        next_command="folith schema approval --json")
            if payload is not None and strict_terms:
                payload = dict(payload)
                payload["strict_terms"] = dict(strict_terms)
            result = _operations.submit_book_bible_approval(
                job_id, raw_proposals, payload=payload,
                strict_terms=strict_terms,
                order_id=str(getattr(ns, "order_id", "") or ""),
                version=getattr(ns, "version", None),
                expected_version=getattr(ns, "expected_version", None),
                proposal_hash=str(getattr(ns, "proposal_hash", "") or ""),
                source_signature=str(getattr(ns, "source_signature", "") or ""),
                actor=actor, confirmed=False,
                source=_operations.SOURCE_CLI, note=note)
        elif action in {"approve", "reject"}:
            function = (_operations.approve_book_bible_approval
                        if action == "approve"
                        else _operations.reject_book_bible_approval)
            result = function(
                job_id,
                order_id=str(getattr(ns, "order_id", "") or ""),
                expected_version=getattr(ns, "version", None),
                proposal_hash=str(getattr(ns, "proposal_hash", "") or ""),
                source_signature=str(getattr(ns, "source_signature", "") or ""),
                actor=actor, note=note,
                confirmed=bool(getattr(ns, "confirm", False)),
                source=_operations.SOURCE_CLI)
        else:  # pragma: no cover - argparse restricts choices
            raise CliCommandError(
                "invalid_arguments", f"未知审批操作：{action}",
                next_command="folith schema approval --json")
    except CliCommandError:
        raise
    except (_operations.OperationError, _operations.ConfirmationRequiredError,
            ValueError, RuntimeError) as exc:
        raise _operation_error(exc) from exc
    result["data_dir"] = str(resolved)
    return result
