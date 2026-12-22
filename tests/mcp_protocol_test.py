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
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODERN = "2026-07-28"
LEGACY = "2025-11-25"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": str(ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
        "QT_QPA_PLATFORM": "offscreen",
        "FOLITH_SKIP_ONBOARDING": "1",
        "CI": "1",
    })
    return env


def _run_raw(text: str, *, timeout: float = 10.0) -> tuple[int, list[dict], str, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "folith.mcp"],
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(ROOT),
        env=_env(),
        timeout=timeout,
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    payloads = [json.loads(line) for line in lines]
    return proc.returncode, payloads, proc.stdout, proc.stderr


def _run_messages(messages: list[dict]) -> tuple[int, list[dict], str, str]:
    text = "".join(json.dumps(msg, ensure_ascii=False) + "\n" for msg in messages)
    return _run_raw(text)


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


def test_modern_discover_list_call_and_utf8_over_stdio():
    messages = [
        _modern_request(1, "server/discover"),
        _modern_request(2, "tools/list"),
        _modern_request(3, "tools/list"),
        _modern_request(4, "tools/call", params={
            "name": "echo", "arguments": {"message": "你好，世界 🌏"}}),
    ]
    rc, responses, raw_out, raw_err = _run_messages(messages)
    assert rc == 0
    assert len(responses) == 4
    by_id = _by_id(responses)

    discover = by_id[1]["result"]
    assert discover["resultType"] == "complete"
    assert discover["supportedVersions"] == [MODERN]
    assert discover["capabilities"]["tools"] == {}
    assert discover["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "Folith"
    assert discover["ttlMs"] >= 0
    assert discover["cacheScope"] in ("public", "private")

    first = by_id[2]["result"]
    second = by_id[3]["result"]
    assert first["resultType"] == "complete"
    assert first["ttlMs"] >= 0
    assert first["cacheScope"] in ("public", "private")
    assert [tool["name"] for tool in first["tools"]] == ["echo"]
    assert first["tools"] == second["tools"]
    assert first["ttlMs"] == second["ttlMs"]
    assert first["cacheScope"] == second["cacheScope"]
    schema = first["tools"][0]["inputSchema"]
    assert schema["type"] == "object"
    assert schema["properties"]["message"]["type"] == "string"

    called = by_id[4]["result"]
    assert called["resultType"] == "complete"
    assert called["isError"] is False
    assert called["content"] == [{"type": "text", "text": "你好，世界 🌏"}]
    assert "你好，世界 🌏" in raw_out  # UTF-8, not ASCII-escaped
    assert "[folith.mcp] echo tool called" in raw_err
    assert "[folith.mcp] echo tool called" not in raw_out
    # Every stdout line is a JSON-RPC protocol message; nothing else leaked.
    for line in raw_out.splitlines():
        parsed = json.loads(line)
        assert parsed["jsonrpc"] == "2.0"
        assert "result" in parsed or "error" in parsed


def test_legacy_handshake_ping_list_call_and_notifications():
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": LEGACY, "capabilities": {},
            "clientInfo": {"name": "legacy-raw", "version": "1.0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "echo", "arguments": {"text": "legacy-ok"}}},
        {"jsonrpc": "2.0", "method": "notifications/cancelled",
         "params": {"requestId": 999, "reason": "completed request"}},
        {"jsonrpc": "2.0", "id": 5, "method": "ping"},
    ]
    rc, responses, _, raw_err = _run_messages(messages)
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
    assert [tool["name"] for tool in listed["tools"]] == ["echo"]
    called = by_id[4]["result"]
    assert "resultType" not in called
    assert called["content"] == [{"type": "text", "text": "legacy-ok"}]
    assert called["isError"] is False
    assert by_id[5]["result"] == {}
    assert "legacy-ok" in raw_err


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
            "name": "echo", "arguments": []})),
        json.dumps(_modern_request(8, "tools/call", params={
            "name": "echo", "arguments": {"message": 42}})),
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
def test_official_sdk_client_connects_lists_calls_and_exits():
    try:
        import anyio
        from mcp import Client, StdioServerParameters
    except ImportError:
        pytest.skip("official MCP SDK not installed (pinned test dependency: mcp==2.4.0)")

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "folith.mcp"],
        cwd=str(ROOT),
        env={"PYTHONPATH": str(ROOT)},
    )

    async def exercise() -> None:
        async with Client(params) as client:
            assert client.protocol_version == MODERN
            listed = await client.list_tools()
            assert [tool.name for tool in listed.tools] == ["echo"]
            result = await client.call_tool("echo", {"message": "hello from sdk"})
            assert not result.is_error
            text = "".join(
                part.text for part in result.content
                if getattr(part, "type", None) == "text"
            )
            assert text == "hello from sdk"
        async with Client(params, mode="legacy") as client:
            assert client.protocol_version == LEGACY
            listed = await client.list_tools()
            assert [tool.name for tool in listed.tools] == ["echo"]
            result = await client.call_tool("echo", {"text": "legacy from sdk"})
            assert not result.is_error
            text = "".join(
                part.text for part in result.content
                if getattr(part, "type", None) == "text"
            )
            assert text == "legacy from sdk"

    anyio.run(exercise)
