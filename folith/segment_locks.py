"""Explicit segment lock/unlock policy for the CAT workbench (#151 AC3).

Two different locks share the read-only gate on a pair:

``imported``
    The bilingual file itself declares the segment locked (``translate="no"``,
    SDLXLIFF ``sdl:seg/@locked``, MQXLIFF ``mq:locked``).  The user may lift the
    gate in this task, but the original file's lock attributes are never
    rewritten: export writes the new target and keeps the lock.
``user``
    The user locked a normal workbench segment.  It can be unlocked again; a
    later re-lock always comes back as a user lock.

Unlocking an imported segment records the target that was on disk when the
gate was lifted (``lock_baseline_target``).  Export uses that baseline to count
"how many originally locked segments were modified" honestly, without guessing
from the current target.  Re-locking keeps the baseline and the edited target:
the lock only closes the editing gate, it does not roll back the edit.  Such a
row stays exportable and countable as an originally locked segment that was
modified.

This module is Qt-free and never imports :mod:`core` at module import time.
"""
from __future__ import annotations

IMPORTED = "imported"
USER = "user"

IMPORTED_LOCKED = "imported_locked"
LOCK_UNLOCKED = "lock_unlocked"
LOCK_BASELINE = "lock_baseline_target"
USER_LOCKED = "user_locked"
READONLY_REASON = "readonly_reason"


def _reason(pair) -> str:
    return str(pair.get("readonly_reason") or "")


def _external(pair) -> dict:
    external = pair.get("external_segment")
    return external if isinstance(external, dict) else {}


def imported_locked(pair) -> bool:
    """True when this pair carries an imported (file-level) lock."""
    if pair.get("user_locked"):
        return False
    if pair.get(IMPORTED_LOCKED):
        return True
    if _reason(pair) == "locked":
        return True
    return bool(_external(pair).get("locked"))


def user_locked(pair) -> bool:
    return bool(pair.get(USER_LOCKED))


def is_locked(pair) -> bool:
    """The authoritative editing gate shared with ``adapter.segment_is_readonly``."""
    return bool(pair.get("readonly"))


def lock_kind(pair):
    """``"imported"`` / ``"user"`` for a currently locked pair, else ``None``."""
    if not is_locked(pair):
        return None
    if user_locked(pair):
        return USER
    if imported_locked(pair):
        return IMPORTED
    return None


def is_readonly_for_filter(pair) -> bool:
    """The 「已锁定」 filter covers every imported read-only row plus user locks.

    Some imported rows are read-only for structural safety (comment in target,
    partial subsegment lock, unmapped unit) rather than a lock attribute.  They
    still belong in the filter — the status label already calls them locked —
    but :func:`unlockable` refuses to lift that safety gate.
    """
    return is_locked(pair)


def unlockable(pair) -> bool:
    return lock_kind(pair) is not None


def is_unlocked_imported(pair) -> bool:
    return bool(pair.get(IMPORTED_LOCKED) and pair.get(LOCK_UNLOCKED)
                and not is_locked(pair))


def explicitly_unlocked(pair) -> bool:
    """True only for an imported lock the user explicitly lifted in this task."""
    return bool(pair.get(LOCK_UNLOCKED) and imported_locked(pair)
                and not is_locked(pair))


def modified_original_lock(pair) -> bool:
    """True when an imported lock's target was changed while the gate was lifted.

    The baseline survives a re-lock, so this deliberately does not require the
    row to be currently unlocked: an edit made during the unlocked window stays
    an "originally locked segment that was modified" after the user locks it
    again.  A row that was never unlocked has no baseline and never counts.
    """
    if not imported_locked(pair) or LOCK_BASELINE not in pair:
        return False
    return str(pair.get("target") or "") != str(pair.get(LOCK_BASELINE) or "")


def writable_after_unlock(pair) -> bool:
    """Export guard for the current unlock window or an edit kept across re-lock."""
    return explicitly_unlocked(pair) or modified_original_lock(pair)


def lock_marker(pair) -> str:
    """Stable marker token used by the UI to translate the visible status."""
    if is_unlocked_imported(pair):
        return "unlocked_imported"
    return lock_kind(pair) or ""


def _pairs(state):
    pairs = state.get("pairs")
    return pairs if isinstance(pairs, list) else []


def _mutate(job_id: str, index: int, change):
    import core as _c

    def apply(state):
        pairs = _pairs(state)
        if not 0 <= int(index) < len(pairs) or not isinstance(pairs[int(index)], dict):
            raise ValueError("段落索引超出范围，请刷新后重试。")
        change(pairs[int(index)])
        return {"index": int(index), "pairs": pairs}

    return _c.mutate_job_state(job_id, apply)


def unlock_segment(job_id: str, index: int) -> dict:
    """Lift the editing gate; the original file's lock attribute stays untouched."""

    def change(pair):
        if not is_locked(pair):
            raise ValueError("当前段落没有锁定。")
        if not unlockable(pair):
            raise ValueError("这一段的只读原因不是锁定，不能解锁。")
        if imported_locked(pair):
            if LOCK_BASELINE not in pair:
                pair[LOCK_BASELINE] = str(pair.get("target") or "")
            pair[IMPORTED_LOCKED] = True
            pair[LOCK_UNLOCKED] = True
            pair[READONLY_REASON] = "locked"
        else:
            pair[USER_LOCKED] = False
            pair[LOCK_UNLOCKED] = False
            pair[READONLY_REASON] = ""
        pair["readonly"] = False

    return _mutate(job_id, index, change)


def lock_segment(job_id: str, index: int) -> dict:
    """Lock a segment again; imported lock provenance and the edit baseline stay."""

    def change(pair):
        if is_locked(pair):
            raise ValueError("当前段落已经锁定。")
        if imported_locked(pair):
            pair[IMPORTED_LOCKED] = True
            pair[LOCK_UNLOCKED] = False
            pair[READONLY_REASON] = "locked"
            # LOCK_BASELINE deliberately survives: an edit made during the
            # unlocked window remains exportable and countable after this lock.
        else:
            pair[USER_LOCKED] = True
            pair[LOCK_UNLOCKED] = False
            pair[READONLY_REASON] = "user"
        pair["readonly"] = True

    return _mutate(job_id, index, change)


def modified_original_locked_count(pairs) -> int:
    """Originally locked rows whose target differs from the unlock baseline.

    A row re-locked after editing still counts: locking closes the editing
    gate, it does not revert the target.
    """
    total = 0
    for pair in pairs or []:
        if isinstance(pair, dict) and modified_original_lock(pair):
            total += 1
    return total
