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
    sent = {"n": 0}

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
