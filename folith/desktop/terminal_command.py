# -*- coding: utf-8 -*-
"""Windows terminal command and per-user PATH management (#1096).

This module owns the small, testable boundary between the Folith desktop
installer and the user's terminal environment.  It is deliberately stdlib-only
so the frozen console executable (``bin\\folith.exe``) can import it without
loading Qt or the translation core.

Windows layout
--------------
* ``Folith.exe`` in the install root stays a windowed program.
* ``bin\\folith.exe`` is a console-subsystem launcher.  It starts the real
  console runtime ``_internal\\folith.exe`` in the same one-folder bundle and
  forwards arguments, inherited stdio and the exit code unchanged.
* ``bin`` (never the whole install root) is the single directory added to the
  per-user ``HKCU\\Environment\\Path`` value.  Installing and uninstalling go
  through :func:`install_terminal_path` / :func:`uninstall_terminal_path`, not
  through NSIS string surgery: long PATH values, ``%VAR%`` references and the
  original registry type (``REG_EXPAND_SZ`` vs ``REG_SZ``) must survive.

The public functions take an explicit ``backend`` and registry key names so
tests can use an in-memory fake or an isolated test key.  The default backend
only ever writes the per-user ``Environment\\Path`` value when called by the
installer/uninstaller.  No test in the repository writes the real user PATH.
"""
from __future__ import annotations

import argparse
import json
import ntpath
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

DEFAULT_PATH_KEY = r"Environment"
DEFAULT_PATH_VALUE = "Path"
DEFAULT_MARKER_KEY = r"Software\Folith\TerminalCommand"
DEFAULT_MARKER_VALUE = "PathEntry"

# winreg values; duplicated as plain ints so this module stays importable on
# macOS/Linux where winreg does not exist.
REG_SZ = 1
REG_EXPAND_SZ = 2

TERMINAL_PATH_COMMANDS = ("terminal-path", "terminal_path", "__terminal-path")


class TerminalPathError(RuntimeError):
    """The PATH change could not be written or verified; original state kept."""


def _is_windows(platform: Optional[str] = None) -> bool:
    if platform is not None:
        return str(platform).lower() in ("win", "windows", "nt", "win32")
    return os.name == "nt"


def _separator(platform: Optional[str] = None) -> str:
    return ";" if _is_windows(platform) else ":"


def clean_entry(entry: Any) -> str:
    """Return the literal entry we store: trimmed, surrounding quotes removed."""
    text = str(entry or "").strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1].strip()
    if not text:
        raise TerminalPathError("PATH entry must not be empty")
    if "\x00" in text or "\r" in text or "\n" in text:
        raise TerminalPathError("PATH entry contains a control character")
    return text


def _comparable(entry: str, platform: Optional[str] = None) -> str:
    """Comparison key only; never written back to the registry.

    Expands environment variables for comparison so an existing expanded entry
    and a new ``%LOCALAPPDATA%\\...`` entry are recognised as the same place,
    while the raw registry text stays untouched.
    """
    text = clean_entry(entry)
    if _is_windows(platform):
        text = text.replace("/", "\\")
        text = ntpath.expandvars(text)
        text = ntpath.normpath(text)
        while len(text) > 3 and text.endswith("\\"):
            text = text[:-1]
        return ntpath.normcase(text)
    text = os.path.expanduser(text)
    text = os.path.normpath(text)
    return text.rstrip("/") or "/"


def split_path(value: Any, *, platform: Optional[str] = None) -> List[str]:
    """Split a raw PATH value, preserving every entry (including empties)."""
    text = str(value or "")
    if not text:
        return []
    return text.split(_separator(platform))


def join_path(entries: Sequence[str], *, platform: Optional[str] = None) -> str:
    return _separator(platform).join(str(item) for item in entries)


def path_entries(value: Any, *, platform: Optional[str] = None) -> List[str]:
    """Non-empty entries in order."""
    return [item for item in split_path(value, platform=platform) if str(item).strip()]


