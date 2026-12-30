"""#653 / CX-46: repeatable frozen selftest rounds entry and its CI coverage."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from folith.qt import app as app_module
from folith.qt import selftest, selftest_rounds

ROOT = Path(__file__).resolve().parents[1]


def test_parser_accepts_rounds_mode_and_internal_round_number():
    args = app_module._parser().parse_args(
        ["--selftest-rounds", "3", "--selftest-round", "2",
         "--rounds-mode", "spawn"])
    assert args.selftest_rounds == 3
    assert args.selftest_round == 2
    assert args.rounds_mode == "spawn"
    assert app_module._parser().parse_args([]).rounds_mode == "in-process"
    assert app_module._parser().parse_args([]).selftest_rounds == 0


def test_source_round_command_uses_absolute_entry_script():
    command = selftest_rounds.round_command([])
    assert Path(command[1]).name == "qt_client.py"
    assert Path(command[1]).is_absolute()


def test_frozen_round_command_is_the_binary_itself(monkeypatch):
    monkeypatch.setattr(selftest_rounds.sys, "frozen", True, raising=False)
    assert selftest_rounds.round_command([]) == [selftest_rounds.sys.executable]


def test_isolation_env_pins_every_config_path(tmp_path):
    dirs = selftest_rounds.isolated_directories(tmp_path / "run")
    env: dict[str, str] = {"HOME": "<real-home>"}
    selftest_rounds.force_isolation(env, dirs)
    for name, directory in (("data", dirs["data"]), ("logs", dirs["logs"]),
                            ("output", dirs["data"]), ("settings", dirs["settings"])):
        assert env[selftest_rounds.ISOLATION_ENVS[name]] == str(directory)
    assert "<real-home>" not in env["FOLITH_DESKTOP_DATA_DIR"]
    assert all(Path(env[name]).is_dir() for name in selftest_rounds.ISOLATION_ENVS.values())


def test_run_rounds_keeps_going_after_a_failed_round(tmp_path):
    seen: list[tuple[int, dict[str, str]]] = []

    def fake_round(number, round_dir, argv, env):
        seen.append((number, env))
        round_dir.mkdir(parents=True, exist_ok=True)
        report = round_dir / "report.json"
        report.write_text(json.dumps({
            "ok": number != 2, "steps": ["imported", "reopened"],
            "error": None if number != 2 else "人工修改未提交",
        }), encoding="utf-8")
        return (0 if number != 2 else 1), json.loads(report.read_text()), ""

    result_path = tmp_path / "summary.json"
    summary = selftest_rounds.run_rounds(
        rounds=3, out_dir=tmp_path / "out", argv=["--selftest"],
        invoke_round=fake_round, report_path=result_path)

    assert [number for number, _ in seen] == [1, 2, 3]
    assert summary["ok"] is False
    assert summary["failed_rounds"] == [2]
    assert summary["passed"] == 2
    assert summary["rounds_detail"][1]["error"] == "人工修改未提交"
    assert [env["FOLITH_QT_SELFTEST_ROUND"] for _, env in seen] == ["1", "2", "3"]
    assert all(env["FOLITH_QT_NONINTERACTIVE"] == "1" for _, env in seen)
    assert Path(summary["isolation"]["data"]) == Path(summary["isolation"]["out"]) / "data"
    assert json.loads(result_path.read_text(encoding="utf-8"))["failed_rounds"] == [2]


def test_run_rounds_rejects_zero_rounds(tmp_path):
    with pytest.raises(ValueError, match="至少是 1"):
        selftest_rounds.run_rounds(rounds=0, out_dir=tmp_path, argv=[])


def test_windows_process_memory_counters_has_the_full_windows_layout():
    """CX-104: the Windows RSS struct must match PROCESS_MEMORY_COUNTERS.

    The missing ``QuotaPeakNonPagedPoolUsage`` made ``GetProcessMemoryInfo``
    reject the 64-byte struct, so frozen rounds reported ``rss was not
    measured`` and failed CI.  This layout check runs on every platform.
    """
    import ctypes

    counters = selftest_rounds._WindowsMemoryCounters
    fields = [name for name, _kind in counters._fields_]
    assert fields == [
        "cb", "PageFaultCount", "PeakWorkingSetSize", "WorkingSetSize",
        "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
        "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
        "PagefileUsage", "PeakPagefileUsage",
    ]
    assert ctypes.sizeof(counters) == 2 * 4 + 8 * ctypes.sizeof(ctypes.c_size_t)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process memory API")
def test_windows_current_rss_mb_is_actually_measured():
    """Windows CI must prove the frozen rounds' RSS evidence exists."""
    value = selftest_rounds.current_rss_mb()
    assert value is not None, (
        "GetProcessMemoryInfo returned no value; frozen rounds would fail "
        "validate_summary(require_rss=True) with 'rss was not measured'")
    assert value > 0


