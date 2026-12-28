"""#1058: CLI background run, pause/resume/cancel/retry and checkpoint tests.

Every test uses temporary data directories and the repository's deterministic
local model endpoint; no real provider or user data is touched.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import segment_locks  # noqa: E402
from folith.application import cli_run  # noqa: E402
from folith.batch_alignment import numbered_prompt  # noqa: E402
from scripts import d0_fake_llm_server  # noqa: E402

KEY = "stub-key"
PROVIDER = "自定义中转站"
MODEL = "stub-model"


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


def _run_cli(args: list[str], data_dir: Path, timeout: float = 90.0
             ) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args], cwd=str(ROOT),
        env=_env(data_dir), capture_output=True, text=True, encoding="utf-8",
        timeout=timeout, check=False)


def _popen_cli(args: list[str], data_dir: Path) -> subprocess.Popen[str]:
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen(
        [sys.executable, "-m", "folith.cli", *args], cwd=str(ROOT),
        env=_env(data_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", **kwargs)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (result.stdout, result.stderr)
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


def _write_provider(data_dir: Path, url: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": PROVIDER, "model": MODEL, "api_key": KEY, "base_url": url,
        "connections": [{
            "id": "stub-conn", "name": "stub", "provider": PROVIDER,
            "model": MODEL, "api_key": KEY, "base_url": url,
        }],
        "connection_roles": {"translation": "stub-conn"},
    }, ensure_ascii=False), encoding="utf-8")


@contextmanager
def _gateway(tmp_path: Path, *, delay: float = 0.4,
             content_hook: Callable[[dict], tuple[str, str]] | None = None,
             send_hook: Callable[[Any, int, dict], None] | None = None,
             on_request: Callable[[], None] | None = None):
    log_path = tmp_path / "gateway.jsonl"
    full_log_path = tmp_path / "gateway_full.jsonl"
    original_build = d0_fake_llm_server.build_content
    original_send = d0_fake_llm_server.Handler._send
    original_record = d0_fake_llm_server.Handler._record
    original_post = d0_fake_llm_server.Handler.do_POST

    def record(handler, body, content, kind):
        original_record(handler, body, content, kind)
        messages = body.get("messages") or []
        row = {
            "at": time.time(), "kind": kind,
            "system": "\n".join(str(m.get("content") or "") for m in messages
                                if m.get("role") == "system"),
            "user": "\n".join(str(m.get("content") or "") for m in messages
                              if m.get("role") == "user"),
        }
        try:
            with handler.server.log_lock:
                with full_log_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass

    d0_fake_llm_server.Handler._record = record
    if on_request is not None:
        def do_post(handler):
            on_request()
            return original_post(handler)

        d0_fake_llm_server.Handler.do_POST = do_post
    if content_hook is not None:
        d0_fake_llm_server.build_content = content_hook
    if send_hook is not None:
        d0_fake_llm_server.Handler._send = send_hook
    server = d0_fake_llm_server.serve(0, str(log_path), delay)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", log_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        d0_fake_llm_server.build_content = original_build
        d0_fake_llm_server.Handler._send = original_send
        d0_fake_llm_server.Handler._record = original_record
        d0_fake_llm_server.Handler.do_POST = original_post


def _seed_job(data_dir: Path, job_id: str, paragraphs: list[str], *,
              concurrency: int = 1, batch_profile: str = "保守") -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(f"{job_id}.txt")
    state.update({
        "target_lang": "简体中文", "auto_term": False, "use_tm": False,
        "enable_understanding": False, "enable_review": False,
        "enable_annotate": False, "report_enabled": False,
        "strict_terminology_governance": False, "knowledge_feedback": False,
        "style_rules": "", "segmentation_mode": "sentence",
        "translation_concurrency": concurrency, "batch_profile": batch_profile,
        "enable_source_cleanup": False,
        "delivery_config": core.default_delivery_config(),
    })
    core.save_job_state(job_id, state)
    core.save_source(job_id, ("\n\n".join(paragraphs) + "\n").encode("utf-8"))


def _runtime(data_dir: Path, job_id: str) -> dict:
    try:
        return json.loads((data_dir / job_id / "runtime_state.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _wait_until(predicate: Callable[[], bool], timeout: float = 60.0,
                interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _translation_requests(log_path: Path) -> list[dict]:
    full_path = log_path.with_name("gateway_full.jsonl")
    source = full_path if full_path.is_file() else log_path
    try:
        lines = source.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        system = str(entry.get("system_prompt_excerpt") or entry.get("system") or "")
        user = str(entry.get("user_prompt_excerpt") or entry.get("user") or "")
        if "专业翻译人员" not in system:
            continue
        if "以下译文未通过检查" in user:
            continue
        if full_path.is_file():
            found.append({**entry, "user_prompt": user, "system_prompt": system})
        else:
            found.append(entry)
    return found


def _interrupt(proc: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        sig = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGINT)
        proc.send_signal(sig)
    else:
        proc.send_signal(signal.SIGINT)


def _paragraphs(count: int = 8, *, long: bool = False) -> list[str]:
    tail = (" discusses ecological restoration and adaptive monitoring in careful "
            "detail across several connected clauses." * (8 if long else 1))
    return [f"Unique sentence number {i}{tail}" for i in range(count)]


# ---------------------------------------------------------------------------
# run --detach + wait + pause/resume (cross-process)
# ---------------------------------------------------------------------------

def test_detached_run_survives_and_another_process_can_wait_pause_resume(tmp_path):
    data_dir = tmp_path / "data"
    paragraphs = _paragraphs(40)
    book = tmp_path / "book.txt"
    book.write_text("\n\n".join(paragraphs) + "\n", encoding="utf-8")
    request_seen = threading.Event()
    with _gateway(tmp_path, delay=0.4,
                  on_request=request_seen.set) as (url, log_path):
        _write_provider(data_dir, url)
        started = _run_cli([
            "run", str(book), "--target", "简体中文", "--preset", "fast",
            "--connection", "stub", "--detach", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert started.returncode == 0, (started.stdout, started.stderr)
        payload = _json(started)
        job_id = payload["job_id"]
        assert payload["detached"] is True
        assert isinstance(payload["pid"], int) and payload["pid"] > 0
        # The initiating CLI process has already exited; the detached worker
        # must still be alive and finish the task in another process.
        assert payload.get("worker_alive") is True
        assert payload["status"] not in {"completed", "failed", "cancelled"}
        # On slow Windows runners the pause command can start before the first
        # batch reaches the endpoint.  Wait for that first request (its response
        # is delayed, so the job still has work left) instead of racing it.
        assert request_seen.wait(timeout=30.0), \
            "the job never issued a translation request"

        paused_request = _run_cli([
            "pause", job_id, "--json", "--data-dir", str(data_dir)], data_dir)
        assert paused_request.returncode == 0, (
            paused_request.stdout, paused_request.stderr)
        assert _json(paused_request)["requested"] is True
        paused = _run_cli([
            "wait", job_id, "--until", "human", "--timeout", "30", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert paused.returncode == 3, (paused.stdout, paused.stderr)
        paused_payload = _json(paused)
        assert paused_payload["status"] == "paused"
        assert paused_payload["reached"] == "human"
        assert paused_payload["worker_alive"] is True
        assert "continue" in paused_payload["runtime"]["available_actions"]

        # Pausing an already-paused live worker is invalid and reports the
        # actions that are legal right now.
        invalid = _run_cli([
            "pause", job_id, "--json", "--data-dir", str(data_dir)], data_dir)
        assert invalid.returncode == 2
        error = _json(invalid)["error"]
        assert error["code"] == "invalid_operation"
        assert error["current_status"] == "paused"
        assert error["worker_alive"] is True
        assert "continue" in error["available_actions"]
        assert error["next_command"] == f"folith status {job_id} --json"

        requests_before = _translation_requests(log_path)
        assert requests_before, "the job never issued a translation request"

        resumed = _run_cli([
            "resume", job_id, "--json", "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        resumed_payload = _json(resumed)
        assert resumed_payload["status"] == "completed"
        assert resumed_payload["progress"]["percent"] == 100

        requests_after = _translation_requests(log_path)
        assert len(requests_after) >= len(requests_before)
        # Completed translation batches were not requested a second time: at
        # most the remaining batches were sent after resume (never all again).
        assert len(requests_after) - len(requests_before) <= len(requests_before)


def test_detached_pause_preserves_locks_and_does_not_repeat_completed_batches(tmp_path):
    data_dir = tmp_path / "data"
    paragraphs = _paragraphs(8, long=True)
    with _gateway(tmp_path, delay=2.0) as (url, log_path):
        _write_provider(data_dir, url)
        _seed_job(data_dir, "paused-job", paragraphs, concurrency=1,
                  batch_profile="保守")
        proc = _popen_cli([
            "resume", "paused-job", "--json", "--data-dir", str(data_dir)],
            data_dir)
        try:
            def _first_batch_persisted() -> bool:
                pairs = (core.load_job_state("paused-job") or {}).get("pairs") or []
                return 0 < len(pairs) < len(paragraphs)

            assert _wait_until(_first_batch_persisted, timeout=30.0), \
                "first batch was not persisted"
            pause = _run_cli([
                "pause", "paused-job", "--json", "--data-dir", str(data_dir)],
                data_dir)
            assert pause.returncode == 0, (pause.stdout, pause.stderr)
            assert _wait_until(
                lambda: _runtime(data_dir, "paused-job").get("status") == "paused",
                timeout=30.0), "job did not pause at the batch boundary"
            pairs = (core.load_job_state("paused-job") or {}).get("pairs") or []
            assert 0 < len(pairs) < len(paragraphs)
            core.OUTPUT_DIR = data_dir
            first_targets = [str(pair.get("target") or "") for pair in pairs]

            before = len(_translation_requests(log_path))
            resumed = _run_cli([
                "resume", "paused-job", "--json", "--data-dir", str(data_dir)],
                data_dir)
            assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
            assert _json(resumed)["status"] == "completed"
            after = len(_translation_requests(log_path))
            # Only the remaining batch(es) were requested; the completed ones
            # were already committed and must not be repeated.
            remaining = (len(paragraphs) - len(pairs) + 3) // 4
            assert after - before == remaining
            final_pairs = (core.load_job_state("paused-job") or {}).get("pairs") or []
            assert len(final_pairs) == len(paragraphs)
            assert [str(pair.get("target") or "") for pair in final_pairs[:len(pairs)]] \
                == first_targets
            assert proc.wait(timeout=60) in (0, 3, 4)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()


# ---------------------------------------------------------------------------
# foreground Ctrl-C checkpoint + resume
# ---------------------------------------------------------------------------

def test_foreground_ctrl_c_saves_progress_and_resume_keeps_lock(tmp_path):
    data_dir = tmp_path / "data"
    paragraphs = _paragraphs(8, long=True)
    with _gateway(tmp_path, delay=0.6) as (url, log_path):
        _write_provider(data_dir, url)
        _seed_job(data_dir, "interrupt-job", paragraphs, concurrency=1,
                  batch_profile="保守")
        proc = _popen_cli([
            "resume", "interrupt-job", "--json", "--data-dir", str(data_dir)],
            data_dir)
        try:
            def _first_batch_committed() -> bool:
                pairs = (core.load_job_state("interrupt-job") or {}).get("pairs") or []
                return len(pairs) >= 4 and len(pairs) < len(paragraphs)

            assert _wait_until(_first_batch_committed, timeout=30.0), \
                "first translation batch was not committed"
            _interrupt(proc)
            stdout, stderr = proc.communicate(timeout=40)
            assert proc.returncode == 4, (stdout, stderr, proc.returncode)
            error = json.loads(stdout.splitlines()[0])["error"]
            assert error["code"] == "interrupted"
            runtime = _runtime(data_dir, "interrupt-job")
            assert runtime.get("status") == "interrupted"
            pairs_before = (core.load_job_state("interrupt-job") or {}).get("pairs") or []
            assert 0 < len(pairs_before) < len(paragraphs)
            completed_indices = {
                int(re.search(r"number (\d+)", str(pair.get("source") or "")).group(1))
                for pair in pairs_before
            }
            core.OUTPUT_DIR = data_dir
            locked_target = str(pairs_before[0].get("target") or "")
            segment_locks.lock_segment("interrupt-job", 0)
            resume_started_at = time.time()

            resumed = _run_cli([
                "resume", "interrupt-job", "--json", "--data-dir", str(data_dir)],
                data_dir)
            assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
            assert _json(resumed)["status"] == "completed"
            requested_after = set()
            for entry in _translation_requests(log_path):
                if float(entry.get("at") or 0) < resume_started_at:
                    continue
                prompt = str(entry.get("user_prompt") or
                             entry.get("user_prompt_excerpt") or "")
                for match in re.finditer(
                        r"(?m)^\s*\d+[.)、]\s*Unique sentence number (\d+)", numbered_prompt(prompt)):
                    requested_after.add(int(match.group(1)))
            assert requested_after.isdisjoint(completed_indices), (
                requested_after, completed_indices)
            assert requested_after, "resume issued no translation request"
            final_pairs = (core.load_job_state("interrupt-job") or {}).get("pairs") or []
            assert len(final_pairs) == len(paragraphs)
            assert segment_locks.is_locked(final_pairs[0])
            assert str(final_pairs[0].get("target") or "") == locked_target
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


# ---------------------------------------------------------------------------
# cancel + failed-step retry
# ---------------------------------------------------------------------------

def test_cancel_stops_after_batch_boundary_and_keeps_completed_segments(tmp_path):
    data_dir = tmp_path / "data"
    paragraphs = _paragraphs(24, long=True)
    with _gateway(tmp_path, delay=1.0) as (url, _log_path):
        _write_provider(data_dir, url)
        _seed_job(data_dir, "cancel-job", paragraphs, concurrency=1,
                  batch_profile="保守")
        proc = _popen_cli([
            "resume", "cancel-job", "--json", "--data-dir", str(data_dir)],
            data_dir)
        try:
            assert _wait_until(
                lambda: _runtime(data_dir, "cancel-job").get("status") == "running",
                timeout=30.0)
            cancelled = _run_cli([
                "cancel", "cancel-job", "--json", "--data-dir", str(data_dir)],
                data_dir)
            assert cancelled.returncode == 0, (cancelled.stdout, cancelled.stderr)
            payload = _json(cancelled)
            assert payload["requested"] is True
            assert _wait_until(
                lambda: _runtime(data_dir, "cancel-job").get("status")
                in {"cancelled", "cancelling"}, timeout=30.0)
            stdout, stderr = proc.communicate(timeout=40)
            assert proc.returncode in (0, 4), (proc.returncode, stdout, stderr)
            assert _wait_until(
                lambda: _runtime(data_dir, "cancel-job").get("status") == "cancelled",
                timeout=30.0)
            pairs = (core.load_job_state("cancel-job") or {}).get("pairs") or []
            assert len(pairs) < len(paragraphs)
            assert all(pair.get("target") for pair in pairs)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


def test_retry_only_reruns_failed_step_and_keeps_locked_segments(tmp_path):
    data_dir = tmp_path / "data"
    paragraphs = [
        f"Unique sentence number {i} " + (
            "discusses ecological restoration and monitoring in detail. " * 8)
        for i in range(8)
    ]
    state: dict[str, object] = {"translations": 0, "fail": True,
                                "requested": set()}
    original_build = d0_fake_llm_server.build_content
    original_send = d0_fake_llm_server.Handler._send

    def is_translation(body: dict) -> bool:
        messages = body.get("messages") or []
        system = "\n".join(str(m.get("content") or "") for m in messages
                           if m.get("role") == "system")
        user = "\n".join(str(m.get("content") or "") for m in messages
                         if m.get("role") == "user")
        return "专业翻译人员" in system and "以下译文未通过检查" not in user

    def current_indices(body: dict) -> set[int]:
        messages = body.get("messages") or []
        user = "\n".join(str(m.get("content") or "") for m in messages
                         if m.get("role") == "user")
        part = user[user.rfind("【待翻译段落"):]
        return {int(match.group(1)) for match in re.finditer(
            r"(?m)^\s*\d+[.)、]\s*Unique sentence number (\d+)", numbered_prompt(part))}

    def build(body: dict):
        if is_translation(body):
            state["translations"] = int(state["translations"]) + 1
            indices = current_indices(body)
            if state["fail"] and any(index >= 4 for index in indices):
                raise RuntimeError("simulated translation failure")
            requested = state["requested"]
            assert isinstance(requested, set)
            requested.update(indices)
        return original_build(body)

    def send(handler, status: int, payload: dict):
        if status == 500 and state["fail"]:
            status = 400
        return original_send(handler, status, payload)

    with _gateway(tmp_path, delay=0.05, content_hook=build) as (url, _log_path):
        # `send` hook is installed below the gateway context's send_hook default.
        d0_fake_llm_server.Handler._send = send
        _write_provider(data_dir, url)
        _seed_job(data_dir, "retry-job", paragraphs, concurrency=1,
                  batch_profile="保守")
        failed = _run_cli([
            "resume", "retry-job", "--json", "--data-dir", str(data_dir)],
            data_dir)
        assert failed.returncode == 1, (failed.stdout, failed.stderr)
        assert _json(failed)["error"]["code"] == "execution_failed"
        assert _runtime(data_dir, "retry-job").get("status") == "failed"
        first_pairs = (core.load_job_state("retry-job") or {}).get("pairs") or []
        assert 0 < len(first_pairs) < len(paragraphs)
        completed_indices = {
            int(re.search(r"number (\d+)", str(pair.get("source") or "")).group(1))
            for pair in first_pairs
        }
        core.OUTPUT_DIR = data_dir
        locked_target = str(first_pairs[0].get("target") or "")
        segment_locks.lock_segment("retry-job", 0)

        state["fail"] = False
        requested_before_retry = set(state["requested"])  # type: ignore[arg-type]
        state["requested"] = set()
        retried = _run_cli([
            "retry", "retry-job", "--json", "--data-dir", str(data_dir)],
            data_dir)
        assert retried.returncode == 0, (retried.stdout, retried.stderr)
        payload = _json(retried)
        assert payload["status"] == "completed"
        requested_after_retry = set(state["requested"])  # type: ignore[arg-type]
        assert requested_after_retry, "retry issued no translation request"
        assert requested_after_retry.isdisjoint(completed_indices), (
            requested_after_retry, completed_indices, requested_before_retry)
        final_pairs = (core.load_job_state("retry-job") or {}).get("pairs") or []
        assert len(final_pairs) == len(paragraphs)
        assert segment_locks.is_locked(final_pairs[0])
        assert str(final_pairs[0].get("target") or "") == locked_target


# ---------------------------------------------------------------------------
# invalid operations and live-paused resume integration
# ---------------------------------------------------------------------------

def test_invalid_operations_report_stable_error_and_available_actions(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir, "http://127.0.0.1:9/v1")
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state("done.txt")
    state.update({
        "target_lang": "简体中文", "p1_done": True, "p2_done": True,
        "report_enabled": False, "delivery_status": "draft",
        "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        "delivery_config": core.default_delivery_config(),
    })
    from folith.storage import job_repository
    job_repository.save_job_state_atomic("done-job", state, output_dir=data_dir)
    for command in ("pause", "cancel", "retry"):
        result = _run_cli([
            command, "done-job", "--json", "--data-dir", str(data_dir)], data_dir)
        assert result.returncode == 2, (command, result.stdout, result.stderr)
        error = _json(result)["error"]
        assert error["code"] == "invalid_operation"
        assert error["current_status"] == "completed"
        assert "view" in error["available_actions"]
        assert error["next_command"] == "folith status done-job --json"

    # A paused checkpoint whose worker exited is distinguishable from a live
    # paused worker: worker_alive is false and `continue` is not offered.
    paused_dir = tmp_path / "paused-data"
    _write_provider(paused_dir, "http://127.0.0.1:9/v1")
    core.OUTPUT_DIR = paused_dir
    state = core.new_job_state("paused.txt")
    state.update({
        "target_lang": "简体中文", "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        "delivery_config": core.default_delivery_config(),
    })
    job_repository.save_job_state_atomic("paused-dead", state, output_dir=paused_dir)
    (paused_dir / "paused-dead" / "runtime_state.json").write_text(json.dumps({
        "status": "paused", "phase": "paused", "phase_label": "等待人工",
        "worker": {"owner_pid": None, "worker_id": None},
    }), encoding="utf-8")
    status = _run_cli([
        "status", "paused-dead", "--json", "--data-dir", str(paused_dir)], paused_dir)
    assert status.returncode == 0, (status.stdout, status.stderr)
    status_payload = _json(status)
    assert status_payload["worker_alive"] is False
    assert "continue" not in status_payload["runtime"]["available_actions"]
    assert "resume" in status_payload["runtime"]["available_actions"]
    invalid = _run_cli([
        "pause", "paused-dead", "--json", "--data-dir", str(paused_dir)], paused_dir)
    assert invalid.returncode == 2
    error = _json(invalid)["error"]
    assert error["code"] == "invalid_operation"
    assert error["worker_alive"] is False
    assert "resume" in error["available_actions"]
    assert "continue" not in error["available_actions"]


def test_live_paused_resume_uses_continue(monkeypatch, tmp_path):
    """resume on a paused worker that is still alive continues it (not job_busy)."""
    data_dir = tmp_path / "data"
    _write_provider(data_dir, "http://127.0.0.1:9/v1")
    _seed_job(data_dir, "live-paused", ["Hello world."])
    (data_dir / "live-paused" / "runtime_state.json").write_text(json.dumps({
        "status": "paused", "phase": "paused", "phase_label": "等待人工",
        "worker": {"owner_pid": 424242, "worker_id": "w1"},
    }), encoding="utf-8")
    calls = {"continue": 0}

    def fake_continue(job_id, values):
        calls["continue"] += 1
        core.update_runtime_state(job_id, status="running", phase="running")
        return True

    def fake_wait(job_id, resolved, on_started, reused, on_progress=None, **kwargs):
        if on_started is not None:
            on_started(job_id, True)
        return {
            "job_id": job_id, "status": "completed",
            "status_label": "已完成", "stage": "done",
            "progress": {"done": 1, "total": 1, "percent": 100},
            "active": False, "blocking_count": 0, "can_deliver": True,
            "next_action": "gui:x/delivery", "error": "",
            "usage": {}, "last_model_error": None,
            "reused": True, "dry_run": False, "plan": None,
        }

    monkeypatch.setattr(cli_run, "worker_alive", lambda job_id: True)
    monkeypatch.setattr(cli_run, "continue_job_command", fake_continue)
    monkeypatch.setattr(cli_run, "_wait", fake_wait)
    result = cli_run.resume_job("live-paused", data_dir)
    assert calls["continue"] == 1
    assert result["status"] == "completed"
