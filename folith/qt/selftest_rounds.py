"""Repeatable long-run driver for the scripted frozen-package flow.

``--selftest-rounds N`` asks the *frozen application itself* to run the real
``--selftest`` flow N times in fresh processes, over the same isolated data
directory, and to write one aggregate report.  This is the entry point the
nightly frozen stress job uses: before it existed, a repeat run had to be
assembled from source-tree probes (C-71), so no CI job could exercise a
packaged artifact more than once.

Each round is a separate process: the product's single-instance lock, the
window's own exit path and file-system leftovers must all be exercised again,
which is exactly what a repeated run is meant to catch.  A failed round never
prevents the following one from running, so the aggregate report says how many
rounds actually failed rather than stopping at the first one.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

RoundRunner = Callable[[int, Path, list[str], dict[str, str]], tuple[int, dict | None, str]]


def round_command(base_argv: list[str]) -> list[str]:
    """Command for one round, in a source checkout or in a frozen bundle.

    In a frozen bundle ``sys.executable`` *is* the application binary, so no
    script path is needed.  In a source checkout the driver is reached through
    Python, so the entry script has to be passed explicitly; using
    ``folith.qt.app`` as a module keeps it independent of the checkout's cwd.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable]
    # An absolute script path keeps the child working from its isolated round
    # directory: ``python -m folith.qt`` would resolve modules from that cwd.
    root = Path(__file__).resolve().parents[2]
    return [sys.executable, str(root / "qt_client.py")]


def _default_round(number: int, round_dir: Path, argv: list[str],
                   env: dict[str, str], command_prefix: list[str] | None = None
                   ) -> tuple[int, dict | None, str]:
    round_dir.mkdir(parents=True, exist_ok=True)
    result = round_dir / "report.json"
    prefix = command_prefix or round_command(argv)
    command = [*prefix, *argv,
               "--selftest-round", str(number), "--result", str(result)]
    completed = None
    error_tail = ""
    try:
        from .. import subprocess_bounds

        # A hung round must never hang the nightly job: the bounded runner
        # kills the whole process tree after the timeout.
        timeout = float(os.environ.get("FOLITH_QT_SELFTEST_ROUND_TIMEOUT") or 1800)
        completed = subprocess_bounds.run_bounded(
            command, cwd=str(round_dir), env=env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=timeout)
        tail = "\n".join((completed.stderr or "").splitlines()[-20:])
    except subprocess.TimeoutExpired as exc:
        error_tail = f"round timed out after {exc.timeout}s"
    except Exception as exc:  # noqa: BLE001 - a failed round must be recorded
        error_tail = f"{type(exc).__name__}: {exc}"
    payload = None
    if result.is_file():
        try:
            loaded = json.loads(result.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload = loaded
        except ValueError:
            pass
    tail = error_tail or tail
    return (completed.returncode if completed is not None else -1), payload, tail


def run_rounds(*, rounds: int, out_dir: Path, argv: list[str],
               env: dict[str, str] | None = None,
               invoke_round: RoundRunner | None = None,
               report_path: Path | None = None,
               command_prefix: list[str] | None = None) -> dict[str, Any]:
    """Run ``rounds`` independent selftests and write the aggregate report.

    ``invoke_round`` is injectable so the aggregation can be tested without a
    Qt window, a model endpoint or a frozen artifact.  The production runner
    uses :func:`_default_round`.
    """
    if rounds < 1:
        raise ValueError("--selftest-rounds 至少是 1")
    out_dir.mkdir(parents=True, exist_ok=True)
    child_env = dict(os.environ if env is None else env)
    # The rounds are scripted: no modal dialog, no second-instance prompt.
    child_env["FOLITH_QT_NONINTERACTIVE"] = "1"
    child_env["FOLITH_EXIT_FORCE_PROMPT"] = "0"
    # A driver that was itself launched as a round must not recurse.
    child_env.pop("FOLITH_QT_SELFTEST_ROUND", None)

    started = time.time()
    records: list[dict[str, Any]] = []
    runner = invoke_round or (
        lambda number, round_dir, child_argv, child_env: _default_round(
            number, round_dir, child_argv, child_env, command_prefix))
    for number in range(1, rounds + 1):
        round_dir = out_dir / f"round-{number:02d}"
        child = dict(child_env)
        child["FOLITH_QT_SELFTEST_ROUND"] = str(number)
        round_started = time.monotonic()
        exit_code, payload, tail = runner(number, round_dir, list(argv), child)
        row: dict[str, Any] = {
            "round": number,
            "exit_code": exit_code,
            "duration_s": round(time.monotonic() - round_started, 3),
            "report": str(round_dir / "report.json"),
            "ok": bool(exit_code == 0 and payload and payload.get("ok")),
            "steps": len((payload or {}).get("steps") or []),
        }
        if not row["ok"]:
            row["error"] = (payload or {}).get("error") or f"exit_code={exit_code}"
            if tail:
                row["stderr_tail"] = tail
        records.append(row)

    finished = time.time()
    failed = [row["round"] for row in records if not row["ok"]]
    summary: dict[str, Any] = {
        "ok": not failed,
        "mode": "selftest-rounds",
        "rounds": rounds,
        "passed": rounds - len(failed),
        "failed": len(failed),
        "failed_rounds": failed,
        "rounds_detail": records,
        "started_at": started,
        "finished_at": finished,
        "duration_s": round(finished - started, 3),
    }
    text = json.dumps(summary, ensure_ascii=False, indent=2, default=str)
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(text + "\n", encoding="utf-8")
    # Console copy is diagnostic only; the report file keeps Unicode.
    print(json.dumps(summary, ensure_ascii=True, default=str), flush=True)
    return summary
