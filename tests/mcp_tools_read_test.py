"""B3 read tools (#485): projects, tasks, status, segments and findings.

Every fixture uses a temporary data directory and a synthetic project/task.
The tools are read-only: the data-directory hash is identical before/after a
full read sweep, and no source/target/argument text reaches stderr or logs.
"""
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
from folith.mcp import access, protocol, server, tools_read  # noqa: E402
from folith.storage import job_repository  # noqa: E402

MODERN = "2026-07-28"
STAMP = "2026-12-23T00:00:00+00:00"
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
    yield directory
    try:
        job_repository.invalidate_cache()
    except Exception:  # noqa: BLE001
        pass


def _project(data_dir: Path, name: str) -> dict:
    record = project_model.empty_project(project_model.new_project_id(), name)
    return project_model.save_project(data_dir, record)


def _grant(data_dir: Path, project_ids) -> None:
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=tuple(project_ids),
        allow_suggestions=False, export_dir=""))


def _task(data_dir: Path, project_id: str | None, job_id: str, *,
          pairs=None, findings=None, filename: str = "样书.docx") -> None:
    state = core.new_job_state(filename)
    if project_id is not None:
        state["project_id"] = project_id
    state.update({
        "target_lang": "简体中文",
        "created_at": STAMP,
        "updated_at": STAMP,
        "p1_done": True,
        "p2_done": True,
    })
    if pairs is not None:
        state["pairs"] = list(pairs)
        state["paras"] = [str(pair.get("source") or "") for pair in pairs]
    if findings is not None:
        state["findings"] = list(findings)
    core.save_job_state(job_id, state)


def _sample_finding(index: int = 0, *, severity: str = "blocking",
                    segment_index: int = 0) -> dict:
    return {
        "finding_id": f"finding-{index}",
        "type": "review",
        "category": "semantic_accuracy",
        "severity": severity,
        "segment_index": segment_index,
        "reason": "术语译名不一致",
        "summary": f"译名需统一 {index}",
        "explanation": "同一人名出现两种译名",
        "recommendation": "全书统一",
        "source_span": "Alice",
        "target_span": "Alice",
        "detected_text": "Alice",
        "resolved": False,
    }


def _meta() -> dict:
    return {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
    }


def _call(srv: server.MCPServer, name: str, arguments: dict,
          request_id: int = 1) -> tuple[bool, dict, dict]:
    response = srv.handle_message({
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"_meta": _meta(), "name": name, "arguments": arguments},
    })
    assert "result" in response, response
    result = response["result"]
    text = result["content"][0]["text"]
    return bool(result["isError"]), json.loads(text), response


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


def _run_cli(data_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_cli_env(data_dir), capture_output=True,
        text=True, encoding="utf-8", check=False)


def _cli_json(proc: subprocess.CompletedProcess[str], *, ok: bool = True) -> dict:
    if ok:
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
    else:
        assert proc.returncode != 0, (proc.stdout, proc.stderr)
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (lines, proc.stderr)
    return json.loads(lines[0])


def test_tools_list_exposes_real_read_tools_without_echo(data_dir):
    srv = server.MCPServer(data_dir=data_dir)
    response = srv.handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "tools/list",
        "params": {"_meta": _meta()},
    })
    names = [tool["name"] for tool in response["result"]["tools"]]
    assert names == TOOL_NAMES
    assert names == [tool["name"] for tool in protocol.tool_definitions()]
    assert "echo" not in json.dumps(response)
    echo = srv.handle_message({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"_meta": _meta(), "name": "echo", "arguments": {}},
    })
    assert echo["error"]["code"] == protocol.INVALID_PARAMS


