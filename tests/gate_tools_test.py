"""Unit tests for the 0.8.5 gate tools (F-4).

Only argument parsing, log parsing and summary judgement are tested; the real
run needs GitHub and a 40-process local gate.  ``gh`` is stubbed everywhere.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import gate_full_runs, gate_local_rounds  # noqa: E402


# --------------------------------------------------------------------------- #
# gate_full_runs: parsing
# --------------------------------------------------------------------------- #
def test_full_run_defaults():
    args = gate_full_runs.parse_args([])
    assert args.ref == "main"
    assert args.runs == 5
    assert args.resume is False
    assert args.poll_seconds == 30.0


def test_full_run_rejects_zero_runs():
    with pytest.raises(SystemExit):
        gate_full_runs.parse_args(["--runs", "0"])


def test_sha_detection_is_only_hex_shaped():
    assert gate_full_runs.looks_like_sha("a" * 40)
    assert gate_full_runs.looks_like_sha("0123abc")
    assert not gate_full_runs.looks_like_sha("main")
    assert not gate_full_runs.looks_like_sha("gate/0.8.5-0123abc")


def test_parse_failed_tests_reads_both_shapes():
    log = "\n".join([
        "[FAIL] pytest brand_regression_test.py   3s  1 failed, 2 passed",
        "2026-11-30T17:57:45.2656042Z FAILED tests/brand_regression_test.py::test_legacy_brand_hits_are_allowlisted - AssertionError: x",
        "FAILED tests/other_test.py::test_two - ValueError",
        "1 failed, 2 passed",
    ])
    assert gate_full_runs.parse_failed_tests(log) == [
        "tests/brand_regression_test.py::test_legacy_brand_hits_are_allowlisted",
        "tests/other_test.py::test_two",
    ]


def test_parse_failed_tests_keeps_file_only_fallback():
    log = "[FAIL] pytest brand_regression_test.py   3s  1 failed, 2 passed\n"
    assert gate_full_runs.parse_failed_tests(log) == ["brand_regression_test.py"]


def test_parse_failed_tests_deduplicates_and_ignores_noise():
    log = "FAILED tests/a_test.py::test_a - x\nFAILED tests/a_test.py::test_a - x\n"
    assert gate_full_runs.parse_failed_tests(log) == ["tests/a_test.py::test_a"]


def test_classify_failures_separates_flaky_from_new():
    flaky = {"tests/jank_monitor_test.py::test_known"}
    result = gate_full_runs.classify_failures(
        ["tests/jank_monitor_test.py::test_known", "tests/new_test.py::test_new"], flaky)
    assert result == {"flaky": ["tests/jank_monitor_test.py::test_known"],
                      "new": ["tests/new_test.py::test_new"]}


def test_load_flaky_tests_parses_pipe_rows(tmp_path: Path):
    path = tmp_path / "flaky.txt"
    path.write_text("# comment\n\ntests/a_test.py::test_one | evidence | owner | 2026-12-01\n",
                    encoding="utf-8")
    assert gate_full_runs.load_flaky_tests(path) == {"tests/a_test.py::test_one"}
    assert gate_full_runs.load_flaky_tests(tmp_path / "missing.txt") == set()


def test_select_run_picks_the_newest_matching_trigger():
    since = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    candidates = [
        {"databaseId": 1, "headBranch": "main", "headSha": "a" * 40,
         "createdAt": "2026-12-01T00:00:05Z"},
        {"databaseId": 2, "headBranch": "main", "headSha": "a" * 40,
         "createdAt": "2026-12-01T00:00:01Z"},
        {"databaseId": 3, "headBranch": "other", "headSha": "a" * 40,
         "createdAt": "2026-12-01T00:00:02Z"},
    ]
    assert gate_full_runs.select_run(candidates, since=since, ref="main",
                                     sha="a" * 40, kind="branch") == 2
    assert gate_full_runs.select_run([], since=since, ref="main",
                                     sha="a" * 40, kind="branch") is None
    tags = [{"databaseId": 9, "headBranch": "v0.8.5", "headSha": "b" * 40,
             "createdAt": "2026-12-01T00:00:03Z"}]
    assert gate_full_runs.select_run(tags, since=since, ref="v0.8.5",
                                     sha="b" * 40, kind="tag") == 9
    assert gate_full_runs.select_run(tags, since=since, ref="v0.8.5",
                                     sha="c" * 40, kind="tag") is None


# --------------------------------------------------------------------------- #
# gate_full_runs: summary judgement
# --------------------------------------------------------------------------- #
def _run(index: int, conclusion: str = "success", failed: list[str] | None = None,
         flaky: list[str] | None = None, new: list[str] | None = None) -> dict:
    return {"index": index, "run_id": 100 + index, "conclusion": conclusion,
            "failed_tests": failed or [], "flaky_tests": flaky or [],
            "new_regressions": new or [], "jobs": [], "url": ""}


def test_summary_five_green_passes():
    summary = gate_full_runs.summarize([_run(i) for i in range(1, 6)], 5)
    assert summary["gate_pass"] is True
    assert summary["green"] == 5
    assert "5/5" in summary["verdict"]


def test_summary_four_green_plus_flaky_only_passes():
    runs = [_run(i) for i in range(1, 5)]
    runs.append(_run(5, "failure",
                     failed=["tests/jank_monitor_test.py::test_known"],
                     flaky=["tests/jank_monitor_test.py::test_known"]))
    summary = gate_full_runs.summarize(runs, 5)
    assert summary["gate_pass"] is True
    assert summary["flaky_hits"] == ["tests/jank_monitor_test.py::test_known"]
    assert summary["new_regressions"] == []


def test_summary_four_green_plus_new_regression_fails():
    runs = [_run(i) for i in range(1, 5)]
    runs.append(_run(5, "failure", failed=["tests/new_test.py::test_new"],
                     new=["tests/new_test.py::test_new"]))
    summary = gate_full_runs.summarize(runs, 5)
    assert summary["gate_pass"] is False
    assert summary["new_regressions"] == ["tests/new_test.py::test_new"]


def test_summary_three_green_fails_even_without_new_regressions():
    runs = [_run(i) for i in range(1, 4)]
    runs.append(_run(4, "cancelled"))
    runs.append(_run(5, "cancelled"))
    summary = gate_full_runs.summarize(runs, 5)
    assert summary["gate_pass"] is False
    assert summary["cancelled"] == 2


def test_summary_failure_with_no_parsed_test_is_unexplained():
    runs = [_run(i) for i in range(1, 5)]
    runs.append(_run(5, "failure"))
    summary = gate_full_runs.summarize(runs, 5)
    assert summary["gate_pass"] is False
    assert summary["unexplained_runs"] == [5]


def test_summary_incomplete_gate_fails():
    summary = gate_full_runs.summarize([_run(1), _run(2)], 5)
    assert summary["gate_pass"] is False
    assert summary["completed"] == 2


def test_tsv_and_summary_render_the_expected_columns():
    runs = [_run(1, "success"), _run(2, "failure",
                                     failed=["tests/a_test.py::test_a"],
                                     new=["tests/a_test.py::test_a"])]
    tsv = gate_full_runs.render_tsv(runs)
    assert tsv.splitlines()[0].split("\t") == [
        "run", "run_id", "conclusion", "started_at", "finished_at", "url",
        "jobs", "failed_tests", "flaky_tests", "new_regressions"]
    summary = gate_full_runs.summarize(runs, 2)
    text = gate_full_runs.render_summary(runs, summary, ref="main",
                                         sha="a" * 40, runs_requested=2)
    assert "0.8.5 Main Full Regression gate" in text
    assert "tests/a_test.py::test_a" in text


# --------------------------------------------------------------------------- #
# gate_full_runs: resume without touching gh
# --------------------------------------------------------------------------- #
class _FakeGh:
    def __init__(self, *args, **kwargs):
        pass


def test_resume_skips_completed_runs(tmp_path: Path, monkeypatch):
    out = tmp_path / "gate"
    out.mkdir()
    state = {
        "ref": "main", "sha": "a" * 40, "requested": 2, "entries": {
            "1": {"status": "completed", "result": _run(1)},
            "2": {"status": "completed", "result": _run(2)},
        },
    }
    (out / "state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(gate_full_runs, "resolve_ref",
                        lambda ref: ("branch", "a" * 40, ref))
    monkeypatch.setattr(gate_full_runs, "Gh", _FakeGh)
    code = gate_full_runs.main(["--ref", "main", "--runs", "2",
                                "--out", str(out), "--resume"])
    assert code == 0
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["summary"]["green"] == 2
    assert (out / "gate-full-runs.tsv").is_file()
    assert "2/2" in (out / "summary.md").read_text(encoding="utf-8")


def test_resume_ref_mismatch_is_refused(tmp_path: Path, monkeypatch):
    out = tmp_path / "gate"
    out.mkdir()
    (out / "state.json").write_text(json.dumps(
        {"ref": "other", "sha": "a" * 40, "entries": {}}), encoding="utf-8")
    monkeypatch.setattr(gate_full_runs, "resolve_ref",
                        lambda ref: ("branch", "a" * 40, ref))
    with pytest.raises(gate_full_runs.GateError, match="state is for ref"):
        gate_full_runs.main(["--ref", "main", "--runs", "1",
                             "--out", str(out), "--resume"])


class _SequenceGh:
    """Fake gh for one completed run: list -> view -> job log."""

    def __init__(self) -> None:
        self.triggered = 0
        self.created = (datetime.now(timezone.utc) + timedelta(seconds=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")

    def run(self, *args, check=True):
        if args[:2] == ("workflow", "run"):
            self.triggered += 1
            return ""
        if args[:2] == ("run", "view") and "--log" in args:
            return ("[FAIL] pytest new_test.py 2s 1 failed, 1 passed\n"
                    "FAILED tests/new_test.py::test_new - AssertionError: x\n")
        return ""

    def json(self, *args):
        if args[:2] == ("run", "list"):
            return [{"databaseId": 42, "headBranch": "main", "headSha": "a" * 40,
                     "createdAt": self.created, "status": "completed",
                     "conclusion": "failure", "url": "https://example/42"}]
        if args[:2] == ("run", "view"):
            return {"status": "completed", "conclusion": "failure",
                    "headSha": "a" * 40, "createdAt": self.created,
                    "updatedAt": self.created, "url": "https://example/42",
                    "jobs": [{"databaseId": 1, "name": "linux", "conclusion": "success"},
                             {"databaseId": 2, "name": "windows", "conclusion": "failure"}]}
        raise AssertionError(args)


def test_full_run_end_to_end_with_stubbed_gh(tmp_path: Path, monkeypatch):
    fake = _SequenceGh()
    monkeypatch.setattr(gate_full_runs, "resolve_ref",
                        lambda ref: ("branch", "a" * 40, ref))
    monkeypatch.setattr(gate_full_runs, "Gh", lambda executable: fake)
    out = tmp_path / "gate"
    code = gate_full_runs.main(["--ref", "main", "--runs", "1",
                                "--out", str(out), "--poll-seconds", "0.01"])
    assert code == 1, "a new regression must fail the gate"
    assert fake.triggered == 1
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    run = summary["runs"][0]
    assert run["conclusion"] == "failure"
    assert run["failed_tests"] == ["tests/new_test.py::test_new"]
    assert run["new_regressions"] == ["tests/new_test.py::test_new"]
    assert summary["summary"]["gate_pass"] is False


# --------------------------------------------------------------------------- #
# gate_local_rounds
# --------------------------------------------------------------------------- #
def test_local_rounds_defaults():
    args = gate_local_rounds.parse_args([])
    assert args.rounds == 20
    assert args.tests == list(gate_local_rounds.DEFAULT_TESTS)


def test_local_counts_and_failed_tests():
    output = ("FAILED tests/state_journal_test.py::test_x - AssertionError\n"
              "1 failed, 49 passed, 20 skipped in 31.2s\n")
    assert gate_local_rounds.parse_failed_tests(output) == [
        "tests/state_journal_test.py::test_x"]
    assert gate_local_rounds.parse_counts(output) == {
        "failed": 1, "passed": 49, "skipped": 20}


def test_local_summary_all_passed():
    records = [{"round": r, "test": t, "returncode": 0, "seconds": 10.0,
                "counts": {"passed": 10}, "failed_tests": []}
               for r in (1, 2) for t in ("a", "b")]
    summary = gate_local_rounds.summarize(records, rounds=2, tests=("a", "b"))
    assert summary["ok"] is True
    assert summary["completed_runs"] == 4


def test_local_summary_failure_is_not_ok():
    records = [{"round": 1, "test": "a", "returncode": 0, "seconds": 1.0,
                "counts": {}, "failed_tests": []},
               {"round": 1, "test": "b", "returncode": 1, "seconds": 2.0,
                "counts": {"failed": 1}, "failed_tests": ["tests/b::test_b"]}]
    summary = gate_local_rounds.summarize(records, rounds=1, tests=("a", "b"))
    assert summary["ok"] is False
    assert summary["failed_tests"] == ["tests/b::test_b"]


def test_local_summary_incomplete_gate_is_not_ok():
    records = [{"round": 1, "test": "a", "returncode": 0, "seconds": 1.0,
                "counts": {}, "failed_tests": []}]
    summary = gate_local_rounds.summarize(records, rounds=20, tests=("a", "b"))
    assert summary["ok"] is False
    assert summary["completed_runs"] == 1
