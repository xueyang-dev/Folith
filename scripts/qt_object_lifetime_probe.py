#!/usr/bin/env python3
"""Object-lifetime evidence for the #651 theme-change SIGSEGV.

This is a **pytest plugin**, enabled with ``-p qt_object_lifetime_probe`` or by
setting ``FOLITH_LIFETIME_PROBE=1`` in the crash loop.  It records, around each
test in the crashing shard:

* every Qt message (``qInstallMessageHandler``) with a timestamp and thread, so
  Qt's own ``QObject::… destroyed`` / paint warnings are not lost with stderr;
* the identity (C++ pointer) and validity of every live ``QWidgetItem``,
  ``QLayout`` and ``QListWidgetItem`` wrapper, before and after the test;
* wrappers whose registered C++ pointer is no longer in any live layout item
  (the stale-wrapper precondition from docs/segfault-audit-harness.md), with the
  creation site recorded when the wrapper first appeared;
* a faulthandler SIGSEGV registration that dumps all threads' stacks to
  ``.regression-logs/<prefix>-native.txt`` on a native crash.

The probe does not dereference stale items (``item.widget()`` on a dead item
kills the process); it only uses ``Shiboken.getCppPointer`` / ``isValid`` and
walks live layouts through their Python wrappers.

Evidence is JSON lines at ``FOLITH_LIFETIME_OUT`` (default
``.regression-logs/qt-object-lifetime.jsonl``).
"""
from __future__ import annotations

import faulthandler
import gc
import json
import os
import signal
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_OUT = "FOLITH_LIFETIME_OUT"
VICTIMS = ("QWidgetItem", "QListWidgetItem", "QTreeWidgetItem", "QLayout")

_native_handle = None
_handle = None
_log_path: Path | None = None
_native_path: Path | None = None
_before: dict = {}
_seen: dict = {}


def _out_path() -> Path:
    value = os.environ.get(ENV_OUT)
    path = Path(value) if value else ROOT / ".regression-logs" / "qt-object-lifetime.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _emit(event: str, **payload) -> None:
    record = {"ts": datetime.now().isoformat(timespec="milliseconds"),
              "thread": threading.current_thread().name, "event": event, **payload}
    try:
        with _log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def _record_new(pointers: dict[str, dict[int, bool]]) -> None:
    """Remember where each wrapper pointer was first observed (creation site)."""
    import traceback

    stack = [line.strip() for line in traceback.format_stack()
             if "/pytest/" not in line and "pluggy" not in line]
    for name, entries in pointers.items():
        for ptr in entries:
            key = f"{name}:{ptr}"
            if key not in _seen:
                _seen[key] = " <- ".join(stack[-6:])


def _qt_message_handler(mode, context, message) -> None:
    try:
        level = {0: "debug", 1: "warning", 2: "critical", 3: "fatal"}.get(int(mode), str(mode))
        _emit("qt_message", level=level, message=str(message))
    except Exception:  # noqa: BLE001 - logging must never break the product
        pass


def _snapshot() -> dict:
    """Valid wrapper C++ pointers, keyed by victim type."""
    from shiboken6 import Shiboken

    gc.collect()
    result: dict[str, dict[int, bool]] = {}
    for obj in gc.get_objects():
        name = type(obj).__name__
        if name not in VICTIMS:
            continue
        try:
            valid = bool(Shiboken.isValid(obj))
            ptr = int(Shiboken.getCppPointer(obj)[0])
        except Exception:  # noqa: BLE001
            continue
        result.setdefault(name, {})[ptr] = valid
    return result


def _live_layout_pointers() -> set[int]:
    """C++ pointers of items currently held by live layouts."""
    from shiboken6 import Shiboken
    from PySide6.QtWidgets import QApplication, QLayout

    live: set[int] = set()
    layouts = [obj for obj in gc.get_objects()
               if isinstance(obj, QLayout) and Shiboken.isValid(obj)]
    for layout in layouts:
        try:
            for index in range(layout.count()):
                item = layout.itemAt(index)
                if item is not None and Shiboken.isValid(item):
                    live.add(int(Shiboken.getCppPointer(item)[0]))
        except Exception:  # noqa: BLE001 - a layout may die during the walk
            continue
    widgets = QApplication.allWidgets() if QApplication.instance() else []
    for widget in widgets:
        layout = widget.layout()
        if layout is not None and Shiboken.isValid(layout):
            layouts.append(layout)
            try:
                for index in range(layout.count()):
                    item = layout.itemAt(index)
                    if item is not None and Shiboken.isValid(item):
                        live.add(int(Shiboken.getCppPointer(item)[0]))
            except Exception:  # noqa: BLE001
                continue
    return live