def test_list_projects_and_tasks_never_reveal_unauthorized_projects(data_dir):
    allowed = _project(data_dir, "允许访问项目")
    hidden = _project(data_dir, "绝不能出现的项目名")
    _task(data_dir, allowed["project_id"], "allowed-job",
          filename="可见任务.docx",
          pairs=[{"source": "Visible", "target": "可见"}])
    _task(data_dir, hidden["project_id"], "hidden-job-1",
          filename="机密任务甲.docx")
    _task(data_dir, hidden["project_id"], "hidden-job-2",
          filename="机密任务乙.docx")
    _task(data_dir, None, "unclassified-job", filename="未归类任务.docx")
    _grant(data_dir, [allowed["project_id"]])
    srv = server.MCPServer(data_dir=data_dir)

    is_error, projects, raw = _call(srv, "list_projects", {})
    assert is_error is False
    assert projects["count"] == 1
    assert [item["name"] for item in projects["projects"]] == ["允许访问项目"]
    rendered = json.dumps(raw, ensure_ascii=False)
    for secret_text in ("绝不能出现的项目名", "机密任务甲", "机密任务乙",
                        "未归类任务"):
        assert secret_text not in rendered

    is_error, tasks, raw = _call(srv, "list_tasks", {})
    assert is_error is False
    assert tasks["count"] == 1
    assert tasks["total"] == 1
    assert [item["job_id"] for item in tasks["jobs"]] == ["allowed-job"]
    rendered = json.dumps(raw, ensure_ascii=False)
    for secret_text in ("绝不能出现的项目名", "hidden-job-1", "hidden-job-2",
                        "机密任务甲", "机密任务乙", "unclassified-job"):
        assert secret_text not in rendered

    is_error, filtered, _ = _call(
        srv, "list_tasks", {"project_id": allowed["project_id"]})
    assert is_error is False and filtered["count"] == 1
    is_error, denied, raw = _call(
        srv, "list_tasks", {"project_id": hidden["project_id"]})
    assert is_error is True
    assert denied["error"]["code"] == access.ERROR_PROJECT
    assert "绝不能出现的项目名" not in json.dumps(raw, ensure_ascii=False)

    # Closed access returns zero project/task data.
    access.save_access(data_dir, access.AccessConfig.closed())
    for tool_name, arguments in (("list_projects", {}), ("list_tasks", {})):
        is_error, denied, raw = _call(srv, tool_name, arguments)
        assert is_error is True
        assert denied["error"]["code"] == access.ERROR_DISABLED
        assert "允许访问项目" not in json.dumps(raw, ensure_ascii=False)
        assert "allowed-job" not in json.dumps(raw, ensure_ascii=False)


