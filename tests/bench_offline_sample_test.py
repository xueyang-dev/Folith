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
    """Run the CLI in bytes mode so assertions compare exact output bytes."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=ROOT,
        capture_output=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=False)


def _sample_dict() -> dict:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def test_bundled_sample_is_fixed_at_twenty_segments():
    sample = bench.load_sample()
    assert sample["sample_id"] == "small-sample-467-v1"
    assert len(sample["segments"]) == bench.MAX_SEGMENTS == 20


def test_two_cli_runs_are_byte_identical_with_lf_only(tmp_path):
    first, second = tmp_path / "one.json", tmp_path / "two.json"
    one = _run_cli("--json-out", str(first))
    two = _run_cli("--json-out", str(second))
    assert one.returncode == 0, one.stderr.decode("utf-8", "replace")
    assert two.returncode == 0, two.stderr.decode("utf-8", "replace")
    first_bytes, second_bytes = first.read_bytes(), second.read_bytes()
    assert first_bytes == second_bytes
    assert one.stdout == first_bytes
    assert two.stdout == second_bytes
    assert b"\r" not in first_bytes, "output must use LF on every platform"
    assert first_bytes.endswith(b"\n")
    report = json.loads(first_bytes.decode("utf-8"))
    assert report["schema_version"] == 1
    assert report["segment_count"] == 20
    assert report["mode"] == "offline-replay"
    assert report["target_lang"] == "简体中文"
    assert report["sample_sha256"] == bench.sample_sha256(bench.load_sample())
    assert len(report["sample_sha256"]) == 64
    assert "generated_at" not in report


def test_json_out_passes_newline_lf_explicitly(tmp_path, monkeypatch):
    """Windows Path.write_text defaults to CRLF; the CLI must force LF."""
    import pathlib

    seen: dict = {}
    real_write_text = pathlib.Path.write_text

    def capture(self, data, encoding=None, errors=None, newline=None):
        seen.update(encoding=encoding, newline=newline)
        return real_write_text(self, data, encoding=encoding,
                               errors=errors, newline=newline)

    monkeypatch.setattr(pathlib.Path, "write_text", capture)
    monkeypatch.setattr(bench, "_write_stdout", lambda _text: None)
    out = tmp_path / "bench.json"
    assert bench.main(["--json-out", str(out)]) == 0
    assert seen == {"encoding": "utf-8", "newline": "\n"}
    assert b"\r" not in out.read_bytes()


def test_stdout_exists_as_utf8_bytes_with_lf(monkeypatch):
    class FakeBuffer:
        def __init__(self):
            self.data = bytearray()

        def write(self, payload):
            self.data.extend(payload)
            return len(payload)

        def flush(self):
            pass

    class FakeStdout:
        def __init__(self):
            self.buffer = FakeBuffer()

        def write(self, _text):
            raise AssertionError("text stdout must not translate newlines")

    fake = FakeStdout()
    monkeypatch.setattr(bench.sys, "stdout", fake)
    bench._write_stdout("甲\n乙\n")
    assert bytes(fake.buffer.data) == "甲\n乙\n".encode("utf-8")


def test_stdout_fallback_reconfigures_newline(monkeypatch):
    class TextOnlyStdout:
        def __init__(self):
            self.written = []
            self.reconfigured = {}

        def reconfigure(self, **kwargs):
            self.reconfigured.update(kwargs)

        def write(self, text):
            self.written.append(text)

    fake = TextOnlyStdout()
    monkeypatch.setattr(bench.sys, "stdout", fake)
    bench._write_stdout("甲\n乙\n")
    assert fake.reconfigured.get("newline") == "\n"
    assert fake.written == ["甲\n乙\n"]


def test_report_metrics_come_from_the_existing_evaluators():
    report = bench.build_report(bench.load_sample())
    metrics = report["metrics"]
    terminology = metrics["terminology"]
    assert terminology["locked_term_adoption_rate"] == 0.9333
    assert terminology["forbidden_term_violations"] == 1
    assert terminology["preserve_failures"] == 1
    assert terminology["per_term"][0]["rate"] == 0.8
    assert metrics["qa"]["actionable_total"] > 0
    assert metrics["qa"]["source_chars"] == 1071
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
    sample = _sample_dict()
    sample["segments"].append(copy.deepcopy(sample["segments"][0]))
    path = tmp_path / "too-many.json"
    path.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(bench.SampleLimitError, match="20"):
        bench.load_sample(path)
    with pytest.raises(bench.SampleLimitError, match="20"):
        bench.replay_state(sample)
    completed = _run_cli("--sample", str(path))
    assert completed.returncode == 2
    assert completed.stdout == b""
    assert "超过小样上限 20" in completed.stderr.decode("utf-8")


@pytest.mark.parametrize("mutation", [
    lambda s: s.update(glossary="not-a-list"),
    lambda s: s.update(glossary={"a": 1}),
    lambda s: s.update(glossary=5),
    lambda s: s.update(glossary=[1, 2]),
    lambda s: s.update(glossary=[None]),
    lambda s: s.update(glossary=[{"source": "term"}]),
    lambda s: s.update(glossary=[{"source": "x", "target": "y", "forbidden": "z"}]),
    lambda s: s.update(glossary=[{"source": "x", "target": 5}]),
    lambda s: s.update(target_lang=123),
    lambda s: s.update(target_lang=""),
    lambda s: s.update(target_lang=None),
    lambda s: s.update(segments=[{"source": 5, "replay_target": "译文"}]),
])
def test_malformed_sample_schema_is_rejected(tmp_path, mutation):
    sample = _sample_dict()
    mutation(sample)
    with pytest.raises(bench.SampleError):
        bench.build_report(sample)
    with pytest.raises(bench.SampleError):
        bench.replay_state(sample)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    completed = _run_cli("--sample", str(path))
    assert completed.returncode == 2
    assert completed.stdout == b""
    assert "small-sample bench:" in completed.stderr.decode("utf-8")


def test_json_out_write_failures_return_controlled_exit_code(tmp_path):
    missing_parent = tmp_path / "missing" / "bench.json"
    for target in (tmp_path, missing_parent):
        completed = _run_cli("--json-out", str(target))
        assert completed.returncode == 2
        assert completed.stdout == b""
        stderr = completed.stderr.decode("utf-8")
        assert "small-sample bench:" in stderr
        assert "Traceback" not in stderr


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
    entity_report = bench.build_report(
        bench.load_sample(suite=bench.SUITE_ENTITY_CONSISTENCY))
    assert calls == []
    assert entity_report["metrics"]["workflow"]["total_segments"] == 12


def test_entity_consistency_suite_is_fixed_repairable_and_offline():
    sample = bench.load_sample(suite=bench.SUITE_ENTITY_CONSISTENCY)
    assert sample["sample_id"] == "entity-consistency-479-v1"
    assert len(sample["segments"]) == 12 <= bench.MAX_SEGMENTS
    assert [record["source_form"] for record in sample["entity_registry"]] == [
        "Mara", "Crown"]
    assert [entry["source"] for entry in sample["glossary"]] == [
        "iGhetti", "monitoring plan"]

    report = bench.build_report(sample)
    assert report["suite"] == "entity_consistency"
    comparison = report["repair_comparison"]
    repair = comparison["repair"]
    assert repair["suggestion_count"] == 4
    assert repair["by_kind"] == {
        "entity_conflict": 2, "glossary_consistency": 2}
    assert repair["changes_applied"] == 7
    assert repair["changed_segments"] == [0, 2, 4, 6, 7, 9, 11]
    assert repair["protected_rows"] == 0
    assert repair["manual_rows"] == 0
    assert comparison["before"]["term_adherence"]["adherence_rate"] == 0.625
    assert comparison["after"]["term_adherence"]["adherence_rate"] == 1.0
    assert comparison["before"]["entity_consistency"]["adherence_rate"] == 0.4286
    assert comparison["after"]["entity_consistency"]["adherence_rate"] == 1.0
    assert comparison["before"]["consistency"]["total_conflicts"] == 4
    assert comparison["before"]["consistency"]["repairable_conflicts"] == 4
    assert comparison["after"]["consistency"]["total_conflicts"] == 0
    assert comparison["delta"] == {
        "term_adherence_rate": 0.375,
        "entity_adherence_rate": 0.5714,
        "entity_consistency_rate": 1.0,
        "total_conflicts": -4,
    }
    assert report == bench.build_report(
        bench.load_sample(suite=bench.SUITE_ENTITY_CONSISTENCY))


def test_entity_suite_cli_is_deterministic_and_keeps_smoke_sample_intact():
    first = _run_cli("--suite", "entity_consistency")
    second = _run_cli("--suite", "entity_consistency")
    assert first.returncode == 0, first.stderr.decode("utf-8", "replace")
    assert second.returncode == 0, second.stderr.decode("utf-8", "replace")
    assert first.stdout == second.stdout
    assert b"\r" not in first.stdout
    assert first.stdout.endswith(b"\n")
    report = json.loads(first.stdout.decode("utf-8"))
    assert report["suite"] == "entity_consistency"
    assert report["segment_count"] == 12
    assert report["repair_comparison"]["after"]["consistency"]["total_conflicts"] == 0
    smoke = bench.load_sample()
    assert smoke["sample_id"] == "small-sample-467-v1"
    assert len(smoke["segments"]) == 20
    assert "entity_registry" not in smoke


@pytest.mark.parametrize("mutation", [
    lambda s: s.update(entity_registry="not-a-list"),
    lambda s: s.update(entity_registry=[1]),
    lambda s: s.update(entity_registry=[{"source_form": ""}]),
    lambda s: s.update(entity_registry=[{
        "source_form": "Mara", "preferred_target": 5}]),
    lambda s: s.update(entity_registry=[{
        "source_form": "Mara", "observations": [{"target": ""}]}]),
])
def test_malformed_entity_registry_is_rejected(mutation):
    sample = bench.load_sample(suite=bench.SUITE_ENTITY_CONSISTENCY)
    mutation(sample)
    with pytest.raises(bench.SampleError):
        bench.build_report(sample)
    with pytest.raises(bench.SampleError):
        bench.replay_state(sample)
