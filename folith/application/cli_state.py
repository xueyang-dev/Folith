"""Shared CLI lifecycle predicates (worker liveness and runtime actions).

Kept separate from the read-only inspection module so the background/lifecycle
commands do not depend on each other and stay easy to review.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from folith.application.read_models import get_job_runtime, job_has_live_worker


def _core():
    import core  # noqa: PLC0415

    return core


def worker_alive(job_id: str) -> bool:
    """True when a local thread or another process still owns the task.

    Combines the in-process thread check, the cross-process owner evidence
    (engine token / live owner pid) and the OS-held ``.worker.lock``.  The lock
    is the strongest answer a foreign CLI process can get: the kernel releases
    it when the worker dies, including during a cold start that has not
    published its pid yet.
    """
    job_id = str(job_id or "").strip()
    if not job_id:
        return False
    core = _core()
    try:
        if core.is_job_worker_alive(job_id):
            return True
    except Exception:  # noqa: BLE001 - liveness probe must never raise
        pass
    try:
        if core._job_execution_alive(job_id):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        if core._worker_lock_held(job_id):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def runtime_actions(job_id: str, state: Optional[Mapping[str, Any]] = None) -> list[str]:
    """The canonical action policy for this job, honouring live ownership."""
    try:
        view = get_job_runtime(job_id, state)
        return list(view.available_actions)
    except Exception:  # noqa: BLE001 - an unreadable task exposes no actions
        return []


__all__ = ["job_has_live_worker", "runtime_actions", "worker_alive"]