def test_read_tools_match_cli_counts_blockers_and_error_codes(data_dir):
    project = _project(data_dir, "样例项目")
    job_id = "sample-job"
    pairs = [
        {"segment_uid": "uid-0", "source": "Alice met Bob.",
         "target": "Alice 与 Bob 见面。", "readonly": True,
         "user_locked": True, "target_provenance": "human_edit",
         "human_edited": True, "reviewed": False},
        {"segment_uid": "uid-1", "source": "Bob left.", "target": "",
         "target_provenance": "generated", "reviewed": False},
        {"segment_uid": "uid-2", "source": "Alice returned.",
         "target": "Alice 回来了。", "from_tm": True, "reviewed": True,
         "review_status": "approved", "target_provenance": "tm_approved"},
    ]
    _task(data_dir, project["project_id"], job_id, pairs=pairs,
          findings=[_sample_finding(1)])
    _grant(data_dir, [project["project_id"]])
    srv = server.MCPServer(data_dir=data_dir)

    is_error, status, _ = _call(srv, "get_task_status", {"task_id": job_id})
    assert is_error is False
    cli_status = _cli_json(_run_cli(
        data_dir, ["status", job_id, "--json", "--data-dir", str(data_dir)]))
    assert status["blocking_count"] == cli_status["blocking_count"]
    assert status["reason_codes"] == cli_status["reason_codes"]
    assert status["next_action"] == cli_status["next_action"]
    assert status["can_deliver"] == cli_status["can_deliver"]
    assert status["available_actions"] == list(
        cli_status["runtime"]["available_actions"])
    assert status["available_actions"]

    is_error, segments, _ = _call(srv, "get_segments", {"task_id": job_id})
    assert is_error is False
    cli_segments = _cli_json(_run_cli(
        data_dir, ["segments", job_id, "--json", "--data-dir", str(data_dir)]))
    assert segments["count"] == cli_segments["count"] == 3
    assert segments["total"] == cli_segments["total"] == 3
    assert segments["segments"] == cli_segments["segments"]

    is_error, findings, _ = _call(srv, "get_findings", {"task_id": job_id})
    assert is_error is False
    cli_findings = _cli_json(_run_cli(
        data_dir, ["findings", job_id, "--json", "--data-dir", str(data_dir)]))
    assert findings["count"] == cli_findings["count"] == 1
    assert findings["findings"] == cli_findings["findings"]

    is_error, tasks, _ = _call(srv, "list_tasks", {})
    assert is_error is False
    cli_jobs = _cli_json(_run_cli(
        data_dir, ["jobs", "--json", "--data-dir", str(data_dir)]))
    assert tasks["count"] == cli_jobs["count"] == 1
    assert tasks["jobs"][0]["job_id"] == job_id
    assert tasks["jobs"][0]["segment_count"] == cli_jobs["jobs"][0]["segment_count"]

    # Error codes stay the same as the CLI's typed application errors.
    cli_bad = _cli_json(_run_cli(
        data_dir, ["findings", job_id, "--severity", "bogus", "--json",
                   "--data-dir", str(data_dir)]), ok=False)
    is_error, bad, _ = _call(
        srv, "get_findings", {"task_id": job_id, "severity": "bogus"})
    assert is_error is True
    assert cli_bad["error"]["code"] == bad["error"]["code"] == "invalid_arguments"

    cli_fields = _cli_json(_run_cli(
        data_dir, ["segments", job_id, "--fields", "bogus", "--json",
                   "--data-dir", str(data_dir)]), ok=False)
    is_error, bad_fields, _ = _call(
        srv, "get_segments", {"task_id": job_id, "fields": "bogus"})
    assert is_error is True
    assert cli_fields["error"]["code"] == bad_fields["error"]["code"] == (
        "invalid_arguments")


def test_missing_task_and_bad_arguments_return_safe_errors(data_dir):
    allowed = _project(data_dir, "允许访问项目")
    hidden = _project(data_dir, "未授权机密项目")
    _task(data_dir, allowed["project_id"], "allowed-job",
          pairs=[{"source": "Source marker 967", "target": "译文标记 967"}])
    _task(data_dir, hidden["project_id"], "hidden-job",
          filename="机密任务.docx",
          pairs=[{"source": "Hidden marker", "target": "隐藏译文"}])
    _grant(data_dir, [allowed["project_id"]])
    srv = server.MCPServer(data_dir=data_dir)
    before = _tree(data_dir)

    for tool_name in ("get_task_status", "get_segments", "get_findings"):
        for task_id in ("missing-job", "hidden-job"):
            is_error, payload, raw = _call(
                srv, tool_name, {"task_id": task_id})
            assert is_error is True, (tool_name, task_id)
            assert payload["error"]["code"] == access.ERROR_TASK
            rendered = json.dumps(raw, ensure_ascii=False)
            assert "未授权机密项目" not in rendered
            assert "机密任务" not in rendered
            assert "Hidden marker" not in rendered

    bad_cases = [
        ("list_projects", {"unexpected": 1}, "invalid_arguments"),
        ("list_tasks", {"limit": 0}, "invalid_arguments"),
        ("list_tasks", {"project_id": 123}, "invalid_arguments"),
        ("get_task_status", {}, "invalid_arguments"),
        ("get_task_status", {"task_id": 123}, "invalid_arguments"),
        ("get_task_status", {"task_id": "allowed-job", "job_id": "other"},
         "invalid_arguments"),
        ("get_segments", {"task_id": "allowed-job", "limit": 0},
         "invalid_arguments"),
        ("get_segments", {"task_id": "allowed-job", "limit": "10"},
         "invalid_arguments"),
        ("get_segments", {"task_id": "allowed-job", "cursor": "not-a-cursor"},
         "invalid_arguments"),
        ("get_segments", {"task_id": "allowed-job", "fields": "bogus"},
         "invalid_arguments"),
        ("get_segments", {"task_id": "allowed-job", "range": "10:1"},
         "invalid_arguments"),
        ("get_findings", {"task_id": "allowed-job", "severity": "bogus"},
         "invalid_arguments"),
        ("get_findings", {"task_id": "allowed-job", "limit": -1},
         "invalid_arguments"),
        ("get_findings", {"task_id": "allowed-job", "cursor": "bad"},
         "invalid_arguments"),
    ]
    for tool_name, arguments, code in bad_cases:
        is_error, payload, _ = _call(srv, tool_name, arguments)
        assert is_error is True, (tool_name, arguments)
        assert payload["error"]["code"] == code, (tool_name, arguments, payload)

    assert _tree(data_dir) == before


