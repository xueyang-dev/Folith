"""``folith formats`` command: list format read/write and structural capabilities."""
from __future__ import annotations

import argparse
from typing import Any, Dict, Optional

from folith.format_capabilities import format_capability_rows

_FORMAT_ROW_SCHEMA = {
    "type": "object",
    "required": [
        "id", "extensions", "can_read", "can_write", "export_format",
        "assets", "reports", "source_required", "fidelity_checked",
        "preserves", "partially_preserves", "does_not_preserve",
    ],
    "properties": {
        "id": {"type": "string"},
        "extensions": {"type": "array", "items": {"type": "string"}},
        "can_read": {"type": "boolean"},
        "can_write": {"type": "boolean"},
        "export_format": {"type": ["string", "null"]},
        "assets": {"type": "array", "items": {"type": "string"}},
        "reports": {"type": "array", "items": {"type": "string"}},
        "source_required": {"type": ["string", "null"]},
        "fidelity_checked": {"type": "boolean"},
        "preserves": {"type": "array", "items": {"type": "string"}},
        "partially_preserves": {"type": "array", "items": {"type": "string"}},
        "does_not_preserve": {"type": "array", "items": {"type": "string"}},
    },
}

COMMAND = {
    "summary": "列出每种格式的读写支持与结构保留能力（单一能力表，只读）",
    "arguments": [
        {"name": "--json", "type": "boolean", "required": False,
         "description": "输出单个 JSON 对象（stdout）；日志走 stderr"},
        {"name": "--data-dir", "type": "string", "required": False,
         "description": "覆盖数据目录（本命令不读写数据目录）"},
        {"name": "--events", "type": "string", "required": False,
         "description": "按 JSON Lines 向 stderr 写入进度事件（仅支持 jsonl；固定类型：started / stage / progress / waiting_human / usage / warning / finished）；stdout 仍只有单个最终 JSON 对象"},
    ],
    "result_schema": {
        "type": "object",
        "required": ["schema_version", "command", "formats"],
        "properties": {
            "schema_version": {"type": "integer", "const": 1},
            "command": {"type": "string", "const": "formats"},
            "formats": {"type": "array", "items": _FORMAT_ROW_SCHEMA},
        },
    },
}


def render_formats(result: Dict[str, Any]) -> str:
    lines = ["格式能力清单："]
    for row in result.get("formats") or []:
        rw = "".join([
            "R" if row.get("can_read") else "-",
            "W" if row.get("can_write") else "-",
        ])
        preserves = ",".join(row.get("preserves") or []) or "-"
        partial = ",".join(row.get("partially_preserves") or []) or "-"
        drops = ",".join(row.get("does_not_preserve") or []) or "-"
        lines.append(
            f"- {row['id']} [{rw}] 保留={preserves} 部分保留={partial} 不保留={drops}"
        )
    return "\n".join(lines)


def dispatch(ns: argparse.Namespace, json_mode: bool,
             events: Optional[Any] = None) -> int:
    _ = (ns, events)
    from folith.cli import entry  # noqa: PLC0415

    result = {
        "schema_version": entry.SCHEMA_VERSION,
        "command": "formats",
        "formats": format_capability_rows(),
    }
    if json_mode:
        entry._write_json(result)
    else:
        entry._write_text(render_formats(result))
    return 0
