"""MCP access call log (#487, B5): metadata-only, bounded, failure-aware."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import privacy_mode  # noqa: E402
from folith import project as project_model  # noqa: E402
from folith.application import operations  # noqa: E402
from folith import operation_log  # noqa: E402
from folith.mcp import access, call_log  # noqa: E402

FAKE_SECRET = "sk-" + "calllog-FAKE-000000001"
PLAIN_SECRET = "plainCallLogSecret-FAKE-9988"
BODY_SOURCE = "机密原文-不可入日志-ACME"
BODY_TARGET = "机密译文-不可入日志-ACME"
PARAM_QUERY = "私有查询词-不可入日志"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    # Every writing test pins the data directory to this temp dir.
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLIOTHREAD_OUTPUT_DIR", str(data_dir))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    monkeypatch.setattr(privacy_mode, "_OVERRIDE", None)
    project = project_model.save_project(
        data_dir, project_model.empty_project(
            project_model.new_project_id(), "调用记录项目"))
    state = core.new_job_state("book.docx")
    state["project_id"] = project["project_id"]
    state["pipeline_config"] = {
        "api_key": FAKE_SECRET,
        "connection_params": {"token": PLAIN_SECRET},
    }
    job_id = f"mcpjob{uuid.uuid4().hex[:12]}"
    core.save_job_state(job_id, state)
    key = core.tm_scope_key("简体中文", BODY_SOURCE)
    tm = core.load_tm()
    tm[key] = core.tm_record(BODY_TARGET, "简体中文")
    core.save_tm(tm)
    (data_dir / "provider_config.json").write_text(
        json.dumps({"provider": "OpenAI", "model": "fake-model",
                    "api_key": FAKE_SECRET, "base_url": ""}),
        encoding="utf-8")
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project["project_id"],),
        allow_suggestions=True, export_dir=str(tmp_path / "exports")))
    return {"data_dir": data_dir, "project": project, "job_id": job_id}


def _raw_lines(path: Path) -> list[bytes]:
    return [line for line in path.read_bytes().split(b"\n") if line]


def _snapshot(root: Path) -> dict:
    entries: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            entries[rel + "/"] = "dir"
        else:
            entries[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entries


def _assert_private_text_absent(text: str) -> None:
    for value in (FAKE_SECRET, PLAIN_SECRET, BODY_SOURCE, BODY_TARGET,
                  PARAM_QUERY):
        assert value not in text, value


def test_success_denied_error_are_recorded_with_metadata_only(env, capsys):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    project_id = env["project"]["project_id"]
    calls: list[str] = []
    client = {"name": "Claude Desktop", "version": "1.2.3"}

    def success_handler(_grant):
        calls.append("success")
        return {
            "count": 2,
            "items": [{"source": BODY_SOURCE, "target": BODY_TARGET}],
            "arguments": {"query": PARAM_QUERY},
            "api_key": FAKE_SECRET,
        }

    success = call_log.logged_guarded_tool_call(
        data_dir, success_handler, tool="get_segments", task_id=job_id,
        project_id=project_id, client=client,
        timestamp="2026-12-23T00:00:00+00:00")
    assert success["ok"] is True
    assert success["result"]["count"] == 2
    assert calls == ["success"]

    def denied_handler(_grant):
        calls.append("denied")
        return {"count": 99}

    denied = call_log.logged_guarded_tool_call(
        data_dir, denied_handler, tool="get_segments",
        task_id="mcpjob-does-not-exist", client=client,
        timestamp="2026-12-23T00:00:01+00:00")
    assert denied["ok"] is False
    assert denied["error"]["code"] == access.ERROR_TASK
    assert calls == ["success"]  # denied handler never ran

    def failing_handler(_grant):
        calls.append("error")
        raise RuntimeError(
            f"{BODY_SOURCE} {BODY_TARGET} {FAKE_SECRET} {PARAM_QUERY}")

    failed = call_log.logged_guarded_tool_call(
        data_dir, failing_handler, tool="get_segments", task_id=job_id,
        project_id=project_id, client=client,
        timestamp="2026-12-23T00:00:02+00:00")
    assert failed["ok"] is False
    assert "code" not in failed["error"]
    assert failed["error"]["type"] == "RuntimeError"
    assert calls == ["success", "error"]

    # Both the raw log and stderr contain metadata only.
    path = data_dir / call_log.CALL_LOG_FILENAME
    raw = path.read_text(encoding="utf-8")
    _assert_private_text_absent(raw)
    _assert_private_text_absent(capsys.readouterr().err)
    lines = [json.loads(line) for line in raw.splitlines() if line.strip()]
    assert len(lines) == 3
    expected_keys = {
        "schema_version", "timestamp", "client_name", "client_version",
        "tool", "project_id", "task_id", "count", "result_code",
    }
    assert all(set(line) == expected_keys for line in lines)
    assert lines[0] == {
        "schema_version": call_log.CALL_LOG_VERSION,
        "timestamp": "2026-12-23T00:00:00+00:00",
        "client_name": "Claude Desktop", "client_version": "1.2.3",
        "tool": "get_segments", "project_id": project_id,
        "task_id": job_id, "count": 2, "result_code": "ok",
    }
    assert lines[1]["task_id"] == "mcpjob-does-not-exist"
    assert lines[1]["project_id"] == ""
    assert lines[1]["result_code"] == access.ERROR_TASK
    assert lines[1]["count"] == 0
    assert lines[2]["task_id"] == job_id
    assert lines[2]["project_id"] == project_id
    assert lines[2]["result_code"] == "error"
    assert lines[2]["count"] == 0
    assert {line.get("result_code") for line in lines} == {
        "ok", access.ERROR_TASK, "error"}

    # Reads are newest-first by default and can filter by task/project/tool.
    all_rows = call_log.read_calls(data_dir)
    assert [row["timestamp"] for row in all_rows] == [
        "2026-12-23T00:00:02+00:00",
        "2026-12-23T00:00:01+00:00",
        "2026-12-23T00:00:00+00:00",
    ]
    by_task = call_log.read_calls(data_dir, task_id=job_id)
    assert {row["result_code"] for row in by_task} == {"ok", "error"}
    assert all(row["task_id"] == job_id for row in by_task)
    by_project = call_log.read_calls(data_dir, project_id=project_id)
    assert len(by_project) == 2
    assert len(call_log.read_calls(data_dir, tool="get_segments")) == 3
    assert len(call_log.read_calls(data_dir, tool="other")) == 0
    assert len(call_log.read_calls(data_dir, limit=1)) == 1
    chrono = call_log.read_calls(data_dir, newest_first=False)
    assert chrono[0]["result_code"] == "ok"
    assert call_log.read_calls(data_dir, task_id="bad/id") == []


def test_client_info_from_modern_and_legacy_requests():
    modern = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {
                "name": "Claude Desktop", "version": "1.2.3"},
        }}}
    legacy = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "clientInfo": {"name": "legacy-raw", "version": "1.0"}}}
    assert call_log.client_info_from_message(modern) == (
        "Claude Desktop", "1.2.3")
    assert call_log.client_info_from_message(legacy) == ("legacy-raw", "1.0")
    assert call_log.client_info_from_message(None) == ("", "")
    assert call_log.client_info_from_message({"params": {"clientInfo": []}}) == (
        "", "")


def test_read_calls_is_read_only_and_skips_corrupt_or_extra_fields(env):
    data_dir = env["data_dir"]
    call_log.record_call(data_dir, tool="get_segments", count=1,
                         task_id="task-read", client={"name": "c", "version": "1"})
    before = _snapshot(data_dir)

    # Reading must not read task state at all.
    from folith.storage import job_repository

    original = job_repository.load_job_state_view

    def refuse(*_args, **_kwargs):
        raise AssertionError("read_calls must not touch task state")

    job_repository.load_job_state_view = refuse
    try:
        rows = call_log.read_calls(data_dir, task_id="task-read")
    finally:
        job_repository.load_job_state_view = original
    assert len(rows) == 1 and rows[0]["count"] == 1
    assert _snapshot(data_dir) == before

    # Corrupt lines and unknown fields are ignored/never returned.
    path = data_dir / call_log.CALL_LOG_FILENAME
    with path.open("ab") as stream:
        stream.write(b"{broken\n")
        stream.write(json.dumps({
            "schema_version": 1, "timestamp": "2026-12-23T01:00:00+00:00",
            "client_name": "c", "client_version": "1", "tool": "get_segments",
            "project_id": "", "task_id": "task-read", "count": 2,
            "result_code": "ok", "body": BODY_SOURCE, "secret": FAKE_SECRET,
        }).encode("utf-8") + b"\n")
        stream.write(b'{"partial":\n')
    rows = call_log.read_calls(data_dir, task_id="task-read", newest_first=False)
    assert len(rows) == 2
    assert rows[-1]["count"] == 2
    assert "body" not in rows[-1] and "secret" not in rows[-1]
    _assert_private_text_absent(json.dumps(rows, ensure_ascii=False))

    # A missing log is an empty read and creates nothing.
    empty_dir = data_dir.parent / "empty-data"
    empty_dir.mkdir()
    assert call_log.read_calls(empty_dir) == []
    assert list(empty_dir.iterdir()) == []


def test_call_log_rotation_is_bounded_and_keeps_recent_records(env):
    data_dir = env["data_dir"]
    limit = 650
    for index in range(25):
        call_log.record_call(
            data_dir, tool="get_segments", count=index,
            task_id="task-rotation", timestamp=f"2026-12-23T00:00:{index:02d}+00:00",
            max_bytes=limit)
    active = data_dir / call_log.CALL_LOG_FILENAME
    backup = data_dir / call_log.CALL_LOG_BACKUP_FILENAME
    assert active.is_file()
    assert active.stat().st_size <= limit
    assert backup.is_file() and backup.stat().st_size <= limit
    # Only the active file and one rotated sibling, each capped.
    assert active.stat().st_size + backup.stat().st_size <= 2 * limit

    rows = call_log.read_calls(data_dir, task_id="task-rotation")
    assert rows[0]["count"] == 24
    assert len(rows) >= 2
    assert all(row["result_code"] == "ok" for row in rows)

    # A torn tail is kept separate from the next appended record.
    with active.open("ab") as stream:
        stream.write(b'{"torn":')
    call_log.record_call(data_dir, tool="get_segments", count=99,
                         task_id="task-rotation", max_bytes=limit)
    rows = call_log.read_calls(data_dir, task_id="task-rotation",
                               newest_first=False)
    assert rows[-1]["count"] == 99
    raw_all = active.read_bytes() + backup.read_bytes()
    assert BODY_SOURCE.encode("utf-8") not in raw_all


def test_log_write_failure_refuses_writes_but_reads_continue(env, capsys):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    project_id = env["project"]["project_id"]
    # Make the log path a directory so every append/open fails.
    (data_dir / call_log.CALL_LOG_FILENAME).mkdir()
    called: list[str] = []

    def handler(_grant):
        called.append("ran")
        return {"count": 1, "items": [{"source": BODY_SOURCE,
                                        "target": BODY_TARGET}]}

    for tool_name in ("submit_suggestions", "export_review_copy"):
        err = io.StringIO()
        result = call_log.logged_guarded_tool_call(
            data_dir, handler, tool=tool_name, task_id=job_id,
            project_id=project_id, client={"name": "Client", "version": "1"},
            errstream=err)
        assert result["ok"] is False
        assert result["error"]["code"] == call_log.CALL_LOG_UNAVAILABLE_CODE
        assert result["error"]["message"] == call_log.CALL_LOG_UNAVAILABLE_MESSAGE
        assert called == []
        _assert_private_text_absent(err.getvalue())
        assert err.getvalue() == call_log.CALL_LOG_STDERR_MESSAGE

    # A read tool still executes; stderr reports failure without content.
    capsys.readouterr()
    read_result = call_log.logged_guarded_tool_call(
        data_dir, handler, tool="get_segments", task_id=job_id,
        project_id=project_id, client={"name": "Client", "version": "1"})
    assert read_result["ok"] is True
    assert read_result["result"]["count"] == 1
    assert called == ["ran"]
    captured = capsys.readouterr()
    assert call_log.CALL_LOG_STDERR_MESSAGE in captured.err
    _assert_private_text_absent(captured.err + captured.out)
    assert str(data_dir) not in captured.err
    assert (data_dir / call_log.CALL_LOG_FILENAME).is_dir()


def test_post_execution_log_failure_keeps_success_and_warns(env, monkeypatch):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    project_id = env["project"]["project_id"]
    called: list[str] = []
    preflight_calls: list[tuple] = []
    append_calls: list[tuple] = []

    def handler(_grant):
        called.append("ran")
        return {
            "count": 7,
            "items": [{"source": BODY_SOURCE, "target": BODY_TARGET}],
        }

    def preflight(*args, **kwargs):
        preflight_calls.append((args, kwargs))

    def failed_append(*args, **kwargs):
        append_calls.append((args, kwargs))
        raise call_log.CallLogWriteError(call_log.CALL_LOG_UNAVAILABLE_MESSAGE)

    monkeypatch.setattr(call_log, "ensure_call_log_writable", preflight)
    monkeypatch.setattr(call_log, "record_call", failed_append)
    err = io.StringIO()
    result = call_log.logged_guarded_tool_call(
        data_dir, handler, tool="submit_suggestions", task_id=job_id,
        project_id=project_id, client={"name": "Client", "version": "1"},
        errstream=err)

    assert called == ["ran"]  # handler ran exactly once
    assert len(preflight_calls) == 1
    assert len(append_calls) == 1
    assert result["ok"] is True
    assert result["result"]["count"] == 7
    assert result["result"]["items"] == [
        {"source": BODY_SOURCE, "target": BODY_TARGET}]
    assert result["warning"] == call_log.CALL_LOG_WARNING_MESSAGE
    assert "已执行，但这次没有记录" in result["warning"]
    assert "call_log_unavailable" not in json.dumps(result, ensure_ascii=False)
    assert err.getvalue() == call_log.CALL_LOG_STDERR_MESSAGE
    _assert_private_text_absent(err.getvalue())
    _assert_private_text_absent(json.dumps(
        {"warning": result["warning"]}, ensure_ascii=False))


def test_post_execution_log_failure_never_disguises_real_error_as_refusal(
        env, monkeypatch):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    project_id = env["project"]["project_id"]
    calls: list[str] = []

    def failing_handler(_grant):
        calls.append("ran")
        raise RuntimeError(f"failed with {BODY_SOURCE} {FAKE_SECRET}")

    monkeypatch.setattr(call_log, "ensure_call_log_writable",
                        lambda *args, **kwargs: None)

    def failed_append(*args, **kwargs):
        raise call_log.CallLogWriteError(call_log.CALL_LOG_UNAVAILABLE_MESSAGE)

    monkeypatch.setattr(call_log, "record_call", failed_append)
    err = io.StringIO()
    result = call_log.logged_guarded_tool_call(
        data_dir, failing_handler, tool="export_review_copy",
        task_id=job_id, project_id=project_id, client={"name": "Client"},
        errstream=err)
    assert calls == ["ran"]
    assert result["ok"] is False
    assert result["error"]["type"] == "RuntimeError"
    assert result["error"].get("code") != call_log.CALL_LOG_UNAVAILABLE_CODE
    assert err.getvalue() == call_log.CALL_LOG_STDERR_MESSAGE
    assert FAKE_SECRET not in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("name", [
    "list_projects", "list_tasks", "get_task_status", "get_segments",
    "get_findings", "read_status", "lookup_terms", "search_memory",
    "LIST_PROJECTS",
])
def test_only_explicit_read_prefixes_are_read_tools(name):
    assert call_log.is_mutating_tool(name) is False


@pytest.mark.parametrize("name", [
    "submit_suggestions", "export_review_copy", "apply_consistency_repair",
    "import_assets", "create_project", "delete_project", "update_rule",
    "set_flag", "add_term", "remove_term", "rename_project", "archive_project",
    "unknown_tool", "echo", "do_something", "", "get", "list", "search",
    "listing_tasks", "searchx", None,
])
def test_unknown_and_non_read_names_are_write_tools_by_default(name):
    assert call_log.is_mutating_tool(name) is True


def test_caller_project_and_task_ids_matching_known_secrets_are_blanked(env):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    project_id = env["project"]["project_id"]

    # Config credential value in project_id and embedded in task_id.
    call_log.record_call(
        data_dir, tool="get_segments", project_id=FAKE_SECRET,
        task_id=f"task-{FAKE_SECRET}",
        timestamp="2026-12-23T02:00:00+00:00")
    row = call_log.read_calls(data_dir, limit=1)[0]
    assert row["project_id"] == ""
    assert row["task_id"] == ""

    # State credential value is known when the actual task is provided.
    call_log.record_call(
        data_dir, tool="get_segments", project_id=f"proj-{PLAIN_SECRET}",
        task_id=job_id, timestamp="2026-12-23T02:00:01+00:00")
    row = call_log.read_calls(data_dir, limit=1)[0]
    assert row["project_id"] == ""
    assert row["task_id"] == job_id

    # Explicit extra secrets are compared too.
    extra_secret = "extraCallLogSecret-7788"
    call_log.record_call(
        data_dir, tool="get_segments", project_id=extra_secret,
        task_id=job_id, extra_secrets=[extra_secret],
        timestamp="2026-12-23T02:00:02+00:00")
    row = call_log.read_calls(data_dir, limit=1)[0]
    assert row["project_id"] == ""
    assert row["task_id"] == job_id

    # Ordinary IDs still round-trip unchanged.
    call_log.record_call(
        data_dir, tool="get_segments", project_id=project_id, task_id=job_id,
        timestamp="2026-12-23T02:00:03+00:00")
    row = call_log.read_calls(data_dir, limit=1)[0]
    assert row["project_id"] == project_id
    assert row["task_id"] == job_id

    # The wrapped boundary blanks caller-supplied fallback IDs on denial too.
    seen: list[str] = []

    def handler(_grant):
        seen.append("called")
        return {"count": 1}

    denied = call_log.logged_guarded_tool_call(
        data_dir, handler, tool="get_segments",
        project_id=FAKE_SECRET, task_id=FAKE_SECRET,
        client={"name": "Client", "version": "1"})
    assert denied["ok"] is False and seen == []
    row = call_log.read_calls(data_dir, limit=1)[0]
    assert row["project_id"] == ""
    assert row["task_id"] == ""


def test_missing_data_dir_raises_instead_of_writing_relative_outputs(monkeypatch):
    monkeypatch.delenv("FOLITH_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("FOLIOTHREAD_OUTPUT_DIR", raising=False)

    for bad_output in (None, "", Path("outputs")):
        monkeypatch.setattr(core, "OUTPUT_DIR", bad_output)
        with pytest.raises(call_log.CallLogWriteError):
            call_log._resolve_data_dir()
        with pytest.raises(call_log.CallLogWriteError):
            call_log._resolve_data_dir("")
        with pytest.raises(call_log.CallLogWriteError):
            call_log.call_log_path()
        with pytest.raises(call_log.CallLogWriteError):
            call_log.record_call(None, tool="get_segments")
        with pytest.raises(call_log.CallLogWriteError):
            call_log.read_calls(None)

    # Explicit data directories and configured env directories still work.
    explicit = Path("explicit-data")
    assert call_log._resolve_data_dir(explicit) == explicit
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", "configured-data")
    assert call_log._resolve_data_dir() == Path("configured-data")


def test_missing_core_output_dir_raises_call_log_write_error(
        monkeypatch, tmp_path):
    monkeypatch.delenv("FOLITH_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("FOLIOTHREAD_OUTPUT_DIR", raising=False)
    monkeypatch.setitem(sys.modules, "core", None)
    with pytest.raises(call_log.CallLogWriteError):
        call_log._resolve_data_dir()
    assert call_log._resolve_data_dir(tmp_path) == tmp_path


def test_two_processes_append_concurrently_without_corrupt_lines(env):
    data_dir = env["data_dir"]
    script = """
