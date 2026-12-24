"""Locate the Folith program for the copied MCP client configuration.

The settings page must not branch on the operating system itself.  This desktop
helper owns the platform paths: frozen builds point at their own executable
(``bin/folith.exe`` on Windows, the bundle binary on macOS), while source runs
use the running interpreter with the repository entry script so the copied
configuration still launches without depending on PATH.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional, Sequence


def _absolute(path: Any) -> Path:
    value = Path(str(path)).expanduser()
    try:
        return value.resolve(strict=False)
    except (OSError, RuntimeError):
        return value.absolute()


def _source_root() -> Optional[Path]:
    try:
        from folith.desktop import paths as desktop_paths  # noqa: PLC0415

        return desktop_paths.repo_root()
    except Exception:  # noqa: BLE001 - a missing source root only affects previews
        return None


def _is_windows(platform: str) -> bool:
    return str(platform or "").lower() in {"win32", "nt", "windows"}


def _is_macos(platform: str) -> bool:
    return str(platform or "").lower() in {"darwin", "macos"}


def program_invocation(*, platform: Optional[str] = None,
                       frozen: Optional[bool] = None,
                       executable: Any = None,
                       app_path: Any = None) -> tuple[str, list[str]]:
    """Return the full program path and arguments that launch ``folith mcp serve``."""
    active = str(platform or sys.platform)
    is_frozen = bool(getattr(sys, "frozen", False) if frozen is None else frozen)
    if app_path:
        is_frozen = True
    exe = Path(str(executable if executable is not None else sys.executable)).expanduser()
    if not exe.is_absolute():
        exe = exe.absolute()
    if not is_frozen:
        root = _source_root()
        if root is not None:
            client = root / "qt_client.py"
            if client.is_file():
                return str(exe), [str(client), "mcp", "serve"]
        return str(exe), ["-m", "folith.cli", "mcp", "serve"]
    resolved = _absolute(exe)
    if _is_windows(active):
        if resolved.name.lower() == "folith.exe" and resolved.parent.name.lower() == "bin":
            return str(resolved), ["mcp", "serve"]
        if resolved.name.lower() == "folith.exe" and resolved.parent.name.lower() == "_internal":
            return str(resolved.parent.parent / "bin" / "folith.exe"), ["mcp", "serve"]
        return str(resolved.parent / "bin" / "folith.exe"), ["mcp", "serve"]
    if _is_macos(active):
        from folith.desktop import terminal_command  # noqa: PLC0415

        bundle = terminal_command.macos_app_bundle(
            executable=resolved, frozen=True, app_path=app_path)
        if bundle is not None:
            target = terminal_command._macos_bundle_executable(bundle, resolved)
            return str(target), ["mcp", "serve"]
    return str(resolved), ["mcp", "serve"]


def config_payload(command: str, args: Sequence[str]) -> dict[str, Any]:
    """The MCP client configuration fragment (shared by all three clients)."""
    return {
        "mcpServers": {
            "folith": {
                "command": str(command),
                "args": [str(item) for item in args],
            },
        },
    }


def config_text(command: str, args: Sequence[str]) -> str:
    return json.dumps(config_payload(command, args), ensure_ascii=False, indent=2)


def is_transient_location(*, platform: Optional[str] = None,
                          frozen: Optional[bool] = None,
                          executable: Any = None,
                          app_path: Any = None,
                          home: Any = None) -> bool:
    """True when a packaged macOS app still runs outside Applications."""
    active = str(platform or sys.platform)
    if not _is_macos(active):
        return False
    is_frozen = bool(getattr(sys, "frozen", False) if frozen is None else frozen)
    if app_path:
        is_frozen = True
    if not is_frozen:
        return False
    from folith.desktop import terminal_command  # noqa: PLC0415

    exe = Path(str(executable if executable is not None else sys.executable)).expanduser()
    bundle = terminal_command.macos_app_bundle(
        executable=exe, frozen=True, app_path=app_path)
    if bundle is None:
        return False
    return terminal_command.macos_install_location_state(bundle, home=home) == "transient"
