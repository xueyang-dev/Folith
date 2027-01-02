"""Registration table for CLI commands implemented outside entry/schema.

Each registered module exposes ``COMMAND`` (summary, arguments and result
schema), ``dispatch(ns, json_mode, events)`` and optionally
``add_arguments(child)`` for command-specific parser options.  Adding a command
needs its module plus one entry in :data:`COMMAND_MODULES`; ``entry`` and
``schema`` read this table instead of carrying another branch.

A module extending an existing command may provide only ``add_arguments`` and
``dispatch``; its command metadata stays at the existing schema position.
"""
from __future__ import annotations

from importlib import import_module
from typing import Any, Dict

#: One line per command: subcommand name -> import path (or module object).
COMMAND_MODULES: Dict[str, Any] = {
    "init": "folith.cli.init_command",
    "formats": "folith.cli.formats_command",
    "glossary": "folith.cli.asset_commands",
    "tm": "folith.cli.asset_commands",
    "style": "folith.cli.asset_commands",
    "projects": "folith.cli.project_admin",
    "batch": "folith.cli.batch_command",
    "mcp": "folith.cli.mcp_command",
}


def _load_commands() -> Dict[str, Any]:
    return {
        name: (import_module(target) if isinstance(target, str) else target)
        for name, target in COMMAND_MODULES.items()
    }


REGISTERED_COMMANDS: Dict[str, Any] = _load_commands()


def command_schemas() -> Dict[str, Dict[str, Any]]:
    return {
        name: module.COMMAND
        for name, module in REGISTERED_COMMANDS.items()
        if isinstance(getattr(module, "COMMAND", None), dict)
    }


def add_arguments(name: str, child: Any) -> None:
    module = REGISTERED_COMMANDS.get(name)
    add = getattr(module, "add_arguments", None)
    if callable(add):
        add(child)


def dispatch(name: str, ns: Any, json_mode: bool,
             events: Any = None) -> int:
    return int(REGISTERED_COMMANDS[name].dispatch(ns, json_mode, events))
