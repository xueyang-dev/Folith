"""The #820 benchmark is importable and produces the documented metrics."""
from __future__ import annotations

from benchmarks.performance.note_save_benchmark import run


def test_note_save_benchmark_runs_on_a_small_synthetic_task(tmp_path, monkeypatch):
    import core

    old_output = core.OUTPUT_DIR
    try:
        result = run(segments=80, notes_count=40, rounds=2, workdir=tmp_path)
    finally:
        core.OUTPUT_DIR = old_output
    assert result["segments"] == 80
    assert result["notes"] == 40
    assert result["before"]["renders_per_save"] == 1
    assert result["after"]["renders_per_save"] == 0
    assert result["after"]["reads_per_save"] == 1
    assert result["before"]["reads_per_save"] == 2
    assert result["after"]["click_p95_ms"] <= result["before"]["feedback_p95_ms"]
