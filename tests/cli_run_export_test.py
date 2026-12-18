"""OC-31: CLI run/resume/export minimal slice, all offline on temporary dirs."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for entry in (str(ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import core  # noqa: E402
from cli_contract_test import _assert_matches_schema  # noqa: E402
from folith.application import cli_run  # noqa: E402
from folith.cli.schema import ERRORS  # noqa: E402
from folith.storage import job_repository  # noqa: E402

SYNTHETIC_KEY = "SYNTHETIC-CLI-RUN-8a2f4c"
URL_PASSWORD_AUTH = "RUNURLPW777"
URL_QUERY_AUTH = "RUNQUERY888"

_FAKE_SCRIPT = r'''
import sys
import core
import folith.application.cli_run as cli_run
from folith.cli import main

def _mark(job_id, filename="book.txt"):
    st = core.load_job_state(job_id) or core.new_job_state(filename)
    st.update({
        "p1_done": True, "p2_done": True, "report_enabled": False, "enable_annotate": False,
        "target_lang": st.get("target_lang") or "English",
        "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        "pipeline_config": {
            "target_lang": st.get("target_lang") or "English",
            "auto_term": True, "enable_review": False,
            "strict_terminology_governance": False, "use_tm": True,
            "enable_understanding": True, "translation_concurrency": 4,
            "batch_size": 4, "max_batch_chars": 2400,
            "segmentation_mode": "sentence", "knowledge_feedback": True,
        },
    })
    core.save_job_state(job_id, st)
    try:
        (core.job_dir(job_id) / "runtime_state.json").unlink()
    except OSError:
        pass
    return True

def fake_start(job_id, values, **kwargs):
    return _mark(job_id, kwargs.get("filename") or "book.txt")

def fake_resume(job_id, values):
    return _mark(job_id)

if "--no-start" in sys.argv:
    sys.argv.remove("--no-start")
    def fake_start(*args, **kwargs):
        raise AssertionError("start_job must not be called")
cli_run.start_job = fake_start
cli_run.resume_job_command = fake_resume
sys.exit(main(sys.argv[1:]))
'''


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old


def _env(data_dir: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if data_dir is not None:
        env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
        env.pop("FOLITH_OUTPUT_DIR", None)
    return env


def _run_cli(args: list[str], *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "folith.cli", *args],
                          cwd=str(ROOT), env=_env(data_dir), capture_output=True,
                          text=True, encoding="utf-8", check=False)


def _run_cli_stub(args: list[str], *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", _FAKE_SCRIPT, *args],
                          cwd=str(ROOT), env=_env(data_dir), capture_output=True,
                          text=True, encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    return json.loads(result.stdout)


def _write_provider(data_dir: Path, *, key: str = SYNTHETIC_KEY,
                    base_url: str = "http://127.0.0.1:9/v1",
                    connections: list[dict] | None = None,
                    top_level: bool = True) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    payload: dict = {}
    if top_level:
        payload.update({"provider": "OpenAI", "model": "gpt-5", "api_key": key,
                        "base_url": base_url})
    if connections is not None:
        payload["connections"] = connections
    (data_dir / "provider_config.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _seed_job(data_dir: Path, job_id: str, *, p2_done: bool = True,
              filename: str = "book.txt", pipeline_config: dict | None = None) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(filename)
    state.update({"target_lang": "English", "report_enabled": False,
                  "p1_done": True, "p2_done": p2_done, "delivery_status": "draft",
                  "paras": ["Hello world."],
                  "pairs": [{"source": "Hello world.", "target": "你好，世界。"}]})
    cfg = {k: False for k in core.DELIVERY_CONFIG_DEFAULTS}
    cfg.update({"deliver_tbx": True, "deliver_tmx": True, "deliver_jsonl": True})
    state["delivery_config"] = core.normalize_delivery_config(
        cfg, enable_report=False, enable_annotate=False)
    if pipeline_config:
        state["pipeline_config"] = dict(pipeline_config)
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    core.save_source(job_id, b"Hello world.\n")


def _tree_hash(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): (
        "dir" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest())
        for p in sorted(root.rglob("*"))}


def _schema_payload(data_dir: Path) -> dict:
    result = _run_cli(["schema", "--json"], data_dir=data_dir)
    assert result.returncode == 0, result.stderr
    return _json(result)


# ---------------------------------------------------------------------------
# run / resume
# ---------------------------------------------------------------------------

def test_run_dry_run_plan_is_offline_and_writes_nothing(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir, base_url=f"https://u:{URL_PASSWORD_AUTH}@relay.invalid/v1?key={URL_QUERY_AUTH}")
    book = tmp_path / "我的 书.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    before = _tree_hash(data_dir)
    result = _run_cli(["run", str(book), "--target", "English", "--preset", "standard",
                       "--dry-run", "--json", "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    schema = _schema_payload(data_dir)
    _assert_matches_schema(payload, next(e["result_schema"] for e in schema["commands"]
                                         if e["name"] == "run"), path="$.run")
    assert payload["dry_run"] is True and payload["plan"]["preset"] == "standard"
    assert payload["plan"]["target_lang"] == "English"
    assert payload["plan"]["effective_config"]["enable_review"] is False
    assert payload["plan"]["connection"] == "OpenAI · gpt-5"
    assert payload["plan"]["base_url"] == "https://relay.invalid/v1"
    assert payload["plan"]["privacy_blocked"] is False
    assert payload["plan"]["segment_count"] == 1
    assert payload["plan"]["estimated_calls"] > 0
    assert payload["plan"]["estimated_tokens"] > 0
    assert _tree_hash(data_dir) == before
    assert not (data_dir / payload["job_id"]).exists()
    human = _run_cli(["run", str(book), "--target", "English", "--preset", "standard",
                      "--dry-run", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "段数：1" in human.stdout
    assert "估算" in human.stdout
    assert "预计调用" in human.stdout
    assert _tree_hash(data_dir) == before
    stream = result.stdout + result.stderr
    for secret in (SYNTHETIC_KEY, URL_PASSWORD_AUTH, URL_QUERY_AUTH):
        assert secret not in stream


def test_run_dry_run_reports_unknown_when_source_cannot_be_estimated(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    broken = tmp_path / "损坏的.docx"
    broken.write_bytes(b"not a real docx zip")
    before = _tree_hash(data_dir)
    result = _run_cli(["run", str(broken), "--target", "English", "--dry-run", "--json",
                       "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    plan = _json(result)["plan"]
    assert plan["segment_count"] is None
    assert plan["estimated_calls"] is None
    assert plan["estimated_tokens"] is None
    assert _tree_hash(data_dir) == before
    human = _run_cli(["run", str(broken), "--target", "English", "--dry-run",
                      "--data-dir", str(data_dir)], data_dir=data_dir)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "未知" in human.stdout


def test_run_requires_saved_connection_and_never_decides_network_silently(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    before = _tree_hash(data_dir)
    result = _run_cli(["run", str(book), "--json", "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert result.returncode == 2
    error = _json(result)["error"]
    assert error["code"] == "connection_missing"
    assert error["hint"] and error["next_command"].startswith("folith ")
    assert _tree_hash(data_dir) == before

    _write_provider(data_dir, connections=[
        {"id": "conn-1", "name": "我的中转", "provider": "OpenAI", "model": "gpt-5",
         "api_key": SYNTHETIC_KEY, "base_url": "http://127.0.0.1:9/v1"}],
        top_level=False)
    named = _run_cli(["run", str(book), "--connection", "我的中转", "--target", "English",
                      "--dry-run", "--json", "--data-dir", str(data_dir)],
                     data_dir=data_dir)
    assert named.returncode == 0, named.stderr
    assert _json(named)["plan"]["connection"] == "我的中转"
    by_id = _run_cli(["run", str(book), "--connection", "conn-1", "--target", "English",
                      "--dry-run", "--json", "--data-dir", str(data_dir)],
                     data_dir=data_dir)
    assert by_id.returncode == 0, by_id.stderr
    missing = _run_cli(["run", str(book), "--connection", "nope", "--dry-run", "--json",
                        "--data-dir", str(data_dir)], data_dir=data_dir)
    assert missing.returncode == 2
    assert _json(missing)["error"]["code"] == "connection_missing"


def test_privacy_mode_blocks_external_connection_before_any_job_write(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir, base_url="https://relay.invalid/v1")
    (data_dir / "privacy_mode.json").write_text(json.dumps({"enabled": True}), encoding="utf-8")
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    before = _tree_hash(data_dir)
    dry = _run_cli(["run", str(book), "--target", "English", "--dry-run", "--json",
                    "--data-dir", str(data_dir)], data_dir=data_dir)
    assert dry.returncode == 0, dry.stderr
    plan = _json(dry)["plan"]
    assert plan["privacy_mode"] is True and plan["privacy_blocked"] is True
    assert plan["online"] is True
    actual = _run_cli(["run", str(book), "--target", "English", "--json",
                       "--data-dir", str(data_dir)], data_dir=data_dir)
    assert actual.returncode == 3
    error = _json(actual)["error"]
    assert error["code"] == "privacy_blocked"
    assert error["hint"] and error["next_command"]
    assert _tree_hash(data_dir) == before


def test_run_completes_prints_receipt_and_reuses_completed_job(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    result = _run_cli_stub(["run", str(book), "--target", "English", "--preset", "standard",
                            "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    assert payload["reused"] is False and payload["dry_run"] is False
    assert payload["status"] == "completed"
    assert payload["job_id"] and payload["usage"]["available"] is False
    receipt = [json.loads(line) for line in result.stderr.splitlines()
               if line.startswith("{") and '"type":"started"' in line]
    assert receipt and receipt[0]["job_id"] == payload["job_id"]
    schema = _schema_payload(data_dir)
    _assert_matches_schema(payload, next(e["result_schema"] for e in schema["commands"]
                                         if e["name"] == "run"), path="$.run")

    before = _tree_hash(data_dir)
    again = _run_cli_stub(["run", str(book), "--target", "English", "--preset", "standard",
                           "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert again.returncode == 0, again.stderr
    second = _json(again)
    assert second["reused"] is True and second["job_id"] == payload["job_id"]
    assert _tree_hash(data_dir) == before


def test_run_conflicting_configuration_reports_config_conflict(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    first = _run_cli_stub(["run", str(book), "--target", "English", "--preset", "standard",
                           "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert first.returncode == 0, first.stderr
    job_id = _json(first)["job_id"]
    state_before = (data_dir / job_id / "state.json").read_bytes()
    conflict = _run_cli_stub(["run", str(book), "--target", "English", "--preset", "precise",
                              "--no-start", "--json", "--data-dir", str(data_dir)],
                             data_dir=data_dir)
    assert conflict.returncode == 2
    error = _json(conflict)["error"]
    assert error["code"] == "config_conflict"
    assert error["hint"] and error["next_command"]
    assert (data_dir / job_id / "state.json").read_bytes() == state_before


def test_resume_unknown_busy_and_offline_completion(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    unknown = _run_cli(["resume", "missing-job", "--json", "--data-dir", str(data_dir)],
                       data_dir=data_dir)
    assert unknown.returncode == 2
    assert _json(unknown)["error"]["code"] == "job_not_found"

    _seed_job(data_dir, "job-resume")
    busy_dir = data_dir / "job-resume"
    (busy_dir / "runtime_state.json").write_text(json.dumps({
        "status": "running", "phase": "running", "worker": {"owner_pid": os.getpid()}}),
        encoding="utf-8")
    busy = _run_cli(["resume", "job-resume", "--json", "--data-dir", str(data_dir)],
                    data_dir=data_dir)
    assert busy.returncode == 1
    assert _json(busy)["error"]["code"] == "job_busy"

    # Clear the active status and complete through the offline stub.
    (busy_dir / "runtime_state.json").unlink()
    _seed_job(data_dir, "job-resume", p2_done=False)
    resumed = _run_cli_stub(["resume", "job-resume", "--json", "--data-dir", str(data_dir)],
                            data_dir=data_dir)
    assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
    payload = _json(resumed)
    assert payload["job_id"] == "job-resume" and payload["status"] == "completed"
    schema = _schema_payload(data_dir)
    _assert_matches_schema(payload, next(e["result_schema"] for e in schema["commands"]
                                         if e["name"] == "resume"), path="$.resume")
    receipt = [json.loads(line) for line in resumed.stderr.splitlines()
               if line.startswith("{") and '"type":"started"' in line]
    assert receipt and receipt[0]["job_id"] == "job-resume"


def test_resume_paused_without_worker_succeeds_and_live_worker_is_busy(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _seed_job(data_dir, "job-paused", p2_done=False)
    paused = data_dir / "job-paused" / "runtime_state.json"
    paused.write_text(json.dumps({
        "status": "paused", "phase": "paused", "phase_label": "隐私模式已暂停",
        "worker": {"owner_pid": None, "worker_id": None}}), encoding="utf-8")
    result = _run_cli_stub(["resume", "job-paused", "--json", "--data-dir", str(data_dir)],
                           data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    assert payload["job_id"] == "job-paused" and payload["status"] == "completed"

    # A paused checkpoint whose recorded owner pid already exited is an
    # interrupted run: resume starts a new worker from the saved checkpoint.
    _seed_job(data_dir, "job-paused-stale", p2_done=False)
    stale = data_dir / "job-paused-stale" / "runtime_state.json"
    stale.write_text(json.dumps({
        "status": "paused", "phase": "paused",
        "worker": {"owner_pid": 99999999, "worker_id": None}}), encoding="utf-8")
    resumed_stale = _run_cli_stub(
        ["resume", "job-paused-stale", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert resumed_stale.returncode == 0, (resumed_stale.stdout, resumed_stale.stderr)
    assert _json(resumed_stale)["job_id"] == "job-paused-stale"


def test_working_export_failure_does_not_mutate_job_state(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state("book.txt")
    state.update({"target_lang": "English", "report_enabled": False,
                  "p1_done": True, "p2_done": True, "delivery_status": "approved",
                  "paras": ["Hello world.", "Second paragraph."],
                  "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
                  "findings": []})
    cfg = {k: False for k in core.DELIVERY_CONFIG_DEFAULTS}
    cfg.update({"deliver_tbx": True, "deliver_tmx": True, "deliver_jsonl": True})
    state["delivery_config"] = core.normalize_delivery_config(
        cfg, enable_report=False, enable_annotate=False)
    job_repository.save_job_state_atomic("job-blocked", state, output_dir=data_dir)
    core.save_source("job-blocked", b"Hello world.\n")
    state_path = data_dir / "job-blocked" / "state.json"
    before = state_path.read_bytes()
    out = tmp_path / "blocked-out"
    result = _run_cli(["export", "job-blocked", "--working", "--json",
                       "--output", str(out), "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert result.returncode == 5, (result.stdout, result.stderr)
    assert _json(result)["error"]["code"] == "export_not_ready"
    assert not out.exists()
    assert state_path.read_bytes() == before


def test_interrupted_wait_maps_to_exit_4(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    stops: list[str] = []
    monkeypatch.setattr(cli_run, "job_status_view",
                        lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(cli_run, "stop_job_for_exit", lambda job_id: stops.append(job_id))
    monkeypatch.setattr(cli_run, "job_has_live_worker", lambda job_id: False)
    with pytest.raises(cli_run.CliCommandError) as info:
        cli_run._wait("job-x", data_dir, None, False)
    assert info.value.code == "interrupted"
    assert stops == ["job-x"]
    assert ERRORS["interrupted"]["exit_code"] == 4
    assert "resume job-x" in info.value.next_command


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

def test_export_working_draft_never_freezes_or_overwrites(tmp_path):
    data_dir = tmp_path / "data"
    _seed_job(data_dir, "job-export")
    source_before = hashlib.sha256((data_dir / "job-export" / "source.bin").read_bytes()).hexdigest()
    out = tmp_path / "draft output"
    dry = _run_cli(["export", "job-export", "--working", "--dry-run", "--json",
                    "--output", str(out), "--data-dir", str(data_dir)],
                   data_dir=data_dir)
    assert dry.returncode == 0, dry.stderr
    dry_payload = _json(dry)
    assert dry_payload["dry_run"] is True and dry_payload["files"]
    assert all(item["size"] is None for item in dry_payload["files"])
    assert not out.exists()
    human_dry = _run_cli(["export", "job-export", "--working", "--dry-run",
                          "--output", str(out), "--data-dir", str(data_dir)],
                         data_dir=data_dir)
    assert human_dry.returncode == 0, (human_dry.stdout, human_dry.stderr)
    assert "0 bytes" not in human_dry.stdout
    assert "（预演，未生成）" in human_dry.stdout
    assert not out.exists()
    first = _run_cli(["export", "job-export", "--working", "--json",
                      "--output", str(out), "--data-dir", str(data_dir)],
                     data_dir=data_dir)
    assert first.returncode == 0, (first.stdout, first.stderr)
    payload = _json(first)
    schema = _schema_payload(data_dir)
    _assert_matches_schema(payload, next(e["result_schema"] for e in schema["commands"]
                                         if e["name"] == "export"), path="$.export")
    assert payload["source"] == "working" and payload["frozen"] is False
    assert payload["snapshot_version"] is None
    assert Path(payload["output_dir"]).is_absolute()
    assert payload["files"] and all(Path(item["path"]).is_file() for item in payload["files"])
    manifest_path = next(Path(item["path"]) for item in payload["files"]
                         if item["name"].endswith("delivery_manifest.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["delivery_status"] == "draft" and manifest["frozen"] is False
    core.OUTPUT_DIR = data_dir
    assert core.list_delivery_snapshots("job-export") == []
    state = core.load_job_state("job-export")
    assert state.get("delivery_status") == "draft"
    assert hashlib.sha256((data_dir / "job-export" / "source.bin").read_bytes()).hexdigest() == source_before
    before_files = _tree_hash(out)
    conflict = _run_cli(["export", "job-export", "--working", "--json",
                         "--output", str(out), "--data-dir", str(data_dir)],
                        data_dir=data_dir)
    assert conflict.returncode == 5
    assert _json(conflict)["error"]["code"] == "export_not_ready"
    assert _tree_hash(out) == before_files


def test_working_export_marks_jsonl_draft_and_keeps_state_unchanged(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state("book.txt")
    state.update({"target_lang": "English", "report_enabled": False,
                  "p1_done": True, "p2_done": True, "delivery_status": "approved",
                  "paras": ["Hello world."],
                  "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
                  "findings": []})
    cfg = {k: False for k in core.DELIVERY_CONFIG_DEFAULTS}
    cfg.update({"deliver_tbx": True, "deliver_tmx": True, "deliver_jsonl": True})
    state["delivery_config"] = core.normalize_delivery_config(
        cfg, enable_report=False, enable_annotate=False)
    job_repository.save_job_state_atomic("job-approved", state, output_dir=data_dir)
    core.save_source("job-approved", b"Hello world.\n")
    state_path = data_dir / "job-approved" / "state.json"
    before = state_path.read_bytes()
    out = tmp_path / "approved-draft"
    result = _run_cli(["export", "job-approved", "--working", "--json",
                       "--output", str(out), "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    assert payload["frozen"] is False and payload["source"] == "working"
    manifest_path = next(Path(item["path"]) for item in payload["files"]
                         if item["name"].endswith("delivery_manifest.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["delivery_status"] == "draft"
    assert manifest["frozen"] is False and manifest["export_kind"] == "working"
    jsonl_path = next(Path(item["path"]) for item in payload["files"]
                      if item["name"].endswith("bilingual.jsonl"))
    rows = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    assert rows and all(row["delivery_status"] == "draft" for row in rows)
    assert state_path.read_bytes() == before
    assert json.loads(before)["delivery_status"] == "approved"


def test_export_snapshot_verifies_assets_and_missing_conditions(tmp_path):
    data_dir = tmp_path / "data"
    _seed_job(data_dir, "job-export")
    core.OUTPUT_DIR = data_dir
    manifest = core.create_delivery_snapshot(
        "job-export", core.load_job_state("job-export"), target_lang="English")
    assert manifest["snapshot_version"] == 1
    out = tmp_path / "delivery"
    result = _run_cli(["export", "job-export", "--snapshot", "1", "--json",
                       "--output", str(out), "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    assert payload["source"] == "snapshot" and payload["frozen"] is True
    assert payload["snapshot_version"] == 1
    assert payload["files"] and all(Path(item["path"]).is_file() for item in payload["files"])

    missing = _run_cli(["export", "job-export", "--snapshot", "99", "--json",
                        "--output", str(tmp_path / "none"), "--data-dir", str(data_dir)],
                       data_dir=data_dir)
    assert missing.returncode == 5
    assert _json(missing)["error"]["code"] == "export_not_ready"
    assert not (tmp_path / "none").exists()

    asset = next(item["name"] for item in manifest["assets"] or []
                 if item["name"] != "snapshot_manifest.json")
    path = Path(core.delivery_snapshot_asset_path("job-export", 1, asset))
    path.write_bytes(b"corrupted")
    corrupt = _run_cli(["export", "job-export", "--snapshot", "1", "--json",
                        "--output", str(tmp_path / "corrupt"), "--data-dir", str(data_dir)],
                       data_dir=data_dir)
    assert corrupt.returncode == 5
    assert _json(corrupt)["error"]["code"] == "export_not_ready"
    assert not (tmp_path / "corrupt").exists()


def test_export_not_ready_for_untranslated_job_and_lock_timeout(tmp_path):
    data_dir = tmp_path / "data"
    _seed_job(data_dir, "job-partial", p2_done=False)
    not_ready = _run_cli(["export", "job-partial", "--working", "--json",
                          "--output", str(tmp_path / "out"), "--data-dir", str(data_dir)],
                         data_dir=data_dir)
    assert not_ready.returncode == 5
    assert _json(not_ready)["error"]["code"] == "export_not_ready"

    _seed_job(data_dir, "job-lock")
    holder_script = "\n".join([
        "import sys, time, core",
        "from pathlib import Path",
        "core.OUTPUT_DIR = Path(sys.argv[1])",
        "print('LOCKED', flush=True)",
        "with core.job_state_mutation_lock('job-lock', timeout=5):",
        "    print('HELD', flush=True)",
        "    time.sleep(10)",
    ])
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_script, str(data_dir)],
        cwd=str(ROOT), env=_env(data_dir), stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        assert holder.stdout is not None
        line = holder.stdout.readline().strip()
        assert line == "LOCKED", holder.stderr.read() if holder.stderr else ""
        time.sleep(0.2)
        locked = _run_cli(["export", "job-lock", "--working", "--json",
                           "--output", str(tmp_path / "locked"), "--data-dir", str(data_dir)],
                          data_dir=data_dir)
        assert locked.returncode == 1, (locked.stdout, locked.stderr)
        assert _json(locked)["error"]["code"] == "lock_timeout"
        assert not (tmp_path / "locked").exists()
    finally:
        holder.terminate()
        try:
            holder.wait(timeout=5)
        except subprocess.TimeoutExpired:
            holder.kill()
