"""Protocol-core tests for the stdio MCP server (`python -m folith.mcp`).

The raw-message tests cover both eras without any third-party dependency.
The official SDK client test is optional: it runs only when the pinned
``mcp==2.4.0`` test dependency is installed on Python 3.11+.
"""
from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODERN = "2026-07-28"
LEGACY = "2025-11-25"


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": str(ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
        "QT_QPA_PLATFORM": "offscreen",
        "FOLITH_SKIP_ONBOARDING": "1",
        "CI": "1",
    })
    if extra:
        env.update(extra)
    return env


def _run_raw(text: str, *, timeout: float = 10.0,
             env_extra: dict[str, str] | None = None) -> tuple[int, list[dict], str, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "folith.mcp"],
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(ROOT),
        env=_env(env_extra),
        timeout=timeout,
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    payloads = [json.loads(line) for line in lines]
    return proc.returncode, payloads, proc.stdout, proc.stderr


def _run_messages(messages: list[dict],
                  env_extra: dict[str, str] | None = None) -> tuple[int, list[dict], str, str]:
    text = "".join(json.dumps(msg, ensure_ascii=False) + "\n" for msg in messages)
    return _run_raw(text, env_extra=env_extra)


def _seed_project_dir(tmp_path: Path, name: str = "协议测试项目") -> tuple[Path, str]:
    from folith import project as project_model

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    project = project_model.save_project(
        data_dir,
        project_model.empty_project(project_model.new_project_id(), name),
    )
    (data_dir / "mcp_access.json").write_text(json.dumps({
        "enabled": True,
        "project_ids": [project["project_id"]],
        "allow_suggestions": False,
        "export_dir": "",
    }), encoding="utf-8")
    return data_dir, str(project["project_id"])


TOOL_NAMES = [
    "list_projects", "list_tasks", "get_task_status",
    "get_segments", "get_findings",
    "lookup_terms", "search_memory", "get_style_guide",
    "export_review_copy", "submit_suggestions",
]


def _meta(version: str = MODERN) -> dict:
    return {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "raw-test", "version": "1.0"},
        }
    }


def _modern_request(request_id, method: str, *, version: str = MODERN,
                    params: dict | None = None) -> dict:
    body = _meta(version)
    if params is not None:
        body.update(params)
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": body}


def _by_id(responses: list[dict]) -> dict:
    return {item.get("id"): item for item in responses}