def test_read_sweep_keeps_data_hash_and_never_prints_content_or_args(data_dir):
    project = _project(data_dir, "只读项目")
    source_marker = "SOURCE_MARKER_9f2a"
    target_marker = "TARGET_MARKER_7c1b"
    argument_marker = "ARGUMENT_MARKER_4d8e"
    finding_marker = "FINDING_MARKER_6a3f"
    _task(data_dir, project["project_id"], "read-only-job",
          pairs=[{"source": source_marker, "target": target_marker}],
          findings=[{**_sample_finding(1), "summary": finding_marker}])
    _grant(data_dir, [project["project_id"]])
    srv = server.MCPServer(data_dir=data_dir)
    before = _tree(data_dir)

    calls = [
        ("list_projects", {}),
        ("list_tasks", {}),
        ("get_task_status", {"task_id": "read-only-job"}),
        ("get_segments", {"task_id": "read-only-job"}),
        ("get_findings", {"task_id": "read-only-job"}),
    ]
    for name, arguments in calls:
        is_error, payload, raw = _call(srv, name, arguments)
        assert is_error is False, (name, payload)
    assert _tree(data_dir) == before

    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "_meta": _meta(), "name": "get_segments",
            "arguments": {"task_id": "read-only-job"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "_meta": _meta(), "name": "get_findings",
            "arguments": {"task_id": "read-only-job"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "_meta": _meta(), "name": "get_segments",
            "arguments": {"task_id": "read-only-job",
                          "limit": argument_marker}}},
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "folith.mcp"],
        input="".join(json.dumps(msg, ensure_ascii=False) + "\n"
                      for msg in messages),
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(ROOT), env=_cli_env(data_dir), timeout=30)
    assert proc.returncode == 0, proc.stderr
    stdout_lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(stdout_lines) == 3
    assert all(json.loads(line)["jsonrpc"] == "2.0" for line in stdout_lines)
    for marker in (source_marker, target_marker, argument_marker,
                   finding_marker):
        assert marker not in proc.stderr
    assert "Traceback" not in proc.stderr
    assert proc.stderr == ""
    assert _tree(data_dir) == before