def pytest_configure(config) -> None:
    global _handle, _log_path, _native_path, _before, _native_handle
    _log_path = _out_path()
    _native_path = _log_path.with_suffix(".native.txt")
    from PySide6.QtCore import qInstallMessageHandler

    _handle = qInstallMessageHandler
    qInstallMessageHandler(_qt_message_handler)
    try:
        _native_handle = _native_path.open("w")
        faulthandler.register(signal.SIGSEGV, file=_native_handle,
                              all_threads=True, chain=True)
    except (ValueError, OSError, RuntimeError):  # noqa: BLE001 - platforms without register
        pass
    _before = _snapshot()
    _emit("session_start", before={k: len(v) for k, v in _before.items()})


def pytest_runtest_setup(item) -> None:
    global _before
    _before = _snapshot()
    _record_new(_before)
    _emit("test_setup", nodeid=item.nodeid,
          wrappers={k: len(v) for k, v in _before.items()})


def pytest_runtest_teardown(item, nextitem) -> None:
    global _before
    from shiboken6 import Shiboken

    after = _snapshot()
    _record_new(after)
    live = _live_layout_pointers()
    stale = {}
    stale_sites = {}
    stale_holders = {}

    def _holders(ptr: int, name: str) -> list[str]:
        found = set()
        for obj in gc.get_objects():
            if type(obj).__name__ != name or not Shiboken.isValid(obj):
                continue
            try:
                if int(Shiboken.getCppPointer(obj)[0]) != ptr:
                    continue
            except Exception:  # noqa: BLE001
                continue
            for ref in gc.get_referrers(obj):
                kind = type(ref).__name__
                module = type(ref).__module__ or ""
                label = f"{module}.{kind}" if module else kind
                if isinstance(ref, list):
                    # A gc.get_objects() result is a heterogeneous list held by
                    # this probe, not a product owner.  Ignore large lists.
                    if len(ref) > 200:
                        continue
                    owners = sorted({type(owner).__name__
                                     for owner in gc.get_referrers(ref)})[:4]
                    label += f"[owner={','.join(owners)}]"
                found.add(label)
            break
        return sorted(found)[:8]

    for name, pointers in after.items():
        if name not in ("QWidgetItem", "QListWidgetItem", "QTreeWidgetItem"):
            continue
        gone = [ptr for ptr, valid in pointers.items() if valid and ptr not in live]
        if gone:
            stale[name] = [hex(p) for p in gone]
            stale_sites[name] = sorted({_seen.get(f"{name}:{p}", "<unknown>")
                                        for p in gone})[:5]
            stale_holders[name] = [_holders(p, name) for p in gone[:5]]
    grown = {name: [hex(p) for p in pointers if p not in _before.get(name, {})]
             for name, pointers in after.items()}
    grown = {k: v for k, v in grown.items() if v}
    invalid = {name: [hex(p) for p, valid in pointers.items() if not valid]
               for name, pointers in after.items()}
    invalid = {k: v for k, v in invalid.items() if v}
    _emit("test_teardown", nodeid=item.nodeid,
          wrappers={k: len(v) for k, v in after.items()},
          new_wrappers=grown, invalid_wrappers=invalid, stale_candidates=stale,
          stale_creation_sites=stale_sites, stale_holders=stale_holders)
    _before = after


def pytest_unconfigure(config) -> None:
    _emit("session_end", wrappers={k: len(v) for k, v in _snapshot().items()})
    if _handle is not None:
        try:
            from PySide6.QtCore import qInstallMessageHandler

            qInstallMessageHandler(_handle)
        except Exception:  # noqa: BLE001
            pass
