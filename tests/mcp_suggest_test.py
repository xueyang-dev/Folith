"""B7 submit_suggestions tool (#485): protected candidates and source plumbing."""
from __future__ import annotations

import hashlib
import io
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
from folith.application import operations  # noqa: E402
from folith.mcp import access, call_log, server, tools_suggest  # noqa: E402
from folith.storage import job_repository  # noqa: E402

MODERN = "2026-07-28"
STAMP = "2026-12-15T00:00:00+00:00"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    monkeypatch.setattr(privacy_mode, "_OVERRIDE", None)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    project = project_model.save_project(
        data_dir, project_model.empty_project(
            project_model.new_project_id(), "建议项目"))
    job_id = "suggest-job"
    _seed_job(data_dir, job_id, project["project_id"])
    _save_access(data_dir, project["project_id"], allow_suggestions=True)
    return {
        "data_dir": data_dir,
        "project": project,
        "job_id": job_id,
        "tmp_path": tmp_path,
    }


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _seed_job(data_dir: Path, job_id: str, project_id: str) -> None:
    state = core.new_job_state("候选样书.docx")
    pairs = [
        {"segment_uid": "uid-0", "source": "你好。", "target": "Hello.",
         "target_provenance": "generated", "reviewed": False},
        {"segment_uid": "uid-1", "source": "锁定。", "target": "Locked.",
         "readonly": True, "user_locked": True,
         "target_provenance": "generated", "reviewed": False},
        {"segment_uid": "uid-2", "source": "人工。", "target": "Human.",
         "human_edited": True, "target_provenance": "human_edit",
         "reviewed": False},
        {"segment_uid": "uid-3", "source": "原文已改。", "target": "Source old.",
         "retranslation_required": True, "target_provenance": "generated",
         "reviewed": False},
    ]
    state.update({
        "project_id": project_id,
        "target_lang": "English",
        "created_at": STAMP,
        "updated_at": STAMP,
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "p1_done": True,
        "p2_done": True,
        "findings": [],
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)


def _save_access(data_dir: Path, project_id: str, *,
                 allow_suggestions: bool) -> None:
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project_id,),
        allow_suggestions=allow_suggestions, export_dir=""))


def _state(data_dir: Path, job_id: str) -> dict:
    return job_repository.load_job_state_view(
        job_id, output_dir=data_dir, include_layout=False)


def _change(segment_id: str, target: str, *, base_hash: str | None = None,
            rationale: str = "说明", author: str = "agent:claude-code",
            source: str | None = None, **extra) -> dict:
    old_target = {"uid-0": "Hello.", "uid-1": "Locked.",
                  "uid-2": "Human.", "uid-3": "Source old."}.get(
        segment_id, "Unknown.")
    row = {"segment_id": segment_id,
           "base_hash": base_hash or _hash(old_target),
           "target": target, "rationale": rationale, "author": author}
    if source is not None:
        row["source"] = source
    row.update(extra)
    return row


def _meta(client_name: str = "Claude Desktop",
          version: str = "1.2.3") -> dict:
    return {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {
            "name": client_name, "version": version},
    }


def _call(srv: server.MCPServer, arguments: dict, request_id: int = 1, *,
          client_name: str = "Claude Desktop",
          version: str = "1.2.3") -> tuple[bool, dict, dict]:
    response = srv.handle_message({
        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
        "params": {"_meta": _meta(client_name, version),
                   "name": "submit_suggestions", "arguments": arguments},
    })
    assert "result" in response, response
    result = response["result"]
    return (bool(result["isError"]),
            json.loads(result["content"][0]["text"]), response)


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


