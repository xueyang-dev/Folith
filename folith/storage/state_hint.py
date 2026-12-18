"""In-process provenance tokens binding cached state dicts to a saved disk revision.

A save hint is only an optimisation: it must never let a stale, foreign or
deleted-job state be written over the authoritative snapshot.  The signature
string includes the job id and the state/journal stat tuple, and this registry
additionally binds the exact Python state object to the job + signature it was
loaded/saved under.  Unregistered/dict copies simply fall back to the
authoritative load path; the registry keeps at most one state per job and a
small bounded number of jobs alive so it never becomes a second state cache.
"""
from __future__ import annotations

from collections import OrderedDict
import threading

_LOCK = threading.RLock()
_MAX_JOBS = 4
_ENTRIES: "OrderedDict[int, tuple[dict, str, str]]" = OrderedDict()


def remember(state: dict, job_id: str, signature: str) -> None:
    if not isinstance(state, dict) or not job_id:
        return
    signature = str(signature or "")
    if not signature or signature == "missing":
        return
    job_id = str(job_id)
    key = id(state)
    with _LOCK:
        for old_key, (old_state, old_job, _old_sig) in list(_ENTRIES.items()):
            if old_key != key and old_job == job_id:
                del _ENTRIES[old_key]
        _ENTRIES[key] = (state, job_id, signature)
        _ENTRIES.move_to_end(key)
        while len(_ENTRIES) > _MAX_JOBS:
            _ENTRIES.popitem(last=False)


def signature_for(state: dict, job_id: str) -> str | None:
    if not isinstance(state, dict) or not job_id:
        return None
    with _LOCK:
        entry = _ENTRIES.get(id(state))
        if entry is None or entry[0] is not state or entry[1] != str(job_id):
            return None
        return entry[2]


def matches(state: dict, job_id: str, signature: str) -> bool:
    expected = signature_for(state, job_id)
    return expected is not None and expected == str(signature or "")


def forget(job_id: str) -> None:
    with _LOCK:
        for key, entry in list(_ENTRIES.items()):
            if entry[1] == str(job_id):
                del _ENTRIES[key]


__all__ = ["remember", "signature_for", "matches", "forget"]