def test_modern_discover_list_call_and_utf8_over_stdio(tmp_path):
    data_dir, _project_id = _seed_project_dir(tmp_path, "你好，世界 🌏")
    messages = [
        _modern_request(1, "server/discover"),
        _modern_request(2, "tools/list"),
        _modern_request(3, "tools/list"),
        _modern_request(4, "tools/call", params={
            "name": "list_projects", "arguments": {}}),
    ]
    rc, responses, raw_out, raw_err = _run_messages(
        messages, env_extra={"FOLITH_OUTPUT_DIR": str(data_dir),
                   "FOLITH_DESKTOP_DATA_DIR": str(data_dir)})
    assert rc == 0
    assert len(responses) == 4
    by_id = _by_id(responses)

    discover = by_id[1]["result"]
    assert discover["resultType"] == "complete"
    assert discover["supportedVersions"] == [MODERN]
    assert discover["capabilities"]["tools"] == {}
    assert discover["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "Folith"
    assert discover["ttlMs"] >= 0
    assert discover["cacheScope"] == "private"

    first = by_id[2]["result"]
    second = by_id[3]["result"]
    assert first["resultType"] == "complete"
    assert first["ttlMs"] >= 0
    assert first["cacheScope"] == "private"
    assert [tool["name"] for tool in first["tools"]] == TOOL_NAMES
    assert first["tools"] == second["tools"]
    assert first["ttlMs"] == second["ttlMs"]
    assert first["cacheScope"] == second["cacheScope"]
    schema = first["tools"][0]["inputSchema"]
    assert schema["type"] == "object"
    assert schema["properties"] == {}

    called = by_id[4]["result"]
    assert called["resultType"] == "complete"
    assert called["isError"] is False
    payload = json.loads(called["content"][0]["text"])
    assert payload["count"] == 1
    assert payload["projects"][0]["name"] == "你好，世界 🌏"
    assert "你好，世界 🌏" in raw_out  # UTF-8, not ASCII-escaped
    assert raw_err == ""
    # Every stdout line is a JSON-RPC protocol message; nothing else leaked.
    for line in raw_out.splitlines():
        parsed = json.loads(line)
        assert parsed["jsonrpc"] == "2.0"
        assert "result" in parsed or "error" in parsed


def test_legacy_handshake_ping_list_call_and_notifications(tmp_path):
    data_dir, _project_id = _seed_project_dir(tmp_path, "旧协议项目")
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": LEGACY, "capabilities": {},
            "clientInfo": {"name": "legacy-raw", "version": "1.0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "list_projects", "arguments": {}}},
        {"jsonrpc": "2.0", "method": "notifications/cancelled",
         "params": {"requestId": 999, "reason": "completed request"}},
        {"jsonrpc": "2.0", "id": 5, "method": "ping"},
    ]
    rc, responses, _, raw_err = _run_messages(
        messages, env_extra={"FOLITH_OUTPUT_DIR": str(data_dir),
                   "FOLITH_DESKTOP_DATA_DIR": str(data_dir)})
    assert rc == 0
    assert [item.get("id") for item in responses] == [1, 2, 3, 4, 5]
    by_id = _by_id(responses)

    init = by_id[1]["result"]
    assert init["protocolVersion"] == LEGACY
    assert init["capabilities"]["tools"] == {}
    assert init["serverInfo"]["name"] == "Folith"

    assert by_id[2]["result"] == {}
    listed = by_id[3]["result"]
    assert "resultType" not in listed
    assert [tool["name"] for tool in listed["tools"]] == TOOL_NAMES
    called = by_id[4]["result"]
    assert "resultType" not in called
    payload = json.loads(called["content"][0]["text"])
    assert payload["count"] == 1
    assert payload["projects"][0]["name"] == "旧协议项目"
    assert called["isError"] is False
    assert by_id[5]["result"] == {}
    assert raw_err == ""


def test_legacy_old_and_unknown_initialize_versions_negotiate():
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {}}},
        {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {
            "protocolVersion": "1900-01-01", "capabilities": {}, "clientInfo": {}}},
    ]
    rc, responses, _, _ = _run_messages(messages)
    assert rc == 0
    assert responses[0]["result"]["protocolVersion"] == "2024-11-05"
    assert responses[1]["result"]["protocolVersion"] == LEGACY


