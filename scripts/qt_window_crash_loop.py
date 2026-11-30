#!/usr/bin/env python3
"""Single-job crash loop for the Linux PySide6 SIGSEGV (#651).

Runs one pytest shard over and over in a fresh process, with
``PYTHONFAULTHANDLER=1`` so a native crash records the Python stack.  Each
round gets a private HOME/XDG/TMPDIR/basetemp: the window tests write real
QSettings, and sharing them between rounds would make the loop a different
workload from the CI shard that crashed.

The loop stops at the first non-zero exit (SIGSEGV is -11), writes a compact
summary and keeps the full stdout/stderr of *every* round.  A crash log is
also written under ``.regression-logs/`` for artifact upload.

Usage::

    python scripts/qt_window_crash_loop.py --rounds 30
    python scripts/qt_window_crash_loop.py --rounds 30 --nodes-file shard1.txt
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / ".regression-logs"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=30)
    parser.add_argument("--target", default="tests/qt_client_window_test.py")
    parser.add_argument("--nodes-file", default="",
                        help="optional text file with one pytest nodeid per line")
    parser.add_argument("--timeout", type=int, default=600,
                        help="per-round wall clock limit in seconds")
    parser.add_argument("--stop-on-crash", action="store_true", default=True)
    parser.add_argument("--native", action="store_true",
                        help="run each round under gdb and append a native backtrace "
                             "to the round log (needs gdb on the runner)")
    parser.add_argument("--log-prefix", default="qt-window-crash-loop",
                        help="basename for per-round logs and the TSV summary")
    parser.add_argument("--lifetime", action="store_true",
                        help="enable the object-lifetime pytest plugin (Qt messages, "
                             "wrapper validity, stale candidates)")
    args = parser.parse_args(argv)

    nodes: list[str] = []
    if args.nodes_file:
        nodes = [line.strip() for line in Path(args.nodes_file).read_text(
            encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]
    targets = nodes or [args.target]

    scratch = Path(tempfile.mkdtemp(prefix="folio-crash-loop-")).resolve()
    LOGS.mkdir(parents=True, exist_ok=True)
    summary = LOGS / f"{args.log_prefix}.tsv"
    lines = ["round\texit\tseconds\tnodes"]
    crashes: list[int] = []
    started = time.time()
    try:
        for round_no in range(1, args.rounds + 1):
            # A new directory per round: pytest --basetemp must not exist yet,
            # and QSettings/HOME must not leak between windows.
            base = scratch / f"round-{round_no:03d}"
            home = base / "home"
            for sub in ("", ".config", ".local/share", ".cache"):
                (home / sub).mkdir(parents=True, exist_ok=True)
            env = dict(os.environ)
            env.update(
                PYTHONFAULTHANDLER="1",
                QT_QPA_PLATFORM="offscreen",
                PYTHONUTF8="1",
                TMPDIR=str(base),
                HOME=str(home),
                XDG_CONFIG_HOME=str(home / ".config"),
                XDG_DATA_HOME=str(home / ".local/share"),
                XDG_CACHE_HOME=str(home / ".cache"),
            )
            if args.lifetime:
                env["PYTHONPATH"] = os.pathsep.join(
                    [str(ROOT / "scripts"), env.get("PYTHONPATH", "")])
                env["FOLITH_LIFETIME_OUT"] = str(
                    LOGS / f"{args.log_prefix}-lifetime-round-{round_no:03d}.jsonl")
            command = [sys.executable, "-X", "faulthandler", "-m", "pytest",
                       *targets, "-q", "--no-header", "-p", "no:cacheprovider",
                       *(["-p", "qt_object_lifetime_probe"] if args.lifetime else []),
                       "--basetemp", str(base / "pytest-base")]
            if args.native:
                # gdb prints Python's faulthandler output too (it is written to
                # the same stderr) but adds the C++ frames that identify the
                # Qt object whose virtual method was entered on a dead item.
                command = ["gdb", "-q", "-batch",
                           "-ex", "set pagination off",
                           "-ex", "set confirm off",
                           "-ex", "run",
                           "-ex", "thread apply all bt 40",
                           "--args", *command]
            begin = time.time()
            try:
                proc = subprocess.run(command, cwd=ROOT, env=env,
                                      capture_output=True, text=True,
                                      timeout=args.timeout)
                code = proc.returncode
                output = (proc.stdout or "") + (proc.stderr or "")
                if args.native and code == 0 and (
                        "received signal SIGSEGV" in output
                        or "Fatal Python error: Segmentation fault" in output):
                    # gdb -batch returns 0 even when the inferior segfaults;
                    # the native log is the source of truth in native mode.
                    code = -11
            except subprocess.TimeoutExpired as exc:
                code = 124
                def text(value) -> str:
                    if isinstance(value, bytes):
                        return value.decode("utf-8", "replace")
                    return value or ""
                output = text(exc.stdout) + text(exc.stderr) + "\nTIMEOUT\n"
            elapsed = int(time.time() - begin)
            lines.append(f"{round_no}\t{code}\t{elapsed}\t{len(targets)}")
            (LOGS / f"{args.log_prefix}-round-{round_no:03d}.log").write_text(
                output, encoding="utf-8")
            print(f"round={round_no} exit={code} {elapsed}s "
                  f"({len(targets)} nodes)", flush=True)
            if code != 0:
                crashes.append(round_no)
                print(f"::error title=#651 crash::round {round_no} exit={code}", flush=True)
                if args.stop_on_crash:
                    break
    finally:
        summary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        shutil.rmtree(scratch, ignore_errors=True)

    total = int(time.time() - started)
    print(f"RESULT: {len(crashes)} non-zero rounds in {len(lines) - 1} "
          f"({total}s); logs={LOGS}", flush=True)
    return 1 if crashes else 0


if __name__ == "__main__":
    raise SystemExit(main())