def path_contains(value: Any, entry: str, *, platform: Optional[str] = None) -> bool:
    wanted = _comparable(entry, platform)
    return any(_comparable(item, platform) == wanted for item in path_entries(value, platform=platform))


def count_path_entries(value: Any, entry: str, *, platform: Optional[str] = None) -> int:
    wanted = _comparable(entry, platform)
    return sum(1 for item in path_entries(value, platform=platform)
               if _comparable(item, platform) == wanted)


def add_path_entry(value: Any, entry: str, *, platform: Optional[str] = None) -> str:
    """Append *entry* once.  Existing text (including %variables%) is untouched."""
    raw_entry = clean_entry(entry)
    text = str(value or "")
    if path_contains(text, raw_entry, platform=platform):
        return text
    if not text:
        return raw_entry
    sep = _separator(platform)
    if text.endswith(sep):
        # Keep the original trailing separator as an empty final entry so
        # uninstall can restore the exact original text ("a;" -> "a;bin;").
        return text + raw_entry + sep
    return text + sep + raw_entry


def remove_path_entry(value: Any, entry: str, *, platform: Optional[str] = None) -> str:
    """Remove only entries equal to *entry*; keep all other entries in order."""
    raw_entry = clean_entry(entry)
    wanted = _comparable(raw_entry, platform)
    parts = split_path(value, platform=platform)
    kept = [part for part in parts
            if not (str(part).strip() and _comparable(part, platform) == wanted)]
    return join_path(kept, platform=platform)


def removed_path_entries(value: Any, entry: str, *, platform: Optional[str] = None) -> List[str]:
    raw_entry = clean_entry(entry)
    wanted = _comparable(raw_entry, platform)
    return [part for part in path_entries(value, platform=platform)
            if _comparable(part, platform) == wanted]


def reg_type_name(reg_type: int) -> str:
    return {REG_SZ: "REG_SZ", REG_EXPAND_SZ: "REG_EXPAND_SZ"}.get(int(reg_type), str(int(reg_type)))


class RegistryBackend:
    """Tiny registry interface; see :class:`WindowsRegistryBackend`."""

    def read_value(self, key_path: str, value_name: str) -> Optional[Tuple[Any, int]]:
        raise NotImplementedError

    def write_value(self, key_path: str, value_name: str, value: Any, reg_type: int) -> None:
        raise NotImplementedError

    def delete_value(self, key_path: str, value_name: str) -> None:
        raise NotImplementedError

    def delete_key_if_empty(self, key_path: str) -> None:
        raise NotImplementedError


