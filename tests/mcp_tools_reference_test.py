"""B4 read tools (#485): project terms, translation memory and style guide."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import privacy_mode  # noqa: E402
from folith import project as project_model  # noqa: E402
from folith import project_style  # noqa: E402
from folith.mcp import access, protocol, server, tools_read  # noqa: E402
from folith.translation_memory import tm_scope_key  # noqa: E402

MODERN = "2026-07-28"
STAMP = "2026-12-15T00:00:00+00:00"
TOOL_NAMES = [
    "list_projects", "list_tasks", "get_task_status",
    "get_segments", "get_findings",
    "lookup_terms", "search_memory", "get_style_guide",
    "export_review_copy", "submit_suggestions",
]


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    directory = tmp_path / "data"
    directory.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", directory)
    monkeypatch.setattr(privacy_mode, "_OVERRIDE", None)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(directory))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(directory))
    core.reset_tm_dir_cache()
    try:
        yield directory
    finally:
        core.reset_tm_dir_cache()


def _meta() -> dict:
    return {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
    }


def _call(srv: server.MCPServer, name: str, arguments: dict,
          request_id: int = 1) -> tuple[bool, dict, dict]:
    response = srv.handle_message({
        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
        "params": {"_meta": _meta(), "name": name, "arguments": arguments},
    })
    assert "result" in response, response
    result = response["result"]
    text = result["content"][0]["text"]
    return bool(result["isError"]), json.loads(text), response


def _cli_env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": str(ROOT),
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


def _cli_json(data_dir: Path, args: list[str]) -> dict:
    proc = subprocess.run(
        [sys.executable, "-m", "folith.cli", *args,
         "--json", "--data-dir", str(data_dir)],
        cwd=str(ROOT), env=_cli_env(data_dir), capture_output=True,
        text=True, encoding="utf-8", check=False)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (lines, proc.stderr)
    return json.loads(lines[0])


def _tree(root: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        # Access log files are the documented exception to read-only hashes.
        if (rel in {"mcp_calls.jsonl", "mcp_calls.jsonl.1"}
                or rel.startswith(".locks")):
            continue
        entries[rel] = ("dir" if path.is_dir()
                        else hashlib.sha256(path.read_bytes()).hexdigest())
    return entries


def _grant(data_dir: Path, project_ids) -> None:
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=tuple(project_ids),
        allow_suggestions=False, export_dir=""))


def _save_project(data_dir: Path, name: str, *, glossary=None,
                  style_guide=None, style_rules=None) -> dict:
    record = project_model.empty_project(project_model.new_project_id(), name)
    record["source_lang"] = "English"
    record["target_lang"] = "简体中文"
    record["glossary"] = list(glossary or [])
    record["term_origins"] = {
        "quantum": {"how": "manual", "job_id": "job-1",
                    "job_name": "book", "at": STAMP},
    }
    if style_guide is not None:
        record["style_guide"] = project_style.normalize_style_guide(style_guide)
    if style_rules is not None:
        record["style_rules"] = list(style_rules)
    return project_model.save_project(data_dir, record)


def _seed_projects(data_dir: Path) -> tuple[dict, dict]:
    project_a = _save_project(
        data_dir, "项目甲",
        glossary=[
            {"source": "quantum", "preferred": "量子", "status": "locked",
             "domain": "物理", "note": "确认译名"},
            {"source": "flux", "preferred": "通量", "status": "provisional"},
        ],
        style_guide={
            "register": "正式、克制", "person": "第三人称",
            "numbers_units": "千分位", "banned_words": ["进行"],
            "free_notes": "保留作者原注。",
        },
        style_rules=[
            {"rule": "保持短句", "status": "confirmed"},
            {"rule": "术语全书统一", "status": "confirmed"},
        ],
    )
    project_b = _save_project(
        data_dir, "隐藏项目名-NEVER",
        glossary=[{"source": "hidden-source-marker", "preferred": "隐藏术语译名",
                   "status": "locked"}],
        style_guide={"register": "隐藏风格指南"},
        style_rules=[{"rule": "隐藏确认规则", "status": "confirmed"}],
    )
    core.save_tm({
        tm_scope_key("简体中文", "Quantum flux is observed."): {
            "target": "观测到量子通量。", "reviewed": True,
            "target_lang": "简体中文", "updated_at": STAMP,
        },
        tm_scope_key("Français", "Quantum flux is observed."): {
            "target": "On observe un flux quantique.", "reviewed": True,
            "target_lang": "Français", "updated_at": STAMP,
            "source": "tmx_import",
        },
    }, project_a["project_id"])
    core.save_tm({
        tm_scope_key("简体中文", "hidden memory sentence"): {
            "target": "隐藏记忆译文", "reviewed": True,
            "target_lang": "简体中文", "updated_at": STAMP,
        },
    }, project_b["project_id"])
    return project_a, project_b


def test_reference_tools_are_registered_with_bounded_schemas(data_dir):
    srv = server.MCPServer(data_dir=data_dir)
    response = srv.handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "tools/list",
        "params": {"_meta": _meta()},
    })
    tools = response["result"]["tools"]
    assert [tool["name"] for tool in tools] == TOOL_NAMES
    assert [tool["name"] for tool in protocol.tool_definitions()] == TOOL_NAMES
    by_name = {tool["name"]: tool for tool in tools}
    for name in ("lookup_terms", "search_memory", "get_style_guide"):
        schema = by_name[name]["inputSchema"]
        assert schema["additionalProperties"] is False
        assert schema["required"] == ["project_id"]
        assert schema["properties"]["project_id"]["type"] == "string"
        assert schema["properties"]["limit"]["type"] == "integer"
        assert schema["properties"]["limit"]["maximum"] > 0
    assert by_name["lookup_terms"]["inputSchema"]["properties"]["limit"]["maximum"] == \
        tools_read.MAX_TERM_LIMIT
    assert by_name["search_memory"]["inputSchema"]["properties"]["limit"]["maximum"] == \
        tools_read.MAX_MEMORY_LIMIT
    assert by_name["get_style_guide"]["inputSchema"]["properties"]["limit"]["maximum"] == \
        tools_read.MAX_STYLE_LIMIT
    assert "export_review_copy" in by_name
    assert all("apply" not in tool["name"] for tool in tools)
    assert not any("export" in tool["name"] and tool["name"] != "export_review_copy"
                   for tool in tools)


def test_reference_tools_match_cli_results(data_dir):
    project_a, _project_b = _seed_projects(data_dir)
    pid = project_a["project_id"]
    _grant(data_dir, [pid])
    srv = server.MCPServer(data_dir=data_dir)
    before = _tree(data_dir)

    cases = [
        ("lookup_terms", {"project_id": pid},
         ["glossary", "list", "--project", pid]),
        ("lookup_terms", {"project_id": pid, "query": "quant", "limit": 1},
         ["glossary", "list", "--project", pid, "--query", "quant",
          "--limit", "1"]),
        ("lookup_terms", {"project_id": pid, "target_lang": "Français"},
         ["glossary", "list", "--project", pid, "--target-lang", "Français"]),
        ("search_memory", {"project_id": pid, "query": "quantum"},
         ["tm", "search", "--project", pid, "--query", "quantum"]),
        ("search_memory", {"project_id": pid, "query": "量子",
                           "direction": "target"},
         ["tm", "search", "--project", pid, "--query", "量子",
          "--direction", "target"]),
        ("search_memory", {"project_id": pid, "query": "quantum",
                           "target_lang": "Français", "sort": "time"},
         ["tm", "search", "--project", pid, "--query", "quantum",
          "--target-lang", "Français", "--sort", "time"]),
        ("get_style_guide", {"project_id": pid},
         ["style", "show", "--project", pid]),
        ("get_style_guide", {"project_id": pid, "query": "短句"},
         ["style", "show", "--project", pid, "--query", "短句"]),
        ("get_style_guide", {"project_id": pid, "target_lang": "Français"},
         ["style", "show", "--project", pid, "--target-lang", "Français"]),
    ]
    for tool_name, arguments, cli_args in cases:
        is_error, payload, _ = _call(srv, tool_name, arguments)
        assert is_error is False, (tool_name, arguments, payload)
        cli = _cli_json(data_dir, cli_args)
        expected = {key: value for key, value in cli.items()
                    if key not in {"schema_version", "command", "data_dir"}}
        assert payload == expected, (tool_name, arguments)
    assert _tree(data_dir) == before


def test_unauthorized_projects_return_zero_content(data_dir):
    project_a, project_b = _seed_projects(data_dir)
    _grant(data_dir, [project_a["project_id"]])
    srv = server.MCPServer(data_dir=data_dir)
    markers = (
        "隐藏项目名-NEVER", "hidden-source-marker", "隐藏术语译名",
        "隐藏风格指南", "隐藏确认规则", "hidden memory sentence",
        "隐藏记忆译文", project_b["project_id"],
    )
    calls = [
        ("lookup_terms", {"project_id": project_b["project_id"]}),
        ("lookup_terms", {"project_id": project_b["project_id"],
                          "query": "hidden"}),
        ("search_memory", {"project_id": project_b["project_id"],
                           "query": "hidden"}),
        ("get_style_guide", {"project_id": project_b["project_id"]}),
        ("lookup_terms", {"project_id": "missing-project"}),
        ("search_memory", {"project_id": "missing-project", "query": "x"}),
        ("get_style_guide", {"project_id": "missing-project"}),
    ]
    for tool_name, arguments in calls:
        is_error, payload, raw = _call(srv, tool_name, arguments)
        assert is_error is True, (tool_name, arguments)
        assert payload["error"]["code"] == access.ERROR_PROJECT
        assert payload["error"]["message"] == "项目不存在或未授权访问。"
        rendered = json.dumps(raw, ensure_ascii=False)
        for marker in markers:
            assert marker not in rendered, (tool_name, marker)

    allowed = project_a["project_id"]
    bad_cases = [
        ("lookup_terms", {}),
        ("search_memory", {}),
        ("get_style_guide", {}),
        ("lookup_terms", {"project_id": 123}),
        ("lookup_terms", {"project_id": allowed, "limit": 0}),
        ("lookup_terms", {"project_id": allowed, "limit": "5"}),
        ("lookup_terms", {"project_id": allowed, "query": 123}),
        ("lookup_terms", {"project_id": allowed, "unknown": 1}),
        ("search_memory", {"project_id": allowed, "direction": "bogus"}),
        ("search_memory", {"project_id": allowed, "sort": "bogus"}),
        ("search_memory", {"project_id": allowed, "limit": True}),
        ("get_style_guide", {"project_id": allowed, "limit": -1}),
        ("get_style_guide", {"project_id": allowed, "source_lang": 1}),
    ]
    for tool_name, arguments in bad_cases:
        is_error, payload, raw = _call(srv, tool_name, arguments)
        assert is_error is True, (tool_name, arguments, payload)
        assert payload["error"]["code"] == "invalid_arguments"
        rendered = json.dumps(raw, ensure_ascii=False)
        for marker in markers:
            assert marker not in rendered, (tool_name, marker)


def test_reference_tools_enforce_per_call_limits(data_dir):
    glossary = [
        {"source": f"term {index:03d}", "preferred": f"译名 {index:03d}",
         "status": "locked"}
        for index in range(tools_read.MAX_TERM_LIMIT + 20)
    ]
    rules = [
        {"rule": f"风格规则 {index}", "status": "confirmed"}
        for index in range(tools_read.MAX_STYLE_LIMIT + 20)
    ]
    project = _save_project(
        data_dir, "上限项目", glossary=glossary,
        style_guide={"register": "正式"}, style_rules=rules)
    pid = project["project_id"]
    tm = {
        tm_scope_key("简体中文", f"common memory source {index:03d}"): {
            "target": f"公共记忆译文 {index:03d}", "reviewed": True,
            "target_lang": "简体中文", "updated_at": STAMP,
        }
        for index in range(tools_read.MAX_MEMORY_LIMIT + 20)
    }
    core.save_tm(tm, pid)
    _grant(data_dir, [pid])
    srv = server.MCPServer(data_dir=data_dir)

    is_error, defaults, _ = _call(srv, "lookup_terms", {"project_id": pid})
    assert is_error is False
    assert defaults["count"] == tools_read.DEFAULT_TERM_LIMIT
    assert defaults["total"] == tools_read.MAX_TERM_LIMIT + 20
    assert defaults["truncated"] is True
    is_error, capped, _ = _call(
        srv, "lookup_terms", {"project_id": pid, "limit": 10_000})
    assert is_error is False
    assert capped["count"] == capped["limit"] == tools_read.MAX_TERM_LIMIT
    assert capped["total"] == tools_read.MAX_TERM_LIMIT + 20
    assert capped["truncated"] is True

    is_error, memory, _ = _call(
        srv, "search_memory", {"project_id": pid, "query": "common",
                               "limit": 10_000})
    assert is_error is False
    assert memory["count"] == memory["limit"] == tools_read.MAX_MEMORY_LIMIT
    assert memory["total"] == tools_read.MAX_MEMORY_LIMIT + 20
    assert memory["truncated"] is True
    is_error, memory_default, _ = _call(
        srv, "search_memory", {"project_id": pid, "query": "common"})
    assert is_error is False
    assert memory_default["count"] == tools_read.DEFAULT_MEMORY_LIMIT
    assert memory_default["truncated"] is True

    is_error, style, _ = _call(
        srv, "get_style_guide", {"project_id": pid})
    assert is_error is False
    assert style["count"] == style["limit"] == tools_read.DEFAULT_STYLE_LIMIT
    assert style["total"] == tools_read.MAX_STYLE_LIMIT + 20
    assert style["truncated"] is True
    is_error, style_capped, _ = _call(
        srv, "get_style_guide", {"project_id": pid, "limit": 10_000})
    assert is_error is False
    assert style_capped["count"] == style_capped["limit"] == tools_read.MAX_STYLE_LIMIT
    assert style_capped["truncated"] is True


def test_reference_tools_are_guarded_pure_and_do_not_log_content(
        data_dir, monkeypatch):
    project_a, _project_b = _seed_projects(data_dir)
    pid = project_a["project_id"]
    _grant(data_dir, [pid])
    srv = server.MCPServer(data_dir=data_dir)
    calls = []
    original = access.guarded_tool_call

    def spy(base, handler, **kwargs):
        calls.append(dict(kwargs))
        return original(base, handler, **kwargs)

    monkeypatch.setattr(access, "guarded_tool_call", spy)
    for tool_name, arguments in (
        ("lookup_terms", {"project_id": pid, "query": "quantum"}),
        ("search_memory", {"project_id": pid, "query": "quantum"}),
        ("get_style_guide", {"project_id": pid}),
    ):
        is_error, payload, _ = _call(srv, tool_name, arguments)
        assert is_error is False, (tool_name, payload)
    assert len(calls) == 3
    assert all(call.get("project_id") == pid for call in calls)

    source = (ROOT / "folith" / "mcp" / "tools_read.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden_calls = {
        node.func.id for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "print" not in forbidden_calls
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert "access" not in imported and "sanitize" not in imported
    assert "call_log.logged_guarded_tool_call" in (
        ROOT / "folith" / "mcp" / "server.py").read_text(encoding="utf-8")

    # Subprocess protocol run: arguments and source/target/style text never
    # reach stderr, and the data directory is untouched.
    before = _tree(data_dir)
    marker_query = "参数查询标记-QUERY-7788"
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "_meta": _meta(), "name": "lookup_terms",
            "arguments": {"project_id": pid, "query": marker_query}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "_meta": _meta(), "name": "search_memory",
            "arguments": {"project_id": pid, "query": "quantum"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "_meta": _meta(), "name": "get_style_guide",
            "arguments": {"project_id": pid}}},
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "folith.mcp"],
        input="".join(json.dumps(msg, ensure_ascii=False) + "\n"
                      for msg in messages),
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(ROOT), env=_cli_env(data_dir), timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    assert len([line for line in proc.stdout.splitlines() if line.strip()]) == 3
    for marker in (marker_query, "quantum", "量子", "正式", "保持短句"):
        assert marker not in proc.stderr
    assert _tree(data_dir) == before