def test_in_process_rounds_share_one_gui_and_sample_rss(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMainWindow

    application = QApplication.instance() or QApplication([])
    lifecycle = []

    class FakeFlow:
        def __init__(self, window, app, *, out_dir, timeout, screenshot=None):
            assert app is application
            self.window = window

        def run(self, adapter, core, fixtures):
            self.window.close()
            return {"ok": True, "steps": ["imported", "reopened"]}

    monkeypatch.setattr(selftest, "Flow", FakeFlow)
    monkeypatch.setattr(selftest_rounds, "current_rss_mb", lambda: 128.5)

    def new_window(number):
        lifecycle.append(("create", number))
        window = QMainWindow()
        window.destroyed.connect(lambda: lifecycle.append(("destroy", number)))
        return window

    summary = selftest_rounds.run_rounds_in_process(
        rounds=3, out_dir=tmp_path / "out",
        report_path=tmp_path / "summary.json",
        factory=new_window, fixtures=[Path("a.docx")],
        adapter=type("Adapter", (), {"core": object()})(), timeout=10, rss_interval_s=60)
    assert summary["same_gui_process"] is True
    assert summary["rounds_mode"] == "in-process"
    assert summary["ok"] is True and summary["failed"] == 0
    assert lifecycle == [(event, n) for n in (1, 2, 3) for event in ("create", "destroy")]
    assert summary["rss"]["measured"] is True
    assert summary["rss"]["first_mb"] == 128.5
    assert (tmp_path / "summary.json").is_file()
    assert (tmp_path / "out" / "round-03" / "report.json").is_file()


def test_spawn_driver_forbids_user_files_and_resolves_relative_result(
        tmp_path, monkeypatch):
    captured: dict = {}

    def fake_run_rounds(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "rounds": kwargs["rounds"]}

    monkeypatch.setattr(selftest_rounds, "run_rounds", fake_run_rounds)
    monkeypatch.chdir(tmp_path)
    result = app_module.main([
        "--selftest-rounds", "2", "--rounds-mode", "spawn",
        "--data-dir", str(tmp_path / "ignored-data"),
        "--selftest-fixture", "both",
        "--selftest-screenshot", str(tmp_path / "shot.png"),
        "--result", "summary.json"])
    assert result == 0
    argv = captured["argv"]
    assert argv[0] == "--selftest"
    assert "--selftest-fixture" in argv and "both" in argv
    assert "--selftest-source" not in argv and "--result" not in argv
    assert "--selftest-rounds" not in argv
    # A relative --result must not put round reports under round-01/round-01/.
    assert captured["report_path"] == tmp_path / "summary.json"
    assert captured["out_dir"] == tmp_path
    assert captured["out_dir"] != tmp_path / "summary.json"


@pytest.mark.parametrize("bad", [["a.pdf"], ["--selftest-source", "a.docx"]])
def test_rounds_refuse_real_file_inputs(bad, capsys):
    assert app_module.main(["--selftest-rounds", "2", *bad]) == 2
    assert "synthetic fixtures only" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [
    ["--selftest-rounds", "2", "--selftest"],
    ["--selftest-rounds", "2", "a.pdf"],
    ["--selftest-rounds", "2", "--selftest-source", "a.docx"],
])
def test_rejected_rounds_arguments_leave_the_update_check_env_untouched(
        argv, monkeypatch, capsys):
    """#951: a rejected in-process main() call must not leak the scripted marker.

    ``--selftest`` forces FOLITH_DISABLE_UPDATE_CHECK=1 for the process; doing
    that before validating the mutually exclusive rounds flags left the marker
    behind in tests that call ``main()`` in-process, and later update_notice
    tests saw a disabled launch/sync gate.
    """
    from folith.qt import update_check

    monkeypatch.delenv(update_check.DISABLE_ENV, raising=False)
    assert app_module.main(argv) == 2
    assert update_check.DISABLE_ENV not in os.environ
    capsys.readouterr()


def test_main_refuses_rounds_with_single_selftest(capsys):
    assert app_module.main(["--selftest-rounds", "2", "--selftest"]) == 2
    assert "mutually exclusive" in capsys.readouterr().err


def test_shared_qt_lists_the_rounds_test():
    """CX-46: the cross-platform workflow must actually run this test module."""
    workflow = (ROOT / ".github" / "workflows" / "shared-qt.yml").read_text(
        encoding="utf-8")
    assert "tests/qt_selftest_rounds_test.py" in workflow
    for path in sorted((ROOT / "tests").glob("*selftest_rounds*_test.py")):
        assert path.name in workflow, f"{path.name} is not covered by shared-qt"


