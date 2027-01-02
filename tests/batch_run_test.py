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
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.application import batch, cli_run  # noqa: E402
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
    lines = [line for line in book.read_text(encoding="utf-8").splitlines() if line.strip()]
    state.update({
        "target_lang": "English",
        "project_id": None,
        "source_lang": "English",
        "enable_review": True,
        "review_mode": "always",
        "translation_core_review_required": True,
        "paras": lines,
        "pairs": [
            {"source": line, "target": f"这是第 {idx + 1} 句译文。"}
            for idx, line in enumerate(lines)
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
        assert resumed.returncode == 0, (
            [(item.get("name"), item.get("status"), item.get("error"))
             for item in _json(resumed).get("items") or []], resumed.stderr)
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
            "--batch-max-calls", "2", "--output", str(output_root),
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert capped.returncode == 3, (capped.stdout, capped.stderr)
        payload = _json(capped)
        assert payload["status"] == "cap_reached"
        assert payload["stop_reason"] == "batch_cap_reached"
        assert payload["batch_caps"] == {"max_calls": 2, "max_tokens": None}
        assert payload["used"]["calls"] >= 2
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
        # 12 segments split into 10 + 2 across manual-review batches, so a
        # 1-call cap reviews the first batch and stops with 2 segments still
        # awaiting review.
        book = _write(
            tmp_path / "review.txt",
            "".join(f"Review sentence number {i}.\n" for i in range(1, 13)),
        )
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


def _job_usage_from_files(data_dir: Path, job_id: str) -> dict:
    calls = tokens = 0
    counter = data_dir / job_id / "usage_caps.json"
    if counter.exists():
        data = json.loads(counter.read_text(encoding="utf-8"))
        calls = max(calls, int(data.get("calls") or 0))
        tokens = max(tokens, int(data.get("tokens") or 0))
    state = _read_state(data_dir, job_id)
    ledger = state.get("llm_usage") or {}
    calls = max(calls, int(ledger.get("calls") or 0))
    tokens = max(tokens, int(ledger.get("total_tokens") or 0))
    return {"calls": calls, "tokens": tokens}


def _batch_config(output_root: Path, *, book_caps=None, batch_caps=None) -> dict:
    return {
        "target_lang": "English",
        "preset": "fast",
        "source_lang": "",
        "style": "",
        "project_id": None,
        "connection": "stub",
        "reviewer_connection": None,
        "auxiliary_connection": None,
        "vision_connection": None,
        "output_root": str(output_root),
        "caps": book_caps or {"max_calls": None, "max_tokens": None},
        "batch_caps": batch_caps or {"max_calls": None, "max_tokens": None},
    }


def _seed_batch_record(data_dir: Path, batch_id: str, items: list[dict],
                       output_root: Path, *, book_caps=None,
                       batch_caps=None, status: str = "pending") -> dict:
    batches = data_dir / "batches"
    batches.mkdir(parents=True, exist_ok=True)
    now = "2026-12-23T00:00:00+00:00"
    counts = {
        "total": len(items), "completed": 0, "failed": 0,
        "needs_human": 0, "pending": 0, "running": 0, "bad": 0,
    }
    for item in items:
        key = str(item.get("status") or "pending")
        counts[key if key in counts else "pending"] += 1
    record = {
        "schema_version": 1,
        "batch_id": batch_id,
        "created_at": now,
        "updated_at": now,
        "status": status,
        "status_label": "等待执行",
        "exit_code": 3,
        "stop_reason": "",
        "config": _batch_config(output_root, book_caps=book_caps,
                                batch_caps=batch_caps),
        "items": items,
        "counts": counts,
        "used": {"calls": 0, "tokens": 0},
        "cap_reached": {"calls": False, "tokens": False},
    }
    (batches / f"{batch_id}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def _pending_item_from_plan(entry: dict, data_dir: Path) -> dict:
    job_id = str(entry.get("job_id") or "")
    item = {
        "path": entry.get("path"),
        "source": entry.get("source"),
        "relative_path": entry.get("relative_path"),
        "name": entry.get("name"),
        "filename": entry.get("filename"),
        "stem": entry.get("stem"),
        "job_id": entry.get("job_id"),
        "project_id": entry.get("project_id"),
        "action": entry.get("action"),
        "planned_status": entry.get("status"),
        "status": "pending",
        "status_label": "等待执行",
        "output_dir": entry.get("output_dir"),
        "output_subdir": entry.get("output_subdir"),
        "duplicate_of": entry.get("duplicate_of"),
        "content_sha256": entry.get("content_sha256"),
        "will_call_model": bool(entry.get("will_call_model")),
        "note": str(entry.get("note") or ""),
        "reason": str(entry.get("reason") or ""),
        "attempts": 0,
        "started_at": None,
        "finished_at": None,
        "error": None,
        "task_status": "",
        "task_status_label": "",
        "blocking_count": 0,
        "can_deliver": False,
        "missing_review_segments": None,
        "review_hint": "",
        "deferred_reason": "",
        "exported_files": [],
        "export_output_dir": "",
        "usage_baseline": (
            _job_usage_from_files(data_dir, job_id)
            if job_id and (data_dir / job_id / "state.json").exists()
            else {"calls": 0, "tokens": 0}),
        "original_caps": {"max_calls": None, "max_tokens": None},
        "caps_applied": False,
        "caps_restore_pending": False,
    }
    if job_id and (data_dir / job_id / "state.json").exists():
        state = _read_state(data_dir, job_id)
        saved = state.get("usage_caps")
        if isinstance(saved, dict):
            item["original_caps"] = {
                "max_calls": saved.get("max_calls"),
                "max_tokens": saved.get("max_tokens"),
            }
        counter_path = data_dir / job_id / "usage_caps.json"
        if counter_path.exists():
            counter = json.loads(counter_path.read_text(encoding="utf-8"))
            item["original_caps"] = {
                "max_calls": counter.get("max_calls"),
                "max_tokens": counter.get("max_tokens"),
            }
    return item


def test_batch_cap_counts_auxiliary_requests_and_excludes_history(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "a.txt", "\n\n".join(
        f"Retired book sentence number {index}." for index in range(4)) + "\n")
    _write(books / "b.txt", "\n\n".join(
        f"Batch cap book sentence number {index}." for index in range(40)) + "\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        done = _run_cli([
            "run", str(books / "a.txt"), "--target", "English",
            "--preset", "fast", "--connection", "stub", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert done.returncode == 0, (done.stdout, done.stderr)
        historical_job = _json(done)["job_id"]
        historical_calls = _job_usage_from_files(data_dir, historical_job)["calls"]
        before = _request_count(log_path)
        capped = _run_cli([
            "batch", "run", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--batch-max-calls", "3", "--output", str(output_root),
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert capped.returncode == 3, (capped.stdout, capped.stderr)
        payload = _json(capped)
        new_requests = _request_count(log_path) - before
        assert 0 < new_requests <= 3
        assert payload["used"]["calls"] == new_requests
        assert historical_calls > 0
        items = _items_by_name(payload)
        assert items["a.txt"]["status"] == "completed"
        assert items["a.txt"]["attempts"] == 1
        assert items["b.txt"]["status"] == "pending"
        assert items["b.txt"]["deferred_reason"] == "batch_cap_reached"
        history_after = _read_state(data_dir, historical_job)["llm_usage"]["calls"]
        assert history_after == historical_calls


def test_batch_cap_mid_book_resume_recomputes_and_restores_caps(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    markers = [f"SEG-{index:03d} unique mid book sentence." for index in range(60)]
    _write(books / "long.txt", "\n\n".join(markers) + "\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        capped = _run_cli([
            "batch", "run", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--batch-max-calls", "2", "--output", str(output_root),
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert capped.returncode == 3, (capped.stdout, capped.stderr)
        first = _json(capped)
        item = first["items"][0]
        job_id = item["job_id"]
        assert item["status"] == "pending"
        assert item["deferred_reason"] == "batch_cap_reached"
        sent = _request_count(log_path)
        assert sent == 2
        counter = json.loads(
            (data_dir / job_id / "usage_caps.json").read_text(encoding="utf-8"))
        assert counter.get("max_calls") is None
        assert _read_state(data_dir, job_id).get("usage_caps") is None

        old_requests = _requests(log_path)
        resumed = _run_cli([
            "batch", "resume", first["batch_id"], "--batch-max-calls", "100",
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        second = _json(resumed)
        assert second["items"][0]["status"] == "completed"
        assert second["items"][0]["attempts"] == 2
        new_requests = _requests(log_path)[len(old_requests):]
        assert new_requests
        old_prompts = "\n".join(
            str(row.get("user_prompt_excerpt") or "") for row in old_requests
            if "待翻译段落" in str(row.get("user_prompt_excerpt") or ""))
        done_markers = [marker for marker in markers if marker in old_prompts]
        assert done_markers
        new_prompts = "\n".join(
            str(row.get("user_prompt_excerpt") or "") for row in new_requests
            if "待翻译段落" in str(row.get("user_prompt_excerpt") or ""))
        assert not any(marker in new_prompts for marker in done_markers)
        counter_after = json.loads(
            (data_dir / job_id / "usage_caps.json").read_text(encoding="utf-8"))
        assert counter_after.get("max_calls") is None
        assert _read_state(data_dir, job_id).get("usage_caps") is None


def test_batch_does_not_raise_user_lower_book_cap(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "cap.txt", "\n\n".join(
        f"Lower cap sentence number {index}." for index in range(20)) + "\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        partial = _run_cli([
            "run", str(books / "cap.txt"), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--max-calls", "1", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert partial.returncode == 3, (partial.stdout, partial.stderr)
        job_id = _json(partial)["job_id"]
        before = _request_count(log_path)
        ran = _run_cli([
            "batch", "run", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--max-calls", "50", "--output", str(output_root),
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert ran.returncode == 3, (ran.stdout, ran.stderr)
        payload = _json(ran)
        assert payload["items"][0]["job_id"] == job_id
        assert payload["items"][0]["status"] == "needs_human"
        assert payload["items"][0]["error"]["code"] == "usage_cap_reached"
        assert _request_count(log_path) == before
        counter = json.loads(
            (data_dir / job_id / "usage_caps.json").read_text(encoding="utf-8"))
        assert counter["max_calls"] == 1
        assert _read_state(data_dir, job_id)["usage_caps"]["max_calls"] == 1


def test_batch_resume_adopts_user_raised_cap_after_batch_wrote_caps(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "cap.txt", "\n\n".join(
        f"Cap adoption sentence number {index}." for index in range(40)) + "\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        seeded = _run_cli([
            "run", str(books / "cap.txt"), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--max-calls", "1", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert seeded.returncode == 3, (seeded.stdout, seeded.stderr)
        job_id = _json(seeded)["job_id"]
        old_output = core.OUTPUT_DIR
        core.OUTPUT_DIR = data_dir
        try:
            from folith import usage_caps  # noqa: PLC0415
            usage_caps.set_caps(job_id, max_calls=50, max_tokens=None)
        finally:
            core.OUTPUT_DIR = old_output
        capped = _run_cli([
            "batch", "run", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--batch-max-calls", "2", "--output", str(output_root),
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert capped.returncode == 3, (capped.stdout, capped.stderr)
        first = _json(capped)
        batch_id = first["batch_id"]
        assert first["items"][0]["job_id"] == job_id
        assert first["items"][0]["status"] == "pending"
        record = _batch_record(data_dir, batch_id)
        record_item = record["items"][0]
        assert record_item["original_caps"] == {
            "max_calls": 50, "max_tokens": None}
        assert record_item["caps_written"] == {
            "max_calls": 50, "max_tokens": None}

        counter_path = data_dir / job_id / "usage_caps.json"
        counter = json.loads(counter_path.read_text(encoding="utf-8"))
        counter["calls"] = 48
        counter_path.write_text(json.dumps(counter), encoding="utf-8")
        old_output = core.OUTPUT_DIR
        core.OUTPUT_DIR = data_dir
        try:
            usage_caps.set_caps(job_id, max_calls=100, max_tokens=None)
        finally:
            core.OUTPUT_DIR = old_output

        before = _request_count(log_path)
        resumed = _run_cli([
            "batch", "resume", batch_id, "--batch-max-calls", "100",
            "--json", "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        second = _json(resumed)
        item = second["items"][0]
        assert item["status"] == "completed"
        assert item["original_caps"] == {
            "max_calls": 100, "max_tokens": None}
        assert _request_count(log_path) > before
        counter_after = json.loads(counter_path.read_text(encoding="utf-8"))
        assert counter_after["max_calls"] == 100
        assert _read_state(data_dir, job_id)["usage_caps"]["max_calls"] == 100
        record_after = _batch_record(data_dir, batch_id)
        assert record_after["items"][0]["caps_written"] == {
            "max_calls": 100, "max_tokens": None}


def test_batch_resume_applies_book_cap_to_existing_incomplete_task(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "pre.txt", "\n\n".join(
        f"Existing task sentence number {index}." for index in range(40)) + "\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        seeded = _run_cli([
            "run", str(books / "pre.txt"), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--max-calls", "1", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert seeded.returncode == 3, (seeded.stdout, seeded.stderr)
        job_id = _json(seeded)["job_id"]
        old_output = core.OUTPUT_DIR
        core.OUTPUT_DIR = data_dir
        try:
            from folith import usage_caps  # noqa: PLC0415
            usage_caps.set_caps(job_id, max_calls=None, max_tokens=None)
        finally:
            core.OUTPUT_DIR = old_output
        plan = _run_cli([
            "batch", "plan", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--output", str(output_root), "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert plan.returncode == 0, (plan.stdout, plan.stderr)
        entry = _json(plan)["files"][0]
        assert entry["job_id"] == job_id
        item = _pending_item_from_plan(entry, data_dir)
        batch_id = "batch-20261223-000000-cap-resume"
        _seed_batch_record(
            data_dir, batch_id, [item], output_root,
            book_caps={"max_calls": 2, "max_tokens": None})
        before = _request_count(log_path)
        resumed = _run_cli([
            "batch", "resume", batch_id, "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 3, (resumed.stdout, resumed.stderr)
        after = _request_count(log_path) - before
        assert 0 < after <= 2
        payload = _json(resumed)
        assert payload["items"][0]["attempts"] == 1
        assert payload["items"][0]["status"] == "needs_human"


def test_batch_run_cancel_continues_next_and_job_busy_stays_pending(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "a.txt", "\n\n".join(
        f"Cancel alpha sentence number {index}." for index in range(80)) + "\n")
    _write(books / "b.txt", "Cancel beta unique sentence.\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path, delay=0.25) as (url, log_path):
        _write_provider(data_dir, url)
        proc = subprocess.Popen(
            [sys.executable, "-m", "folith.cli", "batch", "run", str(books),
             "--target", "English", "--preset", "fast", "--connection", "stub",
             "--output", str(output_root), "--json", "--data-dir", str(data_dir)],
            cwd=str(ROOT), env=_env(data_dir), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8")
        record = None
        deadline = time.monotonic() + 60.0
        try:
            while time.monotonic() < deadline:
                files = sorted((data_dir / "batches").glob("batch-*.json"))
                if files:
                    try:
                        current = json.loads(files[0].read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        current = None
                    if isinstance(current, dict) and record is None:
                        running = next(
                            (item for item in current.get("items") or []
                             if item.get("name") == "a.txt" and item.get("job_id")),
                            None)
                        if running and _request_count(log_path, "Cancel alpha") >= 2:
                            record = current
                            break
                time.sleep(0.05)
            assert record is not None
            a_job = next(item["job_id"] for item in record["items"]
                         if item["name"] == "a.txt")
            cancel = _run_cli([
                "cancel", a_job, "--json", "--data-dir", str(data_dir)], data_dir)
            assert cancel.returncode == 0, (cancel.stdout, cancel.stderr)
            stdout, stderr = proc.communicate(timeout=120)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=30)
        assert proc.returncode is not None
        payload = json.loads([line for line in stdout.splitlines() if line.strip()][-1])
        items = _items_by_name(payload)
        assert items["a.txt"]["status"] == "needs_human"
        assert items["a.txt"]["error"]["code"] == "cancelled"
        assert items["b.txt"]["status"] == "completed"
        assert _request_count(log_path, "Cancel beta") > 0

        requests_before_resume = _request_count(log_path)
        resumed = _run_cli([
            "batch", "resume", payload["batch_id"], "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 3, (resumed.stdout, resumed.stderr)
        resumed_payload = _json(resumed)
        after = _items_by_name(resumed_payload)
        assert after["a.txt"]["status"] == "needs_human"
        assert after["a.txt"]["error"]["code"] == "cancelled"
        assert after["a.txt"]["attempts"] == 1
        assert after["b.txt"]["status"] == "completed"
        assert _request_count(log_path) == requests_before_resume


def test_batch_resume_exports_cancelled_book_completed_elsewhere(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    book = books / "done.txt"
    _write(book, "Cancelled then completed elsewhere sentence.\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        finished = _run_cli([
            "run", str(book), "--target", "English", "--preset", "fast",
            "--connection", "stub", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert finished.returncode == 0, (finished.stdout, finished.stderr)
        job_id = _json(finished)["job_id"]
        plan = _run_cli([
            "batch", "plan", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--output", str(output_root), "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert plan.returncode == 0, (plan.stdout, plan.stderr)
        entry = _json(plan)["files"][0]
        item = _pending_item_from_plan(entry, data_dir)
        item["action"] = "new"
        item["planned_status"] = "new"
        item["status"] = "needs_human"
        item["status_label"] = "需人工处理"
        item["attempts"] = 1
        item["error"] = {
            "code": "cancelled", "message": "任务已取消。", "hint": "",
        }
        batch_id = "batch-20261223-000000-cancelled-completed"
        _seed_batch_record(data_dir, batch_id, [item], output_root)
        before = _request_count(log_path)
        resumed = _run_cli([
            "batch", "resume", batch_id, "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        resumed_payload = _json(resumed)
        after = resumed_payload["items"][0]
        assert after["job_id"] == job_id
        assert after["status"] == "completed"
        assert after["error"] is None
        assert after["exported_files"]
        assert Path(after["export_output_dir"]).is_dir()
        assert _request_count(log_path) == before


def test_batch_resume_holds_a_cancelled_book_that_still_has_a_blocker(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    book = books / "done.txt"
    _write(book, "Cancelled then completed elsewhere sentence.\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        finished = _run_cli([
            "run", str(book), "--target", "English", "--preset", "fast",
            "--connection", "stub", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert finished.returncode == 0, (finished.stdout, finished.stderr)
        job_id = _json(finished)["job_id"]
        plan = _run_cli([
            "batch", "plan", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--output", str(output_root), "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert plan.returncode == 0, (plan.stdout, plan.stderr)
        entry = _json(plan)["files"][0]
        item = _pending_item_from_plan(entry, data_dir)
        item["action"] = "new"
        item["planned_status"] = "new"
        item["status"] = "needs_human"
        item["status_label"] = "需人工处理"
        item["attempts"] = 1
        item["error"] = {
            "code": "cancelled", "message": "任务已取消。", "hint": "",
        }
        batch_id = "batch-20261223-000000-cancelled-completed"
        _seed_batch_record(data_dir, batch_id, [item], output_root)
        state = _read_state(data_dir, job_id)
        state["findings"] = [{"type": "number", "severity": "blocking",
                              "segment_index": 0, "message": "number lost"}]
        core.OUTPUT_DIR = data_dir
        core.save_job_state(job_id, state)
        before = _request_count(log_path)
        resumed = _run_cli([
            "batch", "resume", batch_id, "--json",
            "--data-dir", str(data_dir)], data_dir)
        after = _json(resumed)["items"][0]
        assert after["status"] == "needs_human", (resumed.stdout, resumed.stderr)
        assert after["blocking_count"] == 1
        assert not after["exported_files"]
        assert _request_count(log_path) == before


def test_batch_retry_replans_repaired_bad_and_resume_replans_conflict(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "bad.docx", b"not a docx")
    _write(books / "bad.txt", "Repaired same stem sentence.\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        first = _run_cli([
            "batch", "run", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--output", str(output_root), "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert first.returncode == 6, (first.stdout, first.stderr)
        payload = _json(first)
        items = _items_by_name(payload)
        assert items["bad.docx"]["status"] == "failed"
        assert items["bad.txt"]["status"] == "completed"
        bad_subdir = items["bad.txt"]["output_subdir"]
        from docx import Document  # noqa: PLC0415
        document = Document()
        document.add_paragraph("Gamma repaired document sentence.")
        document.save(books / "bad.docx")
        before = _request_count(log_path, "Gamma")
        retried = _run_cli([
            "batch", "retry", payload["batch_id"], "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert retried.returncode == 0, (retried.stdout, retried.stderr)
        after = _json(retried)
        after_items = _items_by_name(after)
        assert after_items["bad.docx"]["status"] == "completed"
        assert after_items["bad.docx"]["attempts"] == 1
        assert _request_count(log_path, "Gamma") > before
        assert after_items["bad.docx"]["output_subdir"] != bad_subdir

    data_dir = tmp_path / "conflict_data"
    conflict_books = tmp_path / "conflict_books"
    _write(conflict_books / "c.txt", "Conflict gamma repaired sentence.\n")
    conflict_out = tmp_path / "conflict_out"
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        previous = _run_cli([
            "run", str(conflict_books / "c.txt"), "--target", "English",
            "--preset", "precise", "--connection", "stub", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert previous.returncode == 0, (previous.stdout, previous.stderr)
        old_job = _json(previous)["job_id"]
        blocked = _run_cli([
            "batch", "run", str(conflict_books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--output", str(conflict_out), "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert blocked.returncode == 3, (blocked.stdout, blocked.stderr)
        blocked_payload = _json(blocked)
        assert blocked_payload["items"][0]["status"] == "needs_human"
        assert blocked_payload["items"][0]["error"]["code"] == "config_conflict"
        import shutil  # noqa: PLC0415
        shutil.rmtree(data_dir / old_job)
        before = _request_count(log_path, "Conflict gamma")
        resumed = _run_cli([
            "batch", "resume", blocked_payload["batch_id"], "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        resumed_payload = _json(resumed)
        assert resumed_payload["items"][0]["status"] == "completed"
        assert resumed_payload["items"][0]["attempts"] == 1
        assert _request_count(log_path, "Conflict gamma") > before


def test_batch_resume_cap_checks_running_and_needs_human_but_not_export(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "a.txt", "\n\n".join(
        f"Resume cap alpha sentence {index}." for index in range(30)) + "\n")
    _write(books / "b.txt", "Resume cap beta sentence.\n")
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
        batch_id = payload["batch_id"]
        record_path = data_dir / "batches" / f"{batch_id}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["items"][0]["status"] = "needs_human"
        record["items"][1]["status"] = "running"
        record_path.write_text(json.dumps(record, ensure_ascii=False),
                               encoding="utf-8")
        before = _request_count(log_path)
        resumed = _run_cli([
            "batch", "resume", batch_id, "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 3, (resumed.stdout, resumed.stderr)
        assert _request_count(log_path) == before
        resumed_payload = _json(resumed)
        for item in resumed_payload["items"]:
            assert item["status"] == "pending"
            assert item["deferred_reason"] == "batch_cap_reached"
        assert resumed_payload["used"]["calls"] == 1

    export_data = tmp_path / "export_data"
    export_books = tmp_path / "export_books"
    _write(export_books / "one.txt", "Export only sentence.\n")
    export_out = tmp_path / "export_out"
    _write(export_out / "one", b"occupied")
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(export_data, url)
        failed = _run_cli([
            "batch", "run", str(export_books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--batch-max-calls", "2", "--output", str(export_out),
            "--json", "--data-dir", str(export_data)], export_data)
        assert failed.returncode == 6, (failed.stdout, failed.stderr)
        failed_payload = _json(failed)
        assert failed_payload["items"][0]["status"] == "failed"
        assert failed_payload["items"][0]["error"]["code"] == "export_not_ready"
        (export_out / "one").unlink()
        before = _request_count(log_path)
        retried = _run_cli([
            "batch", "retry", failed_payload["batch_id"], "--json",
            "--data-dir", str(export_data)], export_data)
        assert retried.returncode == 0, (retried.stdout, retried.stderr)
        retried_payload = _json(retried)
        assert retried_payload["items"][0]["status"] == "completed"
        assert _request_count(log_path) == before


def test_batch_lock_two_subprocesses_and_status_listing(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "a.txt", "\n\n".join(
        f"Lock alpha sentence {index}." for index in range(12)) + "\n")
    _write(books / "b.txt", "\n\n".join(
        f"Lock beta sentence {index}." for index in range(12)) + "\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path, delay=0.2) as (url, log_path):
        _write_provider(data_dir, url)
        proc = subprocess.Popen(
            [sys.executable, "-m", "folith.cli", "batch", "run", str(books),
             "--target", "English", "--preset", "fast", "--connection", "stub",
             "--output", str(output_root), "--json", "--data-dir", str(data_dir)],
            cwd=str(ROOT), env=_env(data_dir), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8")
        record = None
        deadline = time.monotonic() + 60.0
        try:
            while time.monotonic() < deadline:
                files = sorted((data_dir / "batches").glob("batch-*.json"))
                if files:
                    try:
                        current = json.loads(files[0].read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        current = None
                    if isinstance(current, dict) and current.get("status") == "running" \
                            and _request_count(log_path, "Lock alpha") >= 1:
                        record = current
                        break
                time.sleep(0.02)
            assert record is not None
            second = _run_cli([
                "batch", "resume", record["batch_id"], "--json",
                "--data-dir", str(data_dir)], data_dir)
            assert second.returncode == 1, (second.stdout, second.stderr)
            assert _json(second)["error"]["code"] == "batch_busy"
            stdout, stderr = proc.communicate(timeout=120)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=30)
        final_payload = json.loads(
            [line for line in stdout.splitlines() if line.strip()][-1])
        assert final_payload["status"] == "completed"
        assert all(item["status"] == "completed"
                   for item in final_payload["items"])
        assert any(record["batch_id"] in line for line in stderr.splitlines())

        corrupt = data_dir / "batches" / "damaged.json"
        corrupt.write_text("{broken", encoding="utf-8")
        listed = _run_cli([
            "batch", "status", "--json", "--data-dir", str(data_dir)], data_dir)
        assert listed.returncode == 0, (listed.stdout, listed.stderr)
        rows = _json(listed)["batches"]
        assert len(rows) == 2
        by_id = {row["batch_id"]: row for row in rows}
        assert by_id[record["batch_id"]]["status"] == "completed"
        assert by_id[record["batch_id"]]["total"] == 2
        assert by_id["damaged"]["corrupt"] is True
        assert "损坏" in by_id["damaged"]["status_label"]
        human = _run_cli([
            "batch", "status", "--data-dir", str(data_dir)], data_dir)
        assert human.returncode == 0
        assert record["batch_id"] in human.stdout and "损坏" in human.stdout


def test_batch_status_running_without_lock_is_resumable_and_read_only(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "a.txt", "Status read only sentence.\n")
    output_root = tmp_path / "out"
    data_dir.mkdir(parents=True, exist_ok=True)
    batch_id = "batch-20261223-000000-stale"
    item = {
        "path": str(books / "a.txt"), "source": str(books / "a.txt"),
        "relative_path": "a.txt", "name": "a.txt", "filename": "a.txt",
        "stem": "a", "job_id": None, "project_id": None, "action": "new",
        "planned_status": "new", "status": "running", "status_label": "执行中",
        "output_dir": str(output_root / "a"), "output_subdir": "a",
        "duplicate_of": None, "content_sha256": None, "will_call_model": True,
        "note": "", "reason": "", "attempts": 1, "started_at": None,
        "finished_at": None, "error": None, "task_status": "",
        "task_status_label": "", "blocking_count": 0, "can_deliver": False,
        "missing_review_segments": None, "review_hint": "",
        "deferred_reason": "", "exported_files": [], "export_output_dir": "",
        "usage_baseline": {"calls": 0, "tokens": 0},
        "original_caps": {"max_calls": None, "max_tokens": None},
        "caps_applied": False,
        "caps_restore_pending": False,
    }
    _seed_batch_record(data_dir, batch_id, [item], output_root,
                       status="running")
    record_path = data_dir / "batches" / f"{batch_id}.json"
    before = hashlib.sha256(record_path.read_bytes()).hexdigest()
    status_result = _run_cli([
        "batch", "status", batch_id, "--json",
        "--data-dir", str(data_dir)], data_dir)
    assert status_result.returncode == 0, (status_result.stdout, status_result.stderr)
    status_payload = _json(status_result)
    assert status_payload["status"] == "interrupted"
    assert "已中断，可续跑" in status_payload["status_label"]
    human = _run_cli([
        "batch", "status", batch_id, "--data-dir", str(data_dir)], data_dir)
    assert "已中断，可续跑" in human.stdout
    assert hashlib.sha256(record_path.read_bytes()).hexdigest() == before


def test_batch_events_emit_per_book_start_and_finish(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "a.txt", "Events alpha sentence.\n")
    _write(books / "b.txt", "Events beta sentence.\n")
    output_root = tmp_path / "out"
    from folith.cli.schema import EVENT_TYPES  # noqa: PLC0415
    allowed = set(EVENT_TYPES)
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        result = _run_cli([
            "batch", "run", str(books), "--target", "English",
            "--preset", "fast", "--connection", "stub",
            "--output", str(output_root), "--events", "jsonl",
            "--data-dir", str(data_dir)], data_dir)
        assert result.returncode == 0, (result.stdout, result.stderr)
        events = [json.loads(line) for line in result.stderr.splitlines()
                  if line.strip()]
        assert events and all(event["type"] in allowed for event in events)
        assert events[0]["type"] == "started"
        assert events[-1]["type"] == "finished"
        for name in ("a.txt", "b.txt"):
            book_events = [event for event in events
                           if event.get("name") == name]
            assert [event["type"] for event in book_events] == [
                "started", "finished"]
            assert book_events[0]["status"] == "running"
            assert book_events[1]["status"] == "completed"


def test_batch_job_busy_marks_pending_and_continues(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "busy.txt", "\n\n".join(
        f"Busy alpha sentence number {index}." for index in range(60)) + "\n")
    _write(books / "free.txt", "Busy beta unique sentence.\n")
    output_root = tmp_path / "out"
    # Hold the busy book's requests until the batch command has finished, so
    # the job stays running no matter how slowly that command starts.
    arrived, release = threading.Event(), threading.Event()
    answer = d0_fake_llm_server.build_content

    def held(body):
        if "Busy alpha" in json.dumps(body, ensure_ascii=False):
            arrived.set()
            release.wait(timeout=240.0)
        return answer(body)

    monkeypatch.setattr(d0_fake_llm_server, "build_content", held)
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        busy = subprocess.Popen(
            [sys.executable, "-m", "folith.cli", "run",
             str(books / "busy.txt"), "--target", "English",
             "--preset", "fast", "--connection", "stub", "--json",
             "--data-dir", str(data_dir)],
            cwd=str(ROOT), env=_env(data_dir), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8")
        try:
            assert arrived.wait(timeout=40.0)
            ran = _run_cli([
                "batch", "run", str(books), "--target", "English",
                "--preset", "fast", "--connection", "stub",
                "--output", str(output_root), "--json",
                "--data-dir", str(data_dir)], data_dir)
            assert busy.poll() is None
        finally:
            release.set()
            if busy.poll() is None:
                busy.kill()
                busy.communicate(timeout=30)
        assert ran.returncode == 3, (ran.stdout, ran.stderr)
        payload = _json(ran)
        items = _items_by_name(payload)
        assert items["busy.txt"]["status"] == "pending"
        assert items["busy.txt"]["deferred_reason"] == "job_busy"
        assert items["busy.txt"]["error"]["code"] == "job_busy"
        assert items["free.txt"]["status"] == "completed"
        assert _request_count(log_path, "Busy beta") > 0


def test_batch_killed_right_after_cap_set_resumes_and_restores_caps(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "crash.txt", "\n\n".join(
        f"Crash cap sentence number {index}." for index in range(80)) + "\n")
    output_root = tmp_path / "out"
    with _gateway(tmp_path, delay=0.25) as (url, log_path):
        _write_provider(data_dir, url)
        proc = subprocess.Popen(
            [sys.executable, "-m", "folith.cli", "batch", "run", str(books),
             "--target", "English", "--preset", "fast", "--connection", "stub",
             "--batch-max-calls", "3", "--output", str(output_root),
             "--json", "--data-dir", str(data_dir)],
            cwd=str(ROOT), env=_env(data_dir), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8")
        record = None
        deadline = time.monotonic() + 60.0
        try:
            while time.monotonic() < deadline:
                files = sorted((data_dir / "batches").glob("batch-*.json"))
                if files:
                    try:
                        current = json.loads(files[0].read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        current = None
                    if isinstance(current, dict):
                        item = (current.get("items") or [{}])[0]
                        job_id = str(item.get("job_id") or "")
                        counter_path = data_dir / job_id / "usage_caps.json"
                        if item.get("caps_applied") and counter_path.exists():
                            try:
                                counter = json.loads(
                                    counter_path.read_text(encoding="utf-8"))
                            except (OSError, ValueError):
                                counter = {}
                            if counter.get("max_calls") is not None:
                                record = current
                                break
                time.sleep(0.02)
            assert record is not None
            proc.kill()
            proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=30)
        batch_id = record["batch_id"]
        job_id = record["items"][0]["job_id"]
        resumed = _run_cli([
            "batch", "resume", batch_id, "--batch-max-calls", "100",
            "--json", "--data-dir", str(data_dir)], data_dir, timeout=240.0)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        payload = _json(resumed)
        assert payload["items"][0]["status"] == "completed"
        assert payload["used"]["calls"] > 0
        counter = json.loads(
            (data_dir / job_id / "usage_caps.json").read_text(encoding="utf-8"))
        assert counter.get("max_calls") is None
        assert _read_state(data_dir, job_id).get("usage_caps") is None


def _hold_state_lock(job_id: str, release: threading.Event) -> threading.Thread:
    """Hold one task's state lock in another thread until ``release`` is set."""
    held = threading.Event()

    def hold() -> None:
        with core.job_state_mutation_lock(job_id):
            held.set()
            release.wait(timeout=60.0)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    assert held.wait(timeout=10.0)
    return thread


def _batch_with_locked_export(tmp_path, monkeypatch, *, hold_for: float | None):
    """Run a one-book batch whose state lock is taken just before its export."""
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "locked.txt", "Locked book unique sentence.\n")
    output_root = tmp_path / "out"
    release = threading.Event()
    seen: dict = {}
    export = cli_run.export_job

    def locked_first(job_id, *args, **kwargs):
        if "job_id" not in seen:
            seen["job_id"] = job_id
            seen["thread"] = _hold_state_lock(job_id, release)
            seen["requests"] = _request_count(seen["log"])
            if hold_for is not None:
                threading.Timer(hold_for, release.set).start()
        return export(job_id, *args, **kwargs)

    monkeypatch.setattr(cli_run, "export_job", locked_first)
    with _gateway(tmp_path) as (url, log_path):
        seen["log"] = log_path
        _write_provider(data_dir, url)
        try:
            result = batch.run_batch(
                [str(books)], data_dir, target_lang="English", preset="fast",
                connection="stub", output=str(output_root))
        finally:
            release.set()
            if "thread" in seen:
                seen["thread"].join(timeout=10)
        # Waiting for the lock must never translate the book again.
        assert _request_count(log_path) == seen["requests"]
    item = result["items"][0]
    assert item["attempts"] == 1
    leftovers = [path for path in output_root.rglob("*") if path.name.startswith(".")]
    assert not leftovers, leftovers
    return result, item, output_root


def test_batch_export_waits_out_a_briefly_held_state_lock(tmp_path, monkeypatch):
    result, item, _ = _batch_with_locked_export(tmp_path, monkeypatch, hold_for=1.0)
    assert item["status"] == "completed", item.get("error")
    assert item["exported_files"]
    assert result["exit_code"] == 0


def test_batch_export_gives_up_on_a_lock_that_stays_held(tmp_path, monkeypatch):
    monkeypatch.setattr(batch, "EXPORT_LOCK_WAIT_SECONDS", 0.5, raising=False)
    result, item, output_root = _batch_with_locked_export(
        tmp_path, monkeypatch, hold_for=None)
    assert item["status"] == "failed"
    assert item["error"]["code"] == "lock_timeout"
    assert "稍后重试" in item["error"]["hint"]
    assert result["exit_code"] == 6
    assert not [path for path in output_root.rglob("*") if path.is_file()]


def test_batch_export_lock_wait_can_be_interrupted(tmp_path, monkeypatch):
    def interrupted(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(batch, "time", SimpleNamespace(
        monotonic=time.monotonic, sleep=interrupted), raising=False)
    result, item, _ = _batch_with_locked_export(tmp_path, monkeypatch, hold_for=None)
    assert item["status"] == "pending"
    assert result["status"] == "interrupted"
    assert result["exit_code"] == 4


def test_single_export_still_returns_at_once_when_locked(tmp_path):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write(books / "one.txt", "Single export unique sentence.\n")
    release = threading.Event()
    with _gateway(tmp_path) as (url, _log_path):
        _write_provider(data_dir, url)
        result = batch.run_batch(
            [str(books)], data_dir, target_lang="English", preset="fast",
            connection="stub", output=str(tmp_path / "out"))
    job_id = result["items"][0]["job_id"]
    holder = _hold_state_lock(job_id, release)
    started = time.monotonic()
    try:
        with pytest.raises(cli_run.CliCommandError) as raised:
            cli_run.export_job(job_id, data_dir, working=True,
                               output_dir=str(tmp_path / "again"))
    finally:
        release.set()
        holder.join(timeout=10)
    assert raised.value.code == "lock_timeout"
    assert time.monotonic() - started < 3.0


# Exit the process right after the Nth file write inside one task's folder: the
# same place every time, on every platform.
_DIE_AFTER_WRITE = """
import functools, os, sys
job_id, limit = sys.argv[1], int(sys.argv[2])
real, seen = os.replace, []
def replace(src, dst, *args, **kwargs):
    real(src, dst, *args, **kwargs)
    if os.path.basename(os.path.dirname(os.fspath(dst))) == job_id:
        seen.append(dst)
        if len(seen) == limit:
            os._exit(9)
# A plain function would turn into a method where pathlib (3.10) stores it.
os.replace = functools.partial(replace)
from folith.cli.entry import main
sys.exit(main(sys.argv[3:]))
"""


def _batch_killed_during_import(tmp_path: Path, url: str, write: int):
    data_dir = tmp_path / "data"
    books = tmp_path / "books"
    _write_provider(data_dir, url)
    book = _write(books / "half.txt", "Half imported unique sentence.\n")
    job_id = core.resolve_task_id(
        book.read_bytes(), project_id=None, target_lang="English")
    killed = subprocess.run(
        [sys.executable, "-c", _DIE_AFTER_WRITE, job_id, str(write),
         "batch", "run", str(books), "--target", "English", "--preset", "fast",
         "--connection", "stub", "--output", str(tmp_path / "out"), "--json",
         "--data-dir", str(data_dir)],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", timeout=120.0, check=False)
    assert killed.returncode == 9, (killed.stdout, killed.stderr)
    batch_id = next((data_dir / "batches").glob("*.json")).stem
    return data_dir, book, job_id, batch_id


def _resume_batch(data_dir: Path, batch_id: str):
    result = _run_cli(
        ["batch", "resume", batch_id, "--json", "--data-dir", str(data_dir)],
        data_dir)
    return result.returncode, _json(result)["items"][0]


@pytest.mark.parametrize("write", [1, 2])
def test_batch_resume_after_death_during_import(tmp_path, write):
    with _gateway(tmp_path) as (url, _log_path):
        data_dir, _book, _job_id, batch_id = _batch_killed_during_import(
            tmp_path, url, write)
        code, item = _resume_batch(data_dir, batch_id)
    assert code == 0 and item["status"] == "completed", item.get("error")


def _make_half_imported(data_dir: Path, job_id: str) -> Path:
    """The state an interrupted import of an earlier version left behind."""
    source = data_dir / job_id / "source.bin"
    assert (data_dir / job_id / "state.json").exists()
    source.unlink()
    return source


@pytest.mark.parametrize("command", ["batch resume", "run"])
def test_half_imported_task_gets_its_source_back(tmp_path, command):
    with _gateway(tmp_path) as (url, _log_path):
        data_dir, book, job_id, batch_id = _batch_killed_during_import(
            tmp_path, url, 2)
        source = _make_half_imported(data_dir, job_id)
        if command == "run":
            result = _run_cli(
                ["run", str(book), "--target", "English", "--preset", "fast",
                 "--connection", "stub", "--json", "--data-dir", str(data_dir)],
                data_dir)
            assert result.returncode == 0, (result.stdout, result.stderr)
        else:
            code, item = _resume_batch(data_dir, batch_id)
            assert code == 0, item.get("error")
    assert source.read_bytes() == book.read_bytes()


def test_resume_of_a_half_imported_task_says_how_to_recover(tmp_path):
    with _gateway(tmp_path) as (url, _log_path):
        data_dir, _book, job_id, _batch_id = _batch_killed_during_import(
            tmp_path, url, 2)
        _make_half_imported(data_dir, job_id)
        result = _run_cli(
            ["resume", job_id, "--json", "--data-dir", str(data_dir)], data_dir)
    assert "folith run 原文件" in _json(result)["error"]["hint"]


def test_half_imported_task_refuses_a_changed_source(tmp_path):
    with _gateway(tmp_path) as (url, log_path):
        data_dir, book, job_id, batch_id = _batch_killed_during_import(
            tmp_path, url, 2)
        source = _make_half_imported(data_dir, job_id)
        _write(book, "A different book saved over the old one.\n")
        requests = _request_count(log_path)
        code, item = _resume_batch(data_dir, batch_id)
        assert _request_count(log_path) == requests
    assert code == 6 and item["error"]["code"] == "execution_failed"
    assert not source.exists()
    core.OUTPUT_DIR = data_dir
    assert cli_run.restore_missing_source(job_id, book.read_bytes()) is False
    assert not source.exists()
