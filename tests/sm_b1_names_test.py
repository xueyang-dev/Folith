"""B1 of the 0.8.5 runtime state machine: shared names and the API skeleton.

B1's whole promise is "behaviour unchanged".  It extracts the Windows
sharing-violation classification, publishes the state names, the receipt type
and the transition table, and installs an entry point that is **not wired to any
production caller**.  Nothing here may change what a run does today; these tests
pin exactly that.
"""
import pytest

import core
from folith.engine import runtime_state as rs


# --- 1. the old sets keep their exact members -------------------------------

def test_active_set_matches_the_production_constant():
    """``STATE_ACTIVE`` must equal ``core.RUNTIME_ACTIVE_STATUSES`` to the member."""
    assert rs.STATE_ACTIVE == frozenset(core.RUNTIME_ACTIVE_STATUSES)
    # The B1 regression that would matter most: `idle` leaking into ACTIVE.
    assert "idle" not in core.RUNTIME_ACTIVE_STATUSES
    assert "idle" not in rs.STATE_ACTIVE
    assert rs.STATE_IDLE == frozenset({"idle"})


def test_request_only_and_terminal_sets_match_production():
    assert rs.STATE_REQUEST_ONLY == frozenset(core.REQUEST_ONLY_STATUSES)
    # ``core._RUNTIME_TERMINAL_STATUSES`` is the drifted three-member set; B1
    # deliberately does NOT "fix" it (that changes behaviour and belongs with a
    # transition), so this records the known difference instead of hiding it.
    assert rs.STATE_TERMINAL == frozenset(
        {"completed", "failed", "cancelled", "interrupted", "idle_incomplete"})
    assert core._RUNTIME_TERMINAL_STATUSES == frozenset(
        {"completed", "failed", "cancelled"})
    assert rs.STATE_TERMINAL >= core._RUNTIME_TERMINAL_STATUSES


def test_state_sets_are_disjoint_where_they_must_be():
    assert not (rs.STATE_ACTIVE & rs.STATE_TERMINAL)
    assert not (rs.STATE_IDLE & rs.STATE_ACTIVE)
    assert not (rs.STATE_IDLE & rs.STATE_TERMINAL)
    assert rs.STATE_REQUEST_ONLY <= rs.STATE_ACTIVE


# --- 2. the Windows classification keeps its meaning ------------------------

class _Sharing(OSError):
    def __init__(self, winerror):
        super().__init__(13, "sharing violation")
        self.winerror = winerror


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_retryable_winerrors_are_classified(winerror):
    # Pass the platform explicitly: patching the *global* ``os.name`` would make
    # ``pathlib`` hand out WindowsPath on POSIX and poison the rest of the job.
    assert core._runtime_replace_sharing_violation(
        _Sharing(winerror), platform_name="nt") is True


@pytest.mark.parametrize("winerror", [2, 3, 87, None])
def test_other_errors_are_not_retryable(winerror):
    assert core._runtime_replace_sharing_violation(
        _Sharing(winerror), platform_name="nt") is False


def test_non_windows_is_never_retryable():
    """On POSIX the same errno must raise — a lost write is never "fine" there."""
    assert core._runtime_replace_sharing_violation(
        _Sharing(32), platform_name="posix") is False
    assert core._runtime_replace_sharing_violation(
        _Sharing(5), platform_name="darwin") is False


# --- 3. the receipt type cannot launder a failed write ----------------------

def test_write_failed_is_never_a_success():
    failed = core.TransitionResult(core.TransitionResult.WRITE_FAILED,
                                   in_memory_only=True)
    assert failed.ok is False
    assert core.TransitionResult(core.TransitionResult.INDETERMINATE).ok is False
    assert core.TransitionResult(core.TransitionResult.SUPERSEDED).ok is False
    assert core.TransitionResult(core.TransitionResult.COMMITTED).ok is True
    assert core.TransitionResult(core.TransitionResult.SATISFIED).ok is True


# --- 4. the table is data, and nothing is wired yet -------------------------

def test_transition_table_names_every_intent_the_design_uses():
    for intent in ("launch", "resume", "adopt", "retry", "rescan_start",
                   "rescan_end", "pause", "pause_reached", "continue",
                   "stop_cancel", "stop_exit", "abort_launch", "worker_end",
                   "worker_failed", "monitor_end", "lost", "owner_clear",
                   "heartbeat", "progress"):
        assert intent in core.TRANSITIONS, intent


def test_the_code_that_needs_a_receipt_is_marked_strict():
    """``require_replace`` semantics: terminal writes must land, progress need not."""
    strict = {name for name, (_from, must_land, _to) in core.TRANSITIONS.items()
              if must_land}
    assert "worker_end" in strict and "monitor_end" in strict
    assert "stop_cancel" in strict and "stop_exit" in strict
    assert "launch" in strict and "adopt" in strict
    assert "heartbeat" not in strict and "progress" not in strict


def test_transitions_outside_this_boundary_still_raise():
    """B1 installed the skeleton; B2 wired launch/adopt/owner_clear only.

    Everything else must keep raising so no caller depends on semantics that
    have not been settled (the terminal transitions land in B3).
    """
    for transition in ("worker_end", "monitor_end", "stop_cancel", "retry"):
        with pytest.raises(NotImplementedError):
            core.apply_runtime_transition(transition, job_id="any")


#: Call sites that are deliberately migrated to the single entry point.  Wiring
#: a new one is a decision, not an accident: update this set in the same commit
#: so the boundary being crossed is visible in review.
WIRED_CALL_SITES = {
    "folith/desktop/engine_supervisor.py",   # B2: monitor owner cleanup
    "folith/engine/worker_runtime.py",       # B2: worker takeover (adopt)
}


def test_only_the_declared_call_sites_use_the_entry_point():
    """Every production caller of `apply_runtime_transition` must be declared."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    offenders = []
    for path in list(root.glob("folith/**/*.py")) + [root / "core.py"]:
        if path.name == "runtime_state.py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "apply_runtime_transition(" in text:
            name = path.relative_to(root).as_posix()
            if name not in WIRED_CALL_SITES:
                offenders.append(name)
    assert offenders == [], f"undeclared call site(s): {offenders}"
