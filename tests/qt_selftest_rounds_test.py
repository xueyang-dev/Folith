"""#653: the frozen selftest must have a repeatable long-run entry point."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from folith.qt import app as app_module
from folith.qt import selftest_rounds


def test_parser_accepts_rounds_and_internal_round_number():
    args = app_module._parser().parse_args(
        ["--selftest-rounds", "3", "--selftest-round", "2"])
    assert args.selftest_rounds == 3
    assert args.selftest_round == 2
    assert app_module._parser().parse_args([]).selftest_rounds == 0


def test_source_round_command_uses_absolute_entry_script():
    command = selftest_rounds.round_command([])
    assert Path(command[1]).name == "qt_client.py"
    assert Path(command[1]).is_absolute()


def test_frozen_round_command_is_the_binary_itself(monkeypatch):
    monkeypatch.setattr(selftest_rounds.sys, "frozen", True, raising=False)
    assert selftest_rounds.round_command([]) == [selftest_rounds.sys.executable]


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
    assert all(env["FOLITH_EXIT_FORCE_PROMPT"] == "0" for _, env in seen)
    assert json.loads(result_path.read_text(encoding="utf-8"))["failed_rounds"] == [2]


def test_run_rounds_rejects_zero_rounds(tmp_path):
    with pytest.raises(ValueError, match="至少是 1"):
        selftest_rounds.run_rounds(rounds=0, out_dir=tmp_path, argv=[])


def test_main_driver_passes_a_clean_child_argv(tmp_path, monkeypatch):
    captured: dict = {}

    def fake_run_rounds(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "rounds": kwargs["rounds"]}

    monkeypatch.setattr(selftest_rounds, "run_rounds", fake_run_rounds)
    result = app_module.main([
        "--selftest-rounds", "2", "--data-dir", str(tmp_path / "data"),
        "--selftest-fixture", "both", "--selftest-source", "a.docx",
        "--selftest-screenshot", str(tmp_path / "shot.png"),
        "--result", str(tmp_path / "summary.json"), "extra.pdf"])
    assert result == 0
    argv = captured["argv"]
    assert argv[0] == "--selftest"
    assert "--data-dir" in argv and str(tmp_path / "data") in argv
    assert "--selftest-fixture" in argv and "both" in argv
    assert "--selftest-source" in argv and "a.docx" in argv
    assert "--selftest-screenshot" in argv
    assert "--result" not in argv
    assert "--selftest-rounds" not in argv
    assert "extra.pdf" in argv
    assert captured["report_path"] == tmp_path / "summary.json"


def test_main_refuses_rounds_with_single_selftest(capsys):
    assert app_module.main(["--selftest-rounds", "2", "--selftest"]) == 2
    assert "mutually exclusive" in capsys.readouterr().err
