"""B6 export review-copy tool (#485): safe folders, no freeze, worker/EOF."""
from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import book_bible_guard  # noqa: E402
from folith import privacy_mode  # noqa: E402
from folith import project as project_model  # noqa: E402
from folith.application import cli_run, operations  # noqa: E402
from folith.mcp import access, call_log, server  # noqa: E402
from folith.storage import job_repository  # noqa: E402

MODERN = "2026-07-28"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    export_dir = tmp_path / "exports"
    export_dir.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    monkeypatch.setattr(privacy_mode, "_OVERRIDE", None)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    project = project_model.save_project(
        data_dir, project_model.empty_project(
            project_model.new_project_id(), "导出项目"))
    job_id = "job-export"
    state = _task_state(project["project_id"])
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    core.save_source(job_id, b"Hello world.\n")
    _grant(data_dir, project["project_id"], export_dir)
    return {
        "data_dir": data_dir,
        "export_dir": export_dir,
        "project": project,
        "job_id": job_id,
        "tmp_path": tmp_path,
    }


def _task_state(project_id: str, *, job_id: str = "job-export") -> dict:
    state = core.new_job_state("book.txt")
    state.update({
        "project_id": project_id,
        "target_lang": "English",
        "report_enabled": False,
        "enable_annotate": False,
        "p1_done": True,
        "p2_done": True,
        "delivery_status": "draft",
        "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        "findings": [],
        "glossary": [],
        "source_cleanup_done": True,
        "source_cleanup": {"changed": 0},
    })
    cfg = {key: False for key in core.DELIVERY_CONFIG_DEFAULTS}
    cfg.update({
        "deliver_plain_docx": True, "deliver_bilingual_docx": True,
        "deliver_terms_xlsx": True, "deliver_evidence": True,
    })
    state["delivery_config"] = core.normalize_delivery_config(
        cfg, enable_report=False, enable_annotate=False)
    return state


def _grant(data_dir: Path, project_id: str, export_dir: Path | str) -> None:
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project_id,),
        allow_suggestions=False, export_dir=str(export_dir)))


def _meta(client_name: str = "Claude Desktop",
          version: str = "1.2.3") -> dict:
    return {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {
            "name": client_name, "version": version},
    }


def _call(srv: server.MCPServer, name: str, arguments: dict,
          request_id: int = 1, *,
          client_name: str = "Claude Desktop",
          version: str = "1.2.3") -> tuple[bool, dict, dict]:
    response = srv.handle_message({
        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
        "params": {"_meta": _meta(client_name, version),
                   "name": name, "arguments": arguments},
    })
    assert "result" in response, response
    result = response["result"]
    return (bool(result["isError"]),
            json.loads(result["content"][0]["text"]), response)


def _tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        out[rel] = ("dir" if path.is_dir()
                    else hashlib.sha256(path.read_bytes()).hexdigest())
    return out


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


def _cli_json(data_dir: Path, args: list[str]) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-m", "folith.cli", *args, "--json",
         "--data-dir", str(data_dir)],
        cwd=str(ROOT), env=_cli_env(data_dir), capture_output=True,
        text=True, encoding="utf-8", check=False)
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (lines, proc.stderr)
    return proc.returncode, json.loads(lines[0])


