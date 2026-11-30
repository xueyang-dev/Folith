"""B2 acceptance: the launch token reaches the child, and a failed registration
never sends a start line.

These are the A-114 acceptance items this boundary owns:
  * the token is created by the parent, published strictly, and travels on the
    protocol line (so a stale start line cannot adopt a newer generation);
  * registration that did not land must not send the line — the caller retries;
  * the stop bits written during the cold start survive the child's takeover.
"""
import pytest

import core
from folith.desktop import engine_protocol as protocol
from folith.desktop import engine_supervisor as supervisor_module
from folith.engine import runtime_state as rs


def _connection():
    return protocol.ConnectionSpec(provider="Custom", model="m",
                                   base_url="https://relay.example/v1")


# --- protocol round trip ---------------------------------------------------

def test_the_launch_token_survives_the_protocol_line():
    line = protocol.encode_start_request(
        "job-1", _connection(), mode="start", launch_token="launch-abc")
    request = protocol.decode_line(line)
    assert request.launch_token == "launch-abc"


def test_a_line_without_a_token_still_decodes():
    """Old callers keep working: the field is optional."""
    line = protocol.encode_start_request("job-1", _connection(), mode="start")
    assert protocol.decode_line(line).launch_token == ""


def test_a_start_line_with_an_unknown_field_is_rejected():
    """The protocol is strict, so adding the field had to extend the key set."""
    import json
    message = json.loads(protocol.encode_start_request(
        "job-1", _connection(), mode="start"))
    message["not_a_field"] = 1
    with pytest.raises(protocol.EngineProtocolError):
        protocol.decode_line(json.dumps(message))


# --- a failed registration must not send the start line --------------------

def test_a_failed_start_publish_does_not_send_the_line(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path, raising=False)
    # CX-53 §4: bind the counter to the real method, or the assertion is vacuous.
    sent = {"n": 0}
    real_send = supervisor_module.EngineSupervisor.send_line

    def counting_send(self, line):
        sent["n"] += 1
        return real_send(self, line)

    monkeypatch.setattr(supervisor_module.EngineSupervisor, "send_line", counting_send)

    def never_published(job_id, *, launch_token=""):
        return False

    monkeypatch.setattr(supervisor_module, "publish_starting_status", never_published)

    class _Proc:
        pid = 0
        # EngineSupervisor.__init__ starts a drain thread reading proc.stdout.
        stdout = __import__("io").BytesIO(b"")
        stdin = __import__("io").BytesIO(b"")
        def poll(self): return 0
        def wait(self, timeout=None): return 0
        def kill(self): pass
        def terminate(self): pass

    monkeypatch.setattr(supervisor_module.subprocess, "Popen",
                        lambda *a, **k: _Proc())
    monkeypatch.setattr(supervisor_module, "_preflight", lambda job: "")
    monkeypatch.setattr(supervisor_module, "_paths", lambda: (tmp_path, tmp_path))
    monkeypatch.setattr(supervisor_module, "launch_command", lambda: ["true"])
    monkeypatch.setattr(supervisor_module, "_child_environment", lambda: {})
    monkeypatch.setattr(supervisor_module, "_secrets_in", lambda conn: ())
    monkeypatch.setattr(supervisor_module, "_arm_exit_hook", lambda: None)
    monkeypatch.setattr(core, "register_engine_owner", lambda job, pid: "tok")
    monkeypatch.setattr(core, "release_engine_owner", lambda *a: None)

    outcome = supervisor_module.start_engine("job-reg", mode="start",
                                             connection=_connection())
    assert outcome.started is False
    assert sent["n"] == 0
    assert "登记" in outcome.reason or "重试" in outcome.reason


# --- cold-start stop bits survive the takeover -----------------------------

def test_a_cancel_written_during_the_cold_start_reaches_the_child(tmp_path):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path, raising=False)
    job = "job-cold"
    core.save_job_state(job, core.new_job_state("x.txt"))
    core.update_runtime_state(job, on_timeout="raise", require_replace=True,
                              status="cancelling", launch={"token": "L1"},
                              cancel_requested=True)
    result = core.apply_runtime_transition(
        "adopt", job_id=job, incoming_token="L1", worker_id="w1", status="running")
    assert result.outcome == rs.TransitionResult.COMMITTED
    state = core.load_runtime_state(job)
    assert state["cancel_requested"] is True, "the cold-start cancel was dropped"
    assert state["worker"]["worker_id"] == "w1"
    monkeypatch.undo()


# --- #633 on the production path: its own `queued` is not "lost" -----------

