"""B2 wiring: the three start/stop transitions through the single entry point.

Only `launch`, `adopt` and `owner_clear` are wired in this boundary; the rest
still raise.  The decision runs inside `update_runtime_state`'s write lock, so
these tests assert what actually reached disk, not what a callback computed.
"""
import pytest

import core
from folith.engine import runtime_state as rs


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path, raising=False)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path))
    return tmp_path


def _state(job_id):
    return core.load_runtime_state(job_id) or {}


def _seed(job_id, **fields):
    core.save_job_state(job_id, core.new_job_state("x.txt"))
    core.update_runtime_state(job_id, on_timeout="raise", require_replace=True, **fields)


# --- launch ----------------------------------------------------------------

def test_launch_over_no_record_writes_the_token(isolated):
    job = "b2-launch-new"
    core.save_job_state(job, core.new_job_state("x.txt"))
    result = core.apply_runtime_transition(
        "launch", job_id=job, incoming_token="B",
        evidence=rs.OWNER_RELEASED, status="queued", phase="starting")
    assert result.outcome == rs.TransitionResult.COMMITTED
    assert _state(job)["launch"]["token"] == "B"


def test_launch_is_superseded_by_a_live_owner(isolated):
    """A live executor is never replaced, and nothing is written."""
    job = "b2-launch-live"
    _seed(job, status="running", launch={"token": "A"},
          worker={"owner_pid": 4242, "worker_id": "wa"})
    before = _state(job)
    result = core.apply_runtime_transition(
        "launch", job_id=job, incoming_token="B",
        evidence=rs.OWNER_ALIVE, status="queued")
    assert result.outcome == rs.TransitionResult.SUPERSEDED
    assert _state(job) == before, "a superseded launch must not touch a byte"


def test_launch_with_unknown_evidence_writes_nothing(isolated):
    job = "b2-launch-unknown"
    # A legal `from` state, so the only thing that can decline is the evidence.
    _seed(job, status="interrupted", launch={"token": "A"})
    before = _state(job)
    result = core.apply_runtime_transition(
        "launch", job_id=job, incoming_token="B",
        evidence=rs.OWNER_UNKNOWN, status="queued")
    # CX-53 §2: "cannot tell" is its own answer, not "superseded" — the caller
    # may retry instead of giving up.
    assert result.outcome == rs.TransitionResult.INDETERMINATE
    assert _state(job) == before


def test_same_token_launch_is_a_replay(isolated):
    job = "b2-launch-replay"
    _seed(job, status="queued", launch={"token": "A"})
    result = core.apply_runtime_transition(
        "launch", job_id=job, incoming_token="A",
        evidence=rs.OWNER_RELEASED, status="queued")
    # CX-53 §2: a same-token replay is SATISFIED (the generation is already
    # there), not SUPERSEDED, and it still writes nothing.
    assert result.outcome == rs.TransitionResult.SATISFIED
    assert _state(job)["launch"]["token"] == "A"


# --- adopt -----------------------------------------------------------------

def test_first_takeover_binds_the_worker_and_keeps_stop_bits(isolated):
    """The child takes over its own queued generation without clearing requests."""
    job = "b2-adopt-first"
    _seed(job, status="cancelling", launch={"token": "A"}, cancel_requested=True)
    result = core.apply_runtime_transition(
        "adopt", job_id=job, incoming_token="A", worker_id="wa",
        status="running")
    assert result.outcome == rs.TransitionResult.COMMITTED
    state = _state(job)
    assert state["worker"]["worker_id"] == "wa"
    assert state["cancel_requested"] is True, "the pending cancel must survive"


def test_adopt_of_another_generations_token_writes_nothing(isolated):
    job = "b2-adopt-other"
    _seed(job, status="queued", launch={"token": "A"})
    before = _state(job)
    result = core.apply_runtime_transition(
        "adopt", job_id=job, incoming_token="B", worker_id="wb", status="running")
    assert result.outcome == rs.TransitionResult.SUPERSEDED
    assert _state(job) == before


def test_replay_of_an_already_bound_worker_still_advances(isolated):
    """Bound to *me*: a replay may still move `starting` -> `running`.

    Refusing here would leave the child's own `queued` uncommitted (CX-42).
    """
    job = "b2-adopt-replay"
    _seed(job, status="starting", launch={"token": "A"},
          worker={"owner_pid": 7, "worker_id": "wa"})
    result = core.apply_runtime_transition(
        "adopt", job_id=job, incoming_token="A", worker_id="wa", status="running")
    assert result.outcome == rs.TransitionResult.COMMITTED
    assert _state(job)["status"] == "running"
    assert _state(job)["worker"]["worker_id"] == "wa"


def test_adopt_cannot_steal_another_bound_worker(isolated):
    job = "b2-adopt-foreign"
    _seed(job, status="running", launch={"token": "A"},
          worker={"owner_pid": 7, "worker_id": "other"})
    before = _state(job)
    result = core.apply_runtime_transition(
        "adopt", job_id=job, incoming_token="A", worker_id="wa", status="running")
    assert result.outcome == rs.TransitionResult.SUPERSEDED
    assert _state(job) == before


# --- owner_clear -----------------------------------------------------------

def test_owner_clear_of_a_dirty_block_commits(isolated):
    job = "b2-clear-dirty"
    _seed(job, status="completed",
          worker={"owner_pid": 9, "worker_id": "wa", "lease_expires_at": "x"})
    result = core.apply_runtime_transition("owner_clear", job_id=job)
    assert result.outcome == rs.TransitionResult.COMMITTED
    assert _state(job)["worker"]["worker_id"] is None
    assert _state(job)["status"] == "completed", "clearing must not change status"


def test_owner_clear_of_a_clean_block_is_satisfied_without_a_write(isolated):
    job = "b2-clear-clean"
    _seed(job, status="completed", worker={"owner_pid": None, "worker_id": None})
    before = _state(job)
    result = core.apply_runtime_transition("owner_clear", job_id=job)
    assert result.outcome == rs.TransitionResult.SATISFIED
    assert _state(job) == before


# --- the guard and the unmigrated transitions -----------------------------

def test_a_newer_launch_blocks_an_old_generation_write(isolated):
    """`expect_launch_token` is the CX-26 guard: zero bytes change."""
    job = "b2-guard"
    _seed(job, status="running", launch={"token": "B"},
          worker={"owner_pid": 5, "worker_id": "wb"})
    before = _state(job)
    assert core.update_runtime_state(
        job, on_timeout="raise", expect_launch_token="A",
        status="interrupted") is None
    assert _state(job) == before


def test_a_legacy_record_without_a_token_is_allowed_through(isolated):
    job = "b2-guard-legacy"
    _seed(job, status="running")
    written = core.update_runtime_state(
        job, on_timeout="raise", expect_launch_token="A", status="interrupted")
    assert written is not None and _state(job)["status"] == "interrupted"


@pytest.mark.parametrize("transition", ["retry", "worker_end", "monitor_end",
                                        "stop_cancel", "stop_exit", "lost",
                                        "rescan_start"])
def test_unwired_transitions_still_raise(isolated, transition):
    job = "b2-unwired"
    core.save_job_state(job, core.new_job_state("x.txt"))
    with pytest.raises(NotImplementedError):
        core.apply_runtime_transition(transition, job_id=job)