def test_submit_suggestions_creates_pending_candidate_without_touching_text(env):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    project_id = env["project"]["project_id"]
    srv = server.MCPServer(data_dir=data_dir)
    before = _state(data_dir, job_id)
    before_targets = [pair["target"] for pair in before["pairs"]]
    suggestion = _change("uid-0", "Hello, revised.",
                         rationale="更自然的问候")
    is_error, payload, _ = _call(srv, {
        "task_id": job_id, "suggestions": [suggestion]})
    assert is_error is False
    assert payload["status"] == "needs_human"
    assert payload["created_count"] == payload["accepted_count"] == 1
    assert payload["rejected_count"] == 0 and payload["duplicate_count"] == 0
    created = payload["created"][0]
    assert created["segment_id"] == "uid-0"
    assert created["target"] == created["candidate_target"] == "Hello, revised."
    assert created["author"] == "agent:claude-code"
    assert created["rationale"] == "更自然的问候"
    assert created["status"] == "pending" and created["protected"] is False
    assert str(env["tmp_path"]) not in json.dumps(payload, ensure_ascii=False)

    after = _state(data_dir, job_id)
    assert [pair["target"] for pair in after["pairs"]] == before_targets
    records = after["translation_candidates"]
    assert len(records) == 1
    assert records[0]["candidate_target"] == "Hello, revised."
    assert records[0]["status"] == "pending"
    audits = [item for item in after.get("human_actions") or []
              if item.get("action") == "candidate_proposed"]
    assert len(audits) == 1
    assert audits[0]["source"] == "mcp"
    assert audits[0]["actor"] == "agent:claude-code"
    entries = after["operation_log"]
    assert len(entries) == 1
    assert entries[0]["source"] == "mcp"
    assert entries[0]["operation"] == "propose"
    assert entries[0]["created_count"] == 1
    assert entries[0]["candidate_ids"] == [created["candidate_id"]]

    rows = call_log.read_calls(data_dir, tool="submit_suggestions", limit=None)
    assert len(rows) == 1
    assert rows[0]["result_code"] == "ok"
    assert rows[0]["count"] == 1
    assert rows[0]["project_id"] == project_id
    assert rows[0]["task_id"] == job_id
    assert rows[0]["client_name"] == "Claude Desktop"


def test_locked_human_edited_and_stale_suggestions_are_blocked(env):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    srv = server.MCPServer(data_dir=data_dir)
    before = _state(data_dir, job_id)
    suggestions = [
        _change("uid-1", "Changed locked."),
        _change("uid-2", "Human revised."),
        _change("uid-0", "Stale target.", base_hash="0" * 64),
        _change("uid-3", "Source fixed."),
        _change("missing-segment", "Unknown.", base_hash=_hash("x")),
    ]
    is_error, payload, _ = _call(srv, {
        "task_id": job_id, "suggestions": suggestions})
    assert is_error is False
    # Working translation text is never changed by any suggestion.
    after = _state(data_dir, job_id)
    assert [pair["target"] for pair in after["pairs"]] == [
        pair["target"] for pair in before["pairs"]]
    created = payload["created"]
    assert payload["created_count"] == 1
    human = created[0]
    assert human["segment_id"] == "uid-2"
    assert human["protected"] is True
    assert "human_edit" in human["protection"]
    assert human["status"] == "pending"
    rejected = {row["segment_id"]: row for row in payload["rejected"]}
    assert set(rejected) == {"uid-1", "uid-0", "uid-3", "missing-segment"}
    assert rejected["uid-1"]["code"] == "locked"
    assert "locked" in rejected["uid-1"]["reason"]
    assert rejected["uid-0"]["code"] == "target_changed"
    assert rejected["uid-0"]["stale"] is True
    assert "changed" in rejected["uid-0"]["reason"]
    assert rejected["uid-3"]["code"] == "source_changed"
    assert rejected["missing-segment"]["code"] == "segment_missing"
    assert all(row["stale"] for row in rejected.values())
    assert payload["rejected_count"] == 4 and payload["duplicate_count"] == 0


def test_duplicate_submission_and_dry_run_do_not_write_twice(env):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    srv = server.MCPServer(data_dir=data_dir)
    suggestion = _change("uid-0", "Hello again.")

    dry = _call(srv, {"task_id": job_id, "suggestions": [suggestion],
                      "dry_run": True})
    assert dry[0] is False
    assert dry[1]["dry_run"] is True and dry[1]["created_count"] == 1
    assert len(dry[1]["would_create"]) == 1
    assert _state(data_dir, job_id).get("translation_candidates") is None
    state_file = data_dir / job_id / "state.json"
    assert b'"translation_candidates"' not in state_file.read_bytes()

    first_error, first, _ = _call(srv, {
        "task_id": job_id, "suggestions": [suggestion]}, 2)
    assert first_error is False and first["created_count"] == 1
    candidate_id = first["created"][0]["candidate_id"]
    state_before = state_file.read_bytes()
    # Same content through the JSON-string/content alias is deduplicated.
    second_error, second, _ = _call(srv, {
        "task_id": job_id, "content": json.dumps(
            suggestion, ensure_ascii=False)}, 3)
    assert second_error is False
    assert second["created_count"] == 0
    assert second["rejected_count"] == 0
    assert second["duplicate_count"] == 1
    assert second["duplicates"][0]["candidate_id"] == candidate_id
    assert second["duplicates"][0]["line"] == 1
    assert state_file.read_bytes() == state_before
    assert len(_state(data_dir, job_id)["translation_candidates"]) == 1