import sys
from folith.mcp import call_log
data_dir, tag, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
for index in range(count):
    call_log.record_call(
        data_dir, tool="get_segments", count=index,
        project_id="race-project", task_id="race-task",
        client={"name": tag, "version": "1.0"},
        timestamp=f"2026-12-23T00:00:{index:02d}+00:00")
"""
    env_vars = dict(os.environ)
    env_vars.update({
        "PYTHONPATH": str(ROOT),
        "FOLITH_OUTPUT_DIR": str(data_dir),
        "QT_QPA_PLATFORM": "offscreen",
        "FOLITH_SKIP_ONBOARDING": "1",
        "CI": "1",
    })
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(data_dir), tag, "60"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env_vars, cwd=str(ROOT))
        for tag in ("process-a", "process-b")
    ]
    outputs = [worker.communicate(timeout=30) for worker in workers]
    assert [worker.returncode for worker in workers] == [0, 0]
    assert all(not out and not err for out, err in outputs)

    path = data_dir / call_log.CALL_LOG_FILENAME
    raw_lines = _raw_lines(path)
    assert len(raw_lines) == 120
    parsed = []
    for line in raw_lines:
        item = json.loads(line.decode("utf-8"))
        assert item["tool"] == "get_segments"
        assert item["task_id"] == "race-task"
        parsed.append(item)
    rows = call_log.read_calls(data_dir, task_id="race-task", limit=None)
    assert len(rows) == 120
    assert {row["client_name"] for row in rows} == {"process-a", "process-b"}
    counts = {tag: sorted(row["count"] for row in rows
                          if row["client_name"] == tag)
              for tag in ("process-a", "process-b")}
    assert counts["process-a"] == list(range(60))
    assert counts["process-b"] == list(range(60))


def test_write_operation_source_constant_is_mcp():
    assert call_log.SOURCE_MCP == "mcp"
    assert operation_log.SOURCE_MCP == "mcp"
    assert operations.SOURCE_MCP == "mcp"


def test_logged_wrapper_catches_bad_data_dir_and_returns_refusal(monkeypatch):
    monkeypatch.delenv("FOLITH_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("FOLIOTHREAD_OUTPUT_DIR", raising=False)
    monkeypatch.setattr(core, "OUTPUT_DIR", Path("outputs"))
    called = []
    err = io.StringIO()
    for bad_dir in (None, ""):
        result = call_log.logged_guarded_tool_call(
            bad_dir, lambda _grant: called.append(1) or {"count": 1},
            tool="get_segments", task_id="job-x", errstream=err)
        assert result == {
            "ok": False,
            "error": {"code": call_log.CALL_LOG_UNAVAILABLE_CODE,
                      "message": call_log.CALL_LOG_UNAVAILABLE_MESSAGE},
        }
    assert called == []
    assert err.getvalue() == call_log.CALL_LOG_STDERR_MESSAGE * 2
