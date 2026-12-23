"""OC-410 / D5: batch execution, resume, retry, status and batch-level caps.

All tests use temporary data directories, a local deterministic endpoint and
synthetic text; real data, credentials and providers are never touched.
"""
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
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.application.task_setup import STRATEGY_PRESETS, batch_params  # noqa: E402
from folith.storage import job_repository  # noqa: E402
from scripts import d0_fake_llm_server  # noqa: E402

KEY = "stub-key"
PROVIDER = "OpenAI"
MODEL = "gpt-5"


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env["FOLITH_OUTPUT_DIR"] = str(data_dir)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    env["CI"] = "1"
    env.pop("FOLITH_CLI_BACKGROUND", None)
    return env


def _run_cli(args: list[str], data_dir: Path, *,
             timeout: float = 180.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args], cwd=str(ROOT),
        env=_env(data_dir), capture_output=True, text=True, encoding="utf-8",
        timeout=timeout, check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (result.stdout, result.stderr)
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


def _write_provider(data_dir: Path, url: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": PROVIDER, "model": MODEL, "api_key": KEY,
        "base_url": url,
        "connections": [{
            "id": "stub-conn", "name": "stub", "provider": PROVIDER,
            "model": MODEL, "api_key": KEY, "base_url": url,
        }],
        "connection_roles": {"translation": "stub-conn"},
    }, ensure_ascii=False), encoding="utf-8")


@contextmanager
def _gateway(tmp_path: Path, *, delay: float = 0.0):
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


def _requests(log_path: Path) -> list[dict]:
    try:
        text = log_path.read_text(encoding="utf-8")
    except OSError:
        return []
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _request_count(log_path: Path, marker: str = "") -> int:
    rows = _requests(log_path)
    if not marker:
        return len(rows)
    return sum(1 for row in rows
               if marker in str(row.get("user_prompt_excerpt") or ""))


def _read_state(data_dir: Path, job_id: str) -> dict:
    return json.loads(
        (data_dir / job_id / "state.json").read_text(encoding="utf-8"))


def _items_by_name(payload: dict) -> dict[str, dict]:
    return {str(item.get("name") or ""): item for item in payload["items"]}


def _file_hashes(paths: list[Path]) -> dict[str, str]:
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in paths if path.exists()
    }


