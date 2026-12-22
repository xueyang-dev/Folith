"""OC-49: offline `folith bench --suite smoke --json` on isolated work dirs."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for entry in (str(ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from cli_contract_test import _assert_matches_schema  # noqa: E402
from folith.application import cli_run  # noqa: E402

SAMPLE = ROOT / "benchmark" / "small_sample" / "sample.json"
spec = importlib.util.spec_from_file_location(
    "small_sample_run", ROOT / "benchmark" / "small_sample" / "run.py")
bench = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(bench)


def _env(tmp_path: Path, *, data_dir: Path | None = None) -> dict[str, str]:
    tmp_root = tmp_path / "tmpdir"
    tmp_root.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    env["TMPDIR"] = str(tmp_root)
    env["FOLITH_OUTPUT_DIR"] = str(tmp_path / "isolated-core-output")
    env["FOLITH_DESKTOP_DATA_DIR"] = (
        str(data_dir) if data_dir is not None else str(tmp_path / "isolated-desktop-data"))
    return env


def _run_cli(args: list[str], *, tmp_path: Path,
             data_dir: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "folith.cli", *args],
                          cwd=str(ROOT), env=_env(tmp_path, data_dir=data_dir),
                          capture_output=True, text=True, encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    return json.loads(result.stdout)


def _tree_hash(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): (
        "dir" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest())
        for p in sorted(root.rglob("*"))}


def _schema(tmp_path: Path) -> dict:
    result = _run_cli(["schema", "--json"], tmp_path=tmp_path)
    assert result.returncode == 0, result.stderr
    return _json(result)


def test_bench_smoke_json_matches_existing_report_and_schema(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "sentinel.txt").write_text("keep me", encoding="utf-8")
    before = _tree_hash(data_dir)
    result = _run_cli(["bench", "--suite", "smoke", "--json", "--data-dir", str(data_dir)],
                      tmp_path=tmp_path, data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    schema = _schema(tmp_path)
    _assert_matches_schema(
        payload,
        next(e["result_schema"] for e in schema["commands"] if e["name"] == "bench"),
        path="$.bench")
    expected = bench.build_report(bench.load_sample())
    for key in ("schema_version", "sample_id", "sample_sha256", "segment_count",
                "max_segments", "target_lang", "mode", "metrics"):
        assert payload[key] == expected[key]
    assert payload["command"] == "bench" and payload["suite"] == "smoke"
    assert payload["schema_version"] == 1
    assert payload["segment_count"] == 20 and payload["mode"] == "offline-replay"
    work = Path(payload["work_dir"])
    assert payload["data_dir"] == str(work)
    assert work.is_absolute() and work.is_dir()
    assert _tree_hash(data_dir) == before
    for name in ("sample.json", "report.json"):
        data = (work / name).read_bytes()
        assert data and b"\r" not in data, f"{name} must use UTF-8 + LF"
    assert (work / "sample.json").read_text(encoding="utf-8") == SAMPLE.read_text(encoding="utf-8")
    assert json.loads((work / "report.json").read_text(encoding="utf-8")) == expected


def test_bench_default_suite_needs_no_data_dir_and_isolates_each_run(tmp_path):
    default_data = tmp_path / "does-not-exist-default-data"
    first = _run_cli(["bench", "--json"], tmp_path=tmp_path)
    assert first.returncode == 0, (first.stdout, first.stderr)
    first_payload = _json(first)
    work1 = Path(first_payload["work_dir"])
    assert work1.is_absolute() and work1.is_dir()
    assert first_payload["suite"] == "smoke"
    assert not default_data.exists()

    # Put a TM/sentinel product into the first run's directory; the second run
    # must use a fresh directory and never read or copy it.
    (work1 / "memory.tmx").write_text("FIRST-RUN-TM-SENTINEL", encoding="utf-8")
    (work1 / "tm_state.json").write_text("FIRST-RUN-TM-STATE", encoding="utf-8")
    second = _run_cli(["bench", "--suite", "smoke", "--json"], tmp_path=tmp_path)
    assert second.returncode == 0, (second.stdout, second.stderr)
    second_payload = _json(second)
    work2 = Path(second_payload["work_dir"])
    assert work2 != work1 and work2.is_absolute() and work2.is_dir()
    assert second_payload["metrics"] == first_payload["metrics"]
    assert second_payload["sample_sha256"] == first_payload["sample_sha256"]
    assert not (work2 / "memory.tmx").exists()
    assert not (work2 / "tm_state.json").exists()
    for path in work2.rglob("*"):
        if path.is_file():
            assert b"FIRST-RUN-TM" not in path.read_bytes()
    assert (work1 / "memory.tmx").read_text(encoding="utf-8") == "FIRST-RUN-TM-SENTINEL"


def test_bench_unknown_suite_returns_stable_error(tmp_path):
    before = {p.name for p in (tmp_path / "tmpdir").glob("*")} if (tmp_path / "tmpdir").exists() else set()
    result = _run_cli(["bench", "--suite", "full", "--json"], tmp_path=tmp_path)
    assert result.returncode == 2, (result.stdout, result.stderr)
    payload = _json(result)
    error = payload["error"]
    assert error["code"] == "unknown_suite"
    assert error["hint"] and error["next_command"] == "folith bench --suite smoke --json"
    after = {p.name for p in (tmp_path / "tmpdir").glob("*")}
    assert after == before


def test_bench_explicit_bad_data_dir_is_data_dir_unusable_and_human_output(tmp_path):
    missing = tmp_path / "missing-data"
    bad = _run_cli(["bench", "--suite", "smoke", "--json", "--data-dir", str(missing)],
                   tmp_path=tmp_path)
    assert bad.returncode == 2
    assert _json(bad)["error"]["code"] == "data_dir_unusable"
    assert not missing.exists()

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    human = _run_cli(["bench", "--suite", "smoke", "--data-dir", str(data_dir)],
                     tmp_path=tmp_path, data_dir=data_dir)
    assert human.returncode == 0, human.stderr
    assert "small-sample-467-v1" in human.stdout
    assert "工作目录" in human.stdout and "offline-replay" in human.stdout
    assert _tree_hash(data_dir) == {}


def test_bench_makes_no_network_calls(monkeypatch):
    calls: list = []

    def refuse(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("network call attempted by offline bench")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    payload = cli_run.bench_job("smoke")
    try:
        assert calls == []
        assert Path(payload["work_dir"]).is_dir()
        assert payload["sample_id"] == "small-sample-467-v1"
    finally:
        shutil.rmtree(payload["work_dir"], ignore_errors=True)


def test_bench_cli_repeat_runs_exposes_measured_time_and_noise_range(tmp_path):
    result = _run_cli(
        ["bench", "--suite", "smoke", "--json", "--repeat-runs", "2"],
        tmp_path=tmp_path)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    _assert_matches_schema(
        payload,
        next(e["result_schema"] for e in _schema(tmp_path)["commands"]
             if e["name"] == "bench"),
        path="$.bench")
    time_block = payload["metrics"]["time"]
    assert time_block["measured"] is True
    assert time_block["runs"] == 2
    assert time_block["warmup_runs"] == 1
    assert len(time_block["elapsed_ms"]) == 2
    assert payload["noise_range"]["runs"] == 2
    assert payload["noise_range"]["elapsed_ms"]["range"] == round(
        max(time_block["elapsed_ms"]) - min(time_block["elapsed_ms"]), 4)


def test_bench_cli_rejects_invalid_repeat_runs_with_stable_error(tmp_path):
    result = _run_cli(
        ["bench", "--suite", "smoke", "--json", "--repeat-runs", "0"],
        tmp_path=tmp_path)
    assert result.returncode == 2
    payload = _json(result)
    assert payload["error"]["code"] == "invalid_arguments"
    assert "--repeat-runs" in payload["error"]["message"]

def test_bench_entity_consistency_suite_has_isolated_work_dir_and_repair_report(tmp_path):
    result = _run_cli(
        ["bench", "--suite", "entity_consistency", "--json"],
        tmp_path=tmp_path)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    schema = _schema(tmp_path)
    _assert_matches_schema(
        payload,
        next(e["result_schema"] for e in schema["commands"]
             if e["name"] == "bench"),
        path="$.bench")
    assert payload["suite"] == "entity_consistency"
    assert payload["sample_id"] == "entity-consistency-479-v1"
    assert payload["segment_count"] == 12
    assert payload["metrics"]["entity_consistency"]["adherence_rate"] == 0.4286
    comparison = payload["repair_comparison"]
    assert comparison["repair"]["changes_applied"] == 7
    assert comparison["after"]["term_adherence"]["adherence_rate"] == 1.0
    assert comparison["after"]["entity_consistency"]["adherence_rate"] == 1.0
    assert comparison["after"]["consistency"]["total_conflicts"] == 0
    work = Path(payload["work_dir"])
    expected_sample = bench.load_sample(suite="entity_consistency")
    expected_report = bench.build_report(expected_sample)
    assert json.loads((work / "sample.json").read_text(encoding="utf-8")) == expected_sample
    assert json.loads((work / "report.json").read_text(encoding="utf-8")) == expected_report
    for name in ("sample.json", "report.json"):
        assert b"\r" not in (work / name).read_bytes()