def test_export_review_copy_creates_two_complete_folders_and_keeps_task(env):
    data_dir = env["data_dir"]
    export_dir = env["export_dir"]
    job_id = env["job_id"]
    project_id = env["project"]["project_id"]
    state_file = data_dir / job_id / "state.json"
    summary_file = data_dir / job_id / "summary.json"
    state_before = state_file.read_bytes()
    summary_before = summary_file.read_bytes()
    srv = server.MCPServer(data_dir=data_dir)

    first_error, first, _ = _call(srv, "export_review_copy",
                                  {"task_id": job_id}, 1)
    second_error, second, _ = _call(srv, "export_review_copy",
                                    {"task_id": job_id}, 2)
    assert first_error is False and second_error is False
    for payload in (first, second):
        assert set(payload) == {"job_id", "folder", "frozen", "count", "files"}
        assert payload["job_id"] == job_id
        assert payload["frozen"] is False
        assert payload["count"] == len(payload["files"]) > 0
        assert payload["folder"]
        assert "/" not in payload["folder"] and "\\" not in payload["folder"]
        for item in payload["files"]:
            assert set(item) == {"name", "size"}
            assert item["name"] and "/" not in item["name"]
            assert item["size"] > 0
        rendered = json.dumps(payload, ensure_ascii=False)
        for absolute in (str(env["tmp_path"]), str(export_dir), str(data_dir)):
            assert absolute not in rendered
    assert first["folder"] != second["folder"]
    folders = sorted(path.name for path in export_dir.iterdir())
    assert folders == sorted([first["folder"], second["folder"]])
    for payload in (first, second):
        folder = export_dir / payload["folder"]
        actual = sorted(path.name for path in folder.iterdir())
        assert actual == sorted(item["name"] for item in payload["files"])
        for item in payload["files"]:
            assert (folder / item["name"]).stat().st_size == item["size"]
        assert not any(path.name.startswith(".") for path in folder.iterdir())
    assert not any(path.name.startswith(".") for path in export_dir.iterdir())
    assert state_file.read_bytes() == state_before
    assert summary_file.read_bytes() == summary_before
    assert core.list_delivery_snapshots(job_id) == []

    rows = call_log.read_calls(data_dir, tool="export_review_copy", limit=None)
    assert len(rows) == 2
    assert all(row["result_code"] == "ok" for row in rows)
    assert all(row["client_name"] == "Claude Desktop" for row in rows)
    assert all(row["project_id"] == project_id for row in rows)
    assert all(row["task_id"] == job_id for row in rows)
    assert sorted(row["count"] for row in rows) == sorted([
        first["count"], second["count"]])


def test_export_review_copy_rejects_path_arguments_and_missing_folder(env):
    data_dir = env["data_dir"]
    export_dir = env["export_dir"]
    job_id = env["job_id"]
    srv = server.MCPServer(data_dir=data_dir)
    is_error, payload, raw = _call(srv, "export_review_copy", {
        "task_id": job_id, "output_dir": str(env["tmp_path"] / "evil")})
    assert is_error is True
    assert payload["error"]["code"] == "invalid_arguments"
    assert not (env["tmp_path"] / "evil").exists()
    assert list(export_dir.iterdir()) == []
    for absolute in (str(env["tmp_path"]), str(export_dir)):
        assert absolute not in json.dumps(raw, ensure_ascii=False)

    _grant(data_dir, env["project"]["project_id"], "")
    is_error, payload, raw = _call(srv, "export_review_copy",
                                   {"task_id": job_id}, 2)
    assert is_error is True
    assert payload["error"]["code"] == access.ERROR_EXPORT
    assert list(export_dir.iterdir()) == []
    rendered = json.dumps(raw, ensure_ascii=False)
    assert str(env["tmp_path"]) not in rendered


