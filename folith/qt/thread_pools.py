"""Shared ``QThreadPool`` construction for the desktop client (CX-61).

Why a helper instead of five ``QThreadPool(...)`` calls: Qt's ``expiryTimeout``
defaults to **30 000 ms**, i.e. every pool silently destroys a thread that has
been idle for exactly 30 s.  On CPython 3.11 + PySide6 every Python
``QRunnable`` runs inside ``PyGILState_Ensure/Release``, so the thread carries
GIL-state and Shiboken bookkeeping of its own, and Qt's teardown of it is a
native, thread-local lifetime event that happens at a fixed wall-clock distance
from the thread's last use.  CX-61 measured the Windows crash settling at
``t ≈ 30.4 s`` after start, invariant across the number of translation rounds —
the signature of such a fixed 30 s clock rather than of any per-round load, which
is why the expiry was ranked above the other candidates
(``.audit/2026-12-01-cx61``).  Whether thread expiry is what triggered that
crash is still unproven; this change removes the clock, it does not claim the
crash.

All pools here are tiny (``maxThreadCount`` 1–4) and their threads are needed
again as soon as the user opens another job or panel, so keeping them is the
cheap option: the peak thread count is unchanged (the same threads are simply
not reaped), and the cost of an idle pool thread is its stack reservation, not
its GIL state (entered and released per runnable).
A single shared pool was rejected: one long translation task would then block
thumbnails and outline loading, which is why the pools are separate in the first
place.

The setting is deliberately overridable so the Windows A/B stays possible
without a code change: ``FOLITH_QTHREADPOOL_EXPIRY_MS`` accepts any integer
milliseconds, a negative value means "never expire", and anything unparsable
falls back to the default with a warning instead of failing to start the app.
"""
from __future__ import annotations

import logging
import os
from typing import Dict, Optional

from PySide6.QtCore import QObject, QThreadPool

_log = logging.getLogger(__name__)

#: Override for the expiry experiment (same name the CX-61 audit proposed).
ENV_EXPIRY_MS = "FOLITH_QTHREADPOOL_EXPIRY_MS"
#: Negative = a thread never expires; the audit's issue is exactly the expiry.
DEFAULT_EXPIRY_MS = -1


def expiry_timeout_ms(environ: Optional[Dict[str, str]] = None) -> int:
    """``QThreadPool.expiryTimeout`` to use, from the environment or the default."""
    source = os.environ if environ is None else environ
    raw = source.get(ENV_EXPIRY_MS)
    if raw is None or not str(raw).strip():
        return DEFAULT_EXPIRY_MS
    try:
        value = int(str(raw).strip(), 10)
    except (TypeError, ValueError):
        _log.warning("%s=%r is not an integer; keeping %d ms",
                     ENV_EXPIRY_MS, raw, DEFAULT_EXPIRY_MS)
        return DEFAULT_EXPIRY_MS
    # Qt treats every negative value as "never expire"; store the documented -1.
    return -1 if value < 0 else value


def new_thread_pool(parent: Optional[QObject] = None, *,
                    max_threads: Optional[int] = None,
                    name: str = "") -> QThreadPool:
    """A pool that never reaps its threads by default.

    ``parent`` stays optional on purpose: :class:`~folith.qt.workers.TaskRunner`
    must hand its pool no QObject parent (#363), while the panel loaders parent
    theirs to themselves.
    """
    pool = QThreadPool(parent)
    pool.setExpiryTimeout(expiry_timeout_ms())
    if max_threads is not None:
        pool.setMaxThreadCount(max(1, int(max_threads)))
    if name:
        pool.setObjectName(name)
    return pool