def test_get_segments_paginates_through_3000_segments(data_dir):
    project = _project(data_dir, "大任务项目")
    pairs = [{"source": f"源文 {index}", "target": f"译文 {index}"}
             for index in range(3000)]
    _task(data_dir, project["project_id"], "large-job", pairs=pairs)
    _grant(data_dir, [project["project_id"]])
    srv = server.MCPServer(data_dir=data_dir)

    collected: list[str] = []
    seen_cursors: list[str] = []
    arguments = {"task_id": "large-job"}
    pages = 0
    while True:
        is_error, page, _ = _call(srv, "get_segments", arguments)
        assert is_error is False, page
        pages += 1
        assert page["count"] <= tools_read.MAX_PAGE_SIZE
        assert page["total"] == 3000
        collected.extend(row["segment_id"] for row in page["segments"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            assert "next_page" not in page
            break
        assert page["next_cursor"] and page["next_page"]["tool"] == "get_segments"
        seen_cursors.append(page["next_cursor"])
        arguments = page["next_page"]["arguments"]
        assert pages < 100
    assert pages == 30
    assert len(collected) == 3000
    assert len(set(collected)) == 3000
    assert len(seen_cursors) == pages - 1

    # A requested limit larger than the single-call cap is capped, not honored.
    is_error, capped, _ = _call(
        srv, "get_segments", {"task_id": "large-job", "limit": 10_000})
    assert is_error is False
    assert capped["count"] == tools_read.MAX_PAGE_SIZE
    assert capped["has_more"] is True


def test_get_findings_paginates_and_filters_without_apply_tool(data_dir):
    project = _project(data_dir, "问题项目")
    findings = [
        _sample_finding(index, severity=(
            "blocking" if index % 2 == 0 else "actionable"),
            segment_index=index % 3)
        for index in range(120)
    ]
    _task(data_dir, project["project_id"], "findings-job",
          pairs=[{"source": f"S{index}", "target": f"T{index}"}
                 for index in range(3)],
          findings=findings)
    _grant(data_dir, [project["project_id"]])
    srv = server.MCPServer(data_dir=data_dir)

    collected: list[str] = []
    arguments = {"task_id": "findings-job"}
    pages = 0
    while True:
        is_error, page, _ = _call(srv, "get_findings", arguments)
        assert is_error is False, page
        pages += 1
        assert page["count"] <= tools_read.MAX_PAGE_SIZE
        assert page["total"] == 120
        collected.extend(row["finding_id"] for row in page["findings"])
        if not page["has_more"]:
            break
        assert page["next_cursor"]
        arguments = page["next_page"]["arguments"]
        assert pages < 10
    assert pages == 2
    assert len(collected) == len(set(collected)) == 120

    is_error, blocking, _ = _call(
        srv, "get_findings", {"task_id": "findings-job", "severity": "blocking"})
    assert is_error is False
    assert blocking["total"] == 60 and blocking["count"] == 60
    assert all(row["severity"] == "blocking" for row in blocking["findings"])
    assert blocking["repair_suggestions"] is not None
    assert "apply" not in json.dumps(
        protocol.tool_definitions(), ensure_ascii=False).lower()


def test_all_registered_tools_pass_through_guarded_tool_call(data_dir, monkeypatch):
    project = _project(data_dir, "统一出口项目")
    _task(data_dir, project["project_id"], "guard-job",
          pairs=[{"source": "Hello", "target": "你好"}],
          findings=[_sample_finding(1)])
    _grant(data_dir, [project["project_id"]])
    srv = server.MCPServer(data_dir=data_dir)
    calls = []
    original = access.guarded_tool_call

    def spy(base, handler, **kwargs):
        calls.append(set(kwargs))
        return original(base, handler, **kwargs)

    monkeypatch.setattr(access, "guarded_tool_call", spy)
    for name, arguments in (
        ("list_projects", {}),
        ("list_tasks", {}),
        ("get_task_status", {"task_id": "guard-job"}),
        ("get_segments", {"task_id": "guard-job"}),
        ("get_findings", {"task_id": "guard-job"}),
        ("lookup_terms", {"project_id": project["project_id"]}),
        ("search_memory", {"project_id": project["project_id"],
                           "query": "Hello"}),
        ("get_style_guide", {"project_id": project["project_id"]}),
    ):
        is_error, payload, _ = _call(srv, name, arguments)
        assert is_error is False, (name, payload)
    assert len(calls) == 8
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
    assert [tool["name"] for tool in protocol.tool_definitions()] == TOOL_NAMES