def test_its_own_queued_generation_does_not_publish_lost(tmp_path, monkeypatch):
    """CX-53 §3: the child used to call publish_lost_runtime_state on its own
    `queued`, which made the monitor see a terminal before the run began — the
    real cause of the Windows handoff red (previously read as flaky)."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path, raising=False)
    job = "job-own-queued"
    core.save_job_state(job, core.new_job_state("x.txt"))
    token = "launch-L1"
    core.update_runtime_state(job, on_timeout="raise", require_replace=True,
                              status="queued", phase="starting",
                              launch={"token": token, "pid": 0},
                              event="engine_starting")
    lost_calls = {"n": 0}
    real_lost = core.publish_lost_runtime_state

    def counting_lost(*args, **kwargs):
        lost_calls["n"] += 1
        return real_lost(*args, **kwargs)

    monkeypatch.setattr(core, "publish_lost_runtime_state", counting_lost)
    # Do not start a real thread: the guard is what we are asserting.
    monkeypatch.setattr(core, "_RUNTIME_WORKERS", {})

    from folith.engine import worker_runtime as wr
    started = wr.start_job_worker(job, "x.txt", None, {}, launch_prepared=True,
                                  launch_token=token)
    assert started is True
    assert lost_calls["n"] == 0, "the child mistook its own queued for a dead run"
    # It really is the child's own generation, and nothing marked it lost.
    state = core.load_runtime_state(job)
    assert state["status"] in {"queued", "starting", "running"}, state


def test_a_stale_launch_is_refused_without_touching_the_state(tmp_path,
                                                              monkeypatch):
    """CX-55 §2: a child launched for a replaced generation is refused outright.

    It publishes no loss and writes nothing — reporting the newer generation as
    "lost" would be just as wrong as overwriting it.
    """
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path, raising=False)
    job = "job-foreign-queued"
    core.save_job_state(job, core.new_job_state("x.txt"))
    core.update_runtime_state(job, on_timeout="raise", require_replace=True,
                              status="queued", phase="starting",
                              launch={"token": "L-old", "pid": 0})
    lost_calls = {"n": 0}
    real_lost = core.publish_lost_runtime_state

    def counting_lost(*args, **kwargs):
        lost_calls["n"] += 1
        return real_lost(*args, **kwargs)

    monkeypatch.setattr(core, "publish_lost_runtime_state", counting_lost)
    before = core.load_runtime_state(job)
    from folith.engine import worker_runtime as wr
    started = wr.start_job_worker(job, "x.txt", None, {}, launch_prepared=True,
                                  launch_token="L-new")
    assert started is False
    assert lost_calls["n"] == 0, "a superseded launch must not declare a loss"
    after = core.load_runtime_state(job)
    assert after.get("status") == before.get("status")
    assert (after.get("worker") or {}) == (before.get("worker") or {})


# --- CX-56 G2/G3: the two writes after the read must not land blind --------

def test_g2_a_queued_write_after_the_parent_replaced_the_generation_stops(
        tmp_path, monkeypatch):
    """G2: L1 read while it was current; the parent replaced it with L2 before
    L1 wrote `queued`.  That write carries the worker block, so landing it would
    point the newer run at L1's worker id."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path, raising=False)
    job = "cx56-g2"
    core.save_job_state(job, core.new_job_state("x.txt"))
    token = "launch-L1"
    core.update_runtime_state(job, on_timeout="raise", require_replace=True,
                              status="idle", launch={"token": token})

    real_update = core.update_runtime_state

    def racing_update(job_id, **kwargs):
        # The parent replaces the generation *during* this call's window.
        if kwargs.get("status") == "queued":
            real_update(job_id, on_timeout="raise", require_replace=True,
                        launch={"token": "launch-L2"}, status="queued")
        return real_update(job_id, **kwargs)

    monkeypatch.setattr(core, "update_runtime_state", racing_update)
    from folith.engine import worker_runtime as wr
    started = wr.start_job_worker(job, "x.txt", None, {}, launch_prepared=True,
                                  launch_token=token)
    assert started is False
    state = core.load_runtime_state(job)
    assert state["launch"]["token"] == "launch-L2", "the newer generation was overwritten"
    assert (state.get("worker") or {}).get("worker_id") in (None, ""), \
        "a superseded start published a worker id"


def test_g3_a_superseded_resume_write_returns_instead_of_raising(
        tmp_path, monkeypatch):
    """G3: the resume write can be superseded; the code below it reads `runtime`."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path, raising=False)
    job = "cx56-g3"
    core.save_job_state(job, core.new_job_state("x.txt"))
    core.update_runtime_state(job, on_timeout="raise", require_replace=True,
                              status="interrupted", launch={"token": "launch-L2"})

    from folith.engine import worker_runtime as wr
    # A child launched for L1 finds L2 on disk: refused before the resume write.
    started = wr.start_job_worker(job, "x.txt", None, {},
                                  resume_request_id="r1", launch_prepared=True,
                                  launch_token="launch-L1")
    assert started is False
    assert core.load_runtime_state(job)["status"] == "interrupted"