def test_error_codes_for_bad_json_unknown_method_bad_params_and_version():
    lines = [
        "{not json",
        json.dumps([]),
        json.dumps({"jsonrpc": "2.0", "id": None, "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "id": 11, "method": "bogus/method"}),
        json.dumps({"jsonrpc": "2.0", "id": 12, "method": "tools/list"}),
        json.dumps({"jsonrpc": "2.0", "id": 13, "method": "server/discover"}),
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "server/discover",
                    "params": _meta("1900-01-01")}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list",
                    "params": {"_meta": {
                        "io.modelcontextprotocol/protocolVersion": MODERN}}}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list",
                    "params": {"_meta": {
                        "io.modelcontextprotocol/protocolVersion": 123,
                        "io.modelcontextprotocol/clientCapabilities": {}}}}),
        json.dumps(_modern_request(4, "tools/list", params={"cursor": 5})),
        json.dumps(_modern_request(5, "tools/call", params={"arguments": {}})),
        json.dumps(_modern_request(6, "tools/call", params={
            "name": "missing_tool", "arguments": {}})),
        json.dumps(_modern_request(7, "tools/call", params={
            "name": "list_projects", "arguments": []})),
        json.dumps(_modern_request(8, "tools/call", params={
            "name": "echo", "arguments": {}})),
        json.dumps(_modern_request(9, "unknown/method")),
        json.dumps(_modern_request(10, "ping")),
    ]
    rc, responses, _, _ = _run_raw("\n".join(lines) + "\n")
    assert rc == 0
    by_index = {item.get("id"): item for item in responses}
    errors = [item for item in responses if "error" in item]
    parse_errors = [item for item in errors if item["error"]["code"] == -32700]
    invalid_requests = [item for item in errors if item["error"]["code"] == -32600]
    assert len(parse_errors) == 1 and parse_errors[0]["id"] is None
    assert len(invalid_requests) == 2
    assert all(item["id"] is None for item in invalid_requests)

    unsupported = by_index[1]["error"]
    assert unsupported["code"] == -32022
    assert unsupported["data"]["requested"] == "1900-01-01"
    assert unsupported["data"]["supported"] == [MODERN]
    assert by_index[2]["error"]["code"] == -32602
    assert by_index[2]["error"]["message"].find("missing") >= 0
    assert by_index[3]["error"]["code"] == -32602
    assert by_index[4]["error"]["code"] == -32602
    assert by_index[5]["error"]["code"] == -32602
    assert by_index[6]["error"]["code"] == -32602
    assert by_index[7]["error"]["code"] == -32602
    assert by_index[8]["error"]["code"] == -32602
    assert by_index[9]["error"]["code"] == -32601
    assert by_index[10]["error"]["code"] == -32601
    assert by_index[11]["error"]["code"] == -32601
    assert by_index[12]["error"]["code"] == -32602
    assert by_index[13]["error"]["code"] == -32602


def test_legacy_errors_after_handshake():
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": LEGACY, "capabilities": {}, "clientInfo": {}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "no/such/method"},
        {"jsonrpc": "2.0", "id": 4, "method": "server/discover"},
    ]
    rc, responses, _, _ = _run_messages(messages)
    assert rc == 0
    by_id = _by_id(responses)
    assert by_id[2]["error"]["code"] == -32602
    assert by_id[3]["error"]["code"] == -32601
    assert by_id[4]["error"]["code"] == -32601