def test_export_folder_symlink_readonly_and_deleted_are_rejected(
        env, tmp_path, monkeypatch):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    project_id = env["project"]["project_id"]
    srv = server.MCPServer(data_dir=data_dir)

    real = tmp_path / "real-target"
    real.mkdir()
    link = tmp_path / "linked-export"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        link = None  # Windows without the symlink privilege: skip this case only.
    if link is not None:
        _grant(data_dir, project_id, link)
        is_error, payload, raw = _call(srv, "export_review_copy",
                                       {"task_id": job_id})
        assert is_error is True and payload["error"]["code"] == "export_not_ready"
        assert list(real.iterdir()) == []
        assert str(tmp_path) not in json.dumps(raw, ensure_ascii=False)

    # A folder that refuses a write after the first file (chmod cannot build
    # this on Windows, so the refusal is injected into the real write).
    from folith.application import atomic_export

    readonly = tmp_path / "readonly-export"
    readonly.mkdir()
    _grant(data_dir, project_id, readonly)
    open_temp, written = atomic_export._open_sibling_temp, []

    def refuse(parent):
        if readonly in parent.parents or parent == readonly:
            written.append(parent)
            if len(written) > 1:
                raise PermissionError(13, "denied", str(parent))
        return open_temp(parent)

    with monkeypatch.context() as patch:
        patch.setattr(atomic_export, "_open_sibling_temp", refuse)
        is_error, payload, raw = _call(srv, "export_review_copy",
                                       {"task_id": job_id}, 2)
    assert len(written) == 2
    assert is_error is True and payload["error"]["code"] == "export_not_ready"
    assert list(readonly.iterdir()) == []
    assert str(tmp_path) not in json.dumps(raw, ensure_ascii=False)
    last = call_log.read_calls(data_dir, tool="export_review_copy", limit=1)[0]
    assert last["result_code"] == "export_not_ready"

    gone = tmp_path / "deleted-export"
    gone.mkdir()
    _grant(data_dir, project_id, gone)
    gone.rmdir()
    is_error, payload, raw = _call(srv, "export_review_copy",
                                   {"task_id": job_id}, 3)
    assert is_error is True and payload["error"]["code"] == "export_not_ready"
    assert not gone.exists()
    assert str(tmp_path) not in json.dumps(raw, ensure_ascii=False)


def test_export_blockers_match_cli_reasons_and_leave_no_folder(env):
    data_dir = env["data_dir"]
    export_dir = env["export_dir"]
    job_id = "blocked-job"
    project_id = env["project"]["project_id"]
    blocked = _task_state(project_id, job_id=job_id)
    blocked["p2_done"] = False
    job_repository.save_job_state_atomic(job_id, blocked, output_dir=data_dir)
    state_before = (data_dir / job_id / "state.json").read_bytes()
    srv = server.MCPServer(data_dir=data_dir)

    is_error, payload, _ = _call(srv, "export_review_copy",
                                 {"task_id": job_id})
    assert is_error is True
    assert payload["error"]["code"] == "export_not_ready"
    cli_out = env["tmp_path"] / "cli-out"
    returncode, cli_payload = _cli_json(
        data_dir, ["export", job_id, "--working", "--output", str(cli_out)])
    assert returncode != 0
    assert cli_payload["error"]["code"] == payload["error"]["code"]
    assert cli_payload["error"]["message"] == payload["error"]["message"]
    assert cli_payload["error"].get("hint", "") == payload["error"].get("hint", "")
    assert list(export_dir.iterdir()) == []
    assert (data_dir / job_id / "state.json").read_bytes() == state_before
    assert not cli_out.exists()


def test_export_failure_cleans_staging_and_log_failure_refuses_export(
        env, monkeypatch):
    data_dir = env["data_dir"]
    export_dir = env["export_dir"]
    job_id = env["job_id"]

    calls: list[int] = []

    def partial_then_fail(*args, **kwargs):
        calls.append(1)
        output_dir = kwargs.get("output_dir") or args[3]
        Path(output_dir, "half-file.txt").write_text("partial", encoding="utf-8")
        raise cli_run.CliCommandError(
            "export_not_ready", "blocked reason", hint="fix it")

    monkeypatch.setattr(cli_run, "_export_job_impl", partial_then_fail)
    srv = server.MCPServer(data_dir=data_dir)
    is_error, payload, _ = _call(srv, "export_review_copy",
                                 {"task_id": job_id})
    assert is_error is True
    assert payload["error"]["code"] == "export_not_ready"
    assert payload["error"]["message"] == "blocked reason"
    assert list(export_dir.iterdir()) == []

    # A call log write failure refuses the write tool before its handler runs.
    log_path = data_dir / call_log.CALL_LOG_FILENAME
    if log_path.exists():
        log_path.unlink()
    log_path.mkdir()
    err = io.StringIO()
    srv = server.MCPServer(data_dir=data_dir)
    srv.errstream = err
    is_error, payload, _ = _call(srv, "export_review_copy",
                                 {"task_id": job_id}, 2)
    assert is_error is True
    assert payload["error"]["code"] == call_log.CALL_LOG_UNAVAILABLE_CODE
    assert payload["error"]["message"] == call_log.CALL_LOG_UNAVAILABLE_MESSAGE
    assert list(export_dir.iterdir()) == []
    assert len(calls) == 1
    assert err.getvalue() == call_log.CALL_LOG_STDERR_MESSAGE