def test_suggestions_switch_off_refuses_with_zero_content(env):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    _save_access(data_dir, env["project"]["project_id"],
                 allow_suggestions=False)
    state_before = (data_dir / job_id / "state.json").read_bytes()
    srv = server.MCPServer(data_dir=data_dir)
    marker_target = "Suggestion target marker NEVER IN REPLY"
    marker_rationale = "private rationale marker"
    is_error, payload, raw = _call(srv, {
        "task_id": job_id,
        "suggestions": [_change("uid-0", marker_target,
                                rationale=marker_rationale)],
    })
    assert is_error is True
    assert payload["error"]["code"] == access.ERROR_SUGGESTIONS
    rendered = json.dumps(raw, ensure_ascii=False)
    assert marker_target not in rendered and marker_rationale not in rendered
    assert (data_dir / job_id / "state.json").read_bytes() == state_before
    assert not _state(data_dir, job_id).get("translation_candidates")


def test_invalid_suggestion_arguments_return_safe_errors(env):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    state_file = data_dir / job_id / "state.json"
    before = state_file.read_bytes()
    srv = server.MCPServer(data_dir=data_dir)
    bad = [
        {"task_id": job_id},
        {"task_id": job_id, "suggestions": [_change("uid-0", "X")],
         "bogus": 1},
        {"task_id": job_id, "suggestions": [_change("uid-0", "X")],
         "dry_run": "yes"},
        {"task_id": job_id, "suggestions": [_change("uid-0", "X")],
         "changes": [_change("uid-0", "Y")]},
        {"task_id": 123, "suggestions": []},
    ]
    for index, arguments in enumerate(bad, 1):
        is_error, payload, raw = _call(srv, arguments, index)
        assert is_error is True, arguments
        assert payload["error"]["code"] == "invalid_arguments"
        assert str(env["tmp_path"]) not in json.dumps(raw, ensure_ascii=False)
    assert state_file.read_bytes() == before

    # Malformed lines become rejected rows, not a partially written state.
    is_error, payload, _ = _call(srv, {
        "task_id": job_id, "suggestions": [{}, "not json"]}, 10)
    assert is_error is False
    assert payload["created_count"] == 0
    assert {row["line"] for row in payload["rejected"]} == {1, 2}
    assert state_file.read_bytes() == before


def test_operation_source_and_direct_content_paths(env):
    data_dir = env["data_dir"]
    project_id = env["project"]["project_id"]
    job_mcp = "job-content-mcp"
    job_cli = "job-content-cli"
    _seed_job(data_dir, job_mcp, project_id)
    _seed_job(data_dir, job_cli, project_id)
    suggestion = _change("uid-0", "Direct content target.")

    mcp_result = operations.submit_changeset(
        job_mcp, data_dir, content=[suggestion], source=operations.SOURCE_MCP)
    assert mcp_result["created_count"] == 1
    mcp_state = _state(data_dir, job_mcp)
    assert mcp_state["operation_log"][0]["source"] == "mcp"
    assert next(item for item in mcp_state["human_actions"]
                if item.get("action") == "candidate_proposed")["source"] == "mcp"

    jsonl = json.dumps(suggestion, ensure_ascii=False) + "\n"
    cli_result = operations.submit_changeset(
        job_cli, data_dir, content=jsonl)
    assert cli_result["created_count"] == 1
    cli_state = _state(data_dir, job_cli)
    assert cli_state["operation_log"][0]["source"] == "cli"
    assert next(item for item in cli_state["human_actions"]
                if item.get("action") == "candidate_proposed")["source"] == "cli"

    preview = operations.submit_changeset(
        job_cli, data_dir,
        content=json.dumps([_change("uid-0", "Another target.")]),
        dry_run=True, source=operations.SOURCE_MCP)
    assert preview["dry_run"] is True and preview["created_count"] == 1


