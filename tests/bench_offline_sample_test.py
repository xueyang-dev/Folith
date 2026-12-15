"""#467: offline small-sample Bench (deterministic, bounded, no network)."""
from __future__ import annotations

import copy
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmark.small_sample import run as bench  # noqa: E402

SCRIPT = ROOT / "benchmark" / "small_sample" / "run.py"
SAMPLE = ROOT / "benchmark" / "small_sample" / "sample.json"


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=False)


def test_bundled_sample_is_fixed_at_twenty_segments():
    sample = bench.load_sample()
    assert sample["sample_id"] == "small-sample-467-v1"
    assert len(sample["segments"]) == bench.MAX_SEGMENTS == 20


def test_two_cli_runs_are_byte_identical(tmp_path):
    first, second = tmp_path / "one.json", tmp_path / "two.json"
    one = _run_cli("--json-out", str(first))
    two = _run_cli("--json-out", str(second))
    assert one.returncode == 0, one.stderr
    assert two.returncode == 0, two.stderr
    assert first.read_bytes() == second.read_bytes()
    assert one.stdout.encode("utf-8") == first.read_bytes()
    report = json.loads(first.read_text(encoding="utf-8"))
    assert report["schema_version"] == 1
    assert report["segment_count"] == 20
    assert report["mode"] == "offline-replay"
    assert report["sample_sha256"] == bench.sample_sha256(bench.load_sample())
    assert len(report["sample_sha256"]) == 64
    assert "generated_at" not in report


def test_report_metrics_come_from_the_existing_evaluators():
    report = bench.build_report(bench.load_sample())
    metrics = report["metrics"]
    terminology = metrics["terminology"]
    assert terminology["locked_term_adoption_rate"] == 0.9333
    assert terminology["forbidden_term_violations"] == 1
    assert terminology["preserve_failures"] == 1
    assert terminology["per_term"][0]["rate"] == 0.8
    assert metrics["qa"]["actionable_total"] > 0
    assert metrics["qa"]["source_chars"] == 1062
    assert metrics["qa"]["automatic_repair_rate"] == 0.0526
    assert metrics["workflow"]["total_segments"] == 20
    assert metrics["workflow"]["reviewed_segments"] == 19
    assert metrics["workflow"]["review_pass_rate"] == 0.95
    assert metrics["workflow"]["tm_reused_segments"] == 1
    assert metrics["workflow"]["tm_reuse_rate"] == 0.05


def test_sample_hash_ignores_json_key_order_but_tracks_content():
    sample = bench.load_sample()
    reordered = {key: sample[key] for key in reversed(list(sample))}
    assert bench.sample_sha256(reordered) == bench.sample_sha256(sample)
    changed = copy.deepcopy(sample)
    changed["segments"][0]["replay_target"] += "！"
    assert bench.sample_sha256(changed) != bench.sample_sha256(sample)


def test_more_than_twenty_segments_is_rejected(tmp_path):
    sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
    sample["segments"].append(copy.deepcopy(sample["segments"][0]))
    path = tmp_path / "too-many.json"
    path.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(bench.SampleLimitError, match="20"):
        bench.load_sample(path)
    completed = _run_cli("--sample", str(path))
    assert completed.returncode == 2
    assert completed.stdout == ""
    assert "超过小样上限 20" in completed.stderr


def test_report_makes_no_network_calls(monkeypatch):
    calls: list = []

    def refuse(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("network call attempted by offline Bench")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    report = bench.build_report(bench.load_sample())
    assert calls == []
    assert report["metrics"]["workflow"]["total_segments"] == 20
