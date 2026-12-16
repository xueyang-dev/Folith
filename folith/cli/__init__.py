"""Folith command-line interface (read-only base contract, schema_version 1).

The CLI only calls ``folith.application``; it never imports ``core`` or Qt
directly.  Subcommand names are matched before the desktop entry parses argv.
"""
from folith.cli.entry import (
    CLI_COMMAND_NAMES,
    IMPLEMENTED_COMMANDS,
    RESERVED_COMMANDS,
    build_parser,
    is_cli_invocation,
    main,
)

__all__ = [
    "CLI_COMMAND_NAMES",
    "IMPLEMENTED_COMMANDS",
    "RESERVED_COMMANDS",
    "build_parser",
    "is_cli_invocation",
    "main",
]
