"""Reproducible #820 note-save benchmark (10k segments, dense notes by default).

Run from the repository root with the project venv::

    python -m benchmarks.performance.note_save_benchmark --rounds 50

The same process measures the old synchronous path (adapter save + reread +
``_render_segments``) and the background ``NoteSaveController`` path, so both
arms see the same rows, notes, machine and Qt platform.  Data/log directories
are pinned to a temporary directory before ``core`` is imported.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _pin_environment(workdir: Path) -> None:
    data = workdir / "data"
    logs = workdir / "logs"
    data.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    os.environ["FOLITH_OUTPUT_DIR"] = str(data)
    os.environ["FOLITH_DESKTOP_DATA_DIR"] = str(data)
    os.environ["FOLITH_DESKTOP_LOG_DIR"] = str(logs)
    os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _p95(samples):
    if not samples:
        return 0.0
    ordered = sorted(samples)
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[index] * 1000.0, 3)


def run(*, segments: int = 10_000, notes_count: int = 5_000,
        rounds: int = 50, workdir: Path | None = None) -> dict:
    """Measure old/new note saving in one process and return JSON-ready data."""
    workdir = workdir or Path(tempfile.mkdtemp(prefix="folith-note-bench-"))
    _pin_environment(workdir)
    import core
    core.OUTPUT_DIR = workdir / "data"
    from PySide6.QtWidgets import QApplication
    from benchmarks.performance.metrics import EventLoopProbe
    from folith.storage import persistence_guard
    from folith.qt import adapter, note_save, note_store, views

    app = QApplication.instance() or QApplication([])
    job = "note-save-benchmark"
    state = core.new_job_state("benchmark.txt")
    pairs = [{"source": f"Source segment {i}.", "target": f"译文 {i}。",
              "segment_uid": f"u{i}"} for i in range(segments)]
    state.update({"paras": [pair["source"] for pair in pairs], "pairs": pairs,
                  "p1_done": True, "p2_done": True, "target_lang": "简体中文",
                  "use_tm": False, "enable_understanding": False})
    core.save_job_state(job, state)
    notes = {f"u{i * 2}": {"text": f"密集批注 {i} " + "x" * 20,
                           "updated_at": "2026-12-12T00:00:00+00:00"}
             for i in range(min(notes_count, segments // 2))}
    note_store.notes_path(job).write_text(
        json.dumps(notes, ensure_ascii=False), encoding="utf-8")

    view = views.WorkbenchView()
    view.resize(1200, 800)
    view.show()
    view.load(job, adapter.EngineConfig(target_lang="简体中文"),
              adapter.load_state(job), adapter.segment_rows(job), [])
    app.processEvents()
    view.select_segment(0)
    app.processEvents()

    reads = {"n": 0}
    writes = {"n": 0}
    renders = {"n": 0}
    original_read = note_store.read_notes
    original_write = note_store.write_note
    original_note_save_write = note_save.write_note
    original_render = view._render_segments
    original_recover = persistence_guard.recover_existing_json_for_write

    def counted_read(job_id):
        reads["n"] += 1
        return original_read(job_id)

    def counted_write(job_id, uid, text):
        writes["n"] += 1
        return original_write(job_id, uid, text)

    def counted_recover_existing_json(path, **kwargs):
        reads["n"] += 1
        return original_recover(path, **kwargs)

    def counted_render():
        renders["n"] += 1
        return original_render()

    note_store.read_notes = counted_read
    note_store.write_note = counted_write
    note_save.write_note = counted_write
    persistence_guard.recover_existing_json_for_write = (
        counted_recover_existing_json)
    view._render_segments = counted_render

    try:
        probe = EventLoopProbe(interval_ms=10)

        def old_save(uid, text):
            before = time.perf_counter()
            adapter.save_segment_note(job, uid, text)
            view._notes = adapter.segment_notes(job)
            view.note_box.set_note(view._notes.get(uid))
            view._render_segments()
            return time.perf_counter() - before

        def new_save(uid, text):
            before = time.perf_counter()
            view._note_saver.save(job, uid, text)
            click = time.perf_counter() - before
            deadline = time.perf_counter() + 30
            while view._note_saver.busy and time.perf_counter() < deadline:
                app.processEvents()
                time.sleep(0.001)
            app.processEvents()
            return click, time.perf_counter() - before

        old_feedback, old_reads, old_writes, old_renders = [], [], [], []
        probe.start()
        for k in range(rounds):
            r0, w0, rr0 = reads["n"], writes["n"], renders["n"]
            old_feedback.append(old_save(f"u{k % segments}", f"旧路径 {k}"))
            app.processEvents()  # let the event-loop probe observe the stall
            old_reads.append(reads["n"] - r0)
            old_writes.append(writes["n"] - w0)
            old_renders.append(renders["n"] - rr0)
        probe.stop()
        old_gap = probe.report()["gap_ms"]

        new_click, new_done, new_reads, new_writes, new_renders = [], [], [], [], []
        probe.reset()
        probe.start()
        for k in range(rounds):
            r0, w0, rr0 = reads["n"], writes["n"], renders["n"]
            click, done = new_save(f"u{k % segments}", f"新路径 {k}")
            new_click.append(click)
            new_done.append(done)
            new_reads.append(reads["n"] - r0)
            new_writes.append(writes["n"] - w0)
            new_renders.append(renders["n"] - rr0)
        probe.stop()
        new_gap = probe.report()["gap_ms"]

        result = {
            "segments": segments,
            "notes": len(notes),
            "rounds": rounds,
            "before": {
                "feedback_p95_ms": _p95(old_feedback),
                "event_loop_max_gap_ms": old_gap.get("max"),
                "reads_per_save": round(statistics.fmean(old_reads), 3),
                "writes_per_save": round(statistics.fmean(old_writes), 3),
                "renders_per_save": round(statistics.fmean(old_renders), 3),
            },
            "after": {
                "click_p95_ms": _p95(new_click),
                "completion_p95_ms": _p95(new_done),
                "event_loop_max_gap_ms": new_gap.get("max"),
                "reads_per_save": round(statistics.fmean(new_reads), 3),
                "writes_per_save": round(statistics.fmean(new_writes), 3),
                "renders_per_save": round(statistics.fmean(new_renders), 3),
            },
        }
    finally:
        note_store.read_notes = original_read
        note_store.write_note = original_write
        note_save.write_note = original_note_save_write
        persistence_guard.recover_existing_json_for_write = original_recover
        view._render_segments = original_render
    view.hide()
    view.deleteLater()
    app.processEvents()
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--segments", type=int, default=10_000)
    parser.add_argument("--notes", type=int, default=5_000)
    parser.add_argument("--rounds", type=int, default=50)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)
    result = run(segments=args.segments, notes_count=args.notes,
                 rounds=args.rounds)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json_out:
        args.json_out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