def test_in_process_rounds_without_result_writes_a_default_report(tmp_path, monkeypatch):
    """CX-104: --result is optional on the CLI; the driver must still get a path."""
    captured: dict = {}

    def fake_run_rounds_in_process(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "rounds": kwargs["rounds"]}

    monkeypatch.setattr(selftest_rounds, "run_rounds_in_process",
                        fake_run_rounds_in_process)
    monkeypatch.setenv("FOLITH_QT_SELFTEST_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("FOLITH_QT_SELFTEST_PROVIDER", "自定义中转站")
    monkeypatch.setenv("FOLITH_QT_SELFTEST_MODEL", "stub-model")
    monkeypatch.setenv("FOLITH_QT_SELFTEST_API_KEY", "stub-key")
    monkeypatch.chdir(tmp_path)
    assert app_module.main(["--selftest-rounds", "1"]) == 0
    expected = (tmp_path / "selftest-rounds" / "summary.json")
    assert captured["report_path"] == expected
    assert captured["fixture_kind"] == "docx"


def test_in_process_rounds_build_fresh_fixtures_each_round(tmp_path, monkeypatch):
    """CX-104: later rounds must not reopen the first round's finished task.

    The product de-duplicates identical imports; a reused fixture produces a
    second round with a review request but no translation request.  Every round
    therefore gets its own salted fixture bytes, evidenced in the aggregate.
    """
    seen: list[list[Path]] = []

    class FakeFlow:
        def __init__(self, window, app, *, out_dir, timeout, screenshot=None):
            pass

        def run(self, adapter, core, fixtures):
            seen.append(list(fixtures))
            return {"ok": True, "steps": [{"step": "translated", "ok": True}]}

    monkeypatch.setattr(selftest, "Flow", FakeFlow)
    monkeypatch.setattr(selftest_rounds, "_app", lambda: object())

    class FakeWindow:
        def show(self):
            pass

        def deleteLater(self):
            pass

    summary = selftest_rounds.run_rounds_in_process(
        rounds=3, out_dir=tmp_path / "out",
        report_path=tmp_path / "summary.json",
        factory=lambda number: FakeWindow(),
        adapter=type("Adapter", (), {"core": object()})(), timeout=10,
        fixture_kind="docx", rss_interval_s=60)
    assert summary["ok"] is True
    assert len(seen) == 3
    paths = [item[0] for item in seen]
    assert len(set(paths)) == 3, "each round must own its fixture path"
    assert len({item.read_bytes() for item in paths}) == 3, \
        "each round must own distinct fixture bytes"
    for row in summary["rounds_detail"]:
        assert row["fixtures"] and Path(row["fixtures"][0]).is_file()


@pytest.mark.parametrize("rounds_mode", ["in-process", "spawn"])
def test_each_round_sends_real_requests(tmp_path, rounds_mode):
    """CX-104/CX-109: round two must translate again in either mode.

    Drives the real source entry with a loopback stub.  The stub log carries a
    timestamp per request, so requests can be attributed to a round's measured
    window; a reused fixture used to leave round two with a single review
    request (no translation) while still reporting ``ok``.
    """
    import subprocess
    from scripts.qt_desktop_probe import StubEndpoint

    stub = StubEndpoint(tmp_path)
    url = stub.start()
    try:
        env = dict(
            os.environ,
            FOLITH_QT_SELFTEST_BASE_URL=url,
            FOLITH_QT_SELFTEST_PROVIDER="自定义中转站",
            FOLITH_QT_SELFTEST_MODEL="stub-model",
            FOLITH_QT_SELFTEST_API_KEY="stub-key",
            FOLITH_QT_SETTINGS_DIR=str(tmp_path / "settings"),
            QT_QPA_PLATFORM="offscreen", FOLITH_QT_NONINTERACTIVE="1")
        result = tmp_path / "summary.json"
        completed = subprocess.run(
            [sys.executable, str(ROOT / "qt_client.py"),
             "--selftest-rounds", "2", "--rounds-mode", rounds_mode,
             "--result", str(result)],
            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=900)
        assert completed.returncode == 0, completed.stderr[-2000:]
        summary = json.loads(result.read_text(encoding="utf-8"))
        assert summary["ok"] is True and summary["rounds"] == 2
        requests = [json.loads(line) for line in
                    (tmp_path / "stub-llm.jsonl").read_text(
                        encoding="utf-8").splitlines()]
        per_round = []
        for row in summary["rounds_detail"]:
            report = json.loads(Path(row["report"]).read_text(encoding="utf-8"))
            hits = [item for item in requests
                    if report["started_at"] <= item["at"] <= report["finished_at"]]
            assert len(hits) >= 2, (row["round"], len(hits))
            assert any(step.get("step") == "translated" and step.get("settled")
                       and step.get("p1_done") and step.get("p2_done")
                       for step in report.get("steps") or []), row["round"]
            per_round.append(Path(report["fixtures"][0]).read_bytes())
        assert len(set(per_round)) == 2, "each round must import distinct bytes"
    finally:
        stub.stop()


def test_ci_verdict_requires_rss_samples():
    """CX-104: a nightly five-round run without RSS samples is not a pass."""
    from scripts.qt_selftest_rounds_ci import validate_summary

    summary = {
        "ok": True, "rounds": 2, "failed": 0, "same_gui_process": True,
        "isolation": {"out": "/tmp", "data": "/tmp", "logs": "/tmp",
                      "settings": "/tmp"},
        "rounds_detail": [{"ok": True}, {"ok": True}],
        "rss": {"measured": False},
    }
    verdict = validate_summary(summary, rounds=5, out=Path("/tmp"),
                               require_rss=True)
    assert verdict["ok"] is False
    assert any("rss" in problem for problem in verdict["problems"])


# ---------------------------------------------------------------------------
# #898: a hung probe/round must fail readably instead of holding a pipe open
# ---------------------------------------------------------------------------

def test_probe_timeout_is_unavailable_not_a_two_hour_hang(tmp_path, monkeypatch,
                                                          capsys):
    import subprocess

    from scripts import qt_selftest_rounds_ci as driver

    calls: dict = {}

    def fake_bounded(command, **kwargs):
        calls["command"] = list(command)
        calls["timeout"] = kwargs["timeout"]
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(driver, "run_bounded", fake_bounded)
    monkeypatch.setattr(driver, "discover",
                        lambda app: (["fake-folith"], "frozen:fake-folith"))
    assert driver.main(["--frozen-app", "ignored", "--out", str(tmp_path),
                        "--discover-only"]) == 0
    captured = capsys.readouterr()
    assert calls["command"] == ["fake-folith", "--help"]
    assert calls["timeout"] == driver.PROBE_TIMEOUT_S == 120
    assert "timed out after 120s" in captured.err
    entry = json.loads(captured.out.splitlines()[0])
    assert entry["selftest_rounds_flag"] is False
    assert "timed out" in entry["probe_note"]


def test_probe_timeout_includes_partial_output(monkeypatch):
    import subprocess

    from scripts import qt_selftest_rounds_ci as driver

    def fake_bounded(command, **kwargs):
        raise subprocess.TimeoutExpired(
            command, kwargs["timeout"], output="banner\n",
            stderr="Traceback: waiting for console\n")

    monkeypatch.setattr(driver, "run_bounded", fake_bounded)
    exposed, note = driver.probe_entry(["fake-folith"], timeout=30)
    assert exposed is False
    assert "timed out after 30s" in note
    assert "waiting for console" in note


def test_probe_nonzero_exit_reports_code_and_stderr(tmp_path, monkeypatch,
                                                     capsys):
    import subprocess

    from scripts import qt_selftest_rounds_ci as driver

    def fake_bounded(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 3, "", "loading\nRuntimeError: windowed stdio missing\n")

    monkeypatch.setattr(driver, "run_bounded", fake_bounded)
    monkeypatch.setattr(driver, "discover",
                        lambda app: (["fake-folith"], "frozen:fake-folith"))
    assert driver.main(["--frozen-app", "ignored", "--out", str(tmp_path),
                        "--discover-only"]) == 0
    captured = capsys.readouterr()
    assert "exited with code 3" in captured.err
    assert "RuntimeError: windowed stdio missing" in captured.err
    entry = json.loads(captured.out.splitlines()[0])
    assert entry["selftest_rounds_flag"] is False
    assert "exited with code 3" in entry["probe_note"]


def test_round_log_is_split_by_the_product_progress_lines(tmp_path):
    from scripts import qt_selftest_rounds_ci as driver

    text = (
        "driver noise before round one\n"
        "selftest-rounds: round 1/2 start pid=7\n"
        '{"round": 1}\n'
        "selftest-rounds: round 2/2 start pid=7\n"
        '{"round": 2}\n'
    )
    written = driver.split_round_logs(text, tmp_path, rounds=2)
    assert [path.name for path in written] == ["round-01.log", "round-02.log"]
    first = (tmp_path / "round-01.log").read_text(encoding="utf-8")
    second = (tmp_path / "round-02.log").read_text(encoding="utf-8")
    assert "round 1/2 start" in first and '{"round": 1}' in first
    assert "round 2/2 start" in second and '{"round": 2}' in second
    assert "round 2/2" not in first and "round 1/2" not in second
    assert "driver noise" not in first


def test_rounds_print_a_progress_line_before_each_round(tmp_path, monkeypatch,
                                                        capsys):
    class FakeFlow:
        def __init__(self, window, app, *, out_dir, timeout, screenshot=None):
            pass

        def run(self, adapter, core, fixtures):
            return {"ok": True, "steps": []}

    class FakeWindow:
        def show(self):
            pass

        def deleteLater(self):
            pass

    monkeypatch.setattr(selftest, "Flow", FakeFlow)
    monkeypatch.setattr(selftest_rounds, "_app", lambda: object())
    selftest_rounds.run_rounds_in_process(
        rounds=2, out_dir=tmp_path / "out",
        report_path=tmp_path / "summary.json",
        factory=lambda number: FakeWindow(),
        adapter=type("Adapter", (), {"core": object()})(), timeout=10,
        rss_interval_s=60)
    lines = [line for line in capsys.readouterr().out.splitlines()
             if line.startswith("selftest-rounds: round ")]
    assert lines[0].startswith("selftest-rounds: round 1/2 start pid=")
    assert lines[1].startswith("selftest-rounds: round 2/2 start pid=")


def test_round_child_writes_a_file_instead_of_a_pipe(tmp_path, monkeypatch):
    """#898: no capture_output, so a grandchild cannot block communicate()."""
    import subprocess

    from scripts import qt_selftest_rounds_ci as driver

    out = tmp_path / "out"
    out.mkdir()
    captured: dict = {}

    class FakePopen:
        def __init__(self, command, **kwargs):
            captured.update({"command": command, **kwargs})
            log = kwargs["stdout"]
            log.write("selftest-rounds: round 1/2 start pid=11\n"
                      '{"round": 1}\n'
                      "selftest-rounds: round 2/2 start pid=11\n"
                      '{"round": 2}\n')
            log.flush()
            (out / "summary.json").write_text(json.dumps({
                "ok": True, "rounds": 2, "failed": 0, "same_gui_process": True,
                "isolation": {key: str(out) for key in
                              ("out", "data", "logs", "settings")},
                "rounds_detail": [{"ok": True}, {"ok": True}],
                "rss": {"measured": True},
            }), encoding="utf-8")
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

    class FakeStub:
        def __init__(self, directory):
            pass

        def start(self):
            return "http://127.0.0.1:1/v1"

        def stop(self):
            pass

    monkeypatch.setattr(driver, "discover",
                        lambda app: (["fake-folith"], "frozen:fake-folith"))
    monkeypatch.setattr(driver, "probe_entry",
                        lambda prefix: (False, "windowed build"))
    monkeypatch.setattr(driver, "StubEndpoint", FakeStub)
    monkeypatch.setattr(driver.subprocess, "Popen", FakePopen)

    assert driver.main(["--rounds", "2", "--out", str(out)]) == 0
    assert "capture_output" not in captured
    assert captured["stderr"] is subprocess.STDOUT
    assert captured["stdout"] is not subprocess.PIPE
    assert (out / "rounds.log").is_file()
    assert (out / "round-01.log").is_file()
    assert (out / "round-02.log").is_file()
    verdict = json.loads((out / "ci-verdict.json").read_text(encoding="utf-8"))
    assert verdict["ok"] is True


def test_progress_line_survives_a_windowed_build_without_stdout(tmp_path,
                                                                monkeypatch):
    """#900 r1 B1: a windowed frozen build may have sys.stdout=None."""
    progress = tmp_path / "rounds.progress"
    monkeypatch.setenv(selftest_rounds.PROGRESS_ENV, str(progress))
    monkeypatch.setattr(sys, "stdout", None)
    selftest_rounds.print_round_start(3, 5)
    text = progress.read_text(encoding="utf-8")
    assert text.startswith("selftest-rounds: round 3/5 start pid=")


def test_split_round_logs_uses_the_progress_file_when_stdout_is_empty(tmp_path):
    """#900 r1 B1: no app stdout must still yield one file per round."""
    from scripts import qt_selftest_rounds_ci as driver

    progress = ("selftest-rounds: round 1/2 start pid=11\n"
                "selftest-rounds: round 2/2 start pid=11\n")
    written = driver.split_round_logs("", tmp_path, rounds=2,
                                      progress_text=progress)
    assert [path.name for path in written] == ["round-01.log", "round-02.log"]
    assert "round 1/2 start" in (tmp_path / "round-01.log").read_text(
        encoding="utf-8")
    assert "round 2/2 start" in (tmp_path / "round-02.log").read_text(
        encoding="utf-8")


def test_windowed_child_progress_file_still_produces_round_logs(
        tmp_path, monkeypatch):
    """End-to-end B1: the child writes progress only; rounds.log stays empty."""
    from scripts import qt_selftest_rounds_ci as driver

    out = tmp_path / "out"
    out.mkdir()
    captured: dict = {}

    class FakePopen:
        def __init__(self, command, **kwargs):
            captured.update({"command": command, **kwargs})
            progress = Path(kwargs["env"][driver.PROGRESS_ENV])
            progress.write_text(
                "selftest-rounds: round 1/2 start pid=11\n"
                "selftest-rounds: round 2/2 start pid=11\n",
                encoding="utf-8")
            (out / "summary.json").write_text(json.dumps({
                "ok": True, "rounds": 2, "failed": 0, "same_gui_process": True,
                "isolation": {key: str(out) for key in
                              ("out", "data", "logs", "settings")},
                "rounds_detail": [{"ok": True}, {"ok": True}],
                "rss": {"measured": True},
            }), encoding="utf-8")
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

    class FakeStub:
        def __init__(self, directory):
            pass

        def start(self):
            return "http://127.0.0.1:1/v1"

        def stop(self):
            pass

    assert driver.PROGRESS_ENV == selftest_rounds.PROGRESS_ENV
    monkeypatch.setattr(driver, "discover",
                        lambda app: (["fake-folith"], "frozen:fake-folith"))
    monkeypatch.setattr(driver, "probe_entry",
                        lambda prefix: (False, "windowed build"))
    monkeypatch.setattr(driver, "StubEndpoint", FakeStub)
    monkeypatch.setattr(driver.subprocess, "Popen", FakePopen)

    assert driver.main(["--rounds", "2", "--out", str(out)]) == 0
    assert captured["env"][driver.PROGRESS_ENV] == str(
        out / "rounds.progress")
    assert (out / "rounds.log").read_text(encoding="utf-8") == ""
    assert (out / "round-01.log").is_file()
    assert (out / "round-02.log").is_file()
    assert "round 1/2 start" in (out / "round-01.log").read_text(
        encoding="utf-8")
    assert "round 2/2 start" in (out / "round-02.log").read_text(
        encoding="utf-8")
    assert (out / "ci-verdict.json").is_file()


def test_every_ci_call_site_keeps_the_driver_budget_inside_its_job():
    """#900 r2 B2: probe + pre-step + child budget + kill grace < job timeout.

    Pre-step budgets are measured worst cases: frozen-rounds Windows 336 s /
    macOS 207 s; the shared-qt rounds step started at +1102 s on Windows in run
    48972958583, so its job was raised to 30 minutes.
    """
    import re

    from scripts import qt_selftest_rounds_ci as driver

    frozen = (ROOT / ".github" / "workflows" / "release-validation.yml"
              ).read_text(encoding="utf-8")
    matrix = re.findall(
        r"- os: (macos-15|windows-latest)\s*\n\s*timeout: (\d+)\s*\n"
        r"\s*driver_timeout: (\d+)", frozen)
    assert [row[0] for row in matrix] == ["macos-15", "windows-latest"]
    budgets = {os_name: (int(job), int(bound))
               for os_name, job, bound in matrix}
    assert budgets["macos-15"][1] == 720
    assert budgets["windows-latest"][1] == 2100
    assert '--timeout-seconds "${{ matrix.driver_timeout }}"' in frozen

    pre = {"darwin": 240, "win32": 360}
    for platform, os_name in (("darwin", "macos-15"),
                              ("win32", "windows-latest")):
        job, bound = budgets[os_name]
        total = (pre[platform] + driver.PROBE_TIMEOUT_S + bound
                 + driver.KILL_BUDGET_S)
        assert total < job * 60, (os_name, total, job * 60)

    shared = (ROOT / ".github" / "workflows" / "shared-qt.yml"
              ).read_text(encoding="utf-8")
    job_minutes = int(re.search(r"timeout-minutes:\s*(\d+)",
                               shared).group(1))
    assert job_minutes == 30
    assert "--timeout-seconds 180" in shared
    # The Windows step started at +1102 s in run 48972958583; budget a full
    # 20-minute pre-step so a slow dependency/test phase cannot invalidate it.
    total = 1200 + driver.PROBE_TIMEOUT_S + 180 + driver.KILL_BUDGET_S
    assert total < job_minutes * 60, (total, job_minutes * 60)

    candidate = frozen.split("  qt-windows:", 1)[1].split("  frozen-rounds:", 1)[0]
    assert "scripts/qt_selftest_rounds_ci.py" in candidate
    assert "--rounds 1" in candidate
    assert "${{ runner.temp }}/qt-selftest-rounds/" in candidate
    candidate_bound = int(re.search(r"--timeout-seconds\s+(\d+)",
                                   candidate).group(1))
    candidate_job = int(re.search(r"timeout-minutes:\s*(\d+)",
                                  candidate).group(1))
    assert candidate_job == 90
    # Budget a 20-minute pre-step: the candidate runs in ~12 minutes on Windows.
    candidate_total = (1200 + driver.PROBE_TIMEOUT_S + candidate_bound
                       + driver.KILL_BUDGET_S)
    assert candidate_total < candidate_job * 60, (candidate_total,
                                                  candidate_job * 60)


def test_kill_budget_covers_the_tree_kill_worst_case():
    from folith import subprocess_bounds
    from scripts import qt_selftest_rounds_ci as driver

    # taskkill timeout + two bounded grace waits in kill_process_tree.
    assert driver.KILL_BUDGET_S >= (subprocess_bounds.TASKKILL_TIMEOUT
                                    + 2 * driver.KILL_GRACE_S)


def test_timeout_seconds_must_be_positive_and_finite(tmp_path, capsys):
    from scripts import qt_selftest_rounds_ci as driver

    for value in ("0", "-1", "nan", "inf", "-inf"):
        assert driver.main(["--rounds", "1", f"--timeout-seconds={value}",
                            "--out", str(tmp_path)]) == 2, value
    err = capsys.readouterr().err
    assert "finite number greater than zero" in err


def test_round_timeout_kills_then_splits_logs_and_still_fails(
        tmp_path, monkeypatch, capsys):
    """#900 B2: on timeout kill first, then write per-round logs, then fail."""
    import subprocess

    from scripts import qt_selftest_rounds_ci as driver

    out = tmp_path / "out"
    out.mkdir()
    killed: dict = {}

    class FakePopen:
        def __init__(self, command, **kwargs):
            progress = Path(kwargs["env"][driver.PROGRESS_ENV])
            progress.write_text(
                "selftest-rounds: round 1/2 start pid=13\n",
                encoding="utf-8")
            self.returncode = None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("fake-folith", timeout)

        def kill(self):
            killed["called"] = True
            self.returncode = -9

    class FakeStub:
        def __init__(self, directory):
            pass

        def start(self):
            return "http://127.0.0.1:1/v1"

        def stop(self):
            pass

    monkeypatch.setattr(driver, "discover",
                        lambda app: (["fake-folith"], "frozen:fake-folith"))
    monkeypatch.setattr(driver, "probe_entry",
                        lambda prefix: (False, "windowed build"))
    monkeypatch.setattr(driver, "StubEndpoint", FakeStub)
    monkeypatch.setattr(driver.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(driver, "kill_process_tree",
                        lambda process, **kwargs: process.kill() or True)

    assert driver.main(["--rounds", "2", "--timeout-seconds", "3",
                        "--out", str(out)]) == 1
    assert killed == {"called": True}
    assert (out / "round-01.log").is_file()
    assert "round 1/2 start" in (out / "round-01.log").read_text(
        encoding="utf-8")
    captured = capsys.readouterr()
    assert "within 3s" in captured.err
    events = [json.loads(line) for line in captured.out.splitlines()
              if line.startswith("{")]
    started = [event for event in events
               if event.get("event") == "rounds-start"][-1]
    assert started["timeout_s"] == 3
    finished = [event for event in events
                if event.get("event") == "rounds-finished"][-1]
    assert finished["timed_out"] is True
    assert finished["exit_code"] == -9


def test_desktop_help_does_not_reconfigure_pytest_capture(capsys):
    """OC-128 B1: desktop stdio setup must leave pytest's capture streams alone."""
    from folith.qt import app as qt_app

    stdout, stderr = sys.stdout, sys.stderr
    before = (stdout, stderr,
              getattr(stdout, "encoding", None), getattr(stdout, "errors", None),
              getattr(stderr, "encoding", None), getattr(stderr, "errors", None))
    with pytest.raises(SystemExit) as exc:
        qt_app.main(["--help"])
    assert exc.value.code == 0
    after = (sys.stdout, sys.stderr,
             getattr(sys.stdout, "encoding", None), getattr(sys.stdout, "errors", None),
             getattr(sys.stderr, "encoding", None), getattr(sys.stderr, "errors", None))
    assert after == before
    assert "--selftest-rounds" in capsys.readouterr().out


def test_cli_subcommand_succeeds_when_stdio_is_none_in_windowed_build(monkeypatch):
    """OC-128 B2: frozen CLI path with missing stdio must not crash on write."""
    from folith.qt import app as qt_app

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert qt_app.main(["schema", "--json"]) == 0


def test_desktop_help_succeeds_under_cp1252_stream_like_windows_frozen(monkeypatch):
    """#898: frozen Windows runw.exe ignores PYTHONUTF8=1 and opens stdout in cp1252.

    Printing the Chinese --help text used to raise UnicodeEncodeError, which in
    a windowed PyInstaller binary triggers a blocking Win32 MessageBoxW dialog
    and hangs headless CI until the probe timeout kills it.
    """
    import io
    from folith.qt import app as qt_app

    buf = io.BytesIO()
    stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict"))
    with pytest.raises(SystemExit) as exc:
        qt_app.main(["--help"])
    assert exc.value.code == 0
    stream.flush()
    text = buf.getvalue().decode("utf-8")
    assert "--selftest-rounds" in text


def test_desktop_help_succeeds_when_stdio_is_none_in_windowed_build(monkeypatch):
    """#898: unredirected windowed frozen builds start with sys.stdout/stderr=None."""
    from folith.qt import app as qt_app

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    with pytest.raises(SystemExit) as exc:
        qt_app.main(["--help"])
    assert exc.value.code == 0


# ---------------------------------------------------------------------------
# #898 / OC-309: runnable fake frozen executables (no mocked Popen) so the
# timeout, file-backed logs, progress lines and diagnostics are exercised on
# macOS/Linux exactly as the driver calls a real packaged entry.
# ---------------------------------------------------------------------------

def _write_fake_frozen_executable(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


_HANGING_FAKE_BODY = """
import os
import sys
import time

print("probe-start", flush=True)
print("probe-stderr", file=sys.stderr, flush=True)
progress = os.environ.get("FOLITH_QT_SELFTEST_PROGRESS")
if progress:
    with open(progress, "a", encoding="utf-8") as handle:
        handle.write("selftest-rounds: round 1/2 start pid=%d\\n" % os.getpid())
        handle.flush()
print("selftest-rounds: round 1/2 start pid=%d" % os.getpid(), flush=True)
print("round-stderr-before-hang", file=sys.stderr, flush=True)
time.sleep(30)
"""


_NORMAL_FAKE_BODY = """
import json
import os
import sys

if "--help" in sys.argv:
    print("usage: --selftest-rounds N --result PATH")
    sys.exit(0)

args = list(sys.argv[1:])
rounds = int(args[args.index("--selftest-rounds") + 1]) if "--selftest-rounds" in args else 1
result = args[args.index("--result") + 1] if "--result" in args else ""
progress = os.environ.get("FOLITH_QT_SELFTEST_PROGRESS")
for number in range(1, rounds + 1):
    line = f"selftest-rounds: round {number}/{rounds} start pid={os.getpid()}"
    if progress:
        with open(progress, "a", encoding="utf-8") as handle:
            handle.write(line + "\\n")
            handle.flush()
    print(line, flush=True)
    print(f"round-{number}-stderr", file=sys.stderr, flush=True)
    print(f"round-{number}-output", flush=True)
if result:
    out = os.path.dirname(result)
    summary = {
        "ok": True, "rounds": rounds, "failed": 0,
        "same_gui_process": True,
        "isolation": {key: out for key in ("out", "data", "logs", "settings")},
        "rounds_detail": [{"ok": True} for _ in range(rounds)],
        "rss": {"measured": True},
    }
    with open(result, "w", encoding="utf-8") as handle:
        json.dump(summary, handle)
sys.exit(0)
"""


@pytest.mark.skipif(sys.platform == "win32",
                    reason="fake frozen executable uses a POSIX shebang")
def test_real_hanging_fake_exe_probe_times_out_and_reports_partial_output(
        tmp_path, monkeypatch):
    from scripts import qt_selftest_rounds_ci as driver

    fake = _write_fake_frozen_executable(
        tmp_path, "hanging-folith", _HANGING_FAKE_BODY)
    started = time.monotonic()
    exposed, note = driver.probe_entry([str(fake)], timeout=1.0)
    elapsed = time.monotonic() - started
    assert exposed is False
    assert "timed out after 1s" in note
    assert "child=" in note and "exit_code=unavailable" in note
    assert "probe-start" in note or "probe-stderr" in note
    assert elapsed < 10.0

    # Call-time default: shortening the module constant must bound probe_entry()
    # even when the caller omits the explicit timeout argument.
    from scripts import qt_selftest_rounds_ci
    monkeypatch.setattr(qt_selftest_rounds_ci, "PROBE_TIMEOUT_S", 0.5)
    started = time.monotonic()
    exposed, note = qt_selftest_rounds_ci.probe_entry([str(fake)])
    assert exposed is False and "timed out after 0.5s" in note
    assert time.monotonic() - started < 10.0


@pytest.mark.skipif(sys.platform == "win32",
                    reason="fake frozen executable uses a POSIX shebang")
def test_real_hanging_fake_exe_round_times_out_with_logs_and_diagnostics(
        tmp_path, capsys):
    from scripts import qt_selftest_rounds_ci as driver

    fake = _write_fake_frozen_executable(
        tmp_path, "hanging-round", _HANGING_FAKE_BODY)
    out = tmp_path / "out"
    out.mkdir()
    started = time.monotonic()
    exit_code, timed_out, text = driver.run_round_child(
        [str(fake), "--selftest-rounds", "2"], out=out, env=dict(os.environ),
        rounds=2, timeout=1.0)
    assert time.monotonic() - started < 10.0
    assert timed_out is True and exit_code != 0
    assert "round-stderr-before-hang" in text
    assert (out / "rounds.log").is_file()
    round_one = out / "round-01.log"
    assert round_one.is_file()
    round_text = round_one.read_text(encoding="utf-8")
    assert "selftest-rounds: round 1/2 start" in round_text
    assert "round-stderr-before-hang" in round_text
    assert not (out / "round-02.log").exists()

    captured = capsys.readouterr()
    events = [json.loads(line) for line in captured.out.splitlines()
              if line.startswith("{")]
    started_event = next(e for e in events if e.get("event") == "rounds-start")
    finished = next(e for e in events if e.get("event") == "rounds-finished")
    assert started_event["command"][0] == str(fake)
    assert finished["timed_out"] is True
    assert finished["exit_code"] == exit_code
    assert "round-stderr-before-hang" in finished["log_tail"]
    assert finished["log"] == str(out / "rounds.log")


@pytest.mark.skipif(sys.platform == "win32",
                    reason="fake frozen executable uses a POSIX shebang")
def test_real_normal_fake_exe_probe_and_rounds_log_progress_and_exit(
        tmp_path, capsys):
    from scripts import qt_selftest_rounds_ci as driver

    fake = _write_fake_frozen_executable(
        tmp_path, "normal-folith", _NORMAL_FAKE_BODY)
    exposed, note = driver.probe_entry([str(fake)], timeout=5)
    assert exposed is True and note is None
    out = tmp_path / "out"
    code = driver.main([
        "--frozen-app", str(fake), "--rounds", "2",
        "--timeout-seconds", "10", "--out", str(out)])
    assert code == 0
    assert (out / "rounds.log").is_file()
    first = (out / "round-01.log").read_text(encoding="utf-8")
    second = (out / "round-02.log").read_text(encoding="utf-8")
    assert "selftest-rounds: round 1/2 start" in first
    assert "round-1-stderr" in first and "round-1-output" in first
    assert "round-2-stderr" not in first
    assert "selftest-rounds: round 2/2 start" in second
    assert "round-2-stderr" in second and "round-2-output" in second
    verdict = json.loads((out / "ci-verdict.json").read_text(encoding="utf-8"))
    assert verdict["ok"] is True and verdict["rounds"] == 2
    captured = capsys.readouterr()
    lines = [json.loads(line) for line in captured.out.splitlines()
             if line.startswith("{")]
    discovery = lines[0]
    assert discovery["discovered"] == "frozen:normal-folith"
    assert discovery["selftest_rounds_flag"] is True
    finished = next(e for e in lines if e.get("event") == "rounds-finished")
    assert finished["exit_code"] == 0 and finished["timed_out"] is False
    assert len(finished["round_logs"]) == 2
    assert "selftest-rounds: round 1/2 start" in captured.err
    assert "selftest-rounds: round 2/2 start" in captured.err


@pytest.mark.skipif(sys.platform == "win32",
                    reason="fake frozen executable uses a POSIX shebang")
def test_real_hanging_fake_exe_discover_only_continues_after_probe_timeout(
        tmp_path, monkeypatch, capsys):
    from scripts import qt_selftest_rounds_ci as driver

    fake = _write_fake_frozen_executable(
        tmp_path, "hanging-discover", _HANGING_FAKE_BODY)
    monkeypatch.setattr(driver, "PROBE_TIMEOUT_S", 0.5)
    code = driver.main([
        "--frozen-app", str(fake), "--out", str(tmp_path / "out"),
        "--discover-only"])
    assert code == 0
    captured = capsys.readouterr()
    entry = json.loads(captured.out.splitlines()[0])
    assert entry["selftest_rounds_flag"] is False
    assert "timed out after 0.5s" in entry["probe_note"]
    assert "timed out" in captured.err
    assert str(fake) in entry["probe_note"]
