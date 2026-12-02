"""Measure 10k-segment state I/O and real Qt workbench open on either checkout.

Run with the same Python and script for each ref. psutil is needed for RSS.
For example: python state_io_benchmark.py --repo /path/to/checkout --rounds 12
Uses synthetic data and a fresh temporary data directory for each run.
"""
from __future__ import annotations

import argparse
import gc
import json
import math
import os
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path


def measure(fn, *args, **kwargs):
    started = time.perf_counter()
    result = fn(*args, **kwargs)
    return (time.perf_counter() - started) * 1000, result


def summarize(rounds):
    summary = {}
    for key in rounds[0]:
        values = sorted(row[key] for row in rounds)
        summary[key] = {
            "median": round(statistics.median(values), 2),
            "p95": round(values[math.ceil(0.95 * len(values)) - 1], 2),
        }
    return summary


def benchmark(repo, root, rounds):
    sys.path.insert(0, str(repo))
    os.chdir(repo)
    for env, name in {
        "HOME": "home",
        "USERPROFILE": "home",
        "XDG_CONFIG_HOME": "settings",
        "FOLITH_DESKTOP_DATA_DIR": "outputs",
        "FOLITH_OUTPUT_DIR": "outputs",
        "FOLITH_DESKTOP_LOG_DIR": "logs",
        "FOLITH_QT_SETTINGS_DIR": "settings",
    }.items():
        directory = root / name
        directory.mkdir(exist_ok=True)
        os.environ[env] = str(directory)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
    os.environ["FOLITH_SKIP_ONBOARDING"] = "1"

    import psutil
    import core
    from folith.qt import adapter, bootstrap
    from folith.qt.selftest import make_docx, open_job_and_wait
    from folith.qt.window import MainWindow, _outline_loader, build_application
    from folith.storage import job_repository
    from scripts.persistence_serializer_benchmark import _build_state

    job_id = "state-io-bench"
    state = _build_state(10_000)
    state.update({
        "filename": "state-io.docx", "p1_done": True, "p2_done": True,
        "report_enabled": False, "created_at": "2026-01-01T00:00:00+00:00",
    })
    # Include a large, real-shaped cold nested payload and fractional geometry.
    state["extraction_report"] = {"document_ir": {"blocks": [
        {"block_id": f"b{index}", "type": "paragraph", "text": paragraph * 8,
         "source_anchor": {"source_spans": [
             {"page_id": f"p{index // 30}", "bbox": [0.15, 1e-5, 0.83, 0.59]},
         ]}}
        for index, paragraph in enumerate(state["paras"])
    ]}}
    for index, pair in enumerate(state["pairs"]):
        pair["segment_uid"] = f"b{index}"
    source = root / state["filename"]
    make_docx(source, state["paras"])
    job_repository.save_job_state_atomic(job_id, state)
    core.save_source(job_id, source.read_bytes())
    path = job_repository.get_job_state_path(job_id)
    legacy = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode()
    process = psutil.Process()
    samples = []
    with ThreadPoolExecutor(max_workers=1) as worker:
        for _ in range(rounds):
            path.write_bytes(legacy)  # Same legacy file for both cold loaders.
            job_repository.invalidate_cache(job_id)
            load_ms, loaded = worker.submit(measure, core.load_job_state, job_id).result()
            assert len(loaded["pairs"]) == 10_000
            runtime_ms, runtime = worker.submit(measure, adapter.runtime_view, job_id).result()
            assert runtime["status"]
            save_ms, _ = worker.submit(
                measure, job_repository.save_job_state_atomic, job_id, state).result()
            del loaded, runtime
            gc.collect()
            samples.append({"load_ms": round(load_ms, 2), "save_ms": round(save_ms, 2),
                            "runtime_view_ms": round(runtime_ms, 2),
                            "rss_mib": round(process.memory_info().rss / 2**20, 2)})
    assert json.loads(path.read_bytes()) == json.loads(legacy)

    app = build_application([])
    window = MainWindow(adapter.EngineConfig(target_lang="简体中文"),
                        bootstrap.current_paths(), None)
    window.resize(1400, 900)
    window.show()
    app.processEvents()
    job_repository.invalidate_cache(job_id)
    open_ms, _ = measure(open_job_and_wait, window, job_id)
    assert window.workbench.segment_list.rowCount() == 10_000
    window.runner.wait_for_done(30_000)
    _outline_loader().wait(30_000)
    return {"segments": 10_000, "state_bytes": path.stat().st_size,
            "legacy_bytes": len(legacy), "open_ms": round(open_ms, 2),
            "rounds": samples, "summary": summarize(samples)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--rounds", type=int, default=15)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    with tempfile.TemporaryDirectory(prefix="folith-state-io-") as folder:
        with redirect_stdout(sys.stderr):
            report = benchmark(args.repo.resolve(), Path(folder), args.rounds)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
