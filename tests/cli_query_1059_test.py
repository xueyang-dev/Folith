"""#1059: jobs search/sort/limit, watch change stream and redacted runtime logs."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for entry in (str(ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import core  # noqa: E402
from cli_contract_test import _assert_matches_schema  # noqa: E402
from folith.cli.schema import COMMANDS  # noqa: E402
from folith.storage import job_repository  # noqa: E402
from scripts import d0_fake_llm_server  # noqa: E402

STAMP_NEW = "2026-12-16T00:00:00+00:00"
STAMP_OLD = "2026-12-14T00:00:00+00:00"
SECRET = "sk-" + "SECRET-LOG-KEY-123456"
SOURCE_TEXT = "CONFIDENTIAL SOURCE SENTENCE 777"
TARGET_TEXT = "保密译文目标 888"


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old
    if hasattr(core, "reset_tm_dir_cache"):
        core.reset_tm_dir_cache()


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    return env


def _run_cli(args: list[str], data_dir: Path, timeout: float = 60.0
             ) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args], cwd=str(ROOT),
        env=_env(data_dir), capture_output=True, text=True, encoding="utf-8",
        timeout=timeout, check=False)


def _popen_cli(args: list[str], data_dir: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "folith.cli", *args], cwd=str(ROOT),
        env=_env(data_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8")


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (result.stdout, result.stderr)
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


def _seed_job(data_dir: Path, job_id: str, *, filename: str, project_id: str,
              updated_at: str = STAMP_NEW, completed: bool = True,
              failed: bool = False) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(filename)
    state.update({
        "project_id": project_id, "target_lang": "English",
        "created_at": updated_at, "updated_at": updated_at,
        "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        "p1_done": completed, "p2_done": completed,
        "report_enabled": False, "delivery_status": "draft",
        "delivery_config": core.default_delivery_config(),
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    if failed:
        (data_dir / job_id / "runtime_state.json").write_text(json.dumps({
            "status": "failed", "phase": "failed",
            "error": {"type": "RuntimeError", "message": "boom"},
            "worker": {"owner_pid": None, "worker_id": None},
        }), encoding="utf-8")
    elif completed:
        (data_dir / job_id / "runtime_state.json").write_text(json.dumps({
            "status": "completed", "phase": "completed",
            "worker": {"owner_pid": None, "worker_id": None},
        }), encoding="utf-8")


@contextmanager
def _gateway(tmp_path: Path, *, delay: float = 0.4):
    log_path = tmp_path / "gateway.jsonl"
    server = d0_fake_llm_server.serve(0, str(log_path), delay)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", log_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _write_provider(data_dir: Path, url: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "自定义中转站", "model": "stub-model",
        "api_key": "stub-key", "base_url": url,
        "connections": [{
            "id": "stub-conn", "name": "stub", "provider": "自定义中转站",
            "model": "stub-model", "api_key": "stub-key", "base_url": url,
        }],
        "connection_roles": {"translation": "stub-conn"},
    }, ensure_ascii=False), encoding="utf-8")


def _seed_translation_job(data_dir: Path, job_id: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(f"{job_id}.txt")
    state.update({
        "target_lang": "简体中文", "auto_term": False, "use_tm": False,
        "enable_understanding": False, "enable_review": False,
        "enable_annotate": False, "report_enabled": False,
        "strict_terminology_governance": False, "knowledge_feedback": False,
        "style_rules": "", "segmentation_mode": "sentence",
        "translation_concurrency": 1, "batch_profile": "保守",
        "enable_source_cleanup": False,
        "delivery_config": core.default_delivery_config(),
    })
    paragraphs = [
        f"Unique sentence number {i} " + (
            "discusses ecological restoration and monitoring in detail. " * 8)
        for i in range(8)
    ]
    core.save_job_state(job_id, state)
    core.save_source(job_id, ("\n\n".join(paragraphs) + "\n").encode("utf-8"))


def _runtime(data_dir: Path, job_id: str) -> dict:
    try:
        return json.loads((data_dir / job_id / "runtime_state.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _wait_until(predicate, timeout: float = 60.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _tree_hash(root: Path) -> dict[str, str]:
    return {path.relative_to(root).as_posix(): (
        "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(root.rglob("*"))}


# ---------------------------------------------------------------------------
# jobs search / sort / limit
# ---------------------------------------------------------------------------

def test_jobs_combines_filters_search_sort_and_limit(tmp_path):
    data_dir = tmp_path / "data"
    _seed_job(data_dir, "job-a", filename="Shared Title.docx",
              project_id="project-a", updated_at=STAMP_NEW, completed=True)
    _seed_job(data_dir, "job-b", filename="Shared Title.docx",
              project_id="project-b", updated_at=STAMP_NEW, completed=False,
              failed=True)
    _seed_job(data_dir, "job-c", filename="Another Book.epub",
              project_id="project-a", updated_at=STAMP_OLD, completed=True)

    all_jobs = _json(_run_cli([
        "jobs", "--json", "--data-dir", str(data_dir)], data_dir))
    _assert_matches_schema(all_jobs, COMMANDS["jobs"]["result_schema"], path="$.jobs")
    assert all_jobs["count"] == 3 and all_jobs["total"] == 3

    watched = _json(_run_cli([
        "watch", "job-a", "--json", "--data-dir", str(data_dir)], data_dir))
    _assert_matches_schema(watched, COMMANDS["watch"]["result_schema"], path="$.watch")
    assert watched["status"] == "completed" and watched["reached"] == "done"

    by_name = _json(_run_cli([
        "jobs", "--search", "shared", "--json", "--data-dir", str(data_dir)],
        data_dir))
    assert {row["job_id"] for row in by_name["jobs"]} == {"job-a", "job-b"}
    by_id = _json(_run_cli([
        "jobs", "--query", "JOB-C", "--json", "--data-dir", str(data_dir)],
        data_dir))
    assert [row["job_id"] for row in by_id["jobs"]] == ["job-c"]

    combined = _json(_run_cli([
        "jobs", "--project", "project-a", "--status", "completed",
        "--search", "shared", "--sort", "job_id", "--order", "asc",
        "--json", "--data-dir", str(data_dir)], data_dir))
    assert [row["job_id"] for row in combined["jobs"]] == ["job-a"]

    limited = _json(_run_cli([
        "jobs", "--project", "project-a", "--sort", "updated", "--order", "desc",
        "--limit", "1", "--json", "--data-dir", str(data_dir)], data_dir))
    assert limited["count"] == 1 and limited["total"] == 2
    assert [row["job_id"] for row in limited["jobs"]] == ["job-a"]
    oldest = _json(_run_cli([
        "jobs", "--project", "project-a", "--sort", "updated", "--order", "asc",
        "--limit", "1", "--json", "--data-dir", str(data_dir)], data_dir))
    assert [row["job_id"] for row in oldest["jobs"]] == ["job-c"]

    empty = _run_cli([
        "jobs", "--search", "no-such-title", "--json",
        "--data-dir", str(data_dir)], data_dir)
    assert empty.returncode == 0
    empty_payload = _json(empty)
    assert empty_payload["count"] == 0 and empty_payload["total"] == 0
    assert empty_payload["jobs"] == []
    empty_human = _run_cli([
        "jobs", "--search", "no-such-title", "--data-dir", str(data_dir)], data_dir)
    assert empty_human.returncode == 0 and "任务数：0" in empty_human.stdout

    bad_limit = _run_cli([
        "jobs", "--limit", "-1", "--json", "--data-dir", str(data_dir)], data_dir)
    assert bad_limit.returncode == 2
    assert _json(bad_limit)["error"]["code"] == "invalid_arguments"


# ---------------------------------------------------------------------------
# watch
# ---------------------------------------------------------------------------

def test_watch_dedupes_changes_and_reports_terminal_state(monkeypatch, tmp_path):
    from folith.application import cli_query

    data_dir = tmp_path / "data"
    _seed_job(data_dir, "watch-job", filename="watch.docx", project_id="p")
    snapshots = [
        {"job_id": "watch-job", "status": "running", "status_label": "正在运行",
         "stage": "翻译", "progress": {"done": 0, "total": 4, "percent": 0},
         "active": True, "blocking_count": 0, "can_deliver": False,
         "next_action": "gui:watch-job/workbench", "error": ""},
        {"job_id": "watch-job", "status": "running", "status_label": "正在运行",
         "stage": "翻译", "progress": {"done": 0, "total": 4, "percent": 0},
         "active": True, "blocking_count": 0, "can_deliver": False,
         "next_action": "gui:watch-job/workbench", "error": ""},
        {"job_id": "watch-job", "status": "running", "status_label": "正在运行",
         "stage": "翻译", "progress": {"done": 2, "total": 4, "percent": 50},
         "active": True, "blocking_count": 0, "can_deliver": False,
         "next_action": "gui:watch-job/workbench", "error": ""},
        {"job_id": "watch-job", "status": "completed", "status_label": "已完成",
         "stage": "done", "progress": {"done": 4, "total": 4, "percent": 100},
         "active": False, "blocking_count": 0, "can_deliver": True,
         "next_action": "gui:watch-job/delivery", "error": ""},
    ]
    seen = {"index": 0}

    def fake_status(job_id, resolved):
        index = min(seen["index"], len(snapshots) - 1)
        seen["index"] += 1
        return dict(snapshots[index])

    rows: list[dict] = []
    monkeypatch.setattr(cli_query, "job_status_view", fake_status)
    monkeypatch.setattr(cli_query, "worker_alive", lambda job_id: False)
    monkeypatch.setattr(cli_query.time, "sleep", lambda seconds: None)
    result = cli_query.watch_job(
        "watch-job", data_dir, until="any", interval=0.01, timeout=1.0,
        on_change=rows.append)
    assert [row["progress"]["done"] for row in rows] == [0, 2, 4]
    assert [row["status"] for row in rows] == ["running", "running", "completed"]
    assert all(not row["terminal"] for row in rows[:-1])
    assert rows[-1]["terminal"] is True and rows[-1]["reached"] == "done"
    assert result["status"] == "completed" and result["reached"] == "done"


def test_watch_timeout_does_not_stop_the_job(monkeypatch, tmp_path):
    from folith.application import cli_query

    data_dir = tmp_path / "data"
    _seed_job(data_dir, "running-job", filename="running.docx", project_id="p",
              completed=False)
    (data_dir / "running-job" / "runtime_state.json").write_text(json.dumps({
        "status": "running", "phase": "running",
        "worker": {"owner_pid": None, "worker_id": "w"},
    }), encoding="utf-8")
    before = _tree_hash(data_dir)
    monkeypatch.setattr(cli_query, "job_status_view", lambda job_id, resolved: {
        "job_id": job_id, "status": "running", "status_label": "正在运行",
        "stage": "翻译", "progress": {"done": 1, "total": 4, "percent": 25},
        "active": True, "blocking_count": 0, "can_deliver": False,
        "next_action": "gui:running-job/workbench", "error": "",
    })
    monkeypatch.setattr(cli_query, "worker_alive", lambda job_id: True)
    from folith.application.cli_run import CliCommandError

    with pytest.raises(CliCommandError) as caught:
        cli_query.watch_job("running-job", data_dir, timeout=0.0, interval=0.01)
    assert caught.value.code == "interrupted"
    assert caught.value.exit_code == 4
    assert "未被停止" in str(caught.value)
    assert _runtime(data_dir, "running-job").get("status") == "running"
    # Observation is read-only: it never changes the task state.
    assert _tree_hash(data_dir) == before


def test_watch_streams_running_to_terminal_from_another_terminal(tmp_path):
    data_dir = tmp_path / "data"
    with _gateway(tmp_path, delay=0.5) as (url, _log_path):
        _write_provider(data_dir, url)
        _seed_translation_job(data_dir, "watch-live")
        worker = _popen_cli([
            "resume", "watch-live", "--json", "--data-dir", str(data_dir)], data_dir)
        try:
            assert _wait_until(
                lambda: _runtime(data_dir, "watch-live").get("status") == "running",
                timeout=30.0), "worker did not start"
            watched = _run_cli([
                "watch", "watch-live", "--jsonl", "--interval", "0.1",
                "--timeout", "60", "--data-dir", str(data_dir)], data_dir, timeout=90)
            assert watched.returncode == 0, (watched.stdout, watched.stderr)
            rows = [json.loads(line) for line in watched.stdout.splitlines()
                    if line.strip()]
            assert rows, "watch produced no rows"
            assert all(row["schema_version"] == 1 and row["command"] == "watch"
                       for row in rows)
            def _row_signature(row: dict) -> str:
                return json.dumps({
                    key: value for key, value in row.items()
                    if key not in {"schema_version", "command", "job_id"}
                }, sort_keys=True, ensure_ascii=False)

            signatures = [_row_signature(row) for row in rows]
            assert all(a != b for a, b in zip(signatures, signatures[1:])), (
                "watch repeated an unchanged snapshot", rows)
            assert rows[-1]["status"] == "completed"
            assert rows[-1]["terminal"] is True and rows[-1]["reached"] == "done"
            stdout, stderr = worker.communicate(timeout=60)
            assert worker.returncode == 0, (stdout, stderr)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=10)


def test_watch_exit_does_not_stop_the_translation(tmp_path):
    data_dir = tmp_path / "data"
    with _gateway(tmp_path, delay=1.5) as (url, _log_path):
        _write_provider(data_dir, url)
        _seed_translation_job(data_dir, "watch-timeout")
        worker = _popen_cli([
            "resume", "watch-timeout", "--json", "--data-dir", str(data_dir)], data_dir)
        try:
            assert _wait_until(
                lambda: _runtime(data_dir, "watch-timeout").get("status") == "running",
                timeout=30.0), "worker did not start"
            watched = _run_cli([
                "watch", "watch-timeout", "--interval", "0.1", "--timeout", "0.1",
                "--json", "--data-dir", str(data_dir)], data_dir, timeout=60)
            assert watched.returncode == 4, (watched.stdout, watched.stderr)
            error = _json(watched)["error"]
            assert error["code"] == "interrupted"
            assert "未被停止" in error["message"]
            assert worker.poll() is None, "leaving watch stopped the worker process"
            status = _runtime(data_dir, "watch-timeout").get("status")
            assert status in {"running", "waiting_external", "starting", "stalled"}
            waited = _run_cli([
                "wait", "watch-timeout", "--timeout", "60", "--json",
                "--data-dir", str(data_dir)], data_dir, timeout=90)
            assert waited.returncode == 0, (waited.stdout, waited.stderr)
            assert _json(waited)["status"] == "completed"
            stdout, stderr = worker.communicate(timeout=60)
            assert worker.returncode == 0, (stdout, stderr)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=10)


# ---------------------------------------------------------------------------
# logs --tail
# ---------------------------------------------------------------------------

def test_logs_tail_redacts_secrets_source_target_and_missing_log(tmp_path):
    data_dir = tmp_path / "data"
    _seed_job(data_dir, "log-job", filename="log.docx", project_id="p")
    state_path = data_dir / "log-job" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update({
        "paras": [SOURCE_TEXT],
        "pairs": [{"source": SOURCE_TEXT, "target": TARGET_TEXT}],
        "operation_log": [{"operation": "propose", "note": "AUDIT-ONLY-MARKER"}],
    })
    job_repository.save_job_state_atomic("log-job", state, output_dir=data_dir)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "OpenAI", "model": "gpt-5", "api_key": SECRET,
        "base_url": "http://127.0.0.1:9/v1",
    }), encoding="utf-8")
    log_path = data_dir / "log-job" / "runtime_technical.log"
    home_path = "/" + "Users" + "/example"
    log_path.write_text("\n".join([
        "[t1] worker started pid=123",
        f"[t2] Error: bad key {SECRET} at {home_path}/secret/file.py",
        f"[t3] warning: source {SOURCE_TEXT}",
        f"[t4] warning: target {TARGET_TEXT}",
        "[t5] last line normal",
    ]) + "\n", encoding="utf-8")

    result = _run_cli([
        "logs", "log-job", "--tail", "3", "--json", "--data-dir", str(data_dir)],
        data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    _assert_matches_schema(payload, COMMANDS["logs"]["result_schema"], path="$.logs")
    assert payload["available"] is True
    assert payload["total"] == 5 and payload["count"] == 3
    assert payload["truncated"] is True
    assert [entry["line"] for entry in payload["entries"]] == [3, 4, 5]
    rendered = "\n".join(entry["text"] for entry in payload["entries"])
    assert "last line normal" in rendered
    for forbidden in (SECRET, SOURCE_TEXT, TARGET_TEXT, home_path, "AUDIT-ONLY-MARKER"):
        assert forbidden not in rendered
        assert forbidden not in result.stdout
    assert "<source>" in rendered and "<target>" in rendered

    full = _run_cli([
        "logs", "log-job", "--tail", "5", "--data-dir", str(data_dir)], data_dir)
    assert full.returncode == 0
    assert "运行日志：" in full.stdout and "last line normal" in full.stdout
    for forbidden in (SECRET, SOURCE_TEXT, TARGET_TEXT):
        assert forbidden not in full.stdout

    zero = _json(_run_cli([
        "logs", "log-job", "--tail", "0", "--json", "--data-dir", str(data_dir)],
        data_dir))
    assert zero["available"] is True and zero["count"] == 0
    assert zero["entries"] == []

    bad = _run_cli([
        "logs", "log-job", "--tail", "-2", "--json", "--data-dir", str(data_dir)],
        data_dir)
    assert bad.returncode == 2
    assert _json(bad)["error"]["code"] == "invalid_arguments"

    missing = _run_cli([
        "logs", "missing-job", "--json", "--data-dir", str(data_dir)], data_dir)
    assert missing.returncode == 2
    assert _json(missing)["error"]["code"] == "job_not_found"

    _seed_job(data_dir, "no-log-job", filename="nolog.docx", project_id="p")
    missing_log = _run_cli([
        "logs", "no-log-job", "--json", "--data-dir", str(data_dir)], data_dir)
    assert missing_log.returncode == 0, (missing_log.stdout, missing_log.stderr)
    missing_payload = _json(missing_log)
    assert missing_payload["available"] is False
    assert missing_payload["count"] == 0 and missing_payload["entries"] == []
    assert "没有运行日志" in missing_payload["message"]
    missing_human = _run_cli([
        "logs", "no-log-job", "--data-dir", str(data_dir)], data_dir)
    assert missing_human.returncode == 0
    assert "没有运行日志" in missing_human.stdout