def _tree_hashes(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            result[relative + "/"] = "dir"
        else:
            result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _write(path: Path, content: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8", newline="\n")
    return path


def _batch_record(data_dir: Path, batch_id: str) -> dict:
    return json.loads(
        (data_dir / "batches" / f"{batch_id}.json").read_text(encoding="utf-8"))


def _seed_review_paused_job(data_dir: Path, book: Path) -> str:
    data = book.read_bytes()
    job_id = core.resolve_task_id(data, project_id=None, target_lang="English")
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(book.name)
    config = dict(STRATEGY_PRESETS["学术增强"])
    batch_size, max_chars = batch_params(config)
    config = dict(config, batch_size=batch_size, max_batch_chars=max_chars)
    state.update({
        "target_lang": "English",
        "project_id": None,
        "source_lang": "English",
        "enable_review": True,
        "review_mode": "always",
        "translation_core_review_required": True,
        "paras": ["First review sentence.", "Second review sentence."],
        "pairs": [
            {"source": "First review sentence.", "target": "这是第一句译文。"},
            {"source": "Second review sentence.", "target": "这是第二句译文。"},
        ],
        "p1_done": True,
        "p2_done": True,
        "profile_done": True,
        "understanding_done": True,
        "auto_terms": {},
        "pipeline_config": config,
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    core.save_source(job_id, data)
    (data_dir / job_id / "runtime_state.json").write_text(json.dumps({
        "status": "paused", "phase": "paused", "phase_label": "等待继续",
        "pause_requested": False,
        "worker": {"owner_pid": None, "worker_id": None},
    }, ensure_ascii=False), encoding="utf-8")
    return job_id


def test_batch_run_mixed_books_exports_and_partial_failure(tmp_path):
    data_dir = tmp_path / "data"
    marker = _write(data_dir / "keep.txt", "pre-existing marker\n")
    books = tmp_path / "混排 书稿"
    _write(books / "normal.txt", "Normal unique first sentence. Normal unique second sentence.\n")
    _write(books / "same.txt", "Same name text unique content.\n")
    _write(books / "same.md", "Same name markdown unique content.\n")
    _write(books / "dup1.txt", "Duplicate identical content sentence.\n")
    _write(books / "dup2.txt", "Duplicate identical content sentence.\n")
    _write(books / "broken.docx", b"not a docx zip")
    _write(books / "done.txt", "Done unique final sentence.\n")
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        done_run = _run_cli([
            "run", str(books / "done.txt"), "--target", "English",
            "--preset", "fast", "--connection", "stub", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert done_run.returncode == 0, (done_run.stdout, done_run.stderr)
        done_job = _json(done_run)["job_id"]
        done_calls_before = _read_state(data_dir, done_job)["llm_usage"]["calls"]
        done_requests_before = _request_count(log_path, "Done unique final sentence.")
        source_paths = sorted(path for path in books.rglob("*") if path.is_file())
        before_files = _file_hashes(source_paths + [
            marker, data_dir / "provider_config.json"])

        output_root = tmp_path / "batch out"
        result = _run_cli([
            "batch", "run", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--output", str(output_root), "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert result.returncode == 6, (result.stdout, result.stderr)
        payload = _json(result)
        assert payload["schema_version"] == 1
        assert payload["command"] == "batch" and payload["action"] == "run"
        assert payload["status"] == "partial" and payload["exit_code"] == 6
        assert payload["counts"] == {
            "total": 7, "completed": 6, "failed": 1, "needs_human": 0,
            "pending": 0, "running": 0, "bad": 1,
        }
        assert payload["used"]["calls"] > 0
        assert payload["cap_reached"] == {"calls": False, "tokens": False}
        batch_id = payload["batch_id"]
        assert (data_dir / "batches" / f"{batch_id}.json").is_file()
        record = _batch_record(data_dir, batch_id)
        assert record["batch_id"] == batch_id
        assert record["status"] == "partial"
        assert record["counts"]["failed"] == 1

        items = _items_by_name(payload)
        assert items["broken.docx"]["status"] == "failed"
        assert items["broken.docx"]["error"]["code"] == "invalid_source"
        assert items["broken.docx"]["output_dir"] is None
        assert items["normal.txt"]["status"] == "completed"
        assert items["normal.txt"]["exported_files"]
        assert Path(items["normal.txt"]["export_output_dir"]).is_dir()

        same_dirs = sorted(Path(items[name]["output_subdir"]).name
                           for name in ("same.txt", "same.md"))
        assert same_dirs == ["same", "same-2"]
        assert items["same.txt"]["status"] == items["same.md"]["status"] == "completed"
        assert items["dup1.txt"]["job_id"] == items["dup2.txt"]["job_id"]
        assert items["dup1.txt"]["status"] == items["dup2.txt"]["status"] == "completed"
        assert items["dup1.txt"]["output_dir"] != items["dup2.txt"]["output_dir"]
        assert items["done.txt"]["status"] == "completed"
        assert items["done.txt"]["job_id"] == done_job
        assert Path(items["done.txt"]["export_output_dir"]).is_dir()
        assert _read_state(data_dir, done_job)["llm_usage"]["calls"] == done_calls_before
        assert _request_count(log_path, "Done unique final sentence.") == done_requests_before
        assert _file_hashes(source_paths + [
            marker, data_dir / "provider_config.json"]) == before_files

        # batch status is read-only and carries the same execution result.
        tree_before_status = _tree_hashes(data_dir)
        status_result = _run_cli([
            "batch", "status", batch_id, "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert status_result.returncode == 0, (status_result.stdout, status_result.stderr)
        status_payload = _json(status_result)
        assert status_payload["action"] == "status"
        assert status_payload["batch_id"] == batch_id
        assert status_payload["counts"] == payload["counts"]
        assert status_payload["status"] == "partial"
        assert "missing_review_segments" in status_payload
        assert "review_hint" in status_payload
        human_status = _run_cli([
            "batch", "status", batch_id, "--data-dir", str(data_dir)], data_dir)
        assert human_status.returncode == 0, (human_status.stdout, human_status.stderr)
        assert "批次：" in human_status.stdout
        assert "部分失败" in human_status.stdout
        assert "broken.docx" in human_status.stdout
        assert _tree_hashes(data_dir) == tree_before_status

        missing = _run_cli([
            "batch", "status", "no-such-batch", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert missing.returncode == 2
        assert _json(missing)["error"]["code"] == "batch_not_found"
        assert _tree_hashes(data_dir) == tree_before_status

        corrupt_path = data_dir / "batches" / "corrupt-batch.json"
        corrupt_path.write_text("{not json", encoding="utf-8")
        corrupt_before = hashlib.sha256(corrupt_path.read_bytes()).hexdigest()
        corrupt = _run_cli([
            "batch", "status", "corrupt-batch", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert corrupt.returncode == 2
        assert _json(corrupt)["error"]["code"] == "batch_corrupt"
        assert hashlib.sha256(corrupt_path.read_bytes()).hexdigest() == corrupt_before


def test_batch_retry_only_retries_failed_books(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "good_a.txt", "Good alpha unique sentence.\n")
    _write(books / "good_b.txt", "Good beta unique sentence.\n")
    output_root = tmp_path / "out"
    _write(output_root / "good_b", b"occupied")
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        failed = _run_cli([
            "batch", "run", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--output", str(output_root), "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert failed.returncode == 6, (failed.stdout, failed.stderr)
        first = _json(failed)
        assert first["counts"]["completed"] == 1 and first["counts"]["failed"] == 1
        items = _items_by_name(first)
        assert items["good_a.txt"]["status"] == "completed"
        assert items["good_b.txt"]["status"] == "failed"
        assert items["good_b.txt"]["error"]["code"] == "export_not_ready"
        good_a_job = items["good_a.txt"]["job_id"]
        good_b_job = items["good_b.txt"]["job_id"]
        good_a_calls = _read_state(data_dir, good_a_job)["llm_usage"]["calls"]
        good_b_calls = _read_state(data_dir, good_b_job)["llm_usage"]["calls"]
        requests_before = _request_count(log_path)
        batch_id = first["batch_id"]

        (output_root / "good_b").unlink()
        retried = _run_cli([
            "batch", "retry", batch_id, "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert retried.returncode == 0, (retried.stdout, retried.stderr)
        second = _json(retried)
        assert second["action"] == "retry"
        assert second["counts"]["completed"] == 2
        assert second["counts"]["failed"] == 0
        after = _items_by_name(second)
        assert after["good_a.txt"]["attempts"] == 1
        assert after["good_b.txt"]["status"] == "completed"
        assert after["good_b.txt"]["attempts"] == 2
        assert Path(after["good_b.txt"]["export_output_dir"]).is_dir()
        assert _request_count(log_path) == requests_before
        assert _read_state(data_dir, good_a_job)["llm_usage"]["calls"] == good_a_calls
        assert _read_state(data_dir, good_b_job)["llm_usage"]["calls"] == good_b_calls


def test_batch_resume_after_kill_skips_completed_and_keeps_files(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "first.txt", "First book unique sentence.\n")
    _write(books / "second.txt", "\n".join(
        f"Second book unique sentence number {index}." for index in range(12)) + "\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path, delay=0.35) as (url, log_path):
        _write_provider(data_dir, url)
        source_hashes = _file_hashes(sorted(path for path in books.rglob("*")
                                            if path.is_file()))
        proc = subprocess.Popen(
            [sys.executable, "-m", "folith.cli", "batch", "run", str(books),
             "--target", "English", "--preset", "fast", "--connection", "stub",
             "--output", str(output_root), "--json", "--data-dir", str(data_dir)],
            cwd=str(ROOT), env=_env(data_dir), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8")
        record: dict | None = None
        batch_id = ""
        deadline = time.monotonic() + 90.0
        try:
            while time.monotonic() < deadline:
                files = sorted((data_dir / "batches").glob("*.json"))
                if files:
                    try:
                        from folith.storage.atomic_file import read_shared_text
                        current = json.loads(read_shared_text(files[0]))
                    except (OSError, ValueError):
                        current = None
                    if isinstance(current, dict):
                        statuses = [str(item.get("status") or "")
                                    for item in current.get("items") or []]
                        if "completed" in statuses and "running" in statuses:
                            record = current
                            batch_id = str(current["batch_id"])
                            break
                if proc.poll() is not None:
                    break
                time.sleep(0.02)
            assert record is not None, "batch never reached mixed completed/running state"
            proc.kill()
            proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=30)
        first_done = next(item for item in record["items"]
                          if item["status"] == "completed")
        second_running = next(item for item in record["items"]
                              if item["status"] == "running")
        assert first_done["name"] == "first.txt"
        assert second_running["name"] == "second.txt"
        first_job = first_done["job_id"]
        first_calls = _read_state(data_dir, first_job)["llm_usage"]["calls"]
        first_marker_requests = _request_count(log_path, "First book unique sentence.")
        exported_dir = Path(first_done["export_output_dir"])
        first_export_hashes = _file_hashes(
            sorted(path for path in exported_dir.rglob("*") if path.is_file()))
        assert first_export_hashes

        resumed = _run_cli([
            "batch", "resume", batch_id, "--json",
            "--data-dir", str(data_dir)], data_dir, timeout=240.0)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        payload = _json(resumed)
        assert payload["action"] == "resume"
        assert payload["counts"]["completed"] == 2
        assert payload["counts"]["failed"] == 0
        items = _items_by_name(payload)
        assert items["first.txt"]["attempts"] == 1
        assert items["first.txt"]["status"] == "completed"
        assert _read_state(data_dir, first_job)["llm_usage"]["calls"] == first_calls
        assert _request_count(log_path, "First book unique sentence.") == first_marker_requests
        assert _file_hashes(
            sorted(path for path in exported_dir.rglob("*") if path.is_file())
        ) == first_export_hashes
        assert _file_hashes(sorted(path for path in books.rglob("*")
                                   if path.is_file())) == source_hashes
        assert items["second.txt"]["status"] == "completed"
        second_state = _read_state(data_dir, items["second.txt"]["job_id"])
        pairs = second_state.get("pairs") or []
        assert pairs and all(str(pair.get("target") or "") for pair in pairs)


def test_batch_cap_stops_new_books_and_resume_continues(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "cap_a.txt", "Batch cap alpha unique sentence.\n")
    _write(books / "cap_b.txt", "Batch cap beta unique sentence.\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        capped = _run_cli([
            "batch", "run", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--batch-max-calls", "1", "--output", str(output_root),
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert capped.returncode == 3, (capped.stdout, capped.stderr)
        payload = _json(capped)
        assert payload["status"] == "cap_reached"
        assert payload["stop_reason"] == "batch_cap_reached"
        assert payload["batch_caps"] == {"max_calls": 1, "max_tokens": None}
        assert payload["used"]["calls"] >= 1
        assert payload["cap_reached"]["calls"] is True
        assert payload["counts"]["completed"] == 1
        assert payload["counts"]["pending"] == 1
        items = _items_by_name(payload)
        assert items["cap_a.txt"]["status"] == "completed"
        assert items["cap_b.txt"]["status"] == "pending"
        assert items["cap_b.txt"]["deferred_reason"] == "batch_cap_reached"
        assert _request_count(log_path, "Batch cap beta unique sentence.") == 0
        batch_id = payload["batch_id"]

        resumed = _run_cli([
            "batch", "resume", batch_id, "--batch-max-calls", "100",
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        second = _json(resumed)
        assert second["action"] == "resume"
        assert second["status"] == "completed"
        assert second["batch_caps"]["max_calls"] == 100
        assert second["counts"]["completed"] == 2
        assert second["counts"]["pending"] == 0
        after = _items_by_name(second)
        assert after["cap_a.txt"]["attempts"] == 1
        assert after["cap_b.txt"]["status"] == "completed"
        assert _request_count(log_path, "Batch cap beta unique sentence.") > 0


def test_batch_review_cap_status_fields_and_resume_uses_existing_gate(
        tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        book = _write(tmp_path / "review.txt",
                      "First review sentence.\nSecond review sentence.\n")
        monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
        job_id = _seed_review_paused_job(data_dir, book)
        capped = _run_cli([
            "batch", "run", str(book), "--target", "English",
            "--preset", "precise", "--connection", "stub",
            "--max-calls", "1", "--output", str(output_root),
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert capped.returncode == 3, (capped.stdout, capped.stderr)
        payload = _json(capped)
        item = payload["items"][0]
        assert item["job_id"] == job_id
        assert item["status"] == "needs_human"
        assert item["error"]["code"] == "usage_cap_reached"
        assert item["missing_review_segments"] == 2
        assert "下一步是审校" in item["review_hint"]
        assert payload["missing_review_segments"] == 2
        assert "下一步是审校" in payload["review_hint"]
        batch_id = payload["batch_id"]

        status_run = _run_cli([
            "batch", "status", batch_id, "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert status_run.returncode == 0, (status_run.stdout, status_run.stderr)
        status_payload = _json(status_run)
        status_item = status_payload["items"][0]
        assert status_item["status"] == "needs_human"
        assert status_item["missing_review_segments"] == 2
        assert "下一步是审校" in status_item["review_hint"]
        assert status_payload["missing_review_segments"] == 2
        assert "下一步是审校" in status_payload["review_hint"]
        task_status = _run_cli([
            "status", job_id, "--json", "--data-dir", str(data_dir)], data_dir)
        task_payload = _json(task_status)
        assert task_payload["missing_review_segments"] == 2
        assert "下一步是审校" in task_payload["review_hint"]

        requests_before = _request_count(log_path)
        counter_before = json.loads(
            (data_dir / job_id / "usage_caps.json").read_text(encoding="utf-8"))
        assert counter_before["calls"] == 1
        stayed = _run_cli([
            "batch", "resume", batch_id, "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert stayed.returncode == 3, (stayed.stdout, stayed.stderr)
        stayed_payload = _json(stayed)
        assert stayed_payload["items"][0]["status"] == "needs_human"
        assert stayed_payload["items"][0]["error"]["code"] == "usage_cap_reached"
        assert stayed_payload["missing_review_segments"] == 2
        assert "下一步是审校" in stayed_payload["review_hint"]
        assert _request_count(log_path) == requests_before
        counter_after = json.loads(
            (data_dir / job_id / "usage_caps.json").read_text(encoding="utf-8"))
        assert counter_after["calls"] == 1

        resumed = _run_cli([
            "batch", "resume", batch_id, "--max-calls", "500",
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        final = _json(resumed)
        assert final["counts"]["completed"] == 1
        assert final["items"][0]["status"] == "completed"
        assert _request_count(log_path) > requests_before
        final_counter = json.loads(
            (data_dir / job_id / "usage_caps.json").read_text(encoding="utf-8"))
        assert final_counter["max_calls"] == 500
        assert final_counter["calls"] >= 2
        assert final["used"]["calls"] == final_counter["calls"]
