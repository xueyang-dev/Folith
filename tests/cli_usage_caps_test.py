"""#468 D2: usage-cap CLI flags, JSON/events reporting and cap stop behavior.

Every test uses temporary data directories and a local deterministic endpoint;
no real provider or user data is touched.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import usage as usage_module  # noqa: E402
from folith import usage_caps  # noqa: E402
from folith.application import cli_background, cli_run  # noqa: E402
from folith.storage import job_repository  # noqa: E402
from scripts import d0_fake_llm_server  # noqa: E402

KEY = "stub-key"
PROVIDER = "自定义中转站"
MODEL = "stub-model"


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
    return env


def _run_cli(args: list[str], data_dir: Path, *,
             timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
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


def _events(result: subprocess.CompletedProcess[str]) -> list[dict]:
    events = []
    for line in result.stderr.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        assert isinstance(event, dict), (line, event)
        events.append(event)
    return events


def _write_provider(data_dir: Path, url: str = "http://127.0.0.1:9/v1") -> None:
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
def _gateway(tmp_path: Path, *, delay: float = 0.05):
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
        rows = [json.loads(line) for line in
                log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return []
    return rows


def _paragraphs(count: int = 16) -> list[str]:
    tail = (" discusses ecological restoration and adaptive monitoring in careful "
            "detail across several connected clauses." * 8)
    return [f"Unique sentence number {i}{tail}" for i in range(count)]


def _wait_until(predicate: Callable[[], bool], timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def _runtime(data_dir: Path, job_id: str) -> dict:
    try:
        return json.loads((data_dir / job_id / "runtime_state.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _mixed_ledger() -> dict:
    ledger = usage_module.empty_usage()
    usage_module.record_call(
        ledger, role="translation", provider="OpenAI", model="gpt-5",
        system_prompt="system", user_prompt="user", completion="译文",
        usage={"prompt_tokens": 100, "completion_tokens": 20,
               "total_tokens": 120, "cached_tokens": 40,
               "reasoning_tokens": 7},
        latency_seconds=0.25, success=True)
    usage_module.record_call(
        ledger, role="review", provider="OpenAI", model="gpt-5",
        system_prompt="审校提示词" * 8, user_prompt="原文", completion="通过",
        usage=None, latency_seconds=0.5, success=True)
    return ledger


def _seed_job(data_dir: Path, job_id: str, *, ledger: dict | None = None,
              complete: bool = True) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(f"{job_id}.txt")
    state.update({
        "target_lang": "简体中文", "auto_term": False, "use_tm": False,
        "enable_understanding": False, "enable_review": False,
        "enable_annotate": False, "report_enabled": False,
        "strict_terminology_governance": False, "knowledge_feedback": False,
        "translation_concurrency": 1, "batch_profile": "保守",
        "enable_source_cleanup": False,
        "delivery_config": core.default_delivery_config(),
        "paras": ["One sentence."],
        "pairs": [{"source": "One sentence.", "target": "一句话。"}],
        "p1_done": complete, "p2_done": complete,
    })
    if ledger is not None:
        state["llm_usage"] = ledger
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)


def _seed_pending_job(data_dir: Path, job_id: str, paragraphs: list[str]) -> None:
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
    core.save_job_state(job_id, state)
    core.save_source(job_id, ("\n\n".join(paragraphs) + "\n").encode("utf-8"))


@pytest.mark.parametrize("command", ["run", "resume", "retry"])
@pytest.mark.parametrize("flag,value,unsupported", [
    ("--max-usd", "10", True),
    ("--max-usd", "0", True),
    ("--max-calls", "0", False),
    ("--max-calls", "-3", False),
    ("--max-calls", "1.5", False),
    ("--max-calls", "abc", False),
    ("--max-tokens", "0", False),
    ("--max-tokens", "-1", False),
    ("--max-tokens", "1.5", False),
    ("--max-tokens", "ten", False),
    ("--max-calls", "9" * 5000, False),
    ("--max-tokens", "9" * 5000, False),
])
def test_cap_arguments_reject_usd_and_invalid_numbers(tmp_path, command,
                                                      flag, value, unsupported):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    book = tmp_path / "book.txt"
    book.write_text("One sentence.\n", encoding="utf-8")
    target = str(book) if command == "run" else "job-x"
    args = [command, target, flag, value, "--json", "--data-dir", str(data_dir)]
    if command == "run":
        args.insert(-2, "--dry-run")
    result = _run_cli(args, data_dir)
    assert result.returncode == 2, (result.stdout, result.stderr)
    error = _json(result)["error"]
    assert error["code"] == "invalid_arguments"
    if unsupported:
        assert "--max-usd" in error["message"] and "暂不支持" in error["message"]
    else:
        assert flag in error["message"]
    assert not any(data_dir.iterdir())


def test_status_usage_and_events_report_caps_used_warning_and_exceeded(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _seed_job(data_dir, "job-capped", ledger=_mixed_ledger())
    _seed_job(data_dir, "job-plain", ledger=_mixed_ledger())
    _seed_job(data_dir, "job-empty")
    usage_caps.set_caps("job-capped", max_calls=10)
    announced: list[str] = []
    original_announce = usage_caps._announce
    usage_caps._announce = lambda job, text, name: announced.append(name)
    try:
        for _ in range(6):
            usage_caps.reserve("job-capped", prompt_chars=0)
        warning_usage = _json(_run_cli(
            ["usage", "job-capped", "--json", "--data-dir", str(data_dir)],
            data_dir))
        warning_status = _json(_run_cli(
            ["status", "job-capped", "--json", "--data-dir", str(data_dir)],
            data_dir))
        assert warning_usage["caps"]["max_calls"] == 10
        assert warning_usage["caps"]["max_tokens"] is None
        assert warning_usage["caps"]["used"]["calls"] == 8
        assert warning_usage["caps"]["warning"] is True
        assert warning_usage["caps"]["warned"] is True
        assert warning_usage["caps"]["exceeded"] is False
        assert warning_usage["caps"]["used"]["reported"]["calls"] == 1
        assert warning_usage["caps"]["used"]["reported"]["tokens"] == 120
        assert warning_usage["caps"]["used"]["estimated"]["calls"] == 1
        assert (warning_usage["caps"]["used"]["estimated"]["tokens"]
                == warning_usage["estimated"]["total_tokens"] > 0)
        assert warning_status["usage"]["caps"] == warning_usage["caps"]

        events = _events(_run_cli(
            ["status", "job-capped", "--json", "--events", "jsonl",
             "--data-dir", str(data_dir)], data_dir))
        usage_events = [event for event in events if event["type"] == "usage"]
        assert usage_events, events
        assert usage_events[-1]["usage"]["caps"]["max_calls"] == 10
        assert usage_events[-1]["caps"]["used"]["calls"] == 8
        assert usage_events[-1]["caps"]["warning"] is True
        assert any(event.get("code") == "usage_cap_warning" for event in events)

        for _ in range(2):
            usage_caps.reserve("job-capped", prompt_chars=0)
        exceeded = _json(_run_cli(
            ["usage", "job-capped", "--json", "--data-dir", str(data_dir)],
            data_dir))
        assert exceeded["caps"]["used"]["calls"] == 10
        assert exceeded["caps"]["warning"] is True
        assert exceeded["caps"]["exceeded"] is True
        with pytest.raises(usage_caps.UsageCapReachedError):
            usage_caps.reserve("job-capped", prompt_chars=0)
        assert announced and set(announced) == {"usage_cap_warning"}
    finally:
        usage_caps._announce = original_announce

    plain = _json(_run_cli(
        ["usage", "job-plain", "--json", "--data-dir", str(data_dir)], data_dir))
    assert plain["caps"]["configured"] is False
    assert plain["caps"]["max_calls"] is None and plain["caps"]["max_tokens"] is None
    assert plain["caps"]["warning"] is False and plain["caps"]["exceeded"] is False
    assert plain["caps"]["used"]["calls"] == 2
    assert plain["caps"]["used"]["reported"]["tokens"] == 120
    empty = _json(_run_cli(
        ["usage", "job-empty", "--json", "--data-dir", str(data_dir)], data_dir))
    assert empty["caps"]["used"]["reported"]["tokens"] is None
    assert empty["caps"]["used"]["estimated"]["tokens"] is None


def test_foreground_run_stops_at_cap_and_resume_raises_it_without_extra_requests(
        tmp_path):
    data_dir = tmp_path / "data"
    book = tmp_path / "book.txt"
    book.write_text("\n\n".join(_paragraphs()) + "\n", encoding="utf-8")
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        result = _run_cli([
            "run", str(book), "--target", "简体中文", "--preset", "fast",
            "--connection", "stub", "--max-calls", "1", "--json",
            "--events", "jsonl", "--data-dir", str(data_dir)], data_dir)
        assert result.returncode == 3, (result.stdout, result.stderr)
        payload = _json(result)
        error = payload["error"]
        assert error["code"] == "usage_cap_reached"
        assert error["job_id"] == payload["job_id"]
        assert "resume" in error["next_command"]
        assert payload["job_id"] in error["next_command"]
        assert error["details"]["usage_caps"]["exceeded"] is True
        events = _events(result)
        assert any(event["type"] == "usage"
                   and event["usage"]["caps"]["max_calls"] == 1
                   and event["usage"]["caps"]["exceeded"] is True
                   for event in events)
        assert any(event.get("code") == "usage_cap_reached" for event in events)
        assert events[-1]["error_code"] == "usage_cap_reached"
        assert events[-1]["exit_code"] == 3
        job_id = payload["job_id"]

        status = _json(_run_cli(
            ["status", job_id, "--json", "--data-dir", str(data_dir)], data_dir))
        assert status["status"] == "paused"
        caps = status["usage"]["caps"]
        assert caps["configured"] is True
        assert (caps["max_calls"], caps["max_tokens"]) == (1, None)
        assert caps["used"]["calls"] == 1
        assert caps["warning"] is True and caps["exceeded"] is True

        stayed = _run_cli([
            "resume", job_id, "--json", "--data-dir", str(data_dir)], data_dir)
        assert stayed.returncode == 3, (stayed.stdout, stayed.stderr)
        stayed_error = _json(stayed)["error"]
        assert stayed_error["code"] == "usage_cap_reached"
        assert stayed_error["job_id"] == job_id
        assert _runtime(data_dir, job_id).get("status") == "paused"

        before = len(_requests(log_path))
        resumed = _run_cli([
            "resume", job_id, "--max-calls", "200", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        resumed_payload = _json(resumed)
        assert resumed_payload["status"] == "completed"
        assert resumed_payload["usage"]["caps"]["max_calls"] == 200
        assert resumed_payload["usage"]["caps"]["exceeded"] is False
        assert len(_requests(log_path)) > before

        final_usage = _json(_run_cli(
            ["usage", job_id, "--json", "--data-dir", str(data_dir)], data_dir))
        assert final_usage["caps"]["max_calls"] == 200
        assert final_usage["caps"]["used"]["calls"] >= 1
        assert final_usage["caps"]["used"]["tokens"] > 0


def test_detached_run_applies_the_cap_to_the_background_worker(tmp_path):
    data_dir = tmp_path / "data"
    book = tmp_path / "book.txt"
    book.write_text("\n\n".join(_paragraphs()) + "\n", encoding="utf-8")
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        started = _run_cli([
            "run", str(book), "--target", "简体中文", "--preset", "fast",
            "--connection", "stub", "--detach", "--max-calls", "1", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert started.returncode == 0, (started.stdout, started.stderr)
        payload = _json(started)
        job_id = payload["job_id"]
        assert payload["detached"] is True

        def _paused_at_cap() -> bool:
            runtime = _runtime(data_dir, job_id)
            return (runtime.get("status") == "paused"
                    and runtime.get("error", {}).get("type") == "UsageCapReachedError")

        assert _wait_until(_paused_at_cap, timeout=60.0), \
            _runtime(data_dir, job_id)
        status = _json(_run_cli(
            ["status", job_id, "--json", "--data-dir", str(data_dir)], data_dir))
        caps = status["usage"]["caps"]
        assert status["status"] == "paused"
        assert caps["max_calls"] == 1 and caps["exceeded"] is True
        assert caps["used"]["calls"] == 1
        time.sleep(0.2)
        before = len(_requests(log_path))
        stayed = _run_cli([
            "resume", job_id, "--json", "--data-dir", str(data_dir)], data_dir)
        assert stayed.returncode == 3, (stayed.stdout, stayed.stderr)
        assert len(_requests(log_path)) == before

        resumed = _run_cli([
            "resume", job_id, "--max-calls", "200", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        assert _json(resumed)["status"] == "completed"
        assert len(_requests(log_path)) > before


def test_sequential_resume_hits_cap_after_one_request_and_keeps_progress(tmp_path):
    data_dir = tmp_path / "data"
    paragraphs = _paragraphs(8)
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        _seed_pending_job(data_dir, "job-seq", paragraphs)
        capped = _run_cli([
            "resume", "job-seq", "--max-calls", "1", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert capped.returncode == 3, (capped.stdout, capped.stderr)
        error = _json(capped)["error"]
        assert error["code"] == "usage_cap_reached"
        assert error["job_id"] == "job-seq"
        assert "resume" in error["next_command"]
        assert len(_requests(log_path)) == 1
        caps = _json(capped)["usage_caps"]
        assert caps["max_calls"] == 1 and caps["used"]["calls"] == 1
        assert caps["exceeded"] is True

        still_capped = _run_cli([
            "resume", "job-seq", "--json", "--data-dir", str(data_dir)], data_dir)
        assert still_capped.returncode == 3
        assert _json(still_capped)["error"]["code"] == "usage_cap_reached"
        assert len(_requests(log_path)) == 1

        resumed = _run_cli([
            "resume", "job-seq", "--max-calls", "50", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        payload = _json(resumed)
        assert payload["status"] == "completed"
        assert payload["usage"]["caps"]["max_calls"] == 50
        assert payload["usage"]["caps"]["exceeded"] is False
        assert len(_requests(log_path)) > 1


def test_resume_and_retry_apply_cap_flags(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _seed_job(data_dir, "job-complete")
    retry_dir = tmp_path / "retry-data"
    _seed_job(retry_dir, "job-failed", complete=False)
    (retry_dir / "job-failed" / "runtime_state.json").write_text(json.dumps({
        "status": "failed", "phase": "failed", "phase_label": "步骤失败",
        "worker": {"owner_pid": None, "worker_id": None},
    }), encoding="utf-8")

    resumed = _run_cli([
        "resume", "job-complete", "--max-calls", "7", "--json",
        "--data-dir", str(data_dir)], data_dir)
    assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
    assert _json(resumed)["usage"]["caps"]["max_calls"] == 7

    retried = _run_cli([
        "retry", "job-failed", "--max-tokens", "1234", "--json",
        "--data-dir", str(retry_dir)], retry_dir)
    assert retried.returncode == 2, (retried.stdout, retried.stderr)
    assert _json(retried)["error"]["code"] == "connection_missing"
    status = _json(_run_cli(
        ["status", "job-failed", "--json", "--data-dir", str(retry_dir)], retry_dir))
    assert status["usage"]["caps"]["max_tokens"] == 1234
    assert status["usage"]["caps"]["max_calls"] is None


def test_saved_cap_failure_is_an_error_and_does_not_start(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _seed_job(data_dir, "job-busy", complete=False)
    monkeypatch.setattr(usage_caps, "set_caps", lambda *args, **kwargs: False)
    started: list[str] = []
    monkeypatch.setattr(cli_run, "resume_job_command",
                        lambda job_id, sources: started.append(job_id))
    with pytest.raises(cli_run.CliCommandError) as caught:
        cli_run.resume_job("job-busy", data_dir, max_calls=3)
    assert caught.value.code == "execution_failed"
    assert caught.value.exit_code in (None, 1)
    assert started == []

    book = tmp_path / "book.txt"
    book.write_text("One sentence.\n", encoding="utf-8")
    spawned: list[str] = []
    monkeypatch.setattr(cli_background, "_spawn_worker",
                        lambda *args, **kwargs: spawned.append("spawned"))
    with pytest.raises(cli_run.CliCommandError) as detached:
        cli_background.detached_run_job(
            str(book), data_dir, target_lang="简体中文", preset="fast",
            connection="stub", max_calls=3)
    assert detached.value.code == "execution_failed"
    assert spawned == []

@pytest.mark.parametrize("delay", [0.05, 0.4])
@pytest.mark.parametrize("cap", [2, 4, 6])
def test_usage_cap_stop_commits_paid_translations_without_resending(
        tmp_path, cap, delay):
    data_dir = tmp_path / "data"
    book = tmp_path / "book.txt"
    book.write_text("\n\n".join(_paragraphs()) + "\n", encoding="utf-8")
    with _gateway(tmp_path, delay=delay) as (url, log_path):
        _write_provider(data_dir, url)
        result = _run_cli([
            "run", str(book), "--target", "简体中文", "--preset", "fast",
            "--connection", "stub", "--max-calls", str(cap), "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert result.returncode == 3, (result.stdout, result.stderr)
        payload = _json(result)
        error = payload["error"]
        assert error["code"] == "usage_cap_reached"
        assert "增加费用" in error["hint"]
        assert "征得用户同意" in error["hint"]
        assert "--max-calls" not in error["next_command"]
        job_id = payload["job_id"]
        sent_before = len(_requests(log_path))
        counted = json.loads(
            (data_dir / job_id / "usage_caps.json").read_text(encoding="utf-8"))["calls"]
        assert sent_before == counted == cap

        state = json.loads(
            (data_dir / job_id / "state.json").read_text(encoding="utf-8"))
        translated = sum(bool((pair or {}).get("target"))
                         for pair in state.get("pairs") or [])
        assert translated > 0
        assert state.get("findings")
        assert all(not pair.get("reviewed") for pair in state.get("pairs") or [])
        assert all(overlay.get("status") != "accepted"
                   for overlay in state.get("repair_overlays") or [])

        resumed = _run_cli([
            "resume", job_id, "--max-calls", "500", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        final_state = json.loads(
            (data_dir / job_id / "state.json").read_text(encoding="utf-8"))
        assert all(bool(pair.get("target"))
                   for pair in final_state.get("pairs") or [])
        assert len(_requests(log_path)) <= 16


def test_review_cap_stop_keeps_translation_without_marking_reviewed(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _seed_pending_job(data_dir, "job-review-cap", _paragraphs())
    core.OUTPUT_DIR = data_dir
    state = core.load_job_state("job-review-cap")
    state.update(enable_review=True, review_mode="always")
    core.save_job_state("job-review-cap", state)
    with _gateway(tmp_path) as (url, log_path):
        _write_provider(data_dir, url)
        capped = _run_cli([
            "resume", "job-review-cap", "--max-calls", "2", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert capped.returncode == 3, (capped.stdout, capped.stderr)
        assert _json(capped)["error"]["code"] == "usage_cap_reached"
        capped_state = json.loads(
            (data_dir / "job-review-cap" / "state.json").read_text(encoding="utf-8"))
        translated = sum(bool((pair or {}).get("target"))
                         for pair in capped_state.get("pairs") or [])
        assert translated > 0
        assert capped_state.get("findings")
        pairs = capped_state.get("pairs") or []
        assert all(not pair.get("reviewed") for pair in pairs)
        assert all(not str(pair.get("review_status") or "").startswith("reviewed")
                   for pair in pairs)
        assert all(overlay.get("status") != "accepted"
                   for overlay in capped_state.get("repair_overlays") or [])
        sent_before = len(_requests(log_path))
        counted = json.loads(
            (data_dir / "job-review-cap" / "usage_caps.json").read_text(
                encoding="utf-8"))["calls"]
        assert sent_before == counted == 2
        paused_status = _run_cli([
            "status", "job-review-cap", "--json", "--data-dir", str(data_dir)],
            data_dir)
        paused_payload = _json(paused_status)
        assert paused_payload["missing_review_segments"] == 2
        assert "下一步是审校" in paused_payload["review_hint"]

        resumed = _run_cli([
            "resume", "job-review-cap", "--max-calls", "500", "--json",
            "--data-dir", str(data_dir)], data_dir)
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        assert len(_requests(log_path)) <= 24
        status = _run_cli([
            "status", "job-review-cap", "--json", "--data-dir", str(data_dir)],
            data_dir)
        for payload in (_json(resumed), _json(status)):
            assert payload["missing_review_segments"] == 0
            assert not payload.get("review_hint")