def test_input_close_exits_immediately_and_without_qt():
    started = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "folith.mcp"],
        input="",
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=_env(),
        timeout=5,
    )
    assert proc.returncode == 0
    assert proc.stdout == ""
    assert time.monotonic() - started < 5

    code = (
        "import sys\n"
        "class _Block:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname.split('.')[0] in {'PySide6', 'shiboken6', 'PyQt5', 'PyQt6'}:\n"
        "            raise ImportError('blocked ' + fullname)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Block())\n"
        "from folith.mcp.server import MCPServer\n"
        "server = MCPServer()\n"
        "payload = {\n"
        "  'jsonrpc': '2.0', 'id': 1, 'method': 'server/discover',\n"
        "  'params': {'_meta': {\n"
        "    'io.modelcontextprotocol/protocolVersion': '2026-07-28',\n"
        "    'io.modelcontextprotocol/clientCapabilities': {}}}}\n"
        "response = server.handle_line(__import__('json').dumps(payload))\n"
        "assert response['result']['resultType'] == 'complete'\n"
        "print('no-qt-ok')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=_env(),
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    assert "no-qt-ok" in proc.stdout


# --------------------------------------------------------------------------
# OC-375 (#485 rework): malformed input, stdio isolation, broken pipe, mode
# --------------------------------------------------------------------------
def test_deeply_nested_json_is_parse_error_and_server_continues():
    nested = "[" * 200_000
    follow = json.dumps(_modern_request(2, "server/discover"))
    rc, responses, _raw_out, _raw_err = _run_raw(nested + "\n" + follow + "\n")
    assert rc == 0
    assert len(responses) == 2
    assert responses[0]["error"]["code"] == -32700
    assert responses[0]["id"] is None
    assert responses[1]["id"] == 2
    assert responses[1]["result"]["resultType"] == "complete"
    assert responses[1]["result"]["cacheScope"] == "private"


def test_lone_surrogate_id_and_argument_reply_and_continue():
    surrogate = "\ud800"
    request = _modern_request(
        surrogate, "tools/call",
        params={"name": "list_projects", "arguments": {}})
    # ensure_ascii=True on the wire gives the JSON escape sequence \ud800,
    # which json.loads decodes into a lone surrogate Python string.
    wire = json.dumps(request, ensure_ascii=True)
    follow = json.dumps(_modern_request(2, "server/discover"))
    rc, responses, raw_out, raw_err = _run_raw(wire + "\n" + follow + "\n")
    assert rc == 0
    assert len(responses) == 2
    assert responses[0]["id"] == surrogate
    assert responses[0]["result"]["isError"] is True
    assert json.loads(responses[0]["result"]["content"][0]["text"])["ok"] is False
    assert responses[1]["id"] == 2
    assert "\\ud800" in raw_out
    assert surrogate not in raw_err
    assert raw_err == ""


def test_oversized_line_returns_parse_error_without_unbounded_memory():
    from folith.mcp import server

    giant = b"x" * (server.MAX_MESSAGE_BYTES + 4096)
    follow = (json.dumps(_modern_request(2, "server/discover")) + "\n").encode()
    proc = subprocess.run(
        [sys.executable, "-m", "folith.mcp"],
        input=giant + b"\n" + follow,
        capture_output=True,
        cwd=str(ROOT),
        env=_env(),
        timeout=20,
    )
    assert proc.returncode == 0
    payloads = [json.loads(line) for line in proc.stdout.decode().splitlines()
                if line.strip()]
    assert len(payloads) == 2
    assert payloads[0]["error"]["code"] == -32700
    assert payloads[0]["id"] is None
    assert payloads[1]["id"] == 2
    assert payloads[1]["result"]["cacheScope"] == "private"
    assert b"xxxx" not in proc.stderr


def test_real_stdio_redirects_fd1_and_fd0_away_from_protocol_stream():
    code = (
        "import os, subprocess, sys\n"
        "from folith.mcp import server\n"
        "def noisy(name, arguments):\n"
        "    os.write(1, b'FD1_LEAK\\n')\n"
        "    print('PY_LEAK', flush=True)\n"
        "    subprocess.run([sys.executable, '-c', "
        "\"import os; os.write(1, b'CHILD_LEAK\\\\n')\"], check=True)\n"
        "    data = os.read(0, 16)\n"
        "    return 'fd0-empty' if data == b'' else 'fd0-data'\n"
        "server.MCPServer._execute_tool = staticmethod(noisy)\n"
        "raise SystemExit(server.main())\n"
    )
    request = _modern_request(
        1, "tools/call",
        params={"name": "list_projects", "arguments": {
            "payload": "SECRET-PAYLOAD"}})
    proc = subprocess.run(
        [sys.executable, "-c", code],
        input=json.dumps(request, ensure_ascii=False) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(ROOT),
        env=_env(),
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    response = json.loads(lines[0])
    assert response["id"] == 1
    assert response["result"]["content"][0]["text"] == "fd0-empty"
    assert "FD1_LEAK" not in proc.stdout
    assert "PY_LEAK" not in proc.stdout
    assert "CHILD_LEAK" not in proc.stdout
    assert "FD1_LEAK" in proc.stderr
    assert "PY_LEAK" in proc.stderr
    assert "CHILD_LEAK" in proc.stderr
    assert "SECRET-PAYLOAD" not in proc.stderr


def test_broken_pipe_write_exits_zero_quietly():
    proc = subprocess.Popen(
        [sys.executable, "-m", "folith.mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
        env=_env(),
    )
    proc.stdout.close()
    request = json.dumps(_modern_request(1, "tools/list")) + "\n"
    try:
        proc.stdin.write(request.encode("utf-8"))
        proc.stdin.flush()
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
    try:
        rc = proc.wait(timeout=5)
    finally:
        stderr = proc.stderr.read()
        proc.stderr.close()
    assert rc == 0
    assert stderr == b""


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows cannot pass a socket as a child stdout")
def test_large_reply_on_nonblocking_stdout_socket_is_complete(tmp_path):
    data_dir, _project_id = _seed_project_dir(tmp_path, "x" * 5_000_000)
    parent_sock, child_sock = socket.socketpair()
    child_sock.setblocking(False)
    proc = subprocess.Popen(
        [sys.executable, "-m", "folith.mcp"],
        stdin=subprocess.PIPE,
        stdout=child_sock,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
        env=_env({"FOLITH_OUTPUT_DIR": str(data_dir),
                   "FOLITH_DESKTOP_DATA_DIR": str(data_dir)}),
    )
    child_sock.close()
    chunks: list[bytes] = []

    def _reader() -> None:
        while True:
            try:
                chunk = parent_sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            chunks.append(chunk)

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    big = "x" * 5_000_000
    line = (json.dumps(_modern_request(
        1, "tools/call",
        params={"name": "list_projects", "arguments": {}}),
        ensure_ascii=False) + "\n").encode("utf-8")
    try:
        try:
            proc.stdin.write(line)
            proc.stdin.flush()
        except BrokenPipeError:
            pass
        finally:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
        rc = proc.wait(timeout=30)
        stderr = proc.stderr.read()
        proc.stderr.close()
        thread.join(timeout=10)
        parent_sock.close()
    finally:
        if proc.poll() is None:
            proc.kill()
    assert rc == 0, stderr.decode("utf-8", "replace")
    output = b"".join(chunks)
    assert output.endswith(b"\n")
    response = json.loads(output.decode("utf-8"))
    assert response["id"] == 1
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["projects"][0]["name"] == big
    assert b"Traceback" not in stderr
    assert b"BrokenPipe" not in stderr
    assert b"xxxx" not in stderr


def test_large_reply_over_plain_pipes_is_complete(tmp_path):
    big = "x" * 5_000_000
    data_dir, _project_id = _seed_project_dir(tmp_path, big)
    line = json.dumps(_modern_request(
        1, "tools/call",
        params={"name": "list_projects", "arguments": {}})) + "\n"
    done = subprocess.run(
        [sys.executable, "-m", "folith.mcp"], input=line.encode("utf-8"),
        capture_output=True, cwd=str(ROOT), timeout=60,
        env=_env({"FOLITH_OUTPUT_DIR": str(data_dir),
                  "FOLITH_DESKTOP_DATA_DIR": str(data_dir)}))
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert done.stdout.endswith(b"\n")
    response = json.loads(done.stdout.decode("utf-8"))
    payload = json.loads(response["result"]["content"][0]["text"])
    assert payload["projects"][0]["name"] == big


def test_write_message_retries_none_and_partial_raw_writes():
    from folith.mcp import server

    class RawStream:
        def __init__(self) -> None:
            self.data = bytearray()
            self.calls = 0

        def write(self, chunk):
            self.calls += 1
            if self.calls == 1:
                return None
            take = min(7, len(chunk))
            self.data.extend(bytes(chunk[:take]))
            return take

        def flush(self) -> None:
            pass

    raw = RawStream()
    payload = {
        "jsonrpc": "2.0", "id": 1,
        "result": {"content": [{"type": "text", "text": "y" * 200}]},
    }
    assert server._write_message(raw, payload) is True
    assert json.loads(bytes(raw.data).decode("utf-8")) == payload
    assert raw.calls > 2


def test_rejected_modern_envelope_does_not_lock_connection_into_modern():
    # Unsupported new version first: error -32022, then legacy initialize works.
    messages = [
        _modern_request(1, "server/discover", version="1900-01-01"),
        {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {
            "protocolVersion": LEGACY, "capabilities": {}, "clientInfo": {}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
    ]
    rc, responses, _, _ = _run_messages(messages)
    assert rc == 0
    by_id = _by_id(responses)
    assert by_id[1]["error"]["code"] == -32022
    assert by_id[2]["result"]["protocolVersion"] == LEGACY
    assert [tool["name"] for tool in by_id[3]["result"]["tools"]] == TOOL_NAMES

    # Invalid (incomplete) envelope must also leave the mode undecided.
    incomplete = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/list",
        "params": {"_meta": {
            "io.modelcontextprotocol/protocolVersion": MODERN}},
    }
    messages2 = [
        incomplete,
        {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {
            "protocolVersion": LEGACY, "capabilities": {}, "clientInfo": {}}},
    ]
    rc2, responses2, _, _ = _run_messages(messages2)
    assert rc2 == 0
    by_id2 = _by_id(responses2)
    assert by_id2[1]["error"]["code"] == -32602
    assert by_id2[2]["result"]["protocolVersion"] == LEGACY


def test_server_version_falls_back_to_unknown(monkeypatch):
    from folith.mcp import protocol

    import folith.desktop.paths as paths

    monkeypatch.setattr(paths, "app_version", lambda: "")
    assert protocol.server_version() == "unknown"
    monkeypatch.setattr(paths, "app_version",
                        lambda: (_ for _ in ()).throw(RuntimeError("no version")))
    assert protocol.server_version() == "unknown"


def test_server_loop_never_opens_or_listens_on_a_socket(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("MCP stdio server must not use network sockets")

    monkeypatch.setattr(socket.socket, "bind", forbidden)
    monkeypatch.setattr(socket.socket, "listen", forbidden)
    from folith.mcp import server

    modern = _modern_request(1, "server/discover")
    output = io.StringIO()
    errors = io.StringIO()
    rc = server.serve(
        instream=io.StringIO(json.dumps(modern) + "\n"),
        outstream=output,
        errstream=errors,
    )
    assert rc == 0
    response = json.loads(output.getvalue())
    assert response["result"]["resultType"] == "complete"
    assert errors.getvalue() == ""


@pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="official MCP Python SDK 2.x requires Python 3.11+",
)
def test_official_sdk_client_connects_lists_calls_and_exits(tmp_path):
    try:
        import anyio
        from mcp import Client, StdioServerParameters
    except ImportError:
        pytest.skip("official MCP SDK not installed (pinned test dependency: mcp==2.4.0)")

    data_dir, _project_id = _seed_project_dir(tmp_path, "SDK 项目")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "folith.mcp"],
        cwd=str(ROOT),
        env=_env({"FOLITH_OUTPUT_DIR": str(data_dir),
                   "FOLITH_DESKTOP_DATA_DIR": str(data_dir)}),
    )

    async def exercise() -> None:
        async with Client(params) as client:
            assert client.protocol_version == MODERN
            listed = await client.list_tools()
            assert [tool.name for tool in listed.tools] == TOOL_NAMES
            result = await client.call_tool("list_projects", {})
            assert not result.is_error
            text = "".join(
                part.text for part in result.content
                if getattr(part, "type", None) == "text"
            )
            assert json.loads(text)["projects"][0]["name"] == "SDK 项目"
        async with Client(params, mode="legacy") as client:
            assert client.protocol_version == LEGACY
            listed = await client.list_tools()
            assert [tool.name for tool in listed.tools] == TOOL_NAMES
            result = await client.call_tool("list_projects", {})
            assert not result.is_error
            text = "".join(
                part.text for part in result.content
                if getattr(part, "type", None) == "text"
            )
            assert json.loads(text)["projects"][0]["name"] == "SDK 项目"

    anyio.run(exercise)
