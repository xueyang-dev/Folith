"""Compare a 10k-segment source-layout task using the same data on either ref."""
from __future__ import annotations

import argparse
import gc
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path

from state_io_benchmark import measure, summarize


def worker_measure(executor, operation, *args, **kwargs):
    """Sample Python scheduling gaps while the worker owns the operation."""
    stopped = threading.Event()
    ready = threading.Event()
    gaps = []

    def pulse():
        previous = time.perf_counter()
        ready.set()
        while not stopped.wait(0.001):
            now = time.perf_counter()
            gaps.append((now - previous) * 1000)
            previous = now

    watcher = threading.Thread(target=pulse, daemon=True)
    watcher.start()
    ready.wait()
    try:
        elapsed, result = executor.submit(measure, operation, *args, **kwargs).result()
    finally:
        stopped.set()
        watcher.join()
    return elapsed, result, max(gaps, default=0)


def prepare_environment(repo, root):
    sys.path.insert(0, str(repo))
    os.chdir(repo)
    for key, name in {"HOME": "home", "USERPROFILE": "home",
                      "APPDATA": "appdata", "LOCALAPPDATA": "localappdata",
                      "FOLITH_DESKTOP_DATA_DIR": "outputs", "FOLITH_OUTPUT_DIR": "outputs",
                      "FOLITH_DESKTOP_LOG_DIR": "logs", "FOLITH_QT_SETTINGS_DIR": "settings"}.items():
        folder = root / name
        folder.mkdir(exist_ok=True)
        os.environ[key] = str(folder)
    os.environ.update(QT_QPA_PLATFORM="offscreen", FOLITH_QT_NONINTERACTIVE="1",
                      FOLITH_SKIP_ONBOARDING="1")




def seed(repo, root):
    prepare_environment(repo, root)
    import core
    from folith.qt.selftest import make_docx
    from folith.storage import job_repository
    from scripts.persistence_serializer_benchmark import _build_state

    job = "sidecar-bench"
    state = _build_state(10_000)
    state.update(filename="archive.docx", p1_done=True, p2_done=True,
                 report_enabled=False)
    spans = [
        [{"page_id": f"p{i // 30}", "bbox": [0.15, 0.01, 0.83, 0.59]}]
        for i in range(10_000)
    ]
    state["extraction_report"] = {"document_ir": {"blocks": [
        {"block_id": f"b{i}", "type": "paragraph", "text": paragraph * 13,
         "source_anchor": {"source_spans": spans[i]}}
        for i, paragraph in enumerate(state["paras"])
    ]}}
    state["segment_source_spans"] = spans
    state["segment_source_marks"] = [[{"kind": "paragraph"}] for _ in spans]
    for i, pair in enumerate(state["pairs"]):
        pair["segment_uid"] = f"b{i}"
    source = root / state["filename"]
    make_docx(source, state["paras"])
    job_repository.save_job_state_atomic(job, state)
    core.save_source(job, source.read_bytes())


def benchmark(repo, root, rounds):
    # Populate the store in a separate process so the seed's large Python
    # objects and allocator arenas cannot inflate the reader's RSS.
    subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--repo", str(repo), "--seed", str(root)],
        check=True, stdout=sys.stderr)
    prepare_environment(repo, root)
    import core
    import psutil
    from folith.qt import adapter, bootstrap
    from folith.qt.selftest import open_job_and_wait
    from folith.qt.window import MainWindow, _outline_loader, build_application
    from folith.storage import job_repository

    job = "sidecar-bench"
    proc = psutil.Process()
    paths = bootstrap.current_paths()
    snapshot = job_repository.get_job_state_path(job)
    hot_load = getattr(adapter, "load_workbench_state", adapter.load_state)
    samples = []
    app = build_application([])
    window = MainWindow(adapter.EngineConfig(target_lang="简体中文"), paths, None)
    window.resize(1400, 900)
    window.show()
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            for _ in range(rounds):
                job_repository.invalidate_cache(job)
                gc.collect()
                hot_ms, hot, read_gap = worker_measure(worker, hot_load, job)
                assert len(hot["pairs"]) == 10_000
                rss = proc.memory_info().rss / 2**20
                del hot
                job_repository.invalidate_cache(job)
                gc.collect()
                open_ms, _ = measure(open_job_and_wait, window, job)
                assert window.workbench.visible_segment_count() == 10_000
                window.runner.wait_for_done(30_000)
                _outline_loader().wait(30_000)
                samples.append({
                    "cold_workbench_ms": hot_ms, "open_ms": open_ms,
                    "rss_after_hot_mib": rss,
                    "rss_after_open_mib": proc.memory_info().rss / 2**20,
                    "read_python_gap_ms": read_gap,
                })
                window.show_home()
                app.processEvents()
                window.runner.wait_for_done(30_000)
                app.processEvents()
            for i, sample in enumerate(samples):
                job_repository.invalidate_cache(job)
                full_ms, full, _ = worker_measure(worker, core.load_job_state, job)
                assert len(full["extraction_report"]["document_ir"]["blocks"]) == 10_000
                full["benchmark_iteration"] = i
                save_ms, _, save_gap = worker_measure(worker, core.save_job_state, job, full)
                del full
                sample.update(cold_full_ms=full_ms, save_ms=save_ms, save_python_gap_ms=save_gap)
    finally:
        window.close()
        app.processEvents()
    return {
        "segments": 10_000,
        "state_bytes": snapshot.stat().st_size,
        "sidecar_bytes": sum(item.stat().st_size for item in snapshot.parent.glob("state-cold-*.json")),
        "rounds": samples, "summary": summarize(samples),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--seed", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.seed is not None:
        seed(args.repo.resolve(), args.seed)
        return
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    with tempfile.TemporaryDirectory(prefix="folith-sidecar-bench-") as folder:
        with redirect_stdout(sys.stderr):
            report = benchmark(args.repo.resolve(), Path(folder), args.rounds)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
