"""OC-65: folith wait (read-only wait) and folith doctor (pre-start checks)."""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import core  # noqa: E402
from cli_contract_test import _assert_matches_schema  # noqa: E402
from folith.cli.schema import COMMANDS  # noqa: E402
from folith.command_line import status_command  # noqa: E402
from folith.storage import job_repository  # noqa: E402

SYNTHETIC_KEY = "SYNTHETIC-WAIT-DOCTOR-4d9a1c"
REVIEWER_KEY = SYNTHETIC_KEY + "-reviewer"
URL_PASSWORD = "DOCTOR-URL-PW-77c"
URL_QUERY = "DOCTOR-URL-QUERY-99d"
FIXED_STAMP = "2026-12-16T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old


def _env(data_dir: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if data_dir is not None:
        env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
        env.pop("FOLITH_OUTPUT_DIR", None)
    return env


def _run_cli(args: list[str], *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (result.stdout, result.stderr)
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


def _tree_hash(root: Path) -> dict[str, str]:
    return {path.relative_to(root).as_posix(): (
        "dir" if path.is_dir() else str(hashlib.sha256(path.read_bytes()).hexdigest()))
        for path in sorted(root.rglob("*"))}


def _seed_job(data_dir: Path, job_id: str, *, findings: list[dict] | None = None,
              filename: str = "等待 样书.docx") -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(filename)
    state.update({
        "target_lang": "English", "report_enabled": False,
        "created_at": FIXED_STAMP, "updated_at": FIXED_STAMP,
        "p1_done": True, "p2_done": True, "delivery_status": "draft",
        "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        "findings": list(findings or []),
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)


def _write_runtime(data_dir: Path, job_id: str, payload: dict) -> None:
    (data_dir / job_id / "runtime_state.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _write_provider_config(data_dir: Path, *, key: str = SYNTHETIC_KEY,
                           base_url: str | None = None,
                           connections: list[dict] | None = None,
                           roles: dict | None = None) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    if base_url is None:
        base_url = (f"https://relay-user:{URL_PASSWORD}@relay.invalid/v1"
                    f"?key={URL_QUERY}")
    payload: dict = {
        "provider": "OpenAI", "model": "gpt-5", "api_key": key,
        "base_url": base_url, "reasoning_effort": "medium",
        "reviewer": {
            "provider": "OpenAI", "model": "gpt-5-mini",
            "api_key": REVIEWER_KEY, "base_url": "https://relay.invalid/v1",
        },
    }
    if connections is not None:
        payload["connections"] = connections
    if roles is not None:
        payload["connection_roles"] = roles
    (data_dir / "provider_config.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _assert_schema(command: str, payload: dict) -> None:
    _assert_matches_schema(payload, COMMANDS[command]["result_schema"], path=f"$.{command}")


# ---------------------------------------------------------------------------
# wait
# ---------------------------------------------------------------------------

def test_wait_completed_job_exits_0_and_is_read_only(tmp_path):
    data_dir = tmp_path / "data"
    _seed_job(data_dir, "wait-done")
    before = _tree_hash(data_dir)
    result = _run_cli(["wait", "wait-done", "--json", "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    _assert_schema("wait", payload)
    assert payload["job_id"] == "wait-done"
    assert payload["status"] == "completed"
    assert payload["until"] == "any" and payload["reached"] == "done"
    assert payload["blocking_count"] == 0
    assert _tree_hash(data_dir) == before

    human = _run_cli(["wait", "wait-done", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert human.returncode == 0
    assert "任务：wait-done" in human.stdout and "状态：completed" in human.stdout


def test_wait_human_states_exit_3_and_report_reached_human(tmp_path):
    blocked_dir = tmp_path / "blocked"
    _seed_job(blocked_dir, "job-blocked", findings=[{
        "type": "check", "severity": "blocking", "segment_index": 0,
        "summary": "需要人工确认", "resolved": False,
    }])
    before = _tree_hash(blocked_dir)
    blocked = _run_cli(
        ["wait", "job-blocked", "--until", "human", "--json", "--data-dir", str(blocked_dir)],
        data_dir=blocked_dir)
    assert blocked.returncode == 3, (blocked.stdout, blocked.stderr)
    payload = _json(blocked)
    _assert_schema("wait", payload)
    assert payload["status"] == "completed" and payload["blocking_count"] >= 1
    assert payload["reached"] == "human" and payload["can_deliver"] is False
    assert _tree_hash(blocked_dir) == before
    blocked_done = _run_cli(
        ["wait", "job-blocked", "--until", "done", "--json", "--data-dir", str(blocked_dir)],
        data_dir=blocked_dir)
    assert blocked_done.returncode == 3
    assert _json(blocked_done)["reached"] == "human"

    paused_dir = tmp_path / "paused"
    _seed_job(paused_dir, "job-paused")
    _write_runtime(paused_dir, "job-paused", {
        "status": "paused", "phase": "paused", "phase_label": "等待人工",
        "worker": {"owner_pid": None, "worker_id": None}})
    paused = _run_cli(
        ["wait", "job-paused", "--json", "--data-dir", str(paused_dir)],
        data_dir=paused_dir)
    assert paused.returncode == 3, (paused.stdout, paused.stderr)
    payload = _json(paused)
    _assert_schema("wait", payload)
    assert payload["status"] == "paused" and payload["reached"] == "human"
    assert payload["next_action"].startswith("gui:")


def test_wait_until_conditions_and_timeout_exit_4(tmp_path):
    done_dir = tmp_path / "done"
    _seed_job(done_dir, "job-done")
    done = _run_cli(
        ["wait", "job-done", "--until", "done", "--json", "--data-dir", str(done_dir)],
        data_dir=done_dir)
    assert done.returncode == 0
    assert _json(done)["reached"] == "done"

    human_timeout = _run_cli(
        ["wait", "job-done", "--until", "human", "--timeout", "0.05", "--json",
         "--data-dir", str(done_dir)], data_dir=done_dir)
    assert human_timeout.returncode == 4, (human_timeout.stdout, human_timeout.stderr)
    error = _json(human_timeout)["error"]
    assert error["code"] == "interrupted" and error["hint"] and error["next_command"]

    paused_dir = tmp_path / "paused"
    _seed_job(paused_dir, "job-paused")
    _write_runtime(paused_dir, "job-paused", {
        "status": "paused", "phase": "paused", "phase_label": "等待人工",
        "worker": {"owner_pid": None, "worker_id": None}})
    before = _tree_hash(paused_dir)
    timeout = _run_cli(
        ["wait", "job-paused", "--until", "done", "--timeout", "0.05", "--json",
         "--data-dir", str(paused_dir)], data_dir=paused_dir)
    assert timeout.returncode == 4
    assert _json(timeout)["error"]["code"] == "interrupted"
    assert _tree_hash(paused_dir) == before


def test_wait_missing_job_and_invalid_arguments(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    missing = _run_cli(["wait", "absent", "--json", "--data-dir", str(data_dir)],
                       data_dir=data_dir)
    assert missing.returncode == 2
    assert _json(missing)["error"]["code"] == "job_not_found"
    assert not (data_dir / "absent").exists()

    invalid = _run_cli(["wait", "absent", "--timeout", "-1", "--json",
                        "--data-dir", str(data_dir)], data_dir=data_dir)
    assert invalid.returncode == 2
    assert _json(invalid)["error"]["code"] == "invalid_arguments"
    bad_nan = _run_cli(["wait", "absent", "--timeout", "nan", "--json",
                        "--data-dir", str(data_dir)], data_dir=data_dir)
    assert bad_nan.returncode == 2
    assert _json(bad_nan)["error"]["code"] == "invalid_arguments"


def test_wait_job_polls_until_done_and_respects_live_worker(monkeypatch, tmp_path):
    from folith.application import cli_ops

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    snapshots = [
        {"job_id": "job-x", "status": "running", "blocking_count": 0},
        {"job_id": "job-x", "status": "completed", "blocking_count": 0},
    ]
    calls: list[str] = []
    seen = {"index": 0}

    def fake_status(job_id: str, resolved: Path) -> dict:
        calls.append(str(job_id))
        index = min(seen["index"], len(snapshots) - 1)
        seen["index"] += 1
        return dict(snapshots[index])

    monkeypatch.setattr(cli_ops, "job_status_view", fake_status)
    monkeypatch.setattr(cli_ops, "job_has_live_worker", lambda job_id: False)
    sleeps: list[float] = []
    monkeypatch.setattr(cli_ops.time, "sleep", lambda seconds: sleeps.append(seconds))

    payload = cli_ops.wait_job("job-x", data_dir, until="done", timeout=1.0)
    assert payload["status"] == "completed" and payload["reached"] == "done"
    assert calls == ["job-x", "job-x"] and sleeps == [0.05]

    # A terminal status is not "done" while a live worker is still shutting down.
    calls.clear()
    live_calls = {"count": 0}

    def fake_status_live(job_id: str, resolved: Path) -> dict:
        calls.append(str(job_id))
        return {"job_id": "job-x", "status": "completed", "blocking_count": 0}

    def fake_live(job_id: str) -> bool:
        live_calls["count"] += 1
        return live_calls["count"] == 1

    monkeypatch.setattr(cli_ops, "job_status_view", fake_status_live)
    monkeypatch.setattr(cli_ops, "job_has_live_worker", fake_live)
    payload = cli_ops.wait_job("job-x", data_dir, until="done", timeout=1.0)
    assert payload["reached"] == "done" and len(calls) == 2
    assert sleeps == [0.05, 0.05]


def test_wait_job_zero_timeout_raises_interrupted(monkeypatch, tmp_path):
    from folith.application import cli_ops

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(cli_ops, "job_status_view", lambda job_id, resolved: {
        "job_id": "job-x", "status": "running", "blocking_count": 0})
    monkeypatch.setattr(cli_ops, "job_has_live_worker", lambda job_id: False)
    with pytest.raises(cli_ops.CliCommandError) as caught:
        cli_ops.wait_job("job-x", data_dir, until="any", timeout=0)
    assert caught.value.code == "interrupted" and caught.value.exit_code == 4
    assert caught.value.next_command == status_command("job-x", data_dir)


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------

def test_doctor_reports_checks_without_keys_or_writes(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider_config(data_dir)
    before = _tree_hash(data_dir)
    result = _run_cli(["doctor", "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    _assert_schema("doctor", payload)
    assert payload["command"] == "doctor" and payload["data_dir"] == str(data_dir.resolve())
    checks = payload["checks"]
    assert checks["data_dir"]["ok"] is True
    assert checks["data_dir"]["path"] == str(data_dir.resolve())
    assert checks["connections"]["ok"] is True
    assert checks["connections"]["configured"] is True
    assert checks["connections"]["default"] == {
        "label": "OpenAI · gpt-5", "provider": "OpenAI", "model": "gpt-5"}
    assert checks["connections"]["saved_count"] == 0
    assert checks["connections"]["problem"] == "" and checks["connections"]["code"] == ""
    assert checks["privacy"]["enabled"] is False
    assert checks["privacy"]["blocked"] is False
    assert checks["ocr"]["backends"]
    assert {item["backend"] for item in checks["ocr"]["backends"]} == {
        "tesseract", "paddleocr", "online"}
    assert all(isinstance(item["available"], bool) for item in checks["ocr"]["backends"])
    assert _tree_hash(data_dir) == before
    secrets = {SYNTHETIC_KEY, REVIEWER_KEY, URL_PASSWORD, URL_QUERY}
    stream = result.stdout + "\n" + result.stderr
    human = _run_cli(["doctor", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert human.returncode == 0
    assert "数据目录：" in human.stdout and "OCR" in human.stdout
    for secret in secrets:
        assert secret not in stream
        assert secret not in human.stdout and secret not in human.stderr
    assert _tree_hash(data_dir) == before


def test_doctor_uses_saved_connection_role_without_keys(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider_config(
        data_dir,
        connections=[{
            "id": "conn-1", "name": "译者", "provider": "OpenAI", "model": "gpt-5",
            "api_key": SYNTHETIC_KEY,
            "base_url": f"https://u:{URL_PASSWORD}@relay.invalid/v1?key={URL_QUERY}",
            "reasoning_effort": "high",
        }],
        roles={"translation": "conn-1"})
    # Drop the top-level connection so only the saved connection role can resolve.
    cfg_path = data_dir / "provider_config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg.pop("provider", None)
    cfg.pop("model", None)
    cfg.pop("api_key", None)
    cfg.pop("base_url", None)
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    result = _run_cli(["doctor", "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    _assert_schema("doctor", payload)
    connection = payload["checks"]["connections"]
    assert connection["ok"] is True and connection["configured"] is True
    assert connection["default"] == {
        "label": "译者", "provider": "OpenAI", "model": "gpt-5"}
    assert connection["saved_count"] == 1
    assert connection["saved"] == [{
        "id": "conn-1", "name": "译者", "model": "gpt-5", "reasoning_effort": "high"}]
    for secret in (SYNTHETIC_KEY, REVIEWER_KEY, URL_PASSWORD, URL_QUERY):
        assert secret not in result.stdout + result.stderr


def test_doctor_missing_connection_is_reported_without_writes(tmp_path):
    data_dir = tmp_path / "empty"
    data_dir.mkdir()
    before = _tree_hash(data_dir)
    result = _run_cli(["doctor", "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    _assert_schema("doctor", payload)
    assert payload["ok"] is False
    connection = payload["checks"]["connections"]
    assert connection["ok"] is False and connection["configured"] is False
    assert connection["code"] == "connection_missing"
    assert connection["problem"] and connection["default"] is None
    assert payload["checks"]["privacy"]["enabled"] is False
    assert payload["checks"]["privacy"]["blocked"] is False
    assert _tree_hash(data_dir) == before


def test_doctor_privacy_blocked_and_loopback(tmp_path):
    blocked_dir = tmp_path / "blocked"
    _write_provider_config(blocked_dir)
    (blocked_dir / "privacy_mode.json").write_text(
        json.dumps({"enabled": True, "disable_id": ""}), encoding="utf-8")
    blocked = _run_cli(["doctor", "--json", "--data-dir", str(blocked_dir)],
                       data_dir=blocked_dir)
    assert blocked.returncode == 0
    payload = _json(blocked)
    _assert_schema("doctor", payload)
    privacy = payload["checks"]["privacy"]
    assert privacy["enabled"] is True and privacy["online_required"] is True
    assert privacy["blocked"] is True and privacy["ok"] is False
    assert privacy["reason"]
    assert payload["ok"] is False

    local_dir = tmp_path / "local"
    _write_provider_config(local_dir, base_url="http://127.0.0.1:9/v1")
    (local_dir / "privacy_mode.json").write_text(
        json.dumps({"enabled": True, "disable_id": ""}), encoding="utf-8")
    local = _run_cli(["doctor", "--json", "--data-dir", str(local_dir)], data_dir=local_dir)
    assert local.returncode == 0
    privacy = _json(local)["checks"]["privacy"]
    # A loopback endpoint is still a possible forwarding gateway (#1066): it
    # must not be reported as "no external egress", but an unmarked local
    # model remains usable while Privacy Mode is on.
    assert privacy["enabled"] is True and privacy["online_required"] is True
    assert privacy["endpoint_local"] is True
    assert privacy["may_forward"] is True
    assert privacy["forwards_to_cloud"] is False
    assert privacy["egress"] == "local_endpoint_unconfirmed"
    assert privacy["blocked"] is False and privacy["ok"] is True


def test_doctor_unusable_data_dir_exits_2_and_creates_nothing(tmp_path):
    missing = tmp_path / "不存在 目录"
    result = _run_cli(["doctor", "--json", "--data-dir", str(missing)],
                      data_dir=tmp_path / "other")
    assert result.returncode == 2
    assert _json(result)["error"]["code"] == "data_dir_unusable"
    assert not missing.exists()


def test_doctor_does_not_open_sockets_and_scrubs_errors(monkeypatch, tmp_path):
    from folith.application import cli_ops

    data_dir = tmp_path / "data"
    _write_provider_config(data_dir)

    def fail(*args, **kwargs):
        raise AssertionError("doctor attempted network I/O")

    monkeypatch.setattr(socket.socket, "connect", fail)
    monkeypatch.setattr(socket.socket, "connect_ex", fail)
    report = cli_ops.doctor_report(data_dir)
    text = json.dumps(report, ensure_ascii=False)
    for secret in (SYNTHETIC_KEY, REVIEWER_KEY, URL_PASSWORD, URL_QUERY):
        assert secret not in text


def test_wait_works_without_pyside6_importable(tmp_path):
    data_dir = tmp_path / "data"
    _seed_job(data_dir, "wait-job")
    script = r"""
import builtins, sys
real_import = builtins.__import__
def blocked(name, *args, **kwargs):
    if name == "PySide6" or name.startswith("PySide6."):
        raise ImportError("PySide6 is deliberately unavailable")
    return real_import(name, *args, **kwargs)
builtins.__import__ = blocked
from folith.qt.app import main
code = main(sys.argv[1:])
assert "PySide6" not in sys.modules
raise SystemExit(code)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, "wait", "wait-job", "--json",
         "--data-dir", str(data_dir)],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    assert payload["job_id"] == "wait-job" and payload["reached"] == "done"