class WindowsRegistryBackend(RegistryBackend):
    """HKCU-only registry backend (the installer is per-user, never elevated)."""

    def __init__(self, root: Optional[Any] = None) -> None:
        import winreg  # noqa: PLC0415 - Windows-only import

        self._winreg = winreg
        self._root = winreg.HKEY_CURRENT_USER if root is None else root

    def read_value(self, key_path: str, value_name: str) -> Optional[Tuple[Any, int]]:
        winreg = self._winreg
        try:
            with winreg.OpenKey(self._root, key_path, 0, winreg.KEY_READ) as key:
                value, reg_type = winreg.QueryValueEx(key, value_name)
                return value, int(reg_type)
        except FileNotFoundError:
            return None

    def write_value(self, key_path: str, value_name: str, value: Any, reg_type: int) -> None:
        winreg = self._winreg
        with winreg.CreateKeyEx(self._root, key_path, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            # QueryValueEx returns REG_EXPAND_SZ raw (unexpanded); SetValueEx
            # writes the same type back, so %USERPROFILE% stays a reference.
            winreg.SetValueEx(key, value_name, 0, int(reg_type), str(value))

    def delete_value(self, key_path: str, value_name: str) -> None:
        winreg = self._winreg
        try:
            with winreg.OpenKey(self._root, key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, value_name)
        except FileNotFoundError:
            return
        except OSError:
            # Value already absent is the desired state.
            if self.read_value(key_path, value_name) is None:
                return
            raise

    def delete_key_if_empty(self, key_path: str) -> None:
        winreg = self._winreg
        try:
            winreg.DeleteKey(self._root, key_path)
        except OSError:
            pass


class MemoryRegistryBackend(RegistryBackend):
    """In-memory registry for unit tests; stores raw value and type exactly."""

    def __init__(self, initial: Optional[Dict[Tuple[str, str], Tuple[Any, int]]] = None) -> None:
        self.values: Dict[Tuple[str, str], Tuple[Any, int]] = dict(initial or {})
        self.writes: List[Tuple[str, str, Any, int]] = []

    def read_value(self, key_path: str, value_name: str) -> Optional[Tuple[Any, int]]:
        item = self.values.get((key_path, value_name))
        return (item[0], int(item[1])) if item is not None else None

    def write_value(self, key_path: str, value_name: str, value: Any, reg_type: int) -> None:
        self.values[(key_path, value_name)] = (str(value), int(reg_type))
        self.writes.append((key_path, value_name, str(value), int(reg_type)))

    def delete_value(self, key_path: str, value_name: str) -> None:
        self.values.pop((key_path, value_name), None)

    def delete_key_if_empty(self, key_path: str) -> None:
        for key in list(self.values):
            if key[0] == key_path:
                return


def _read_path(backend: RegistryBackend, path_key: str, value_name: str) -> Tuple[str, int, bool]:
    read = backend.read_value(path_key, value_name)
    if read is None:
        return "", REG_EXPAND_SZ, False
    value, reg_type = read
    if not isinstance(value, str):
        value = str(value or "")
    return value, int(reg_type), True


def _restore(backend: RegistryBackend, path_key: str, value_name: str, original: str,
             reg_type: int, existed: bool) -> None:
    try:
        if existed:
            backend.write_value(path_key, value_name, original, reg_type)
        else:
            backend.delete_value(path_key, value_name)
    except Exception:  # noqa: BLE001 - rollback is best effort; original error wins
        pass


def _verify_path(backend: RegistryBackend, path_key: str, value_name: str, expected: str,
                 reg_type: int, entry: str, *, require_exactly_one: bool,
                 platform: Optional[str] = None) -> None:
    read = backend.read_value(path_key, value_name)
    if read is None:
        raise TerminalPathError("PATH value disappeared while verifying the update")
    actual, actual_type = read
    if not isinstance(actual, str) or actual != expected:
        raise TerminalPathError("PATH read-back does not match the value just written")
    if int(actual_type) != int(reg_type):
        raise TerminalPathError(
            f"PATH registry type changed: expected {reg_type_name(reg_type)}, got {reg_type_name(int(actual_type))}")
    count = count_path_entries(actual, entry, platform=platform)
    if require_exactly_one and count != 1:
        raise TerminalPathError(f"PATH verification found {count} copies of the Folith command entry")
    if not require_exactly_one and count < 1:
        raise TerminalPathError("PATH verification did not find the Folith command entry")


def install_terminal_path(entry: str, *, backend: Optional[RegistryBackend] = None,
                          path_key: str = DEFAULT_PATH_KEY, value_name: str = DEFAULT_PATH_VALUE,
                          marker_key: str = DEFAULT_MARKER_KEY,
                          marker_value: str = DEFAULT_MARKER_VALUE,
                          platform: Optional[str] = None) -> Dict[str, Any]:
    """Add *entry* to the per-user PATH once, preserving type and other entries.

    Re-running is idempotent.  If a previous Folith install recorded a
    different entry (upgrade into another folder), that old owned entry is
    removed first so PATH points at the new version only.  The write is read
    back and verified; on any verification failure the original value and type
    are restored and :class:`TerminalPathError` is raised.
    """
    raw_entry = clean_entry(entry)
    backend = backend or WindowsRegistryBackend()
    original, reg_type, existed = _read_path(backend, path_key, value_name)
    if reg_type not in (REG_SZ, REG_EXPAND_SZ):
        raise TerminalPathError(f"unsupported PATH registry type: {reg_type}")
    marker = backend.read_value(marker_key, marker_value)
    old_owned = str(marker[0]).strip() if marker and isinstance(marker[0], str) else ""
    expected = original
    removed_old: List[str] = []
    action = "unchanged"
    if old_owned and not _same_entry(old_owned, raw_entry, platform):
        removed_old = removed_path_entries(expected, old_owned, platform=platform)
        if removed_old:
            expected = remove_path_entry(expected, old_owned, platform=platform)
            action = "updated"
    if not path_contains(expected, raw_entry, platform=platform):
        expected = add_path_entry(expected, raw_entry, platform=platform)
        action = "updated" if action == "updated" else "added"
    changed = expected != original
    if changed:
        try:
            backend.write_value(path_key, value_name, expected, reg_type)
            _verify_path(backend, path_key, value_name, expected, reg_type, raw_entry,
                         require_exactly_one=True, platform=platform)
        except Exception as exc:
            _restore(backend, path_key, value_name, original, reg_type, existed)
            if isinstance(exc, TerminalPathError):
                raise
            raise TerminalPathError(f"could not write the user PATH: {exc}") from exc
    else:
        # No write needed; still prove the existing value is exactly what we expect.
        _verify_path(backend, path_key, value_name, original, reg_type, raw_entry,
                     require_exactly_one=False, platform=platform)
    # Record ownership only after PATH itself is verified.
    try:
        backend.write_value(marker_key, marker_value, raw_entry, REG_SZ)
        check = backend.read_value(marker_key, marker_value)
        if not check or str(check[0]) != raw_entry:
            raise TerminalPathError("could not record the Folith terminal-command ownership marker")
    except Exception as exc:
        if changed:
            _restore(backend, path_key, value_name, original, reg_type, existed)
        if isinstance(exc, TerminalPathError):
            raise
        raise TerminalPathError(f"could not record the PATH ownership marker: {exc}") from exc
    return {"ok": True, "action": action, "entry": raw_entry, "removed_old_entries": removed_old,
            "previous_length": len(original), "length": len(expected),
            "reg_type": reg_type_name(reg_type), "verified": True, "changed": changed}


def uninstall_terminal_path(entry: str = "", *, backend: Optional[RegistryBackend] = None,
                            path_key: str = DEFAULT_PATH_KEY, value_name: str = DEFAULT_PATH_VALUE,
                            marker_key: str = DEFAULT_MARKER_KEY,
                            marker_value: str = DEFAULT_MARKER_VALUE,
                            platform: Optional[str] = None) -> Dict[str, Any]:
    """Remove only the Folith-owned entry recorded by :func:`install_terminal_path`.

    If *entry* is supplied (the installer passes ``$INSTDIR\\bin``), it is used
    when no marker exists.  Other entries, ordering, variable references and
    the registry value type are preserved.  Read-back verification failure
    restores the original PATH.
    """
    backend = backend or WindowsRegistryBackend()
    marker = backend.read_value(marker_key, marker_value)
    stored = str(marker[0]).strip() if marker and isinstance(marker[0], str) else ""
    target = stored or clean_entry(entry) if (stored or str(entry or "").strip()) else ""
    original, reg_type, existed = _read_path(backend, path_key, value_name)
    if not target:
        return {"ok": True, "action": "absent", "entry": "", "removed_entries": [],
                "previous_length": len(original), "length": len(original),
                "reg_type": reg_type_name(reg_type), "verified": True, "changed": False}
    removed = removed_path_entries(original, target, platform=platform)
    expected = remove_path_entry(original, target, platform=platform) if removed else original
    changed = expected != original
    if changed:
        try:
            backend.write_value(path_key, value_name, expected, reg_type)
            read = backend.read_value(path_key, value_name)
            if read is None or not isinstance(read[0], str) or read[0] != expected or int(read[1]) != int(reg_type):
                raise TerminalPathError("PATH read-back does not match the value after removal")
            if path_contains(read[0], target, platform=platform):
                raise TerminalPathError("PATH still contains the Folith command entry after removal")
        except Exception as exc:
            _restore(backend, path_key, value_name, original, reg_type, existed)
            if isinstance(exc, TerminalPathError):
                raise
            raise TerminalPathError(f"could not write the user PATH: {exc}") from exc
    try:
        backend.delete_value(marker_key, marker_value)
        backend.delete_key_if_empty(marker_key)
    except Exception as exc:
        raise TerminalPathError(f"PATH was cleaned but the ownership marker could not be removed: {exc}") from exc
    return {"ok": True, "action": "removed" if changed else "absent", "entry": target,
            "removed_entries": removed, "previous_length": len(original), "length": len(expected),
            "reg_type": reg_type_name(reg_type), "verified": True, "changed": changed}


def _same_entry(left: str, right: str, platform: Optional[str] = None) -> bool:
    try:
        return _comparable(left, platform) == _comparable(right, platform)
    except TerminalPathError:
        return False


def terminal_path_status(entry: str = "", *, backend: Optional[RegistryBackend] = None,
                         path_key: str = DEFAULT_PATH_KEY, value_name: str = DEFAULT_PATH_VALUE,
                         marker_key: str = DEFAULT_MARKER_KEY,
                         marker_value: str = DEFAULT_MARKER_VALUE) -> Dict[str, Any]:
    backend = backend or WindowsRegistryBackend()
    original, reg_type, existed = _read_path(backend, path_key, value_name)
    marker = backend.read_value(marker_key, marker_value)
    stored = str(marker[0]).strip() if marker and isinstance(marker[0], str) else ""
    target = stored or str(entry or "").strip()
    return {"ok": True, "exists": existed, "length": len(original), "reg_type": reg_type_name(reg_type),
            "entry": target, "contains_entry": bool(target and path_contains(original, target)),
            "owned_entry": stored, "raw_expand_reference": "%" in original}


def _terminal_path_cli(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="folith terminal-path",
                                     description="Maintain the Folith terminal command entry in the per-user PATH")
    sub = parser.add_subparsers(dest="action")
    for name in ("install", "uninstall", "status"):
        child = sub.add_parser(name)
        child.add_argument("--entry", default="", help="Directory added to PATH (usually <install>\\bin)")
        # Isolated verification hooks: the installer uses the defaults (real
        # HKCU\Environment\Path); tests point these at a temporary HKCU key.
        child.add_argument("--path-key", default=DEFAULT_PATH_KEY, help=argparse.SUPPRESS)
        child.add_argument("--marker-key", default=DEFAULT_MARKER_KEY, help=argparse.SUPPRESS)
    ns = parser.parse_args(list(argv))
    if ns.action not in ("install", "uninstall", "status"):
        parser.print_usage(sys.stderr)
        return 2
    try:
        if ns.action == "install":
            result = install_terminal_path(ns.entry, path_key=ns.path_key, marker_key=ns.marker_key)
        elif ns.action == "uninstall":
            result = uninstall_terminal_path(ns.entry, path_key=ns.path_key, marker_key=ns.marker_key)
        else:
            result = terminal_path_status(ns.entry, path_key=ns.path_key, marker_key=ns.marker_key)
    except Exception as exc:  # noqa: BLE001 - installer needs a clean nonzero exit, no traceback dialog
        sys.stderr.write(f"folith terminal-path: {exc}\n")
        sys.stderr.flush()
        return 1
    # ASCII-only JSON so NSIS can capture it under any console code page.
    sys.stdout.write(json.dumps(result, ensure_ascii=True, sort_keys=True) + "\n")
    sys.stdout.flush()
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Entry point of the frozen console command (``bin\\folith.exe``).

    ``terminal-path ...`` is the installer/uninstaller maintenance surface;
    everything else is the normal Folith CLI.  The normal CLI owns --json,
    --events jsonl and exit codes 0-5; this wrapper only forwards.
    """
    args = [str(item) for item in (sys.argv[1:] if argv is None else argv)]
    if args and args[0] in TERMINAL_PATH_COMMANDS:
        return _terminal_path_cli(args[1:])
    from folith.cli import main as cli_main  # noqa: PLC0415 - keep PATH helpers Qt/CLI-free

    return int(cli_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
