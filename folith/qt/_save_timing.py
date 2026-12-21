"""Opt-in per-save main-thread segmentation timing for #1009 (OC-280).

Set ``FOLITH_SAVE_TIMING=1`` before the window is created to turn it on.
Off by default: nothing is wrapped and the save path only passes ``seq=0``
around (no string formatting and no log I/O on the hot path).

When on, every ``submit_edit`` gets an increasing save sequence number and
writes one line per timed step into ``qt-client.log`` (through the window's
existing appender, or an injected sink)::

    [save-timing] save=1 step=ui.submit_edit ms=0.412 gui=1
    [save-timing] save=1 step=worker.write ms=12.345 gui=0
    [save-timing] save=1 summary reason=projection_done gui_ms=123.456 \
gui_steps=18 top5=workbench.apply_projection:80.000,review_panel.apply:20.000,...

``gui=1`` marks a step that ran on the thread which created the window; ``top5``
is the five GUI-thread step names with the largest summed duration for that
save (separated by commas).  The timing only observes; it changes no save
semantics, state, UI text or persisted format.
"""
from __future__ import annotations

import os
import threading
import time

ENV_VAR = "FOLITH_SAVE_TIMING"
_PREFIX = "[save-timing]"

_local = threading.local()
_lock = threading.Lock()
_sessions: dict[int, dict] = {}
_seq = 0
_sink = None
_gui_thread = threading.main_thread().ident


def is_enabled() -> bool:
    return os.environ.get(ENV_VAR, "") == "1"


def set_sink(sink) -> None:
    """Route timing lines to ``sink(message)`` instead of qt-client.log."""
    global _sink
    _sink = sink


def reset() -> None:
    """Forget sessions, the sequence counter and any injected sink (tests)."""
    global _seq, _sink, _sessions, _gui_thread
    with _lock:
        _sessions = {}
        _seq = 0
        _sink = None
    _gui_thread = threading.main_thread().ident
    for attr in ("seq", "stack"):
        if hasattr(_local, attr):
            delattr(_local, attr)


# ---- active save context (per thread) ------------------------------------
def enter(seq: int) -> int:
    """Make ``seq`` the current save for this thread; returns restore token."""
    if not seq:
        return -1
    previous = getattr(_local, "seq", 0)
    _local.seq = seq
    return previous


def leave(previous: int) -> None:
    if previous < 0:
        return
    if previous:
        _local.seq = previous
    elif hasattr(_local, "seq"):
        delattr(_local, "seq")


def current() -> int:
    return getattr(_local, "seq", 0)


# ---- session lifecycle ---------------------------------------------------
def begin_save(window, job_id: str, index: int) -> int:
    if not is_enabled():
        return 0
    if not getattr(window, "_save_timing_installed", False):
        install(window)
    global _seq
    with _lock:
        _seq += 1
        seq = _seq
        _sessions[seq] = {
            "job_id": str(job_id or ""),
            "index": int(index),
            "records": [],
            "waiting": False,
            "closed": False,
            "writer": getattr(window, "_log", None),
        }
    queue = getattr(window, "_save_timing_queue", None)
    if queue is None:
        queue = []
        setattr(window, "_save_timing_queue", queue)
    queue.append(seq)
    return seq


def next_queued_save(window) -> int:
    """Return the save sequence submitted for the next queued edit (0 when off)."""
    queue = getattr(window, "_save_timing_queue", None)
    if not queue:
        return 0
    while queue:
        seq = queue.pop(0)
        if seq in _sessions:
            return seq
    return 0


def mark_waiting(seq: int) -> None:
    if not seq:
        return
    with _lock:
        session = _sessions.get(seq)
        if session is not None and not session["closed"]:
            session["waiting"] = True


def finish(window, seq: int, reason: str, *, unless_waiting: bool = False) -> None:
    """Emit the one-line top-5 summary for a save and drop its session."""
    if not seq:
        return
    with _lock:
        session = _sessions.get(seq)
        if session is None or session["closed"]:
            return
        if unless_waiting and session["waiting"]:
            return
        session["closed"] = True
        records = list(session["records"])
        writer = _sink if _sink is not None else session["writer"]
        _sessions.pop(seq, None)
    gui_total = 0.0
    gui_steps = 0
    by_step: dict[str, float] = {}
    for step, ms, on_gui in records:
        if not on_gui:
            continue
        gui_total += ms
        gui_steps += 1
        by_step[step] = by_step.get(step, 0.0) + ms
    top = sorted(by_step.items(), key=lambda item: item[1], reverse=True)[:5]
    top_text = ",".join(f"{name}:{ms:.3f}" for name, ms in top)
    line = (f"{_PREFIX} save={seq} summary reason={reason} "
            f"gui_ms={gui_total:.3f} gui_steps={gui_steps} top5={top_text}")
    _emit(writer, line)


