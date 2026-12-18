"""#1055: long-book wait/run polling avoids repeated whole-book validation."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import core
from folith.application import cli_ops, cli_run, inspection
from folith.application.cli_run import CliCommandError
from folith.engine import delivery_state
from folith.storage import job_repository


def _tree(root: Path) -> dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        out[rel] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _seed(data_dir: Path, job_id: str, *, segments: int,
          findings: list[dict] | None = None,
          runtime_status: str = "running",
          extra: dict | None = None) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(f"long-{segments}.docx")
    pairs = [
        {"source": f"Sentence number {index} for benchmark.",
         "target": f"这是第 {index} 句的译文。"}
        for index in range(segments)
    ]
    state.update({
        "target_lang": "简体中文",
        "report_enabled": False,
        "p1_done": True,
        "p2_done": True,
        "delivery_status": "draft",
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "findings": list(findings or []),
        "review_stats": {},
    })
    state.update(extra or {})
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    job_dir = data_dir / job_id
    if runtime_status:
        now = datetime.now(timezone.utc)
        (job_dir / "runtime_state.json").write_text(json.dumps({
            "status": runtime_status,
            "phase": "translation_generation",
            "phase_label": "正在翻译",
            "operation_id": "translation_generation",
            "operation_label": "翻译批次",
            "completed_units": min(segments, 3),
            "total_units": segments,
            "started_at": (now - timedelta(seconds=2)).isoformat(),
            "last_progress_at": now.isoformat(),
            "last_heartbeat_at": now.isoformat(),
            "updated_at": now.isoformat(),
            "worker": {
                "owner_pid": os.getpid(),
                "worker_id": "test-worker",
                "lease_expires_at": (now + timedelta(seconds=60)).isoformat(),
            },
        }), encoding="utf-8")
    return job_dir


@pytest.fixture()
def validation_calls(monkeypatch):
    calls: list[dict] = []
    original = delivery_state.validate_delivery_translation_state

    def wrapped(state, **kwargs):
        calls.append({"pairs": len(state.get("pairs") or [])})
        return original(state, **kwargs)

    monkeypatch.setattr(
        delivery_state, "validate_delivery_translation_state", wrapped)
    return calls


@pytest.fixture()
def fake_wait_time(monkeypatch):
    class _Clock:
        now = 0.0
        sleeps: list[float] = []

    clock = _Clock()
    fake_time = type("FakeTime", (), {
        "monotonic": staticmethod(lambda: clock.now),
        "sleep": staticmethod(lambda seconds: (
            clock.sleeps.append(float(seconds)),
            setattr(clock, "now", clock.now + float(seconds)))),
    })
    monkeypatch.setattr(cli_ops, "time", fake_time)
    return clock


@pytest.mark.parametrize("segments", [10, 10_000])
def test_active_wait_and_status_use_lightweight_runtime_without_validation(
        tmp_path, monkeypatch, validation_calls, segments):
    data_dir = tmp_path / "data"
    job_id = f"job-{segments}"
    _seed(data_dir, job_id, segments=segments)
    before = _tree(data_dir)

    status = inspection.job_status_view(job_id, data_dir)
    assert status["status"] == "running"
    assert status["active"] is True
    assert status["can_deliver"] is False
    assert status["progress"] == {
        "done": 3, "total": segments,
        "percent": round(100 * 3 / segments),
    }
    assert validation_calls == []

    with pytest.raises(CliCommandError) as caught:
        cli_ops.wait_job(job_id, data_dir, until="human", timeout=0.1)
    assert caught.value.code == "interrupted" and caught.value.exit_code == 4
    assert validation_calls == [], "unchanged running poll must not validate"
    assert _tree(data_dir) == before


def test_wait_deadline_uses_controllable_clock_without_full_scan(
        tmp_path, monkeypatch, validation_calls, fake_wait_time):
    data_dir = tmp_path / "data"
    _seed(data_dir, "job-10k-clock", segments=10_000)
    with pytest.raises(CliCommandError) as caught:
        cli_ops.wait_job(
            "job-10k-clock", data_dir, until="human", timeout=0.1)
    assert caught.value.code == "interrupted" and caught.value.exit_code == 4
    assert fake_wait_time.now == pytest.approx(0.1)
    assert fake_wait_time.sleeps == [0.05, 0.05]
    assert validation_calls == []


def test_progress_updates_stay_timely_and_do_not_validate(
        tmp_path, monkeypatch, validation_calls, fake_wait_time):
    data_dir = tmp_path / "data"
    job_dir = _seed(data_dir, "job-progress", segments=10_000)
    runtime_path = job_dir / "runtime_state.json"
    seen: list[dict] = []
    original_sleep = cli_ops.time.sleep

    def sleep_and_advance(seconds):
        fake_wait_time.sleeps.append(float(seconds))
        fake_wait_time.now += float(seconds)
        if len(fake_wait_time.sleeps) == 1:
            runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
            now = datetime.now(timezone.utc)
            runtime.update({
                "operation_label": "正在翻译第 7 批",
                "completed_units": 7,
                "last_progress_at": now.isoformat(),
                "last_heartbeat_at": now.isoformat(),
                "worker": {
                    **runtime.get("worker", {}),
                    "lease_expires_at": (now + timedelta(seconds=60)).isoformat(),
                },
            })
            runtime_path.write_text(json.dumps(runtime), encoding="utf-8")

    monkeypatch.setattr(
        cli_ops, "time",
        type("FakeTime", (), {
            "monotonic": staticmethod(lambda: fake_wait_time.now),
            "sleep": staticmethod(sleep_and_advance),
        }))
    with pytest.raises(CliCommandError):
        cli_ops.wait_job(
            "job-progress", data_dir, until="human", timeout=0.25,
            on_progress=seen.append)
    assert len(seen) >= 2
    assert seen[0]["progress"]["done"] == 3
    assert seen[-1]["progress"]["done"] == 7
    assert "第 7 批" in seen[-1]["runtime"]["stage"]
    assert validation_calls == []
    assert original_sleep is not None


def test_completed_gate_is_cached_until_task_changes(
        tmp_path, monkeypatch, validation_calls):
    data_dir = tmp_path / "data"
    job_id = "job-completed-cache"
    _seed(
        data_dir, job_id, segments=10_000, runtime_status="",
        findings=[{"type": "check", "severity": "blocking",
                   "segment_index": 0, "summary": "needs review",
                   "resolved": False}])
    before = _tree(data_dir)
    first = cli_ops.wait_job(job_id, data_dir, until="human", timeout=1.0)
    assert first["status"] == "completed"
    assert first["reached"] == "human"
    assert first["blocking_count"] >= 1 and first["can_deliver"] is False
    assert len(validation_calls) == 1
    assert _tree(data_dir) == before

    repeat = cli_ops.wait_job(job_id, data_dir, until="human", timeout=1.0)
    assert repeat["reached"] == "human"
    assert repeat["blocking_count"] == first["blocking_count"]
    assert len(validation_calls) == 1, "unchanged terminal gate is cached"

    state = core.load_job_state(job_id)
    state["findings"] = []
    state["review_stats"] = {}
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    changed = cli_ops.wait_job(job_id, data_dir, until="done", timeout=1.0)
    assert changed["status"] == "completed"
    assert changed["reached"] == "done"
    assert changed["blocking_count"] == 0
    assert changed["can_deliver"] is True
    assert len(validation_calls) == 2
    assert changed["blocking_count"] != first["blocking_count"]


@pytest.mark.parametrize("status,until,expect_human", [
    ("paused", "human", True),
    ("waiting_manual", "human", True),
    ("failed", "done", False),
    ("cancelled", "done", False),
    ("interrupted", "any", False),
    ("stalled", "any", False),
])
def test_terminal_and_human_wait_paths_need_no_delivery_scan(
        tmp_path, validation_calls, status, until, expect_human):
    data_dir = tmp_path / "data"
    job_id = f"job-{status}"
    _seed(data_dir, job_id, segments=10_000, runtime_status=status)
    payload = cli_ops.wait_job(job_id, data_dir, until=until, timeout=1.0)
    assert payload["status"] == status
    assert payload["reached"] == ("human" if expect_human else "done")
    assert payload["can_deliver"] is False
    assert payload["blocking_count"] == 0
    assert validation_calls == []


def test_run_wait_polling_also_uses_lightweight_runtime(
        tmp_path, monkeypatch, validation_calls):
    data_dir = tmp_path / "data"
    _seed(data_dir, "job-run-poll", segments=10_000)
    seen: list[dict] = []

    class _StopPolling(Exception):
        pass

    monkeypatch.setattr(cli_run, "job_has_live_worker", lambda job_id: False)

    def on_progress(payload):
        seen.append(payload)
        raise _StopPolling()

    with pytest.raises(_StopPolling):
        cli_run._wait("job-run-poll", data_dir, None, False,
                      on_progress=on_progress)
    assert seen and seen[0]["status"] == "running"
    assert seen[0]["active"] is True
    assert validation_calls == []


def test_lightweight_preserves_page_scope_and_delivery_shape(
        tmp_path, validation_calls):
    data_dir = tmp_path / "data"
    _seed(
        data_dir, "job-page-scope", segments=10_000,
        extra={"page_range": "2-3", "source_total_pages": 4,
               "omitted_page_ranges": ["1", "4"], "omitted_page_count": 2})
    payload = inspection.job_status_view("job-page-scope", data_dir)
    assert payload["status"] == "running"
    assert payload["page_range"] == "2-3"
    assert payload["source_total_pages"] == 4
    assert payload["omitted_page_ranges"] == ["1", "4"]
    assert payload["partial_page_range"] is True
    assert payload["page_scope"]["omitted_pages"] == [1, 4]
    delivery = payload["delivery"]
    assert delivery["reason_codes"] == []
    assert delivery["page_scope"]["partial"] is True
    assert delivery["warnings"]
    assert validation_calls == []


def test_idle_incomplete_timeout_uses_clock_without_validation(
        tmp_path, validation_calls, fake_wait_time):
    data_dir = tmp_path / "data"
    _seed(data_dir, "job-idle-incomplete", segments=10_000,
          runtime_status="", extra={"p2_done": False})
    with pytest.raises(CliCommandError) as caught:
        cli_ops.wait_job(
            "job-idle-incomplete", data_dir, until="done", timeout=0.1)
    assert caught.value.code == "interrupted"
    assert fake_wait_time.now == pytest.approx(0.1)
    assert fake_wait_time.sleeps == [0.05, 0.05]
    assert validation_calls == []


@pytest.mark.parametrize("status,until", [
    ("failed", "human"),
    ("cancelled", "human"),
    ("interrupted", "human"),
    ("paused", "done"),
    ("waiting_manual", "done"),
    ("idle_incomplete", "done"),
])
def test_terminal_short_timeout_paths_use_clock_without_validation(
        tmp_path, validation_calls, fake_wait_time, status, until):
    data_dir = tmp_path / "data"
    job_id = f"job-short-{status}"
    _seed(data_dir, job_id, segments=10_000, runtime_status=status)
    with pytest.raises(CliCommandError) as caught:
        cli_ops.wait_job(job_id, data_dir, until=until, timeout=0.1)
    assert caught.value.code == "interrupted"
    assert fake_wait_time.now == pytest.approx(0.1)
    assert fake_wait_time.sleeps == [0.05, 0.05]
    assert validation_calls == []


def test_cache_does_not_keep_stale_gate_across_run_and_completion(
        tmp_path, validation_calls):
    data_dir = tmp_path / "data"
    job_id = "job-run-complete-cycle"
    job_dir = _seed(
        data_dir, job_id, segments=10_000, runtime_status="",
        findings=[{"type": "check", "severity": "blocking",
                   "segment_index": 0, "summary": "needs review",
                   "resolved": False}])
    blocked = cli_ops.wait_job(job_id, data_dir, until="human", timeout=1.0)
    assert blocked["blocking_count"] >= 1 and blocked["can_deliver"] is False
    assert len(validation_calls) == 1

    now = datetime.now(timezone.utc)
    (job_dir / "runtime_state.json").write_text(json.dumps({
        "status": "running", "phase": "translation_generation",
        "phase_label": "正在重新翻译", "operation_label": "翻译批次",
        "completed_units": 1, "total_units": 10_000,
        "last_progress_at": now.isoformat(),
        "last_heartbeat_at": now.isoformat(),
        "worker": {"owner_pid": os.getpid(), "worker_id": "test-worker",
                   "lease_expires_at": (now + timedelta(seconds=60)).isoformat()},
    }), encoding="utf-8")
    with pytest.raises(CliCommandError) as caught:
        cli_ops.wait_job(job_id, data_dir, until="human", timeout=0.1)
    assert caught.value.code == "interrupted"
    running_status = inspection.job_status_view(job_id, data_dir)
    assert running_status["status"] == "running"
    assert running_status["blocking_count"] == 0
    assert running_status["can_deliver"] is False
    assert len(validation_calls) == 1

    (job_dir / "runtime_state.json").unlink()
    completed = cli_ops.wait_job(job_id, data_dir, until="human", timeout=1.0)
    assert completed["status"] == "completed"
    assert completed["blocking_count"] == blocked["blocking_count"]
    assert len(validation_calls) == 1
