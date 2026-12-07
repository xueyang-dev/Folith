"""Measure longest GUI heartbeat gaps while deleting active synthetic jobs (#442).

The batch result also carries the GUI-thread spans of the post-delete library
refresh, so a regression can be attributed to a phase instead of only to the
heartbeat gap.  ``--library N`` widens the task library without adding running
engines: the refresh cost was proportional to the library, which is what made a
1 s freeze possible when only a handful of tasks were being deleted.
"""
from __future__ import annotations

import argparse
import functools
import json
import math
import os
import statistics
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path


def seed(core, case, library=None):
    """Five active jobs and a library of older snapshots in the large case."""
    pairs = [{"source": f"Page {i}: The archivist numbered the translated sections. " * 6,
              "target": f"第 {i} 页，档案员为已译章节编号。" * 6}
             for i in range(10_000)] if case == "large" else [{"source": "Page", "target": "页"}]
    paras = [pair["source"] for pair in pairs]
    total = max(5, int(library)) if library else (17 if case == "large" else 5)
    # Only the five delete targets carry the heavy body; the rest of a widened
    # library is ordinary small tasks (300 × 10k segments would be gigabytes).
    light = [{"source": "Page", "target": "页"}]
    ids = []
    for i in range(total):
        job_id = f"gx8-job-{i:03d}"
        state = core.new_job_state(f"archive-{i:03d}.txt")
        bulky = library is None or i < 5
        state.update(paras=paras if bulky else ["Page"],
                     pairs=pairs if bulky else light, p1_done=True)
        core.save_job_state(job_id, state)
        if i < 5:
            ids.append(job_id)
        else:
            # An older task without a derived summary follows the supported
            # read-only fallback. Keep those tasks in the library after deletion.
            (core.job_dir(job_id) / "summary.json").unlink()
    return ids


def run_case(app, window_module, paths, adapter, test_driver, case, library=None):
    base_dir = paths.data_dir
    ids = seed(adapter.core, case, library)
    window = window_module.MainWindow(adapter.EngineConfig(target_lang="简体中文"), paths, None)
    window.show()
    engines = []
    try:
        assert test_driver._pump(app, lambda: not window.runner.busy, timeout=60)
        window.timer.stop()  # isolate the delete's own refresh from periodic polling
        engines = [test_driver.FakeEngine(base_dir, job_id, honor_cancel=case == "large" and i < 4)
                   for i, job_id in enumerate(ids)]
        for engine in engines:
            engine.start()
        for engine in engines:
            engine.wait_running()
        assert all(adapter.core.job_is_active(job_id) for job_id in ids)

        spans = []
        def trace(name, method):
            @functools.wraps(method)
            def timed(*args, **kwargs):
                started = time.perf_counter()
                try:
                    return method(*args, **kwargs)
                finally:
                    spans.append({"name": name, "gui": threading.current_thread() is threading.main_thread(),
                                  "ms": round((time.perf_counter() - started) * 1000, 3)})
            return timed

        methods = [(adapter, name) for name in (
            "load_state", "job_name_for_delete", "list_jobs", "project_options", "delete_job")
            if hasattr(adapter, name)]
        # #442: the delete path's remaining GUI work is the library refresh.
        methods += [(window.home, "set_rows"), (window.home, "set_projects")]
        originals = [(owner, name, getattr(owner, name)) for owner, name in methods]
        for owner, name, method in originals:
            setattr(owner, name, trace(name, method))

        def start():
            assert window.delete_jobs(ids)

        try:
            start_s, gaps, finished, *_ = test_driver._run_with_heartbeat(
                app, start, lambda: not window._delete_in_flight and not window.runner.busy)
        finally:
            for owner, name, method in originals:
                setattr(owner, name, method)

        assert finished
        remaining = [job_id for job_id in ids if (base_dir / job_id).is_dir()]
        assert remaining == (ids if case == "stuck" else ids[-1:])
        assert "WRITE FAILED" not in (base_dir / "engine.log").read_text(encoding="utf-8")
        assert all(adapter.core.load_job_state(job_id) for job_id in remaining)
        gui = {}
        for span in spans:
            if span["gui"]:
                gui.setdefault(span["name"], []).append(span["ms"])
        return {"return_ms": round(start_s * 1000, 3), "max_gap_ms": round(max(gaps) * 1000, 3),
                "gui_ms": {name: round(sum(values), 3) for name, values in gui.items()},
                "spans": spans}
    finally:
        for engine in engines:
            engine.stop()
        window.timer.stop()
        window._closing_accepted = True
        window.close()
        app.removeEventFilter(window)
        window.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def benchmark(repo, root, case, rounds, library=None):
    sys.path[:0] = [str(repo), str(repo / "tests")]
    os.chdir(repo)
    for key, directory in {"HOME": "home", "USERPROFILE": "home", "APPDATA": "appdata",
                           "LOCALAPPDATA": "localappdata", "FOLITH_QT_SETTINGS_DIR": "settings"}.items():
        target = root / directory
        target.mkdir(exist_ok=True)
        os.environ[key] = str(target)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
    os.environ["FOLITH_SKIP_ONBOARDING"] = "1"
    from folith.qt import bootstrap

    bootstrap.prepare_environment(data_dir=root / "boot-data", log_dir=root / "boot-logs")
    from folith.qt import adapter, window
    import task_delete_async_gui_test as driver

    app = window.build_application(["delete-active-jobs"])
    batches = []
    for i in range(rounds):
        paths = bootstrap.prepare_environment(data_dir=root / f"data-{i}", log_dir=root / f"logs-{i}")
        adapter.core.OUTPUT_DIR = paths.data_dir
        batches.append(run_case(app, window, paths, adapter, driver, case, library))
    maxima = sorted(batch["max_gap_ms"] for batch in batches)
    return {"case": case, "library": library or (17 if case == "large" else 5),
            "p50_ms": statistics.median(maxima),
            "p95_ms": maxima[math.ceil(0.95 * len(maxima)) - 1], "max_ms": maxima[-1],
            "batches": batches}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--case", choices=("stuck", "large"), default="large")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--library", type=int, default=None,
                        help="tasks in the library; the delete refreshes all of them")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    if args.library is not None and args.library < 5:
        parser.error("--library must be at least 5")
    with tempfile.TemporaryDirectory(prefix="folith-delete-bench-") as path:
        with redirect_stdout(sys.stderr):
            result = benchmark(args.repo.resolve(), Path(path), args.case, args.rounds,
                               args.library)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
