#!/usr/bin/env python3
"""Discover a Folith app entry and run ITS OWN repeatable selftest entry.

Used by ``shared-qt.yml`` (one short round on each runner image) and by
``release-validation.yml`` (nightly multi-round stress on the frozen binary).
The driver never reimplements the rounds in this repository: it launches the
discovered application with ``--selftest-rounds N`` and validates the aggregate
JSON the application wrote.  A broken product entry therefore fails CI.

No data/log/settings/model-config directory is pre-set for the child: the
product entry must force its own isolation before it reads QSettings or
``provider_config.json``.  The only injected value is the local stub endpoint.
All fixtures are synthetic, created inside ``--out``.

#898: the frozen Windows build is windowed (no console).  Both the ``--help``
probe and the five-round run used pipes (``capture_output``); a child that
never returns, or a grandchild that keeps a pipe handle open, then blocks
``communicate()`` until the job's two-hour timeout, with no log at all.  The
probe is now bounded by :func:`folith.subprocess_bounds.run_bounded` (temp
files, killed process tree).  The round child writes its output straight to
``out/rounds.log`` (never a pipe) and its per-round progress to
``out/rounds.progress``, which the driver tails to stderr and splits into
``round-<nn>.log``; that path does not depend on the application having a
stdout.  Every CI call site passes ``--timeout-seconds``: the budget plus the
120 s probe and the kill grace stays below that step's job timeout, so a hang
is killed and split here rather than canceled by GitHub first (#900 B1/B2).
The Windows candidate job also runs one frozen round through the same entry,
so a ``--help`` regression fails before the nightly five-round job (#898).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith.subprocess_bounds import kill_process_tree, run_bounded  # noqa: E402
from scripts.qt_desktop_probe import StubEndpoint  # noqa: E402

CANDIDATES = (
    ROOT / "dist" / "qt-desktop" / "Folith.app" / "Contents" / "MacOS" / "Folith",
    ROOT / "dist" / "qt-windows" / "Folith" / "Folith.exe",
)

#: The probe may start a GUI that never exits; a bound is the only difference
#: between a readable failure and a two-hour silent job cancellation.
PROBE_TIMEOUT_S = 120
#: Default only for a direct local run; every CI call site passes
#: ``--timeout-seconds`` with the budget measured for that step (#900 r2).
#: They mirror the frozen-rounds values and stay below its 20/45-minute job.
ROUNDS_TIMEOUT_BY_PLATFORM = {"darwin": 12 * 60, "win32": 35 * 60}
ROUNDS_TIMEOUT_S = ROUNDS_TIMEOUT_BY_PLATFORM.get(sys.platform, 35 * 60)
#: Worst-case time for a tree kill: Windows ``taskkill`` has its own 10s bound,
#: and ``kill_process_tree`` can wait the grace twice (after the tree kill and
#: after the direct ``kill`` fallback).  Callers reserve :data:`KILL_BUDGET_S`
#: in the job so the remaining job margin stays a real upper bound.
KILL_GRACE_S = 10
KILL_BUDGET_S = 35
#: Shared with ``folith.qt.selftest_rounds.PROGRESS_ENV``.  The product writes
#: one line per round here, so the driver never depends on the app's stdout.
PROGRESS_ENV = "FOLITH_QT_SELFTEST_PROGRESS"
#: Printed by ``folith.qt.selftest_rounds.print_round_start``.
ROUND_START_RE = re.compile(r"^selftest-rounds: round (\d+)/(\d+) start\b")


def discover(frozen_app: str | None) -> tuple[list[str], str]:
    """Return ``(command prefix, description)`` for the app under test."""
    if frozen_app:
        path = Path(frozen_app).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"--frozen-app not found: {path}")
        return [str(path)], f"frozen:{path.name}"
    for path in CANDIDATES:
        if path.is_file():
            return [str(path)], f"frozen:{path.relative_to(ROOT)}"
    return [sys.executable, str(ROOT / "qt_client.py")], "source:qt_client.py"


def _probe_tail(value: object, limit: int = 400) -> str:
    """One readable line from probe output (the interesting part is the end)."""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[-limit:]


def probe_entry(prefix: list[str], *,
                timeout: float | None = None) -> tuple[bool, str | None]:
    """Return ``(exposed, note)`` for the entry's ``--help`` probe.

    ``TimeoutExpired`` means "the probe is unavailable", not "the entry is
    broken": a windowed frozen build has no useful console anyway, and the
    aggregate ``--result`` file below is the authoritative check (#898).

    ``timeout=None`` resolves :data:`PROBE_TIMEOUT_S` at call time so tests can
    shorten the bound without waiting two minutes; production still uses 120 s.
    """
    if timeout is None:
        timeout = PROBE_TIMEOUT_S
    try:
        completed = run_bounded(
            [*prefix, "--help"], cwd=str(ROOT), capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        child = " ".join(str(part) for part in prefix)
        note = (f"--help probe timed out after {timeout:g}s "
                f"(child={child}; killed; exit_code=unavailable)")
        tail = _probe_tail(exc.stderr) or _probe_tail(exc.output)
        if tail:
            note += f"; partial output: {tail}"
        return False, note
    except OSError as exc:
        return False, f"--help probe failed: {type(exc).__name__}: {exc}"
    if "--selftest-rounds" in (completed.stdout or ""):
        return True, None
    detail = _probe_tail(completed.stderr) or _probe_tail(completed.stdout)
    if completed.returncode:
        note = f"--help probe exited with code {completed.returncode}"
        if detail:
            note += f": {detail}"
        return False, note
    note = "--help output did not show --selftest-rounds (windowed build?)"
    if detail:
        note += f"; output: {detail}"
    return False, note


def split_round_logs(text: str, out: Path, rounds: int,
                     progress_text: str = "") -> list[Path]:
    """Split the child's output into ``round-<nn>.log`` files.

    Round boundaries come from the product's progress file as well as from its
    stdout copy.  A windowed build has no stdout (#900 review B1), but the
    driver still gets one file per round; that file names the round even when
    the application wrote no output at all.
    """
    buckets: dict[int, list[str]] = {}
    current: int | None = None
    for line in text.splitlines(keepends=True):
        match = ROUND_START_RE.match(line)
        if match:
            number = int(match.group(1))
            if 1 <= number <= rounds:
                current = number
                buckets.setdefault(number, []).append(line)
                continue
        if current is not None:
            buckets[current].append(line)

    progress_lines: dict[int, str] = {}
    for line in progress_text.splitlines(keepends=True):
        match = ROUND_START_RE.match(line)
        if match:
            number = int(match.group(1))
            if 1 <= number <= rounds:
                progress_lines.setdefault(
                    number, line if line.endswith("\n") else line + "\n")
    for number, line in progress_lines.items():
        buckets.setdefault(number, [line])

    written: list[Path] = []
    for number in sorted(buckets):
        path = out / f"round-{number:02d}.log"
        path.write_text("".join(buckets[number]), encoding="utf-8",
                        errors="replace")
        written.append(path)
    return written


def _forward_progress(path: Path, offset: int) -> int:
    """Copy new progress-file bytes to the driver's stderr; return new offset."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            handle.seek(offset)
            chunk = handle.read()
            offset = handle.tell()
    except OSError:
        return offset
    if chunk:
        print(chunk, file=sys.stderr, end="", flush=True)
    return offset


def _pump_progress(path: Path, stop: threading.Event) -> None:
    """Tail the product's progress file while the child runs.

    A windowed build has no stdout for the driver to read; this makes the
    per-round line visible in the job log even if the job is canceled later.
    """
    offset = 0
    while not stop.wait(0.2):
        offset = _forward_progress(path, offset)
    _forward_progress(path, offset)


def run_round_child(command: list[str], *, out: Path, env: dict[str, str],
                    rounds: int, timeout: float = ROUNDS_TIMEOUT_S,
                    kill_grace: float = KILL_GRACE_S
                    ) -> tuple[int, bool, str]:
    """Run the app with its output in files, never in a pipe (#898).

    A grandchild that inherits the log handle cannot delay ``wait()`` the way
    it delays a pipe's ``communicate()``.  On timeout the whole child tree is
    killed first, then the logs are split, then this returns ``timed_out`` so
    the caller still fails the step (#900 review B2).
    """
    log_path = out / "rounds.log"
    progress_path = out / "rounds.progress"
    progress_path.write_text("", encoding="utf-8")
    child_env = dict(env)
    child_env[PROGRESS_ENV] = str(progress_path)
    print(json.dumps({"event": "rounds-start", "rounds": rounds,
                      "timeout_s": timeout, "command": command,
                      "log": str(log_path),
                      "progress": str(progress_path)},
                     ensure_ascii=False), flush=True)
    stop = threading.Event()
    pump = threading.Thread(target=_pump_progress,
                            args=(progress_path, stop), daemon=True)
    pump.start()
    timed_out = False
    try:
        with log_path.open("w", encoding="utf-8", errors="replace") as log:
            popen_kwargs: dict = {"cwd": str(ROOT), "env": child_env,
                                  "stdout": log,
                                  "stderr": subprocess.STDOUT}
            if os.name != "nt":
                # Make the child a process-group leader so a timeout can tear
                # down a GUI tree, not only the direct child.
                popen_kwargs["start_new_session"] = True
            process = subprocess.Popen(command, **popen_kwargs)
            try:
                exit_code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                kill_process_tree(process, grace=kill_grace)
                exit_code = (process.returncode
                             if process.returncode is not None else -1)
    finally:
        stop.set()
        pump.join(timeout=2)
    text = log_path.read_text(encoding="utf-8", errors="replace")
    progress_text = progress_path.read_text(encoding="utf-8",
                                            errors="replace")
    round_logs = split_round_logs(text, out, rounds, progress_text)
    print(json.dumps({"event": "rounds-finished", "exit_code": exit_code,
                      "timed_out": timed_out, "log": str(log_path),
                      "progress": str(progress_path),
                      "round_logs": [str(path) for path in round_logs],
                      "log_tail": text[-2000:],
                      "progress_tail": progress_text[-1000:]},
                     ensure_ascii=False), flush=True)
    return exit_code, timed_out, text


def validate_summary(summary: dict, *, rounds: int, out: Path,
                     require_rss: bool = False) -> dict:
    """Fail CI when the product's aggregate report is missing or untrustworthy."""
    problems: list[str] = []
    if summary.get("ok") is not True:
        problems.append("aggregate ok is not true")
    if summary.get("rounds") != rounds:
        problems.append(f"rounds={summary.get('rounds')!r}, expected {rounds}")
    if summary.get("failed") not in (0, None):
        problems.append(f"failed={summary.get('failed')!r}")
    if summary.get("same_gui_process") is not True:
        problems.append("same_gui_process is not true")
    # CX-104: the nightly five-round stress must have RSS evidence; a one-round
    # Shared Qt smoke on a platform that refuses the read is not an endurance
    # run and must not fail just for null samples.
    if require_rss and not (summary.get("rss") or {}).get("measured"):
        problems.append("rss was not measured")
    isolation = summary.get("isolation") or {}
    base = out.resolve()
    for key in ("out", "data", "logs", "settings"):
        value = isolation.get(key)
        if not value:
            problems.append(f"isolation.{key} missing (real config may have been read)")
        elif base not in Path(value).resolve().parents and Path(value).resolve() != base:
            problems.append(f"isolation.{key}={value} is outside {base}")
    details = summary.get("rounds_detail") or []
    if len(details) != rounds or any(not row.get("ok") for row in details):
        problems.append("per-round details do not match the requested rounds")
    return {
        "ok": not problems, "problems": problems,
        "rounds": rounds, "failed": summary.get("failed"),
        "rss_measured": bool((summary.get("rss") or {}).get("measured")),
        "rss_growth_mb": (summary.get("rss") or {}).get("growth_mb"),
        "isolation": isolation,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-app", default=None,
                        help="explicit frozen binary; auto-discovered if omitted")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--out", required=True)
    parser.add_argument("--fixture", default="docx")
    parser.add_argument("--timeout-seconds", type=float, default=None,
                        help="hard bound for the round child; CI passes the "
                             "per-step budget measured against its job timeout")
    parser.add_argument("--discover-only", action="store_true",
                        help="only report the discovered entry and its flag")
    args = parser.parse_args(argv)

    timeout = (args.timeout_seconds if args.timeout_seconds is not None
               else ROUNDS_TIMEOUT_S)
    if not math.isfinite(timeout) or timeout <= 0:
        print("--timeout-seconds must be a finite number greater than zero",
              file=sys.stderr)
        return 2

    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    try:
        prefix, description = discover(args.frozen_app)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    # The frozen binary may be a windowed GUI with no usable stdout/argv echo;
    # the aggregate --result file is the authoritative evidence.  A probe that
    # never returns is treated exactly like a build that printed nothing.
    exposed, probe_note = probe_entry(prefix)
    entry = {"discovered": description, "prefix": prefix,
             "selftest_rounds_flag": exposed}
    if probe_note:
        entry["probe_note"] = probe_note
    print(json.dumps(entry, ensure_ascii=False), flush=True)
    if not exposed:
        # A windowed frozen build has no console stdout; executing the entry
        # below and validating --result is the authoritative check.
        print(probe_note or "--help output did not show --selftest-rounds",
              file=sys.stderr, flush=True)
    if args.discover_only:
        return 0

    stub = StubEndpoint(out)
    # Deliberately do NOT set data/log/settings/model-config dirs here: the
    # product entry has to isolate them itself (verified from its report).
    env = dict(
        os.environ,
        FOLITH_QT_SELFTEST_BASE_URL=stub.start(),
        FOLITH_QT_SELFTEST_PROVIDER="自定义中转站",
        FOLITH_QT_SELFTEST_MODEL="stub-model",
        FOLITH_QT_SELFTEST_API_KEY="stub-key",
        QT_QPA_PLATFORM="offscreen")
    summary_path = (out / "summary.json").resolve()
    command = [*prefix, "--selftest-rounds", str(args.rounds),
               "--selftest-fixture", args.fixture,
               "--result", str(summary_path)]
    try:
        exit_code, timed_out, _ = run_round_child(
            command, out=out, env=env, rounds=args.rounds, timeout=timeout)
    finally:
        stub.stop()
    if timed_out:
        print(f"the application did not finish within {timeout:g}s; "
              f"see {out / 'rounds.log'}", file=sys.stderr)
    if not summary_path.is_file():
        print(f"the application did not write {summary_path}", file=sys.stderr)
        return 1
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    verdict = validate_summary(summary, rounds=args.rounds, out=out,
                               require_rss=args.rounds >= 5)
    verdict["discovered"] = description
    (out / "ci-verdict.json").write_text(
        json.dumps(verdict, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if (not timed_out and exit_code == 0 and verdict["ok"]) else 1


if __name__ == "__main__":
    sys.exit(main())
