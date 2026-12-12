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
files, killed process tree), and the round child writes straight to
``out/rounds.log``; the product's per-round progress lines split that file into
``round-<nn>.log`` so a hang names its round.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith.subprocess_bounds import run_bounded  # noqa: E402
from scripts.qt_desktop_probe import StubEndpoint  # noqa: E402

CANDIDATES = (
    ROOT / "dist" / "qt-desktop" / "Folith.app" / "Contents" / "MacOS" / "Folith",
    ROOT / "dist" / "qt-windows" / "Folith" / "Folith.exe",
)

#: The probe may start a GUI that never exits; a bound is the only difference
#: between a readable failure and a two-hour silent job cancellation.
PROBE_TIMEOUT_S = 120
#: Keep the nightly's existing round budget; the job timeout is the outer bound.
ROUNDS_TIMEOUT_S = 5400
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


def probe_entry(prefix: list[str], *,
                timeout: float = PROBE_TIMEOUT_S) -> tuple[bool, str | None]:
    """Return ``(exposed, note)`` for the entry's ``--help`` probe.

    ``TimeoutExpired`` means "the probe is unavailable", not "the entry is
    broken": a windowed frozen build has no useful console anyway, and the
    aggregate ``--result`` file below is the authoritative check (#898).
    """
    try:
        completed = run_bounded(
            [*prefix, "--help"], cwd=str(ROOT), capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"--help probe timed out after {timeout:g}s"
    except OSError as exc:
        return False, f"--help probe failed: {type(exc).__name__}: {exc}"
    if "--selftest-rounds" in (completed.stdout or ""):
        return True, None
    return False, "--help output did not show --selftest-rounds (windowed build?)"


def split_round_logs(text: str, out: Path, rounds: int) -> list[Path]:
    """Split the round child's combined output into ``round-<nn>.log`` files.

    Everything before the first progress line (startup noise) stays only in
    ``rounds.log``.  A child that never reached round 1 therefore produces no
    round file, which itself is the evidence of where it stopped.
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
    written: list[Path] = []
    for number in sorted(buckets):
        path = out / f"round-{number:02d}.log"
        path.write_text("".join(buckets[number]), encoding="utf-8",
                        errors="replace")
        written.append(path)
    return written


def run_round_child(command: list[str], *, out: Path, env: dict[str, str],
                    rounds: int, timeout: float = ROUNDS_TIMEOUT_S
                    ) -> tuple[int, bool, str]:
    """Run the app with its output in a file, never in a pipe (#898).

    A grandchild that inherits the log handle cannot delay ``wait()`` the way
    it delays a pipe's ``communicate()``.  The product prints a progress line
    before every round, so the file also survives a killed job.
    """
    log_path = out / "rounds.log"
    print(json.dumps({"event": "rounds-start", "rounds": rounds,
                      "command": command, "log": str(log_path)},
                     ensure_ascii=False), flush=True)
    timed_out = False
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        process = subprocess.Popen(command, cwd=str(ROOT), env=env,
                                   stdout=log, stderr=subprocess.STDOUT)
        try:
            exit_code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            try:
                process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                pass
            exit_code = (process.returncode
                         if process.returncode is not None else -1)
    text = log_path.read_text(encoding="utf-8", errors="replace")
    round_logs = split_round_logs(text, out, rounds)
    print(json.dumps({"event": "rounds-finished", "exit_code": exit_code,
                      "timed_out": timed_out, "log": str(log_path),
                      "round_logs": [str(path) for path in round_logs],
                      "log_tail": text[-2000:]}, ensure_ascii=False),
          flush=True)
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
    parser.add_argument("--discover-only", action="store_true",
                        help="only report the discovered entry and its flag")
    args = parser.parse_args(argv)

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
            command, out=out, env=env, rounds=args.rounds)
    finally:
        stub.stop()
    if timed_out:
        print(f"the application did not finish within {ROUNDS_TIMEOUT_S}s; "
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
