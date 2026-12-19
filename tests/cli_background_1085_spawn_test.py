"""#1085: detached CLI worker spawn contract, testable without Windows.

The failure on Windows was "the job never issued a translation request": the
detached child reported ready while the worker was still queued/starting, and
on slow Windows runners the immediate pause landed before the first provider
call.  These tests pin the spawn arguments (detached creation flags, explicit
stdio, cwd, environment), the startup handshake and build-identity pinning so
the Windows-specific pieces stay covered on macOS/Linux CI.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from folith.application import cli_background  # noqa: E402
from folith.desktop import engine_host  # noqa: E402

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200


def test_windows_spawn_flags_and_explicit_stdio_redirect(monkeypatch):
    monkeypatch.setattr(subprocess, "DETACHED_PROCESS", DETACHED_PROCESS,
                        raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP",
                        CREATE_NEW_PROCESS_GROUP, raising=False)
    kwargs = cli_background._popen_kwargs(windows=True)
    assert kwargs["creationflags"] == (
        DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert kwargs["close_fds"] is True
    assert kwargs["cwd"] == cli_background._working_directory()
    assert "start_new_session" not in kwargs
    assert "shell" not in kwargs


def test_posix_spawn_uses_new_session_and_same_redirect(monkeypatch):
    kwargs = cli_background._popen_kwargs(windows=False)
    assert kwargs["start_new_session"] is True
    assert "creationflags" not in kwargs
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert kwargs["cwd"] == cli_background._working_directory()


def test_child_env_carries_job_data_connections_and_drops_engine_switch(
        monkeypatch, tmp_path):
    monkeypatch.setenv("FOLITH_ENGINE_PROCESS", "1")
    ready_file = tmp_path / "ready.json"
    env = cli_background._child_env(
        "job-1", tmp_path, "stub-conn", ready_file,
        reviewer_connection="review-conn",
        auxiliary_connection="aux-conn",
        vision_connection="vision-conn")
    assert env[cli_background.READY_ENV] == "1"
    assert env[cli_background.READY_FILE_ENV] == str(ready_file)
    assert env[cli_background.JOB_ENV] == "job-1"
    assert env[cli_background.DATA_ENV] == str(tmp_path)
    assert env[cli_background.CONNECTION_ENV] == "stub-conn"
    assert env[cli_background.REVIEWER_CONNECTION_ENV] == "review-conn"
    assert env[cli_background.AUXILIARY_CONNECTION_ENV] == "aux-conn"
    assert env[cli_background.VISION_CONNECTION_ENV] == "vision-conn"
    assert "FOLITH_ENGINE_PROCESS" not in env
    assert os.environ["FOLITH_ENGINE_PROCESS"] == "1"
    if not getattr(sys, "frozen", False):
        parts = env["PYTHONPATH"].split(os.pathsep)
        assert str(ROOT) in parts


def test_child_command_source_and_frozen_avoid_shell_quoting(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert cli_background._child_command() == [
        sys.executable, "-m", "folith.cli", "run"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert cli_background._child_command() == [sys.executable, "run"]
    kwargs = cli_background._popen_kwargs(windows=True)
    assert "shell" not in kwargs


def test_working_directory_is_stable_for_source_and_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert cli_background._working_directory() == str(ROOT)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "/opt/Folith/folith.exe")
    assert Path(cli_background._working_directory()).name == "Folith"


def test_spawn_worker_passes_command_env_stdio_and_cwd(monkeypatch, tmp_path):
    captured = {}

    class FakePopen:
        pid = 4321

        def __init__(self, command, **kwargs):
            captured["command"] = command
            captured["kwargs"] = kwargs
            ready = Path(kwargs["env"][cli_background.READY_FILE_ENV])
            ready.write_text(json.dumps({
                "ok": True, "job_id": "job-spawn", "pid": self.pid,
            }), encoding="utf-8")

        def poll(self):
            return None

        def terminate(self):
            pass

        def kill(self):
            pass

    monkeypatch.setattr(cli_background.subprocess, "Popen", FakePopen)
    proc, payload = cli_background._spawn_worker(
        "job-spawn", tmp_path, "stub-conn",
        reviewer_connection="review-conn",
        auxiliary_connection="aux-conn",
        vision_connection="vision-conn")
    assert proc.pid == 4321
    assert payload["ok"] is True
    assert captured["command"] == cli_background._child_command()
    kwargs = captured["kwargs"]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert kwargs["close_fds"] is True
    assert kwargs["cwd"] == cli_background._working_directory()
    env = kwargs["env"]
    assert env[cli_background.JOB_ENV] == "job-spawn"
    assert env[cli_background.DATA_ENV] == str(tmp_path)
    assert env[cli_background.CONNECTION_ENV] == "stub-conn"
    assert env[cli_background.REVIEWER_CONNECTION_ENV] == "review-conn"
    assert env[cli_background.AUXILIARY_CONNECTION_ENV] == "aux-conn"
    assert env[cli_background.VISION_CONNECTION_ENV] == "vision-conn"
    assert not Path(env[cli_background.READY_FILE_ENV]).exists()


def test_wait_worker_started_waits_out_queued_and_starting(monkeypatch):
    clock = {"now": 0.0}
    statuses = iter(["queued", "queued", "starting", "running"])

    class FakeCore:
        def load_runtime_state(self, _job_id):
            try:
                status = next(statuses)
            except StopIteration:
                status = "running"
            return {"status": status}

    monkeypatch.setattr(cli_background, "_core", lambda: FakeCore())
    monkeypatch.setattr(cli_background, "worker_alive", lambda _job_id: True)
    monkeypatch.setattr(cli_background.time, "monotonic",
                        lambda: clock["now"])
    monkeypatch.setattr(
        cli_background.time, "sleep",
        lambda seconds: clock.__setitem__("now", clock["now"] + seconds))
    cli_background._wait_worker_started("job-start", timeout=1.0)
    assert clock["now"] > 0


def test_wait_worker_started_returns_when_worker_dies(monkeypatch):
    monkeypatch.setattr(
        cli_background, "_core",
        lambda: type("FakeCore", (), {
            "load_runtime_state": lambda self, _job_id: {"status": "starting"},
        })())
    monkeypatch.setattr(cli_background, "worker_alive", lambda _job_id: False)
    cli_background._wait_worker_started("job-dead", timeout=10.0)


def test_background_worker_pins_build_identity(monkeypatch, tmp_path):
    ready_file = tmp_path / "ready.json"
    calls = []
    monkeypatch.setenv(cli_background.READY_FILE_ENV, str(ready_file))
    monkeypatch.setenv(cli_background.JOB_ENV, "job-pin")
    monkeypatch.setenv(cli_background.DATA_ENV, str(tmp_path))
    monkeypatch.setattr(
        cli_background, "_start_detached_worker",
        lambda *_args, **_kwargs: None)
    monkeypatch.setattr(cli_background, "worker_alive", lambda _job_id: False)
    monkeypatch.setattr(
        engine_host, "pin_build_identity",
        lambda fallback=engine_host.FALLBACK_BUILD_ID: calls.append(fallback)
        or fallback)
    assert cli_background.background_worker_main() == 0
    assert calls == ["cli-background"]
    payload = json.loads(ready_file.read_text(encoding="utf-8"))
    assert payload["ok"] is True


def test_pin_build_identity_accepts_explicit_fallback(monkeypatch):
    previous = os.environ.pop(engine_host.BUILD_ID_ENV, None)
    try:
        monkeypatch.setattr(
            "folith.desktop.paths.build_info", lambda: {})
        assert engine_host.pin_build_identity("cli-background") == \
            "cli-background"
        assert os.environ[engine_host.BUILD_ID_ENV] == "cli-background"
    finally:
        if previous is None:
            os.environ.pop(engine_host.BUILD_ID_ENV, None)
        else:
            os.environ[engine_host.BUILD_ID_ENV] = previous
