"""Bound cyclic-GC pauses during a human-edit save transaction.

A large task state is tens of MB of plain dicts/lists.  Every save allocates
fresh JSON structures and per-finding copies; automatic generation-2 sweeps
then scan the whole live graph several times while the save worker holds the
GIL, showing up as both save latency and UI event-loop gaps.

The save path temporarily disables cyclic collection, lets reference counting
reclaim the transient graphs, and performs one collection on the worker before
returning.  The GC's previous enabled/disabled state is always restored (even
on exceptions), and a process-wide, re-entrant depth counter makes nested
adapter/core save wrappers collect only once at the outermost exit.
"""
from __future__ import annotations

import gc
import threading
from contextlib import contextmanager
from functools import wraps

_LOCK = threading.RLock()
_DEPTH = 0
_WAS_ENABLED = False


@contextmanager
def pause_cycles():
    global _DEPTH, _WAS_ENABLED
    with _LOCK:
        if _DEPTH == 0:
            _WAS_ENABLED = gc.isenabled()
            if _WAS_ENABLED:
                gc.disable()
        _DEPTH += 1
    try:
        yield
    finally:
        with _LOCK:
            _DEPTH -= 1
            if _DEPTH == 0 and _WAS_ENABLED:
                try:
                    gc.collect()
                finally:
                    gc.enable()


def suspend_cycles(function):
    """Decorator: run *function* inside :func:`pause_cycles`."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        with pause_cycles():
            return function(*args, **kwargs)
    return wrapped


__all__ = ["pause_cycles", "suspend_cycles"]
