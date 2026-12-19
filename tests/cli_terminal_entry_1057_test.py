"""#1057: terminal entry, explicit connection test and executable recovery hints."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

KEY = "SYNTHETIC-1057-CONNECTION-KEY"
KEY_ENV = "FOLITH_1057_TEST_KEY"
FIXED_STAMP = "2026-12-18T00:00:00+00:00"
MANUSCRIPT = "SECRET-MANUSCRIPT-1057-不要发送"


class _ProviderServer:
    def __init__(self) -> None:
        self.mode = "ok"
        self.requests: list[dict] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802 - stdlib handler name
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8", "replace")
                owner.requests.append({
                    "path": self.path,
                    "body": body,
                    "authorization": self.headers.get("Authorization") or "",
                })
                if owner.mode == "sleep":
                    time.sleep(1.5)
                if owner.mode == "auth":
                    payload = {"error": {
                        "message": "Incorrect API key provided",
                        "type": "invalid_request_error",
                        "param": None, "code": "invalid_api_key",
                    }}
                    data = json.dumps(payload).encode("utf-8")
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    try:
                        self.wfile.write(data)
                    except OSError:
                        pass
                    return
                payload = {
                    "id": "chatcmpl-1057",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "local-model",
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": "OK"},
                        "finish_reason": "stop",
                    }],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                              "total_tokens": 2},
                }
                data = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


@pytest.fixture()
def provider_server():
    server = _ProviderServer()
    try:
        yield server
    finally:
        server.close()


def _env(data_dir: Path | None = None, *, key: str | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    if data_dir is not None:
        env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
        env["FOLITH_OUTPUT_DIR"] = str(data_dir)
    env.pop(KEY_ENV, None)
    if key is not None:
        env[KEY_ENV] = key
    return env


def _run_cli(args: list[str], *, data_dir: Path, key: str | None = None,
             script: str | None = None, timeout: float = 30.0
             ) -> subprocess.CompletedProcess[str]:
    env = _env(data_dir, key=key)
    command = ([sys.executable, "-m", "folith.cli", *args] if script is None
               else [sys.executable, "-c", script, *args])
    return subprocess.run(command, cwd=str(ROOT), env=env, capture_output=True,
                          text=True, encoding="utf-8", check=False, timeout=timeout)


def _json_stdout(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


def _add_connection(data_dir: Path, *, name: str, model: str, base_url: str,
                    key: str | None = KEY) -> dict:
    args = ["connections", "add", "--name", name, "--provider", "OpenAI",
            "--model", model, "--base-url", base_url, "--json",
            "--data-dir", str(data_dir)]
    if key is not None:
        args += ["--api-key-env", KEY_ENV]
    result = _run_cli(args, data_dir=data_dir, key=key)
    assert result.returncode == 0, (result.stdout, result.stderr)
    return _json_stdout(result)


def _seed_job(data_dir: Path, job_id: str, *, p2_done: bool = True) -> None:
    import core
    from folith.storage import job_repository

    old = core.OUTPUT_DIR
    try:
        core.OUTPUT_DIR = data_dir
        state = core.new_job_state("书稿 样章.docx")
        state.update({
            "project_id": "project-1057",
            "target_lang": "English",
            "created_at": FIXED_STAMP,
            "updated_at": FIXED_STAMP,
            "paras": ["你好，世界。"],
            "pairs": [{"source": "你好，世界。", "target": "Hello, world."}],
            "p1_done": True,
            "p2_done": p2_done,
        })
        job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    finally:
        core.OUTPUT_DIR = old


def _split_command(command: str) -> list[str]:
    if os.name != "nt":
        return shlex.split(command)
    tokens = shlex.split(command, posix=False)
    return [
        token[1:-1] if len(token) >= 2 and token[0] == token[-1] == '"'
        else token
        for token in tokens
    ]


def _execute_recovery(command: str, data_dir: Path) -> subprocess.CompletedProcess[str]:
    tokens = _split_command(command)
    assert tokens and tokens[0] == "folith", command
    env = _env(data_dir)
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *tokens[1:]],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8",
        check=False, timeout=30)


# ---------------------------------------------------------------------------
# Root help / version / schema without Qt
# ---------------------------------------------------------------------------

_NO_QT = r"""
import builtins, sys
real_import = builtins.__import__
def blocked(name, *args, **kwargs):
    if name == "PySide6" or name.startswith("PySide6."):
        raise ImportError("PySide6 is deliberately unavailable")
    return real_import(name, *args, **kwargs)
