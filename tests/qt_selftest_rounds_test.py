"""#653 / CX-46: repeatable frozen selftest rounds entry and its CI coverage."""
from __future__ import annotations

import json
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


def test_in_process_rounds_share_one_gui_and_sample_rss(tmp_path, monkeypatch):
    calls: list[int] = []

    class FakeFlow:
        def __init__(self, window, app, *, out_dir, timeout, screenshot=None):
            calls.append(window)

        def run(self, adapter, core, fixtures):
            return {"ok": True, "steps": ["imported", "reopened"]}

    monkeypatch.setattr(selftest, "Flow", FakeFlow)
    monkeypatch.setattr(selftest_rounds, "_app", lambda: object())
    monkeypatch.setattr(selftest_rounds, "current_rss_mb", lambda: 128.5)

    class FakeWindow:
        def __init__(self, name):
            self.name = name

        def show(self):
            pass

        def deleteLater(self):
            pass

    summary = selftest_rounds.run_rounds_in_process(
        rounds=3, out_dir=tmp_path / "out",
        report_path=tmp_path / "summary.json",
        factory=lambda number: FakeWindow(f"window-{number}"), fixtures=[Path("a.docx")],
        adapter=type("Adapter", (), {"core": object()})(), timeout=10, rss_interval_s=60)
    assert summary["same_gui_process"] is True
    assert summary["rounds_mode"] == "in-process"
    assert summary["ok"] is True and summary["failed"] == 0
    assert len(calls) == 3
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