def test_export_operation_is_write_tier_without_confirmation(env):
    spec = operations.operation_spec(operations.OPERATION_EXPORT_REVIEW_COPY)
    assert spec.permission is operations.Permission.WRITE
    assert book_bible_guard.model_allowed(
        operations.OPERATION_EXPORT_REVIEW_COPY, actor="model",
        requires_confirmation=False) is True
    assert operations.authorize_operation(
        operations.OPERATION_EXPORT_REVIEW_COPY, actor="model",
        source=operations.SOURCE_MCP).name == operations.OPERATION_EXPORT_REVIEW_COPY
    result = operations.export_review_copy(
        env["job_id"], env["data_dir"],
        export_dir=str(env["export_dir"]), source=operations.SOURCE_MCP)
    assert result["frozen"] is False
    assert result["count"] == len(result["files"]) > 0
    folder = env["export_dir"] / result["folder"]
    assert folder.is_dir()
    assert str(env["export_dir"]) not in json.dumps(result, ensure_ascii=False)


class _CollectingStream(io.TextIOBase):
    def __init__(self) -> None:
        self._parts: list[str] = []
        self._condition = threading.Condition()

    def write(self, text: str) -> int:
        with self._condition:
            self._parts.append(str(text))
            self._condition.notify_all()
        return len(text)

    def flush(self) -> None:
        pass

    def getvalue(self) -> str:
        with self._condition:
            return "".join(self._parts)

    def wait_for(self, predicate, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._condition:
            while not predicate("".join(self._parts)):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True


def test_slow_export_runs_in_worker_and_reader_stays_responsive(
        env, monkeypatch):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    started = threading.Event()
    release = threading.Event()
    worker_threads: list[int] = []

    def slow_export(job_id_arg, data_dir_arg, *, export_dir, source):
        worker_threads.append(threading.get_ident())
        started.set()
        assert release.wait(5)
        return {
            "job_id": job_id_arg, "folder": "fake-folder",
            "frozen": False, "count": 1,
            "files": [{"name": "review.txt", "size": 5}],
        }

    monkeypatch.setattr(operations, "export_review_copy", slow_export)
    output = _CollectingStream()
    errors = _CollectingStream()
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "_meta": _meta(), "name": "export_review_copy",
            "arguments": {"task_id": job_id}}},
        {"jsonrpc": "2.0", "id": 2, "method": "server/discover",
         "params": {"_meta": _meta()}},
    ]
    runner = threading.Thread(
        target=server.serve,
        kwargs={
            "instream": io.StringIO("".join(
                json.dumps(msg, ensure_ascii=False) + "\n"
                for msg in messages)),
            "outstream": output, "errstream": errors,
            "data_dir": data_dir,
        },
        daemon=True)
    runner.start()
    try:
        assert started.wait(5)
        # The reader answers another request while the export is still blocked.
        assert output.wait_for(lambda text: '"id":2' in text)
        assert release.is_set() is False
        assert runner.is_alive()
        assert '"id":1' not in output.getvalue()
    finally:
        release.set()
    runner.join(timeout=10)
    assert not runner.is_alive()
    responses = [json.loads(line) for line in output.getvalue().splitlines()
                 if line.strip()]
    by_id = {item["id"]: item for item in responses}
    assert set(by_id) == {1, 2}
    export_payload = json.loads(
        by_id[1]["result"]["content"][0]["text"])
    assert export_payload["folder"] == "fake-folder"
    assert worker_threads and worker_threads[0] != threading.get_ident()
    assert errors.getvalue() == ""


