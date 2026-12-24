"""``folith mcp serve`` routing: expose the existing stdio MCP server on the CLI.

The MCP protocol owns stdout once serve starts, so this command never prints a
CLI success result there.  Only missing/unknown subcommand errors use the
shared ``--json`` error object.  It reuses :func:`folith.mcp.server.main` (the
same entry as ``python -m folith.mcp``) and passes ``--data-dir`` through.
"""
from __future__ import annotations

import sys
from typing import Any, Optional

_USAGE = (
    "usage: folith mcp serve [--data-dir DIR]\n"
    "在 stdin/stdout 上启动 AI Agent 访问服务（MCP，stdio）：协议走 stdout，"
    "日志走 stderr；访问默认关闭，能做什么由设置决定。\n"
)

_EVENT_DESCRIPTION = (
    "按 JSON Lines 向 stderr 写入进度事件（固定类型：started / stage / progress / "
    "waiting_human / usage / warning / finished）；stdout 仍只有协议消息"
)

COMMAND = {
    "summary": "启动 AI Agent 访问服务（MCP，stdio）：folith mcp serve（访问默认关闭，能做什么由设置决定）",
    "arguments": [
        {"name": "ACTION", "type": "string", "required": True,
         "description": "serve：在 stdin/stdout 上启动 AI Agent 访问服务（MCP，stdio）"},
        {"name": "--json", "type": "boolean", "required": False,
         "description": "缺子命令/未知子命令时按统一 JSON 错误格式输出到 stdout；"
                        "进入 mcp serve 后 stdout 仍只输出 MCP 协议消息"},
        {"name": "--data-dir", "type": "string", "required": False,
         "description": "覆盖数据目录（与 CLI 解析同一目录；不会悄悄换目录）"},
        {"name": "--events", "type": "string", "required": False,
         "description": _EVENT_DESCRIPTION},
    ],
    "result_schema": {
        "type": "object",
        "description": "mcp serve 不输出 CLI 成功结果：stdout 逐行是 MCP JSON-RPC 消息；"
                       "缺子命令或未知子命令的 --json 错误按统一错误对象输出。",
    },
}


def add_arguments(child: Any) -> None:
    child.add_argument(
        "action", metavar="ACTION", nargs="?", default=None,
        help="serve：在 stdin/stdout 上启动 AI Agent 访问服务（MCP，stdio）（省略显示用法并返回 2）")


def dispatch(ns: Any, json_mode: bool,
             events: Optional[Any] = None) -> int:
    action = getattr(ns, "action", None)
    if action is None:
        return _usage_failure("缺少子命令：folith mcp 需要 serve", ns, json_mode, events)
    if str(action) != "serve":
        return _usage_failure(f"未知子命令：{action}", ns, json_mode, events)
    del json_mode, events  # protocol stdout only once serve starts
    from folith.mcp import server  # noqa: PLC0415 - lazy: CLI help stays light

    return int(server.main(["serve"], data_dir=getattr(ns, "data_dir", None)))


def _usage_failure(message: str, ns: Any, json_mode: bool,
                   events: Optional[Any]) -> int:
    if not json_mode:
        prefix = "" if message.startswith("缺少子命令") else f"folith: {message}\n"
        sys.stderr.write(prefix + _USAGE)
        sys.stderr.flush()
        return 2
    if events is not None:
        events.error_code = "invalid_arguments"
    from folith.cli import entry  # noqa: PLC0415 - reuse the single error contract
    from folith.command_line import schema_command  # noqa: PLC0415

    return entry._emit_error(
        "invalid_arguments", message, json_mode=True, command="mcp",
        exit_code=2, hint="用法：folith mcp serve [--data-dir DIR]",
        next_command=schema_command("mcp", getattr(ns, "data_dir", None)))
