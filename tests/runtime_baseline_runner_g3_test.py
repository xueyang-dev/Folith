"""G3（#456）：五个核心操作的 p95 对照计划预算。

0.8.2 计划 §10 给的是**10,000 段任务**上的五条预算：滚动 ≤ 50 ms、选中到详情
≤ 100 ms、切页 ≤ 150 ms（首次 300 ms）、键入回显 ≤ 50 ms、打开浮层 ≤ 100 ms。
S5 场景把这张表变成可以跑的数字：

* 先在**测量窗口之外**把任务做好（导入 + 翻译完成 + 重开），
* 再用 S1 的同一套交互循环驱动这五个操作，
* 所有样本都落在 ``complete`` 阶段，因此报告的 p95 是"读一本已完成的书"。

CI 上没有 10,000 段的真实任务（也不该在 CI 里花那笔时间），所以自测用一个小任务：
它验证**工具与判据**，真实的 10,000 段数据要等冻结候选与安静窗口。
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "runtime_baseline_runner.py"
EVIDENCE_DIR = ROOT / ".regression-logs"


G3_OPERATIONS = ("scroll", "select_segment", "type_echo",
                 "page_switch", "open_panel")


def _g3_brief(g3: dict | None) -> str:
    """Complete g3 failure detail (#899): no truncation.

    The old ``assert g3["ok"] is True, g3`` let pytest format the whole dict;
    saferepr cuts at ~240 characters, losing ``over_budget``/``failures``/p95.
    This message is handed to ``pytest.fail(..., pytrace=False)`` verbatim, so
    it names each operation's p95, budget, sample count and every scenario
    failure without a length budget.
    """
    if not isinstance(g3, dict):
        return f"g3 is not a report: {g3!r}"
    lines = [
        f"g3 verdict={g3.get('verdict')!r} ok={g3.get('ok')!r}",
        f"over_budget={g3.get('over_budget')} missing={g3.get('missing')}",
        f"insufficient_samples={g3.get('insufficient_samples')} "
        f"ui_longest_stall_ms={g3.get('ui_longest_stall_ms')} "
        f"ui_freeze_detected={g3.get('ui_freeze_detected')} "
        f"ui_freeze_threshold_ms={g3.get('ui_freeze_threshold_ms')}",
        f"task_segments={g3.get('task_segments')}",
    ]
    operations = g3.get("operations") or {}
    if operations:
        lines.append("operations (name: p95_ms / budget_ms / count / within_budget):")
        for name, row in operations.items():
            row = row or {}
            lines.append(
                f"  {name}: p95_ms={row.get('p95_ms')} "
                f"budget_ms={row.get('budget_ms')} count={row.get('count')} "
                f"within_budget={row.get('within_budget')}")
    else:
        lines.append("operations: <none>")
    failures = [str(item) for item in (g3.get("failures") or [])]
    lines.append(f"failures ({len(failures)}):")
    if failures:
        lines.extend(f"  - {item}" for item in failures)
    else:
        lines.append("  <none>")
    return "\n".join(lines)


def _g3_problem(g3: dict | None) -> str | None:
    """Return the complete detail when g3 is not a clean pass, else None."""
    if not isinstance(g3, dict) or g3.get("ok") is not True:
        return _g3_brief(g3)
    if g3.get("missing") or g3.get("over_budget") or g3.get("insufficient_samples"):
        return _g3_brief(g3)
    if g3.get("ui_freeze_detected") is True:
        return _g3_brief(g3)
    operations = g3.get("operations") or {}
    if set(operations) != set(G3_OPERATIONS):
        return _g3_brief(g3)
    for row in operations.values():
        row = row or {}
        if row.get("p95_ms") is None or row.get("within_budget") is not True:
            return _g3_brief(g3)
    return None


def _copy_evidence(report_path: Path) -> Path | None:
    """Keep the full report for the CI artifact when the g3 verdict fails."""
    try:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        target = EVIDENCE_DIR / f"{Path(__file__).stem}-{report_path.name}"
        shutil.copyfile(report_path, target)
        return target
    except OSError as exc:  # a read-only checkout must not hide the real failure
        print(f"could not copy {report_path} to {EVIDENCE_DIR}: {exc}",
              file=sys.stderr)
        return None



def _module():
    spec = importlib.util.spec_from_file_location("g3_runner", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["g3_runner"] = module
    spec.loader.exec_module(module)
    return module


def _recorder(mod, samples):
    """An OperationRecorder holding ``{operation: [ms, ...]}`` in ``complete``."""
    recorder = mod.OperationRecorder()
    for name, values in samples.items():
        for value in values:
            recorder.add(name, "complete", float(value))
    return recorder


# ---------------------------------------------------------------------------
# 1. the table's judge
# ---------------------------------------------------------------------------

def test_all_five_operations_within_budget_pass():
    mod = _module()
    recorder = _recorder(mod, {
        "scroll": [1.0, 2.0, 3.0, 4.0, 5.0] * 4,
        "select_segment": [10.0, 20.0, 30.0] * 7,
        "type_echo": [2.0, 3.0] * 10,
        "page_switch": [40.0, 50.0, 60.0] * 7,
        "open_panel": [20.0, 25.0] * 10,
    })
    report = mod.g3_report(recorder, segments=10000)
    assert report["ok"] is True and report["verdict"] == "pass"
    assert set(report["operations"]) == set(mod.CORE_OPERATIONS)
    assert report["operations"]["scroll"]["p95_ms"] is not None
    assert report["operations"]["scroll"]["budget_ms"] == 50.0
    assert report["min_samples"] == 20
    assert report["insufficient_samples"] == []


def test_an_operation_over_budget_fails_and_is_named():
    mod = _module()
    # 20 samples, three far above the 50 ms scroll budget: p95 (nearest-rank,
    # index ceil(0.95*20)=19) lands on the slow tail.
    recorder = _recorder(mod, {
        "scroll": [1.0] * 17 + [900.0] * 3,
        "select_segment": [5.0] * 20,
        "type_echo": [5.0] * 20,
        "page_switch": [5.0] * 20,
        "open_panel": [5.0] * 20,
    })
    report = mod.g3_report(recorder, segments=10000)
    assert report["ok"] is False
    assert report["over_budget"] == ["scroll"]
    assert report["verdict"] == "fail:over:scroll"
    assert report["operations"]["scroll"]["within_budget"] is False


def test_a_zero_scroll_is_labelled_a_clock_floor_not_a_silent_zero():
    """W-89 scroll p95 was 0.0 on every Windows round, with samples present.

    The runner now times with perf_counter; if a machine still reports all-zero
    samples, the row must say it is the timer's lower bound instead of letting a
    0.0 look like a measured zero-cost operation.
    """
    mod = _module()
    recorder = _recorder(mod, {
        "scroll": [0.0] * 20,
        "select_segment": [40.0] * 20, "type_echo": [5.0] * 20,
        "page_switch": [5.0] * 20, "open_panel": [5.0] * 20,
    })
    report = mod.g3_report(recorder, segments=10000)
    scroll = report["operations"]["scroll"]
    assert scroll["p95_ms"] == 0.0
    assert scroll["clock_floor"] is True
    assert "lower bound" in scroll["note"]


def test_a_missing_operation_is_a_failure_not_a_silent_pass():
    mod = _module()
    recorder = _recorder(mod, {
        "scroll": [1.0] * 20, "select_segment": [1.0] * 20,
        "type_echo": [1.0] * 20,
        "page_switch": [1.0] * 20,  # open_panel never sampled
    })
    report = mod.g3_report(recorder, segments=10000)
    assert report["ok"] is False
    assert report["missing"] == ["open_panel"]
    assert report["verdict"] == "fail:missing:open_panel"


def test_scenario_failures_fail_the_g3_verdict():
    mod = _module()
    recorder = _recorder(mod, {name: [1.0] * 20 for name in mod.CORE_OPERATIONS})
    report = mod.g3_report(recorder, segments=10000,
                           failures=["panel(activity_popover): RuntimeError: boom"])
    assert report["ok"] is False and report["verdict"] == "fail:"
    assert report["failures"] == ["panel(activity_popover): RuntimeError: boom"]


def test_the_report_says_which_task_size_the_numbers_came_from():
    """A 500-segment run must not read as if it measured the plan's 10,000."""
    mod = _module()
    recorder = _recorder(mod, {name: [1.0] * 20 for name in mod.CORE_OPERATIONS})
    small = mod.g3_report(recorder, segments=500)
    assert small["task_segments"] == 500
    assert "10,000" in small["budgets_from"]


def test_fewer_than_twenty_samples_is_insufficient_and_cannot_pass():
    mod = _module()
    recorder = _recorder(mod, {
        "scroll": [1.0] * 19,
        "select_segment": [1.0] * 20,
        "type_echo": [1.0] * 20,
        "page_switch": [1.0] * 20,
        "open_panel": [1.0] * 20,
    })
    report = mod.g3_report(recorder, segments=10000)
    assert report["ok"] is False
    assert report["insufficient_samples"] == ["scroll"]
    assert report["verdict"] == "fail:insufficient_samples:scroll"
    assert report["sample_verdict"] == "样本不足"
    row = report["operations"]["scroll"]
    assert row["count"] == 19 and row["samples_sufficient"] is False
    assert row["reason"] == "样本不足"
    assert "样本不足" in json.dumps(report, ensure_ascii=False)


def test_a_131_second_ui_stall_fails_even_when_every_operation_passes():
    mod = _module()
    recorder = _recorder(mod, {name: [1.0] * 20 for name in G3_OPERATIONS})
    jank = {
        "measured": True,
        "enabled": True,
        "observed_s": 48.0,
        "pulse_count": 1900,
        "window": {"observed_s": 48.0},
        "interval_ms": {"max": 131000.0},
        "longest": {"interval_ms": 131000.0, "blocked_ms": 130975.0,
                    "severity": "severe", "at": "2026-12-17T00:00:00.000Z"},
    }
    report = mod.g3_report(recorder, segments=10000, gui_jank=jank)
    assert report["ok"] is False
    assert report["ui_longest_stall_ms"] == 131000.0
    assert report["ui_stall_measured"] is True
    assert report["ui_stall_within_target"] is False
    assert report["ui_freeze_threshold_ms"] == 30_000.0
    assert report["ui_freeze_detected"] is True
    assert report["ui_stall_verdict"] == "freeze"
    assert report["insufficient_samples"] == []
    assert report["verdict"].startswith("fail:")
    assert "ui_freeze:131000.0" in report["verdict"]


def test_a_slow_ci_563ms_stall_is_reported_as_over_target_but_not_a_freeze():
    """The CI short round must not depend on machine speed (Windows risk slice 563 ms)."""
    mod = _module()
    recorder = _recorder(mod, {name: [1.0] * 20 for name in G3_OPERATIONS})
    jank = {
        "measured": True,
        "enabled": True,
        "observed_s": 48.0,
        "pulse_count": 1900,
        "window": {"observed_s": 48.0},
        "interval_ms": {"max": 563.0},
        "longest": {"interval_ms": 563.0, "blocked_ms": 538.0,
                    "severity": "severe", "at": "2026-12-17T00:00:00.000Z"},
    }
    report = mod.g3_report(recorder, segments=10000, gui_jank=jank)
    assert report["ok"] is True and report["verdict"] == "pass"
    assert report["ui_longest_stall_ms"] == 563.0
    assert report["ui_stall_within_target"] is False
    assert report["ui_stall_target_exceeded"] is True
    assert report["ui_freeze_detected"] is False
    assert report["ui_stall_verdict"] == "over_target"
    assert _g3_problem(report) is None


def test_the_freeze_gate_uses_the_product_ui_watchdog_timeout():
    mod = _module()
    recorder = _recorder(mod, {name: [1.0] * 20 for name in G3_OPERATIONS})
    jank = {
        "measured": True,
        "observed_s": 60.0,
        "pulse_count": 2,
        "window": {"observed_s": 60.0},
        "interval_ms": {"max": 30_000.0},
        "longest": {"interval_ms": 30_000.0, "blocked_ms": 29_975.0},
    }
    report = mod.g3_report(recorder, segments=10000, gui_jank=jank)
    assert report["ui_freeze_threshold_ms"] == 30_000.0
    assert report["ui_freeze_detected"] is True
    assert report["ok"] is False


def test_clean_ui_window_reports_longest_interval_and_passes():
    mod = _module()
    recorder = _recorder(mod, {name: [1.0] * 20 for name in G3_OPERATIONS})
    jank = {
        "measured": True,
        "enabled": True,
        "observed_s": 45.0,
        "pulse_count": 1600,
        "window": {"observed_s": 45.0},
        "interval_ms": {"max": 42.0},
        "longest": None,
    }
    report = mod.g3_report(recorder, segments=10000, gui_jank=jank)
    assert report["ok"] is True and report["verdict"] == "pass"
    assert report["ui_longest_stall_ms"] == 42.0
    assert report["ui_stall_within_target"] is True
    assert report["ui_freeze_detected"] is False
    assert report["ui_stall_verdict"] == "within_target"


# ---------------------------------------------------------------------------
# 2. one short real S5 round (small task; CI cannot carry 10,000 segments)
# ---------------------------------------------------------------------------

def test_a_short_s5_round_samples_all_five_operations(tmp_path):
    out = tmp_path / "s5"
    env = dict(os.environ)
    env.update({"QT_QPA_PLATFORM": "offscreen", "FOLITH_QT_NONINTERACTIVE": "1"})
    started = time.monotonic()
    run = subprocess.run(
        [sys.executable, str(SCRIPT), "--out", str(out), "--scenario", "S5",
         "--paras", "40", "--seconds", "45", "--offscreen"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=420)
    elapsed = time.monotonic() - started
    report_path = out / "runtime-baseline.json"
    assert report_path.is_file(), run.stdout[-3000:] + run.stderr[-3000:]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["scenario"] == "S5" and report["implemented"] is True
    g3 = report["g3"]
    problem = _g3_problem(g3)
    if problem is not None:
        _copy_evidence(report_path)
        pytest.fail(problem, pytrace=False)
    # The task is built before measuring: its segment count is reported, and the
    # operations were driven on it (not on an empty window).
    assert report["translation"]["build"]["segments"] >= 1
    # The S5 report carries the UI's longest stall even when all five p95s pass;
    # the sampler window starts before the fresh open of the finished task.
    assert report["metrics"]["gui_jank"]["measured"] is True
    assert g3["ui_longest_stall_ms"] is not None
    assert g3["ui_stall_measured"] is True
    assert g3["ui_freeze_detected"] is False
    assert g3["ui_freeze_threshold_ms"] == round(
        float(report["metrics"]["ui_health"]["timeout_seconds"]) * 1000.0, 2)
    assert g3["min_samples"] == 20
    # #899: every core operation must have enough samples that nearest-rank p95
    # is no longer identical to the single maximum (ceil(0.95 * 20) == 19 < 20).
    for name in G3_OPERATIONS:
        assert g3["operations"][name]["count"] >= 20, g3["operations"]
    cycles = report["translation"]["cycles"]
    assert cycles["scroll"] > 0 and cycles["page"] > 0, cycles
    assert elapsed < 300, f"the round took {elapsed:.0f}s"
    # And --verify judges it by the G3 contract, not the jank one.
    verify = subprocess.run([sys.executable, str(SCRIPT), "--verify", str(out)],
                            cwd=str(ROOT), env=env, capture_output=True, text=True,
                            timeout=120)
    verdict = json.loads(verify.stdout)
    assert verdict["ok"] is True, verdict
    names = {check["check"] for check in verdict["checks"]}
    assert {"g3_table_present", "all_five_operations_reported",
            "budget_verdict_recorded"} <= names


# ---------------------------------------------------------------------------
# #899: a failure must be readable in the log and keep the full report
# ---------------------------------------------------------------------------

def test_g3_failure_detail_names_operation_p95_budget_count_and_failures():
    """Injected over-budget + scenario failures: complete detail, no truncation."""
    mod = _module()
    long_failure = "panel(activity_popover): RuntimeError: " + "x" * 400
    recorder = _recorder(mod, {
        "scroll": [1.0] * 17 + [900.0] * 3,
        "select_segment": [5.0] * 20,
        "type_echo": [5.0] * 20,
        "page_switch": [5.0] * 20,
        "open_panel": [5.0] * 20,
    })
    g3 = mod.g3_report(
        recorder, segments=9999,
        failures=[long_failure, "second scenario failure"])
    assert g3["ok"] is False
    problem = _g3_problem(g3)
    assert problem is not None
    assert "verdict='fail:over:scroll'" in problem
    assert "over_budget=['scroll']" in problem
    assert "missing=[]" in problem
    assert "task_segments=9999" in problem
    assert ("scroll: p95_ms=900.0 budget_ms=50.0 count=20 "
            "within_budget=False") in problem
    assert ("select_segment: p95_ms=5.0 budget_ms=100.0 count=20 "
            "within_budget=True") in problem
    assert "failures (2):" in problem
    assert long_failure in problem
    assert "second scenario failure" in problem
    assert len(problem) > 400 and not problem.endswith("...")


def test_g3_problem_is_none_for_a_clean_pass_and_flags_any_inconsistency():
    mod = _module()
    recorder = _recorder(mod, {name: [1.0] * 20 for name in G3_OPERATIONS})
    clean = mod.g3_report(recorder, segments=10000)
    assert _g3_problem(clean) is None
    inconsistent = dict(clean, ok=True, over_budget=["scroll"])
    detail = _g3_problem(inconsistent)
    assert detail is not None and "over_budget=['scroll']" in detail


def test_copy_evidence_writes_the_full_report_into_the_artifact_dir(
        tmp_path, monkeypatch):
    report = tmp_path / "runtime-baseline.json"
    report.write_text(json.dumps({"g3": {"ok": False, "verdict": "fail:"}}),
                      encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "EVIDENCE_DIR",
                        tmp_path / ".regression-logs")
    target = _copy_evidence(report)
    assert target is not None and target.is_file()
    assert json.loads(target.read_text(encoding="utf-8"))["g3"]["ok"] is False


def _s5_stub_driver(*, clock, seconds=45.0):
    """Minimal S5 window/workbench that records panel open/close pairs.

    The stub implements the real ``isVisible``/``followup_drawer_open`` checks
    so the driver's panel validation runs, not just an unverified no-op.
    """
    from types import SimpleNamespace

    mod = _module()
    panel_events: list[tuple[str, bool]] = []
    drawer_open = {"value": False}

    class _Bar:
        def __init__(self):
            self._v = 0

        def maximum(self):
            return 120

        def value(self):
            return self._v

        def setValue(self, v):
            self._v = v

    class _Popover:
        def __init__(self, kind: str):
            self.kind = kind

        def close(self):
            if self.kind == "activity_popover":
                panel_events.append((self.kind, False))

        def isVisible(self):
            return self.kind == "activity_popover" or drawer_open["value"]

    class _Workbench:
        _projections_loading = False

        def __init__(self):
            self._bar = _Bar()
            self.segment_list = SimpleNamespace(
                verticalScrollBar=lambda: self._bar,
                model=lambda: SimpleNamespace(rowCount=lambda: 10),
            )
            self.activity_popover = _Popover("activity_popover")
            self.followup_popover = _Popover("followup_drawer")

        def visible_segment_count(self):
            return 10

        def select_segment(self, _index):
            return True

        def set_editor_text_for_test(self, _text):
            pass

        def flush_draft(self):
            pass

        def show_page(self, _page_id):
            pass

        def open_activity(self):
            panel_events.append(("activity_popover", True))

        def set_followup_drawer_open(self, open_):
            drawer_open["value"] = bool(open_)
            panel_events.append(("followup_drawer", bool(open_)))

        def followup_drawer_open(self):
            return drawer_open["value"]

    window = SimpleNamespace(
        workbench=_Workbench(),
        submit_edit=lambda _i: None,
        open_job=lambda _jid: None,
        _opening_job_id="",
        _current_job_id="job-1",
        _open_request=None,
    )
    operations = mod.OperationRecorder()
    result = {"steps": [], "failures": []}
    driver = mod._InteractionDriver(
        preset_job="job-1",
        app=SimpleNamespace(quit=lambda: None),
        window=window,
        adapter=SimpleNamespace(),
        jank=None,
        fixture=Path("dummy.epub"),
        seconds=seconds,
        settle_timeout=30.0,
        result=result,
        operations=operations,
        clock=clock,
    )
    return mod, driver, result, operations, panel_events


def test_s5_driver_pairs_panel_open_close_and_samples_above_p95_max_floor():
    """#899: S5 must close the same panel it opened and collect >= 20 samples."""
    now = [0.0]
    mod, driver, result, operations, panel_events = _s5_stub_driver(
        clock=lambda: now[0])
    driver.begin()
    driver.tick()  # _tick_open -> interact
    step = 0.25
    while not driver.finished and now[0] < 60.0:
        now[0] += step
        driver.tick()

    assert result["failures"] == []
    # Every open_panel is paired with a close_panel of the exact same kind.
    assert len(panel_events) >= 40
    for idx in range(0, len(panel_events) - 1, 2):
        open_kind, is_open = panel_events[idx]
        close_kind, is_close = panel_events[idx + 1]
        assert is_open is True and is_close is False
        assert open_kind == close_kind

    g3 = mod.g3_report(operations, segments=80, failures=result["failures"])
    assert g3["ok"] is True
    for name in G3_OPERATIONS:
        assert g3["operations"][name]["count"] >= 20, (name, g3["operations"][name])


def test_s5_sampling_survives_a_slow_event_loop():
    """#899: half-second CI scheduler stalls must not starve open_panel samples.

    With the short round's 45 s window and a tick delayed to 0.6 s, the old
    1.0 s panel cadence rounded to one toggle every 1.2 s: only 19 open_panel
    samples, below the 20-sample floor -> ``fail:insufficient_samples`` even
    though every operation returned in milliseconds.  Densified cadences keep
    a comfortable margin and p95 tolerance without changing budgets.
    """
    now = [0.0]
    mod, driver, result, operations, panel_events = _s5_stub_driver(
        clock=lambda: now[0])
    driver.begin()
    driver.tick()
    while not driver.finished and now[0] < 60.0:
        now[0] += 0.6
        driver.tick()

    assert result["failures"] == []
    g3 = mod.g3_report(operations, segments=80, failures=result["failures"])
    assert g3["ok"] is True, (g3["verdict"], g3["operations"])
    assert g3["insufficient_samples"] == []
    for name in G3_OPERATIONS:
        assert g3["operations"][name]["count"] >= 20, (
            name, g3["operations"][name])
    assert len(panel_events) >= 40
    for idx in range(0, len(panel_events) - 1, 2):
        open_kind, is_open = panel_events[idx]
        close_kind, is_close = panel_events[idx + 1]
        assert is_open is True and is_close is False
        assert open_kind == close_kind


def test_s5_waits_for_projections_before_interacting_and_refuses_fake_open():
    """S5's 0.004 ms open_panel: early no-ops while projections load are not opens."""
    from types import SimpleNamespace

    mod = _module()
    now = [0.0]
    events: list[tuple[str, bool]] = []
    visible = [False]

    class _Bar:
        def __init__(self):
            self._v = 0

        def maximum(self):
            return 120

        def value(self):
            return self._v

        def setValue(self, v):
            self._v = v

    class _Workbench:
        _projections_loading = True

        def __init__(self):
            self.fake_open = False
            self._bar = _Bar()
            self.segment_list = SimpleNamespace(
                verticalScrollBar=lambda: self._bar,
                model=lambda: SimpleNamespace(rowCount=lambda: 10),
            )
            self.activity_popover = SimpleNamespace(
                close=lambda: events.append(("activity_popover", False)),
                isVisible=lambda: visible[0],
            )

        def visible_segment_count(self):
            return 10

        def select_segment(self, _index):
            return True

        def set_editor_text_for_test(self, _text):
            pass

        def flush_draft(self):
            pass

        def show_page(self, _page_id):
            pass

        def open_activity(self):
            if self._projections_loading or self.fake_open:
                return
            events.append(("activity_popover", True))
            visible[0] = True

        def set_followup_drawer_open(self, open_):
            events.append(("followup_drawer", bool(open_)))

    wb = _Workbench()
    window = SimpleNamespace(
        workbench=wb,
        submit_edit=lambda _i: None,
        open_job=lambda _jid: None,
        _opening_job_id="",
        _current_job_id="job-1",
    )
    result = {"steps": [], "failures": []}
    operations = mod.OperationRecorder()
    driver = mod._InteractionDriver(
        preset_job="job-1", app=SimpleNamespace(quit=lambda: None),
        window=window, adapter=SimpleNamespace(), jank=None,
        fixture=Path("dummy.epub"), seconds=45.0, settle_timeout=30.0,
        result=result, operations=operations, clock=lambda: now[0],
    )
    driver.begin()
    driver.tick()
    assert driver.state == "open"
    assert events == [] and operations.count("open_panel", "complete") == 0
    now[0] += 5.0
    driver.tick()
    assert driver.state == "open" and events == []

    wb._projections_loading = False
    now[0] += 0.25
    driver.tick()
    assert driver.state == "interact"
    now[0] += 1.1
    driver.tick()
    assert events and events[0] == ("activity_popover", True)
    assert operations.count("open_panel", "complete") == 1

    # A call that returns without making the popover visible is a failure, not a
    # tiny "successful" sample.
    visible[0] = False
    wb.fake_open = True
    with pytest.raises(RuntimeError, match="did not become visible"):
        driver._toggle_panel(wb, "activity_popover", True)