builtins.__import__ = blocked
from folith.qt.app import main
try:
    code = main(sys.argv[1:])
except SystemExit as exc:
    code = exc.code
raise SystemExit(0 if code is None else code)
"""


def test_root_help_version_and_schema_run_without_qt(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    help_result = _run_cli(["--help"], data_dir=data_dir, script=_NO_QT)
    assert help_result.returncode == 0, (help_result.stdout, help_result.stderr)
    assert "usage: folith" in help_result.stdout
    assert "folith-qt" not in help_result.stdout
    for name in ("jobs", "run", "export", "schema", "connections", "doctor"):
        assert name in help_result.stdout
    assert "--version" in help_result.stdout
    assert "快速上手" in help_result.stdout

    version = _run_cli(["--version"], data_dir=data_dir, script=_NO_QT)
    assert version.returncode == 0, (version.stdout, version.stderr)
    assert version.stdout.strip().startswith("folith ")
    assert version.stdout.strip() != "folith unknown"

    schema = _run_cli(["schema", "--json"], data_dir=data_dir, script=_NO_QT)
    assert schema.returncode == 0, (schema.stdout, schema.stderr)
    payload = _json_stdout(schema)
    assert payload["command"] == "schema"
    assert "connections" in [row["name"] for row in payload["commands"]]
    assert "<job>" not in json.dumps(payload, ensure_ascii=False)


def test_root_cli_flags_route_to_cli_but_desktop_entries_do_not():
    from folith.cli import is_cli_invocation

    assert is_cli_invocation(["--help"])
    assert is_cli_invocation(["-h"])
    assert is_cli_invocation(["--version"])
    assert not is_cli_invocation([])
    assert not is_cli_invocation(["--smoke"])
    assert not is_cli_invocation(["--engine-host"])
    assert not is_cli_invocation(["--selfcheck-lazy-imports"])
    assert not is_cli_invocation(["书.epub"])


# ---------------------------------------------------------------------------
# connections test
# ---------------------------------------------------------------------------

def test_connections_test_local_success_does_not_send_manuscript_or_key(
        tmp_path, provider_server):
    data_dir = tmp_path / "连接 数据"
    data_dir.mkdir()
    manuscript = tmp_path / "书稿 私密.txt"
    manuscript.write_text(MANUSCRIPT, encoding="utf-8")
    _add_connection(data_dir, name="译者 连接", model="local-model",
                    base_url=provider_server.base_url)
    result = _run_cli(
        ["connections", "test", "--connection", "译者 连接", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir, key=KEY)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json_stdout(result)
    assert payload["schema_version"] == 1
    assert payload["command"] == "connections"
    assert payload["action"] == "test"
    assert payload["ok"] is True and payload["status"] == "ok"
    assert payload["connection"]["name"] == "译者 连接"
    assert payload["connection"]["provider"] == "OpenAI"
    assert isinstance(payload["latency_seconds"], (int, float))
    assert payload["latency_seconds"] >= 0
    stream = result.stdout + "\n" + result.stderr
    assert KEY not in stream
    assert MANUSCRIPT not in stream
    assert provider_server.requests, "local provider must receive the minimal probe"
    probe = provider_server.requests[-1]
    assert probe["path"].endswith("/chat/completions")
    assert MANUSCRIPT not in probe["body"]
    assert probe["authorization"].startswith("Bearer ")

    # Local loopback remains allowed even when Privacy Mode is on.
    (data_dir / "privacy_mode.json").write_text(
        json.dumps({"enabled": True, "disable_id": ""}), encoding="utf-8")
    loopback = _run_cli(
        ["connections", "test", "--connection", "译者 连接", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir, key=KEY)
    assert loopback.returncode == 0, (loopback.stdout, loopback.stderr)
    loop_payload = _json_stdout(loopback)
    assert loop_payload["ok"] is True and loop_payload["status"] == "ok"

    human = _run_cli(
        ["connections", "test", "--connection", "译者 连接",
         "--data-dir", str(data_dir)], data_dir=data_dir, key=KEY)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "结果：正常" in human.stdout
    assert KEY not in human.stdout + human.stderr


def test_connections_test_auth_failure_and_timeout_are_classified(
        tmp_path, provider_server):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _add_connection(data_dir, name="auth failed", model="local-model",
                    base_url=provider_server.base_url)

    provider_server.mode = "auth"
    auth = _run_cli(
        ["connections", "test", "--connection", "auth failed", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir, key=KEY)
    assert auth.returncode == 1, (auth.stdout, auth.stderr)
    auth_payload = _json_stdout(auth)
    assert auth_payload["ok"] is False
    assert auth_payload["status"] == "invalid_api_key"
    assert auth_payload["error"]["code"] == "invalid_api_key"
    assert KEY not in auth.stdout + auth.stderr

    provider_server.mode = "sleep"
    started = time.monotonic()
    slow = _run_cli(
        ["connections", "test", "--connection", "auth failed", "--timeout", "0.25",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir, key=KEY,
        timeout=10)
    elapsed = time.monotonic() - started
    assert slow.returncode == 1, (slow.stdout, slow.stderr)
    slow_payload = _json_stdout(slow)
    assert slow_payload["ok"] is False
    assert slow_payload["status"] == "timeout"
    assert slow_payload["error"]["code"] == "timeout"
    assert elapsed < 5.0, f"timeout probe took {elapsed:.2f}s"
    assert KEY not in slow.stdout + slow.stderr


def test_connections_test_privacy_blocks_before_network(tmp_path):
    data_dir = tmp_path / "隐私 数据"
    data_dir.mkdir()
    _add_connection(data_dir, name="远程", model="gpt-5",
                    base_url="https://relay.invalid/v1")
    (data_dir / "privacy_mode.json").write_text(
        json.dumps({"enabled": True, "disable_id": ""}), encoding="utf-8")
    started = time.monotonic()
    result = _run_cli(
        ["connections", "test", "--connection", "远程", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir, key=KEY)
    elapsed = time.monotonic() - started
    assert result.returncode == 3, (result.stdout, result.stderr)
    payload = _json_stdout(result)
    assert payload["ok"] is False and payload["status"] == "privacy_blocked"
    assert payload["error"]["code"] == "privacy_blocked"
    assert "doctor" in payload["error"]["next_command"]
    assert str(data_dir.resolve()) in _split_command(payload["error"]["next_command"])
    assert elapsed < 3.0
    assert KEY not in result.stdout + result.stderr


def test_connections_test_parameter_errors_json_returns_one_error_object(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _add_connection(data_dir, name="c", model="local-model",
                    base_url="http://127.0.0.1:9/v1")
    bad_flag = _run_cli(
        ["connections", "test", "--bogus", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir, key=KEY)
    assert bad_flag.returncode == 2
    lines = [line for line in bad_flag.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (lines, bad_flag.stderr)
    payload = json.loads(lines[0])
    assert payload["schema_version"] == 1
    assert payload["error"]["code"] == "invalid_arguments"
    assert "usage:" not in bad_flag.stderr

    bad_timeout = _run_cli(
        ["connections", "test", "--timeout", "0", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir, key=KEY)
    assert bad_timeout.returncode == 2
    payload = _json_stdout(bad_timeout)
    assert payload["error"]["code"] == "invalid_arguments"
    assert str(data_dir.resolve()) in _split_command(payload["error"]["next_command"])

    missing = _run_cli(
        ["connections", "test", "--connection", "不存在", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir, key=KEY)
    assert missing.returncode == 2
    payload = _json_stdout(missing)
    assert payload["error"]["code"] == "connection_missing"
    assert "<job>" not in payload["error"]["next_command"]


# ---------------------------------------------------------------------------
# executable error recovery with spaces / Chinese paths
# ---------------------------------------------------------------------------

def test_export_lock_timeout_recovery_replays_source_and_output_directly(
        tmp_path):
    data_dir = tmp_path / "数据 目录 with space"
    data_dir.mkdir()
    output_dir = tmp_path / "导出 目录 with space"
    job_id = "job-导出 1"
    _seed_job(data_dir, job_id)
    state_path = data_dir / job_id / "state.json"
    state_before = state_path.read_bytes()

    holder_script = "\n".join([
        "import sys, time, core",
        "from pathlib import Path",
        "core.OUTPUT_DIR = Path(sys.argv[1])",
        "print('LOCKED', flush=True)",
        "with core.job_state_mutation_lock(sys.argv[2], timeout=5):",
        "    print('HELD', flush=True)",
        "    time.sleep(10)",
    ])
    env = _env(data_dir)
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_script, str(data_dir), job_id],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8")
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "LOCKED"
        time.sleep(0.2)
        locked = _run_cli(
            ["export", job_id, "--working", "--output", str(output_dir),
             "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    finally:
        holder.terminate()
        try:
            holder.wait(timeout=5)
        except subprocess.TimeoutExpired:
            holder.kill()
    assert locked.returncode == 1, (locked.stdout, locked.stderr)
    payload = _json_stdout(locked)
    assert payload["error"]["code"] == "lock_timeout"
    next_command = payload["error"]["next_command"]
    assert "<job>" not in next_command
    tokens = _split_command(next_command)
    assert tokens[0] == "folith"
    assert job_id in tokens
    assert "--working" in tokens
    assert "--output" in tokens and str(output_dir.resolve()) in tokens
    assert "--data-dir" in tokens and str(data_dir.resolve()) in tokens

    replayed = _execute_recovery(next_command, data_dir)
    assert replayed.returncode == 0, (replayed.stdout, replayed.stderr)
    assert output_dir.is_dir() and any(output_dir.iterdir())
    # Replaying export must not rerun translation or mutate task state.
    assert state_path.read_bytes() == state_before


def test_export_not_ready_and_missing_job_recovery_are_direct_and_safe(tmp_path):
    data_dir = tmp_path / "出错 数据 目录"
    data_dir.mkdir()
    job_id = "job-部分 1"
    _seed_job(data_dir, job_id, p2_done=False)
    state_path = data_dir / job_id / "state.json"
    state_before = state_path.read_bytes()
    result = _run_cli(
        ["export", job_id, "--working", "--output", str(tmp_path / "out 导出"),
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 5, (result.stdout, result.stderr)
    error = _json_stdout(result)["error"]
    assert error["code"] == "export_not_ready"
    assert "<job>" not in error["next_command"]
    tokens = _split_command(error["next_command"])
    assert job_id in tokens and "--data-dir" in tokens
    assert str(data_dir.resolve()) in tokens
    followed = _execute_recovery(error["next_command"], data_dir)
    assert followed.returncode == 0, (followed.stdout, followed.stderr)
    assert _json_stdout(followed)["job_id"] == job_id
    assert state_path.read_bytes() == state_before

    missing = _run_cli(
        ["status", "missing job", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert missing.returncode == 2
    missing_error = _json_stdout(missing)["error"]
    assert missing_error["code"] == "job_not_found"
    assert "<job>" not in missing_error["next_command"]
    followed = _execute_recovery(missing_error["next_command"], data_dir)
    assert followed.returncode == 0, (followed.stdout, followed.stderr)
    assert str(data_dir.resolve()) in _split_command(missing_error["next_command"])


def test_run_privacy_block_recovery_points_to_offline_doctor_not_rerun(tmp_path):
    data_dir = tmp_path / "隐私 data"
    data_dir.mkdir()
    _add_connection(data_dir, name="远程", model="gpt-5",
                    base_url="https://relay.invalid/v1")
    (data_dir / "privacy_mode.json").write_text(
        json.dumps({"enabled": True, "disable_id": ""}), encoding="utf-8")
    book = tmp_path / "书稿 测试.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    result = _run_cli(
        ["run", str(book), "--target", "English", "--connection", "远程",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir, key=KEY)
    assert result.returncode == 3, (result.stdout, result.stderr)
    error = _json_stdout(result)["error"]
    assert error["code"] == "privacy_blocked"
    assert "<job>" not in error["next_command"]
    tokens = _split_command(error["next_command"])
    assert tokens[:2] == ["folith", "doctor"]
    assert "--data-dir" in tokens and str(data_dir.resolve()) in tokens
    followed = _execute_recovery(error["next_command"], data_dir)
    assert followed.returncode == 0, (followed.stdout, followed.stderr)
