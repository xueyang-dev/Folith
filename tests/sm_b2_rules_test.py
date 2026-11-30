"""B2 of the 0.8.5 state machine: the three start/stop rules CX-43 required.

CX-43 blocked B2 until generation qualification, cold-start stop bits and the
owner-cleanup receipt were "defined for real".  These are the pure decisions; no
production caller uses them yet, so this file is their whole contract.

Each rule is tested against the failure it exists to prevent, using the
scenarios CX-43 named explicitly.
"""
import pytest

import core
from folith.engine import runtime_state as rs


def _state(*, token="", status="queued", worker=None, **extra):
    state = {"status": status, "launch": {"token": token} if token else {},
             "worker": worker or {}}
    state.update(extra)
    return state


# --- rule 1: generation qualification --------------------------------------

def test_first_launch_over_no_record_commits():
    assert rs.qualify_generation(None, incoming_token="B",
                                 evidence=rs.OWNER_RELEASED) == rs.TransitionResult.COMMITTED


def test_same_token_is_a_replay_not_a_replacement():
    current = _state(token="A", status="running")
    assert rs.qualify_generation(current, incoming_token="A",
                                 evidence=rs.OWNER_ALIVE) == rs.TransitionResult.SATISFIED


def test_a_live_owner_is_not_replaced_even_with_a_user_request():
    """CX-43 rule 1: 'the user asked' is not evidence the old executor exited."""
    current = _state(token="A", status="running",
                     worker={"owner_pid": 4242, "worker_id": "wa"})
    assert rs.qualify_generation(current, incoming_token="B",
                                 evidence=rs.OWNER_ALIVE) == rs.TransitionResult.SUPERSEDED


def test_unknown_evidence_retries_instead_of_guessing():
    """A failed probe must not be read as 'no owner'."""
    current = _state(token="A", status="running")
    assert rs.qualify_generation(current, incoming_token="B",
                                 evidence=rs.OWNER_UNKNOWN) == rs.TransitionResult.INDETERMINATE


def test_a_provably_released_generation_is_replaced():
    current = _state(token="A", status="interrupted")
    assert rs.qualify_generation(current, incoming_token="B",
                                 evidence=rs.OWNER_RELEASED) == rs.TransitionResult.COMMITTED


# --- rule 2: cold-start stop bits ------------------------------------------

def test_same_generation_stop_bits_are_carried_over():
    current = _state(token="A", status="cancelling",
                     cancel_requested=True, worker={"owner_pid": 1, "worker_id": "wa"})
    kept = rs.preserve_cold_start_stops(current, incoming_token="A")
    assert kept == {"cancel_requested": True}


def test_all_three_bits_survive_a_same_generation_takeover():
    current = _state(token="A", status="pausing", pause_requested=True,
                     cancel_requested=True, exit_requested=True)
    assert rs.preserve_cold_start_stops(current, incoming_token="A") == {
        "pause_requested": True, "cancel_requested": True, "exit_requested": True}


def test_another_generations_stop_bits_are_not_carried():
    current = _state(token="OLD", status="cancelling", cancel_requested=True)
    assert rs.preserve_cold_start_stops(current, incoming_token="NEW") == {}


def test_no_record_carries_nothing():
    assert rs.preserve_cold_start_stops(None, incoming_token="A") == {}


# --- rule 2b: first takeover vs replay -------------------------------------

def test_unbound_or_own_worker_is_a_first_binding():
    assert rs.takeover_is_first_binding(_state(token="A"), incoming_token="A",
                                        worker_id="wa") is True
    assert rs.takeover_is_first_binding(
        _state(token="A", worker={"worker_id": "wa"}), incoming_token="A",
        worker_id="wa") is False   # already bound to me -> replay


def test_a_foreign_bound_worker_is_neither_replay_nor_first_takeover():
    current = _state(token="A", worker={"worker_id": "other"})
    assert rs.takeover_is_first_binding(current, incoming_token="A",
                                        worker_id="wa") is False


# --- rule 3: owner-cleanup receipt -----------------------------------------

def test_a_dirty_owner_block_is_a_real_write():
    current = _state(worker={"owner_pid": 99, "worker_id": "wa",
                             "lease_expires_at": "2026-01-01T00:00:00Z"})
    result = rs.owner_clear_receipt(current)
    assert result.outcome == rs.TransitionResult.COMMITTED
    assert result.reason == "owner_block_dirty"


def test_an_already_clean_block_is_satisfied():
    result = rs.owner_clear_receipt(_state(worker={}))
    assert result.outcome == rs.TransitionResult.SATISFIED
    assert result.reason == "owner_block_clean"


@pytest.mark.parametrize("field", ["owner_pid", "worker_id", "lease_expires_at"])
def test_any_single_trace_makes_the_block_dirty(field):
    current = _state(worker={field: 1 if field != "worker_id" else "wa"})
    assert rs.owner_clear_receipt(current).outcome == rs.TransitionResult.COMMITTED


# --- these stay dark until the boundary that needs them is wired -----------

def test_the_rules_are_not_wired_into_production_yet():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    names = ("qualify_generation(", "preserve_cold_start_stops(",
             "takeover_is_first_binding(", "owner_clear_receipt(")
    offenders = []
    for path in list(root.glob("folith/**/*.py")) + [root / "core.py"]:
        if path.name == "runtime_state.py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for name in names:
            if name in text:
                offenders.append(f"{path.relative_to(root).as_posix()}:{name}")
    assert offenders == [], f"B2 rules wired before their boundary: {offenders}"


def test_the_entry_point_still_refuses_unwired_transitions():
    with pytest.raises(NotImplementedError):
        core.apply_runtime_transition("worker_end", job_id="any")

# --- design §5.2-A: the queueing whitelist (CX-43 conflict 7) ---------------

def test_queueing_whitelist_excludes_completed_and_waiting_manual():
    assert rs.QUEUEABLE_FROM == frozenset(
        {"idle", "failed", "cancelled", "interrupted", "idle_incomplete"})
    assert "completed" not in rs.QUEUEABLE_FROM
    assert "waiting_manual" not in rs.QUEUEABLE_FROM


def test_every_queueable_state_is_one_resume_actions_allows():
    """`QUEUEABLE_FROM` must not contain a status the product cannot re-run."""
    for status in rs.QUEUEABLE_FROM:
        actions = core.RUNTIME_ACTIONS.get(status, ())
        assert ("resume" in actions) or status == "idle", (status, actions)

def test_no_token_record_is_treated_as_this_generation():
    """An in-process run has no launch token; its stop bits still belong to it."""
    current = _state(status="cancelling", cancel_requested=True)
    assert rs.preserve_cold_start_stops(current, incoming_token=None) == {
        "cancel_requested": True}
