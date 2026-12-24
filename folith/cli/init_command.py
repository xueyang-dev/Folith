"""``folith init`` command routing and human output (kept out of entry.py).

The command exists so a CLI-only install can create the default (or explicit)
data directory from help without hand-running ``mkdir``.  It preserves the
existing strict explicit-directory semantics: a bad explicit path never falls
back to the default library.
"""
from __future__ import annotations

import argparse
from typing import Any, Dict, Optional

COMMAND = {
    "summary": "初始化数据目录（默认目录或 --data-dir）；已存在时保留已有连接和任务，不覆盖文件",
    "arguments": [
        {"name": "--json", "type": "boolean", "required": False,
         "description": "输出单个 JSON 对象（stdout）；日志走 stderr"},
        {"name": "--data-dir", "type": "string", "required": False,
         "description": "覆盖数据目录（必须已存在且可用，不会悄悄换目录）"},
        {"name": "--events", "type": "string", "required": False,
         "description": "按 JSON Lines 向 stderr 写入进度事件（仅支持 jsonl；固定类型：started / stage / progress / waiting_human / usage / warning / finished）；stdout 仍只有单个最终 JSON 对象"},
    ],
    "result_schema": {
        "type": "object",
        "required": ["schema_version", "command", "data_dir", "created"],
        "properties": {
            "schema_version": {"type": "integer", "const": 1},
            "command": {"type": "string", "const": "init"},
            "data_dir": {"type": ["string", "null"]},
            "created": {"type": "boolean"},
        },
    },
}

_REPAIR_HINT = (
    "若路径被同名文件占用、上级路径不是目录或权限不足，请移除冲突文件或修复权限后重试。"
    "CLI 不会悄悄改用其他目录。"
)


def data_dir_hint(*, explicit: bool) -> str:
    if explicit:
        return (
            "运行 folith init --data-dir <目录> --json 创建该显式目录，或修正 --data-dir 路径；"
            + _REPAIR_HINT)
    return "运行 folith init --json 创建默认数据目录后重试；" + _REPAIR_HINT


def render_init(result: Dict[str, Any]) -> str:
    status = ("初始化：已创建" if result.get("created") else
              "初始化：目录已存在（保留已有连接和任务，未改动任何文件）")
    return "\n".join([
        f"数据目录：{result.get('data_dir')}",
        status,
        "下一步：folith connections add --name <名称> --provider <提供商> "
        "--model <模型> --json",
    ])


def dispatch(ns: argparse.Namespace, json_mode: bool,
             events: Optional[Any] = None) -> int:
    from folith.cli import entry  # noqa: PLC0415 - reuse the single output contract
    from folith.application.init_data import initialize_data_dir  # noqa: PLC0415
    from folith.application.inspection import DataDirUnusableError  # noqa: PLC0415

    explicit = getattr(ns, "data_dir", None) is not None
    try:
        payload = initialize_data_dir(getattr(ns, "data_dir", None))
    except DataDirUnusableError as exc:
        if events is not None:
            events.error_code = "data_dir_unusable"
        return entry._emit_error(
            "data_dir_unusable", str(exc), json_mode=json_mode, command="init",
            hint=data_dir_hint(explicit=explicit),
            next_command=("folith init --data-dir <目录> --json" if explicit
                          else "folith init --json"))
    result = {"schema_version": entry.SCHEMA_VERSION, "command": "init", **payload}
    if json_mode:
        entry._write_json(result)
    else:
        entry._write_text(render_init(result))
    return 0