def test_eof_during_export_waits_and_leaves_complete_folder(env, monkeypatch):
    data_dir = env["data_dir"]
    export_dir = env["export_dir"]
    job_id = env["job_id"]
    real_export = operations.export_review_copy
    started = threading.Event()
    release = threading.Event()

    def gated_export(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return real_export(*args, **kwargs)

    monkeypatch.setattr(operations, "export_review_copy", gated_export)
    output = _CollectingStream()
    errors = _CollectingStream()
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "_meta": _meta(), "name": "export_review_copy",
        "arguments": {"task_id": job_id}}}
    runner = threading.Thread(
        target=server.serve,
        kwargs={
            "instream": io.StringIO(json.dumps(request, ensure_ascii=False) + "\n"),
            "outstream": output, "errstream": errors,
            "data_dir": data_dir,
        },
        daemon=True)
    runner.start()
    try:
        assert started.wait(5)
        # Input already reached EOF, yet the process waits for the export.
        time.sleep(0.05)
        assert runner.is_alive()
        assert list(export_dir.iterdir()) == []
    finally:
        release.set()
    runner.join(timeout=15)
    assert not runner.is_alive()
    responses = [json.loads(line) for line in output.getvalue().splitlines()
                 if line.strip()]
    assert len(responses) == 1
    result = responses[0]["result"]
    assert result["isError"] is False
    payload = json.loads(result["content"][0]["text"])
    folder = export_dir / payload["folder"]
    assert folder.is_dir()
    assert sorted(path.name for path in folder.iterdir()) == sorted(
        item["name"] for item in payload["files"])
    assert sorted(path.name for path in export_dir.iterdir()) == sorted(
        [payload["folder"]])
    assert errors.getvalue() == ""
    for marker in ("Hello world", "你好，世界"):
        assert marker not in errors.getvalue()


def test_service_records_read_and_export_calls_with_client_info(env):
    data_dir = env["data_dir"]
    job_id = env["job_id"]
    srv = server.MCPServer(data_dir=data_dir)
    is_error, projects, _ = _call(
        srv, "list_projects", {}, 1, client_name="Cursor", version="9.9")
    assert is_error is False and projects["count"] == 1
    is_error, exported, _ = _call(
        srv, "export_review_copy", {"task_id": job_id}, 2,
        client_name="Cursor", version="9.9")
    assert is_error is False and exported["frozen"] is False
    rows = call_log.read_calls(data_dir, limit=None)
    assert [row["tool"] for row in reversed(rows)] == [
        "list_projects", "export_review_copy"]
    assert all(row["client_name"] == "Cursor" and
               row["client_version"] == "9.9" for row in rows)
    export_row = next(row for row in rows
                      if row["tool"] == "export_review_copy")
    assert export_row["result_code"] == "ok"
    assert export_row["count"] == exported["count"]
    assert export_row["task_id"] == job_id
    raw_log = (data_dir / call_log.CALL_LOG_FILENAME).read_text(encoding="utf-8")
    for marker in ("Hello world", "你好，世界", "book.txt", str(env["tmp_path"])):
        assert marker not in raw_log


