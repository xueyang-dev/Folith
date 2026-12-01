#!/usr/bin/env python3
"""Local directed-test gate (0.8.5, F-4).

Runs two named test files 20 times, one fresh process per file per round, and
records duration and failures.  This is W's local evidence for the final
candidate: the two files cover the supervisor handoff state machine and the
state journal, both of which are timing/concurrency sensitive.

    python scripts/gate_local_rounds.py --rounds 20

"One fresh process per file per round" is deliberate: pytest fixtures, module
state and QSettings leftovers cannot leak between rounds.  With the default two
files, 20 rounds means 40 subprocesses.

Exit code 0 only when every one of those subprocesses passed.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TESTS = (
    "tests/engine_supervisor_handoff_state_test.py",
    "tests/state_journal_test.py",
)
DEFAULT_OUT = Path("gate-local-rounds")
_COUNT_RE = re.compile(r"(\d+)\s+(passed|failed|error|errors|skipped|xfailed|xpassed)")
_FAILED_RE = re.compile(r"^FAILED\s+(\S+?)(?:\s+-\s+.*)?$")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the directed local gate tests N rounds, fresh process each")
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--tests", nargs="+", default=list(DEFAULT_TESTS),
                        help="test files, relative to the repository root")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--python", default=sys.executable,
                        help="interpreter that can import the project (default: this one)")
    parser.add_argument("--timeout", type=float, default=1800.0,
                        help="per-subprocess timeout in seconds")
    parser.add_argument("--fail-fast", action="store_true",
                        help="stop after the first failed process")
    args = parser.parse_args(argv)
    if args.rounds < 1:
        parser.error("--rounds must be >= 1")
    if not args.tests:
        parser.error("--tests must not be empty")
    if args.timeout <= 0:
        parser.error("--timeout must be > 0")
    return args


def parse_counts(output: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for match in _COUNT_RE.finditer(output):
        name = match.group(2)
        if name == "errors":
            name = "error"
        counts[name] = max(counts.get(name, 0), int(match.group(1)))
    return counts


def parse_failed_tests(output: str) -> list[str]:
    found: list[str] = []
    for raw in output.splitlines():
        line = raw.replace("\r", "").strip()
        match = _FAILED_RE.match(line)
        if match and match.group(1) not in found:
            found.append(match.group(1))
    return found


def summarize(records: list[dict], *, rounds: int, tests: Sequence[str]) -> dict:
    expected = rounds * len(tests)
    completed = [record for record in records if record.get("returncode") is not None]
    failures = [record for record in completed if record["returncode"] != 0]
    by_test: dict[str, dict] = {}
    for test in tests:
        rows = [record for record in completed if record["test"] == test]
        by_test[test] = {
            "runs": len(rows),
            "failures": sum(record["returncode"] != 0 for record in rows),
            "median_s": _median([record["seconds"] for record in rows]),
            "max_s": max((record["seconds"] for record in rows), default=None),
        }
    ok = len(completed) == expected and not failures
    return {
        "rounds": rounds,
        "tests": list(tests),
        "expected_runs": expected,
        "completed_runs": len(completed),
        "passed_runs": len(completed) - len(failures),
        "failed_runs": len(failures),
        "failed_tests": sorted({item for record in failures
                                for item in record.get("failed_tests") or []}),
        "by_test": by_test,
        "ok": ok,
        "verdict": (
            "PASS：%d/%d 个进程全部通过" % (len(completed), expected)
            if ok else
            "FAIL：%d/%d 个进程，%d 个失败" % (len(completed), expected, len(failures))
        ),
    }


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[middle], 3)
    return round((ordered[middle - 1] + ordered[middle]) / 2.0, 3)


def _run_one(python: str, test: str, timeout: float) -> dict:
    command = [python, "-m", "pytest", "-q", "--no-header",
               "-p", "no:cacheprovider", test]
    started = time.monotonic()
    try:
        result = subprocess.run(
            command, cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout)
        returncode = result.returncode
        output = (result.stdout or "") + (result.stderr or "")
    except subprocess.TimeoutExpired as exc:
        returncode = 124
        output = ((exc.stdout or "") if isinstance(exc.stdout, str) else "") + \
                 f"\nTIMEOUT after {timeout:.0f}s"
    seconds = time.monotonic() - started
    counts = parse_counts(output)
    return {
        "test": test,
        "returncode": returncode,
        "seconds": round(seconds, 2),
        "counts": counts,
        "failed_tests": parse_failed_tests(output),
        "tail": output[-2000:],
    }


def render_tsv(records: list[dict]) -> str:
    lines = ["round\ttest\tresult\tseconds\tcounts\tfailed_tests"]
    for record in records:
        lines.append("\t".join([
            str(record["round"]),
            record["test"],
            "PASS" if record["returncode"] == 0 else "FAIL",
            f"{record['seconds']:.2f}",
            ",".join(f"{key}={value}" for key, value in sorted(record["counts"].items())),
            "; ".join(record.get("failed_tests") or []),
        ]))
    return "\n".join(lines) + "\n"


def render_summary(summary: dict) -> str:
    lines = [
        "# 0.8.5 local directed-test gate",
        "",
        f"- rounds: {summary['rounds']}",
        f"- tests: {len(summary['tests'])}（每轮每文件一个独立进程）",
        f"- processes: {summary['completed_runs']}/{summary['expected_runs']}",
        "",
        f"**{summary['verdict']}**",
        "",
        "| test | runs | failures | median s | max s |",
        "|---|---:|---:|---:|---:|",
    ]
    for test, item in summary["by_test"].items():
        lines.append(
            f"| `{test}` | {item['runs']} | {item['failures']} | "
            f"{item['median_s'] if item['median_s'] is not None else '—'} | "
            f"{item['max_s'] if item['max_s'] is not None else '—'} |")
    if summary["failed_tests"]:
        lines += ["", "## 失败用例", ""]
        lines += [f"- `{item}`" for item in summary["failed_tests"]]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    out = args.out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    interrupted = False
    for round_number in range(1, args.rounds + 1):
        for test in args.tests:
            record = _run_one(args.python, test, args.timeout)
            record["round"] = round_number
            records.append(record)
            status = "PASS" if record["returncode"] == 0 else "FAIL"
            print(f"[{round_number}/{args.rounds}] {test}: {status} "
                  f"({record['seconds']:.1f}s)")
            if record["returncode"] != 0 and args.fail_fast:
                interrupted = True
                break
        if interrupted:
            break

    summary = summarize(records, rounds=args.rounds, tests=args.tests)
    (out / "gate-local-rounds.tsv").write_text(render_tsv(records), encoding="utf-8")
    (out / "summary.json").write_text(
        json.dumps({"summary": summary, "records": records},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(render_summary(summary), encoding="utf-8")
    print(summary["verdict"])
    print(f"wrote {out / 'gate-local-rounds.tsv'} and {out / 'summary.md'}")
    if interrupted:
        return 1
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