def test_submit_suggestions_schema_and_pure_module():
    tools = {tool["name"]: tool for tool in tools_suggest.tool_definitions()}
    schema = tools["submit_suggestions"]["inputSchema"]
    assert schema["required"] == ["task_id", "suggestions"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["suggestions"]["type"] == "array"
    assert schema["properties"]["dry_run"]["type"] == "boolean"
    assert tools_suggest.SUGGEST_TOOLS[0].require_suggestions is True


def test_suggestions_are_logged_without_content_and_log_failure_refuses(
        env):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    marker_target = "译文标记-TARGET-7733"
    marker_rationale = "参数标记-RATIONALE-9911"
    srv = server.MCPServer(data_dir=data_dir)
    is_error, payload, _ = _call(srv, {
        "task_id": job_id,
        "suggestions": [_change("uid-0", marker_target,
                                rationale=marker_rationale)],
    })
    assert is_error is False and payload["created_count"] == 1
    raw_log = (data_dir / call_log.CALL_LOG_FILENAME).read_text(encoding="utf-8")
    for marker in (marker_target, marker_rationale, "你好。", "Hello."):
        assert marker not in raw_log

    # Real stdio subprocess: suggestion text/params never reach stderr/log.
    sub_target = "子进程译文标记-SUB-8822"
    sub_rationale = "子进程参数标记-SUB-6644"
    request = {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {
        "_meta": _meta(), "name": "submit_suggestions",
        "arguments": {"task_id": job_id, "suggestions": [
            _change("uid-2", sub_target, rationale=sub_rationale)]}}}
    proc = subprocess.run(
        [sys.executable, "-m", "folith.mcp"],
        input=json.dumps(request, ensure_ascii=False) + "\n",
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(ROOT), env=_cli_env(data_dir), timeout=30)
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    response = json.loads(lines[0])
    assert response["result"]["isError"] is False
    for marker in (sub_target, sub_rationale, "人工。", "Human."):
        assert marker not in proc.stderr
        assert marker not in (
            data_dir / call_log.CALL_LOG_FILENAME).read_text(encoding="utf-8")

    # An unwritable call log refuses this write-like tool before any state write.
    state_before = (data_dir / job_id / "state.json").read_bytes()
    log_path = data_dir / call_log.CALL_LOG_FILENAME
    log_path.unlink()
    log_path.mkdir()
    err = io.StringIO()
    srv = server.MCPServer(data_dir=data_dir)
    srv.errstream = err
    is_error, payload, _ = _call(srv, {
        "task_id": job_id,
        "suggestions": [_change("uid-0", "Must not write.")]}, 2)
    assert is_error is True
    assert payload["error"]["code"] == call_log.CALL_LOG_UNAVAILABLE_CODE
    assert payload["error"]["message"] == call_log.CALL_LOG_UNAVAILABLE_MESSAGE
    assert (data_dir / job_id / "state.json").read_bytes() == state_before
    assert err.getvalue() == call_log.CALL_LOG_STDERR_MESSAGE


@pytest.mark.parametrize("author", ["user", "Human", " 人工 ", "用户", "译者"])
def test_reserved_human_authors_are_refused_over_mcp(env, author):
    state_file = env["data_dir"] / env["job_id"] / "state.json"
    before = state_file.read_bytes()
    change = _change("uid-0", "X")
    change["author"] = author
    is_error, payload, _ = _call(server.MCPServer(data_dir=env["data_dir"]), {
        "task_id": env["job_id"], "suggestions": [change]})
    assert is_error is True
    assert payload["error"]["code"] == "invalid_arguments"
    assert "保留署名" in payload["error"]["message"]
    assert state_file.read_bytes() == before


def test_null_suggestions_are_reported_without_cli_wording(env):
    is_error, payload, _ = _call(server.MCPServer(data_dir=env["data_dir"]), {
        "task_id": env["job_id"], "suggestions": None})
    assert is_error is True
    assert payload["error"]["message"] == "suggestions 不能为空。"