def test_export_real_stdio_closes_input_early_and_finishes_complete_folder(env):
    data_dir = env["data_dir"]
    export_dir = env["export_dir"]
    job_id = env["job_id"]
    state_file = data_dir / job_id / "state.json"
    state_before = state_file.read_bytes()
    request = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {
        "_meta": _meta(), "name": "export_review_copy",
        "arguments": {"task_id": job_id}}}
    proc = subprocess.run(
        [sys.executable, "-m", "folith.mcp"],
        input=json.dumps(request, ensure_ascii=False) + "\n",
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(ROOT), env=_cli_env(data_dir), timeout=30)
    assert proc.returncode == 0, proc.stderr
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    response = json.loads(lines[0])
    assert response["id"] == 7
    result = response["result"]
    assert result["isError"] is False
    payload = json.loads(result["content"][0]["text"])
    folder = export_dir / payload["folder"]
    assert folder.is_dir()
    assert sorted(path.name for path in folder.iterdir()) == sorted(
        item["name"] for item in payload["files"])
    assert sorted(path.name for path in export_dir.iterdir()) == [payload["folder"]]
    assert not any(path.name.startswith(".") for path in export_dir.iterdir())
    assert state_file.read_bytes() == state_before
    raw_log = (data_dir / call_log.CALL_LOG_FILENAME).read_text(encoding="utf-8")
    for marker in ("Hello world", "你好，世界", "book.txt", str(env["tmp_path"])):
        assert marker not in raw_log
        assert marker not in proc.stderr


def test_export_denies_unauthorized_task_without_creating_folder(env):
    data_dir = env["data_dir"]
    export_dir = env["export_dir"]
    hidden_project = project_model.save_project(
        data_dir, project_model.empty_project(
            project_model.new_project_id(), "隐藏项目"))
    hidden_job = "hidden-export-job"
    hidden_state = _task_state(hidden_project["project_id"])
    job_repository.save_job_state_atomic(
        hidden_job, hidden_state, output_dir=data_dir)
    core.save_source(hidden_job, b"Secret source.\n")
    srv = server.MCPServer(data_dir=data_dir)
    is_error, payload, raw = _call(srv, "export_review_copy",
                                   {"task_id": hidden_job})
    assert is_error is True
    assert payload["error"]["code"] == access.ERROR_TASK
    rendered = json.dumps(raw, ensure_ascii=False)
    assert hidden_job not in rendered
    assert "隐藏项目" not in rendered
    assert list(export_dir.iterdir()) == []


def test_export_rejects_folder_overlapping_data_directory(env, tmp_path):
    data_dir = env["data_dir"]
    project_id = env["project"]["project_id"]
    job_id = env["job_id"]
    before_top = sorted(path.name for path in tmp_path.iterdir())
    srv = server.MCPServer(data_dir=data_dir)
    access_path = data_dir / access.ACCESS_FILENAME
    for bad in (data_dir, data_dir / "nested", tmp_path):
        access_path.write_text(json.dumps({
            "enabled": True,
            "project_ids": [project_id],
            "allow_suggestions": False,
            "export_dir": str(bad),
        }, ensure_ascii=False), encoding="utf-8")
        is_error, payload, raw = _call(srv, "export_review_copy",
                                       {"task_id": job_id})
        assert is_error is True, bad
        assert payload["error"]["code"] == "export_not_ready"
        assert "数据目录" in payload["error"]["message"]
        rendered = json.dumps(raw, ensure_ascii=False)
        assert str(tmp_path) not in rendered
    assert sorted(path.name for path in tmp_path.iterdir()) == before_top
    assert not (data_dir / "nested").exists()

    with pytest.raises(cli_run.CliCommandError) as direct:
        operations.export_review_copy(
            job_id, data_dir, export_dir=str(data_dir),
            source=operations.SOURCE_MCP)
    assert direct.value.code == "export_not_ready"
    assert "数据目录" in str(direct.value)


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask/chmod semantics")
def test_export_folder_mode_is_fixed_and_leaves_umask_alone(env, monkeypatch):
    previous = os.umask(0o027)
    real_umask = os.umask
    monkeypatch.setattr(os, "umask", lambda mask: pytest.fail("umask is process-wide"))
    try:
        is_error, payload, _ = _call(
            server.MCPServer(data_dir=env["data_dir"]),
            "export_review_copy", {"task_id": env["job_id"]})
        assert is_error is False, payload
        folder = env["export_dir"] / payload["folder"]
        assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    finally:
        real_umask(previous)
