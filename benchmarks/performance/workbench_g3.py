"""Measure the five G3 interactions described in the 0.8.2 plan §10.

Run with the same Python, Qt platform and --rounds, using --repo to select a
checkout. The benchmark opens its own synthetic 10,000-segment finished task.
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
from collections import defaultdict
from contextlib import redirect_stdout
from pathlib import Path

SEGMENTS = 10_000


def make_job(adapter, root, config):
    sources = [
        f"Page {index + 1} records the condition of the illustrated archive. "
        + ("Each volume is checked before the archive opens. " * (index % 3))
        for index in range(SEGMENTS)
    ]
    fixture = root / "g3-archive.txt"
    fixture.write_text("\n\n".join(sources), encoding="utf-8")
    job_id = adapter.import_documents([fixture], config)[0].job_id
    core = adapter.core
    state = core.load_job_state(job_id)
    state.update(
        p1_done=True, p2_done=True, p3_done=True, stage="REPORT_GENERATED",
        paras=sources, target_lang="简体中文", report_enabled=True,
        p3_md="# 档案译文审校\n\n语句通顺。", pairs=[
            {"source": source,
             "target": f"第 {index + 1} 页记录了插图档案的状况。"
                       + ("档案开放前须逐册核查。" * (index % 3)),
             "segment_uid": f"g3-{index}"}
            for index, source in enumerate(sources)
        ],
        findings=[
            {"type": "review_finding", "review_event_id": f"g3-review-{index // 200}",
             "segment_index": index, "reason": "Check the qualifier for condition.",
             "severity": "blocking" if index % 200 == 0 else "actionable"}
            for index in range(0, SEGMENTS, 50)
        ],
    )
    core.save_job_state(job_id, state)
    core.update_runtime_state(job_id, status="completed")
    return job_id


def measure(app, view, rounds):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest

    samples = defaultdict(list)

    def record(name, action, *args):
        started = time.perf_counter()
        result = action(*args)
        app.processEvents()
        samples[name].append((time.perf_counter() - started) * 1_000)
        return result

    for page in ("review", "deliver"):
        record("first_page_switch", view.show_page, page)
        assert view.tabs.currentWidget() is view._pages[page]
    view.show_page("translate")
    app.processEvents()
    table = view.segment_list
    bar = table.verticalScrollBar()
    edit = view.target_edit

    for i in range(rounds):
        view.window().activateWindow()
        table.setFocus()
        app.processEvents()
        assert table.hasFocus(), i
        step = max(bar.pageStep(), 1)
        old_value = bar.value()
        assert bar.maximum() > step
        target_value = (old_value + step) % bar.maximum()
        record("scroll", bar.setValue, target_value)
        assert bar.value() != old_value, i

        index = 23 + i * 7919 % (SEGMENTS - 23)
        assert record("select_segment", view.select_segment, index)
        assert view._current_index == index and edit.isVisible(), (i, index)
        edit.setFocus()
        edit.moveCursor(QTextCursor.MoveOperation.End)
        original = edit.toPlainText()
        assert original.startswith(f"第 {index + 1} 页")
        record("type_echo", QTest.keyClick, edit, Qt.Key.Key_X)
        assert edit.toPlainText() == original + "x"
        QTest.keyClick(edit, Qt.Key.Key_Backspace)
        app.processEvents()

        other_page = ("review", "deliver")[(i // 2) % 2]
        page = other_page
        if i % 2:
            view.show_page(other_page)
            app.processEvents()
            page = "translate"
        record("page_switch", view.show_page, page)
        assert view.tabs.currentWidget() is view._pages[page]
        view.show_page("translate")
        app.processEvents()

        if i % 2:
            record("open_panel", view.open_activity)
            assert view.activity_popover.isVisible()
            view.activity_popover.close()
        else:
            record("open_panel", view.set_followup_drawer_open, True)
            assert view.followup_drawer_open() and view.followup_popover.isVisible()
            view.set_followup_drawer_open(False)
        app.processEvents()

    # GX-6 also identified a focus-dependent scroll failure. Measure those
    # attempts separately so a jump back cannot count as a successful scroll.
    scroll_snaps = 0
    scroll_reselections = 0
    view.window().activateWindow()
    for i in range(rounds):
        index = 23 + i * 7919 % (SEGMENTS - 23)
        assert view.select_segment(index)
        view.focus_editor()
        app.processEvents()
        assert edit.hasFocus(), i
        old_value = bar.value()
        selected_before_scroll = table.currentIndex().row()
        target_value = (old_value + max(bar.pageStep(), 1)) % bar.maximum()
        record("scroll_with_editor_focus", bar.setValue, target_value)
        scroll_snaps += int(bar.value() == old_value)
        scroll_reselections += int(table.currentIndex().row() != selected_before_scroll)

    timings = {
        name: {
            "count": len(values),
            "p50_ms": round(statistics.median(values), 3),
            "p95_ms": round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 3),
            "samples_ms": [round(value, 3) for value in values],
        }
        for name, values in samples.items()
    }
    return timings, {"scroll_snaps": scroll_snaps, "scroll_reselections": scroll_reselections}


def benchmark(repo, root, rounds):
    sys.path.insert(0, str(repo))
    os.chdir(repo)
    for variable, name in {
        "HOME": "home", "USERPROFILE": "home", "APPDATA": "appdata",
        "LOCALAPPDATA": "localappdata", "FOLITH_QT_SETTINGS_DIR": "settings",
    }.items():
        directory = root / name
        directory.mkdir(exist_ok=True)
        os.environ[variable] = str(directory)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
    os.environ["FOLITH_SKIP_ONBOARDING"] = "1"

    from folith.qt import bootstrap

    paths = bootstrap.prepare_environment(data_dir=root / "outputs", log_dir=root / "logs")
    from folith.qt import adapter, window

    app = window.build_application(["workbench-g3"])
    config = adapter.EngineConfig(target_lang="简体中文")
    job_id = make_job(adapter, root, config)
    main = window.MainWindow(config, paths, None)
    main.resize(1400, 900)
    main.show()
    try:
        main.open_job(job_id)
        view = main.workbench
        deadline = time.monotonic() + 120
        # #929 paints the grid before whole-book projections finish; wait for
        # the complete open before taking any latency sample.
        while (main._opening_job_id or main._current_job_id != job_id
               or view.visible_segment_count() != SEGMENTS
               or getattr(view, "_projections_loading", False)):
            if time.monotonic() > deadline:
                raise RuntimeError("The 10,000-segment workbench did not finish opening")
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        timings, effects = measure(app, view, rounds)
        return {
            "segments": SEGMENTS,
            "platform": app.platformName(),
            "operations": timings,
            "effects": effects,
        }
    finally:
        main.close()
        app.processEvents()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--rounds", type=int, default=24)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    with tempfile.TemporaryDirectory(prefix="folith-workbench-g3-") as folder:
        with redirect_stdout(sys.stderr):
            result = benchmark(args.repo.resolve(), Path(folder), args.rounds)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