# ---- recording -----------------------------------------------------------
def start(seq: int):
    if not seq:
        return 0.0
    return time.perf_counter()


def start_active():
    if not getattr(_local, "seq", 0):
        return 0.0
    return time.perf_counter()


def record(seq: int, step: str, started) -> None:
    if not seq or not started:
        return
    _record_ms(seq, step, (time.perf_counter() - started) * 1000.0)


def record_active(step: str, started) -> None:
    seq = getattr(_local, "seq", 0)
    if not seq or not started:
        return
    _record_ms(seq, step, (time.perf_counter() - started) * 1000.0)


def _record_ms(seq: int, step: str, ms: float) -> None:
    with _lock:
        session = _sessions.get(seq)
        if session is None or session["closed"]:
            return
        on_gui = threading.get_ident() == _gui_thread
        session["records"].append((step, ms, on_gui))
        writer = _sink if _sink is not None else session["writer"]
    _emit(writer, f"{_PREFIX} save={seq} step={step} ms={ms:.3f} "
                  f"gui={1 if on_gui else 0}")


def _emit(writer, line: str) -> None:
    try:
        if writer is not None:
            writer(line)
            return
        from . import bootstrap

        bootstrap.appender("qt-client.log")(line)
    except Exception:  # noqa: BLE001 - diagnostics must never break the UI/save
        pass


# ---- installation of GUI-thread probes ----------------------------------
def install(window) -> bool:
    """Wrap the save-path GUI methods on ``window``/``workbench`` when enabled."""
    global _gui_thread
    if not is_enabled():
        return False
    if getattr(window, "_save_timing_installed", False):
        return True
    setattr(window, "_save_timing_installed", True)
    _gui_thread = threading.get_ident()
    workbench = getattr(window, "workbench", None)
    for attr in (
            "_update_save_status", "_set_save_status", "_sync_menu_state",
            "_sync_minimum_size", "_notice", "_failure", "_offer_repetitions",
            "refresh_workbench", "refresh_workbench_soon",
            "_start_queued_edits", "_cancel_save_projection",
            "_request_save_projection", "_kick_save_projection"):
        _wrap(window, attr, f"ui.{attr.lstrip('_')}")
    for attr in (
            "flush_draft", "draft_text", "show_saved_locally", "settle_saved",
            "apply_saved_edit", "confirm_saved", "save_failed",
            "_mark_delivery_stale", "_sync_inline_footer", "apply_projection",
            "_replace_state", "_render_runtime", "_render_stage", "_render_review",
            "_render_delivery", "_render_segments", "_render_segment_detail",
            "_render_terms", "_render_followup", "_render_activity",
            "_render_details", "_render_excluded", "_render_outline",
            "_sync_stage_footer", "_sync_segment_placeholder",
            "_sync_word_count", "_sync_academic_tabs", "_render_report",
            "_render_cases", "_render_qa", "_sync_drafts_banner",
            "_sync_selection_count", "_apply_row_delta", "_schedule_row_heights",
            "_finish_projection_navigation"):
        _wrap(workbench, attr, f"workbench.{attr.lstrip('_')}" if attr.startswith("_")
              else f"workbench.{attr}")
    _wrap(getattr(workbench, "_segment_model", None), "update_rows",
          "table.update_rows")
    _wrap(getattr(workbench, "_segment_model", None), "replace_rows",
          "table.replace_rows")
    _wrap(getattr(workbench, "_segment_model", None), "notify_rows",
          "table.notify_rows")
    _wrap(getattr(workbench, "_segment_model", None), "set_qa_marks",
          "table.set_qa_marks")
    _wrap(getattr(workbench, "review_panel", None), "apply", "review_panel.apply")
    _wrap(getattr(workbench, "review_panel", None), "_rebuild_list",
          "review_panel._rebuild_list")
    _wrap(getattr(workbench, "review_panel", None), "set_source_state",
          "review_panel.set_source_state")
    delivery = getattr(workbench, "delivery", None)
    for attr in ("set_model", "set_gate", "set_supplements", "apply"):
        _wrap(delivery, attr, f"delivery.{attr}")
    return True


def _wrap(owner, attr: str, name: str) -> None:
    if owner is None:
        return
    original = getattr(owner, attr, None)
    if not callable(original):
        return

    def wrapped(*args, **kwargs):
        seq = getattr(_local, "seq", 0)
        if not seq:
            return original(*args, **kwargs)
        started = time.perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            _record_ms(seq, name, (time.perf_counter() - started) * 1000.0)

    setattr(owner, attr, wrapped)
