"""``folith mcp serve`` is a registered CLI command over real stdio.

Every subprocess runs in a temporary data directory (both FOLITH_OUTPUT_DIR and
FOLITH_DESKTOP_DATA_DIR point there) through the desktop entry with PySide6
blocked, proving the command branches before any Qt window/QApplication.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEGACY = "2025-11-25"

_APP_SCRIPT = r'''
import sys

class _BlockQt:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {"PySide6", "shiboken6", "PyQt5", "PyQt6"}:
            raise ImportError("blocked " + fullname)
        return None

sys.meta_path.insert(0, _BlockQt())
from folith.qt.app import main
raise SystemExit(main(sys.argv[1:]))
'''


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "QT_QPA_PLATFORM": "offscreen",
        "FOLITH_SKIP_ONBOARDING": "1",
        "CI": "1",
        "FOLITH_OUTPUT_DIR": str(data_dir),
        "FOLITH_DESKTOP_DATA_DIR": str(data_dir),
    })
    return env


def _run_cli(args: list[str], data_dir: Path, *,
             stdin_text: str = "", timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _APP_SCRIPT, *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(ROOT),
        env=_env(data_dir),
        timeout=timeout,
        check=False,
    )


def _messages(*items: dict) -> str:
    return "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items)


def _initialize(request_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0", "id": request_id, "method": "initialize",
        "params": {"protocolVersion": LEGACY, "capabilities": {},
                   "clientInfo": {"name": "cli-mcp-test", "version": "1.0"}},
    }


def _responses(proc: subprocess.CompletedProcess[str]) -> list[dict]:
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    parsed = [json.loads(line) for line in lines]
    for message in parsed:
        assert message["jsonrpc"] == "2.0"
        assert "result" in message or "error" in message
    return parsed


def test_cli_mcp_serve_handshakes_and_lists_tools_over_real_stdio(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    proc = _run_cli(
        ["mcp", "serve", "--json", "--data-dir", str(data_dir)], data_dir,
        stdin_text=_messages(
            _initialize(1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    responses = _responses(proc)
    assert [item.get("id") for item in responses] == [1, 2]
    init = responses[0]["result"]
    assert init["protocolVersion"] == LEGACY
    assert init["capabilities"]["tools"] == {}
    assert init["serverInfo"]["name"] == "Folith"
    assert "off by default" in init["instructions"]
    assert "read tools" not in init["instructions"]
    tools = responses[1]["result"]["tools"]
    names = [tool["name"] for tool in tools]
    assert "list_projects" in names and len(names) >= 10
    assert "Traceback" not in proc.stderr


def test_cli_mcp_serve_refuses_tools_while_access_is_off_by_default(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    proc = _run_cli(
        ["mcp", "serve", "--data-dir", str(data_dir)], data_dir,
        stdin_text=_messages(
            _initialize(1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "list_projects", "arguments": {}}},
        ))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    responses = _responses(proc)
    assert [item.get("id") for item in responses] == [1, 2]
    refused = responses[1]["result"]
    assert refused["isError"] is True
    payload = json.loads(refused["content"][0]["text"])
    assert payload["ok"] is False
    assert payload["error"]["code"] == "access_disabled"


def test_cli_mcp_serve_uses_the_explicit_data_dir_for_access(tmp_path):
    from folith import project as project_model

    allowed_dir = tmp_path / "allowed"
    other_dir = tmp_path / "other"
    allowed_dir.mkdir()
    other_dir.mkdir()
    allowed = project_model.save_project(
        allowed_dir,
        project_model.empty_project(project_model.new_project_id(), "允许项目"))
    other = project_model.save_project(
        allowed_dir,
        project_model.empty_project(project_model.new_project_id(), "未勾选项目"))
    (allowed_dir / "mcp_access.json").write_text(json.dumps({
        "enabled": True,
        "project_ids": [allowed["project_id"]],
        "allow_suggestions": False,
        "export_dir": "",
    }), encoding="utf-8")

    proc = _run_cli(
        ["mcp", "serve", "--data-dir", str(allowed_dir)], other_dir,
        stdin_text=_messages(
            _initialize(1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "list_projects", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "lookup_terms", "arguments": {
                 "project_id": other["project_id"]}}},
        ))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    responses = _responses(proc)
    assert [item.get("id") for item in responses] == [1, 2, 3]
    listed = responses[1]["result"]
    assert listed["isError"] is False
    listed_payload = json.loads(listed["content"][0]["text"])
    assert listed_payload["count"] == 1
    assert [row["project_id"] for row in listed_payload["projects"]] == [
        allowed["project_id"]]
    refused = responses[2]["result"]
    assert refused["isError"] is True
    refused_payload = json.loads(refused["content"][0]["text"])
    assert refused_payload["ok"] is False
    assert refused_payload["error"]["code"] == "project_denied"


def test_cli_mcp_requires_serve_and_rejects_unknown_subcommands(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    missing = _run_cli(["mcp"], data_dir)
    assert missing.returncode == 2
    assert missing.stdout == ""
    assert "folith mcp serve" in missing.stderr
    unknown = _run_cli(["mcp", "bogus"], data_dir)
    assert unknown.returncode == 2
    assert unknown.stdout == ""
    assert "未知子命令" in unknown.stderr
    assert "folith mcp serve" in unknown.stderr


def _json_error(stdout: str) -> dict:
    lines = [line for line in stdout.splitlines() if line.strip()]
    assert len(lines) == 1, stdout
    payload = json.loads(lines[0])
    assert payload["schema_version"] == 1
    assert payload["command"] == "mcp"
    error = payload["error"]
    assert error["code"] == "invalid_arguments"
    assert error["hint"] and error["next_command"]
    return payload


def test_cli_mcp_subcommand_errors_use_unified_json_when_requested(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    missing = _run_cli(["mcp", "--json"], data_dir)
    assert missing.returncode == 2
    missing_payload = _json_error(missing.stdout)
    assert "缺少子命令" in missing_payload["error"]["message"]
    unknown = _run_cli(["mcp", "bogus", "--json"], data_dir)
    assert unknown.returncode == 2
    unknown_payload = _json_error(unknown.stdout)
    assert "未知子命令" in unknown_payload["error"]["message"]
    assert "bogus" in unknown_payload["error"]["message"]


def test_root_help_lists_mcp_serve(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    proc = _run_cli(["--help"], data_dir)
    assert proc.returncode == 0, proc.stderr
    compact = " ".join(proc.stdout.split())
    assert "mcp" in compact
    assert "folith mcp serve" in compact
