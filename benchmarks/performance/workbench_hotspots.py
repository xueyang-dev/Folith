"""Compare the #454 Workbench hotspots with the same synthetic data on either ref.

Run this script with the same Python, Qt platform and --rounds for both arms.
Use --repo to point it at a detached baseline checkout.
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
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path


def measured(run, *args):
    start = time.perf_counter()
    run(*args)
    return (time.perf_counter() - start) * 1000


def stats(samples):
    sorted_samples = sorted(samples)
    return {
        "median_ms": round(statistics.median(samples), 3),
        "p95_ms": round(sorted_samples[math.ceil(0.95 * len(samples)) - 1], 3),
    }


def synthetic_state(core, segments):
    state = core.new_job_state("archive.txt")
    state.update(p1_done=True, p2_done=True, report_enabled=False)
    state["paras"] = [f"The illustrated archive contains page {index}."
                      for index in range(segments)]
    state["pairs"] = [{"source": source, "target": f"档案第 {index} 页",
                       "segment_uid": f"s{index}"}
                      for index, source in enumerate(state["paras"])]
    return state


def measure_scrolling(app, core, adapter, views, rounds):
    class TracedView(views.WorkbenchView):
        def __init__(self):
            self.samples = Counter()
            self.hiding = False
            super().__init__()
            original = self.inline_editor.hide_all

            def traced_hide():
                previous = self.hiding
                self.hiding = True
                try:
                    original()
                finally:
                    self.hiding = previous

            self.inline_editor.hide_all = traced_hide

        def _row_selected(self, position):
            self.samples["selection_inside_hide"] += int(self.hiding)
            super()._row_selected(position)

    state = synthetic_state(core, 250)
    core.save_job_state("scroll", state)
    view = TracedView()
    view.resize(1300, 800)
    view.show()
    view.load("scroll", adapter.EngineConfig(target_lang="简体中文"),
              state, adapter.segment_rows("scroll", state), [])
    app.processEvents()
    scroll = view.segment_list.verticalScrollBar()

    def scroll_away():
        for value in range(100, 4000, 100):
            scroll.setValue(value)
        app.processEvents()

    samples = []
    reentries = []
    moved = 0
    for _ in range(rounds):
        scroll.setValue(0)
        view.select_segment(0)
        view.target_edit.setFocus()
        app.processEvents()
        assert view.target_edit.hasFocus() and scroll.maximum() >= 3900
        view.samples.clear()
        samples.append(measured(scroll_away))
        reentries.append(view.samples["selection_inside_hide"])
        moved += int(view.segment_list.currentIndex().row() != 0)
    view.close()
    app.processEvents()
    return stats(samples) | {"selection_reentries": reentries, "row_changed_rounds": moved}


def measure_filtering(core, views, delivery, rounds):
    state = synthetic_state(core, 10_000)
    state["findings"] = [
        {"type": "review_finding", "review_event_id": f"review-{i // 10}",
         "segment_index": i, "reason": "The translation dropped a qualifier.",
         "severity": "blocking" if i % 8 == 0 else "actionable"}
        for i in range(9_990)
    ]
    view = views.WorkbenchView()
    view._replace_state(state)
    original = delivery.finding_fingerprint
    calls = 0

    def counted(finding):
        nonlocal calls
        calls += 1
        return original(finding)

    delivery.finding_fingerprint = counted
    def verify_indexes(expected):
        assert view.filtered_indexes() == expected

    output = {}
    try:
        for name, active in (("all_rows", False), ("blocking_filter", True)):
            view._only_issues = active
            expected = list(range(0, 9_990, 8)) if active else list(range(10_000))

            calls = 0
            output[name] = stats([measured(verify_indexes, expected) for _ in range(rounds)]) | {
                "fingerprints_per_round": calls / rounds,
            }
    finally:
        delivery.finding_fingerprint = original
        view.close()
    return output


def measure_layout(app, flow_layout, style, rounds):
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QWidget

    host = QWidget()
    row = flow_layout.FlowRow(host, spacing=8)
    labels = ("Archivdokumente für die Überprüfung", "继续处理尚未完成的段落",
              "Продолжить работу с документом", "متابعة مراجعة المستند")
    for i in range(20):
        button = style.ElideButton(labels[i % len(labels)], host)
        button.setMaximumWidth(240)
        row.addWidget(button)
    host.resize(600, 800)
    host.show()
    app.processEvents()
    original = flow_layout._width_bounds
    calls = 0

    def counted(item):
        nonlocal calls
        calls += 1
        return original(item)

    flow_layout._width_bounds = counted
    widths = [300 + i * 17 for i in range(24)]
    def run_widths(action):
        for width in widths:
            action(width)

    output = {}
    try:
        for name, action in (
            ("measure", lambda width: row.heightForWidth(width)),
            ("place", lambda width: row.setGeometry(QRect(0, 0, width, 800))),
        ):
            calls = 0
            output[name] = stats([measured(run_widths, action) for _ in range(rounds)]) | {
                "widths_per_round": len(widths),
                "item_bounds_per_round": calls / rounds,
            }
    finally:
        flow_layout._width_bounds = original
        host.close()
    return output


def benchmark(repo, root, rounds):
    sys.path.insert(0, str(repo))
    os.chdir(repo)
    for variable, name in {
        "HOME": "home", "USERPROFILE": "home", "FOLITH_OUTPUT_DIR": "outputs",
        "FOLITH_DESKTOP_DATA_DIR": "outputs", "FOLITH_QT_SETTINGS_DIR": "settings",
        "FOLITH_DESKTOP_LOG_DIR": "logs",
    }.items():
        directory = root / name
        directory.mkdir(exist_ok=True)
        os.environ[variable] = str(directory)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
    os.environ["FOLITH_SKIP_ONBOARDING"] = "1"

    from PySide6.QtWidgets import QApplication
    import core
    from folith import delivery
    from folith.qt import adapter, flow_layout, style, views

    app = QApplication([])
    style.set_current_theme("light")
    style.apply_theme(app, "light")
    return {
        "rounds": rounds,
        "scrolling_250_segments": measure_scrolling(app, core, adapter, views, rounds),
        "filtering_10000_segments": measure_filtering(core, views, delivery, rounds),
        "flow_layout_20_buttons": measure_layout(app, flow_layout, style, rounds),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--rounds", type=int, default=20)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    with tempfile.TemporaryDirectory(prefix="folith-workbench-hotspots-") as folder:
        with redirect_stdout(sys.stderr):
            result = benchmark(args.repo.resolve(), Path(folder), args.rounds)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
