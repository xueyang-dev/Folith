"""MCP server and call log pick the same data directory as the CLI."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from folith.application.inspection import resolve_data_dir  # noqa: E402
from folith.mcp import access, call_log  # noqa: E402
from folith.mcp.server import MCPServer, _ToolErrorResult  # noqa: E402

DESKTOP = "FOLITH_DESKTOP_DATA_DIR"
OUTPUT = "FOLITH_OUTPUT_DIR"


@pytest.mark.parametrize("names", [(DESKTOP,), (OUTPUT,), (DESKTOP, OUTPUT)])
def test_server_call_log_and_cli_agree(monkeypatch, tmp_path, names):
    monkeypatch.delenv(DESKTOP, raising=False)
    monkeypatch.delenv(OUTPUT, raising=False)
    for name in names:
        (tmp_path / name).mkdir()
        monkeypatch.setenv(name, str(tmp_path / name))
    expected = (tmp_path / names[0]).resolve()
    assert resolve_data_dir() == expected
    assert MCPServer()._data_directory() == expected
    assert call_log._resolve_data_dir() == expected


@pytest.mark.parametrize("data_dir", [None, ""])
def test_unresolvable_directory_closes_access_and_writes_nothing(
        monkeypatch, tmp_path, data_dir):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(DESKTOP, str(tmp_path / "missing"))
    monkeypatch.setenv(OUTPUT, str(tmp_path / "missing"))
    server = MCPServer(data_dir=data_dir)
    server.errstream = io.StringIO()
    with pytest.raises(_ToolErrorResult) as refused:
        server._execute_tool("list_projects", {})
    payload = json.loads(refused.value.text)
    assert payload["ok"] is False and set(payload) == {"ok", "error"}
    assert payload["error"]["code"] == access.ERROR_DISABLED
    with pytest.raises(call_log.CallLogWriteError):
        call_log._resolve_data_dir(data_dir)
    assert list(tmp_path.iterdir()) == []
