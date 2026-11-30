"""UV4 — S4 endurance: RSS slope per round and over the last two hours.

This drives the repository's own ``runtime_baseline_runner.py --scenario S4``
(source mode, offscreen), so the cycles are the product's real
import → translate → deliver path and the sampling cadence is the runner's
``--s4-sample-seconds``.  The frozen arm is intentionally not used here: the
runner refuses ``--seconds`` in frozen mode (the app's own ``--selftest`` flow
owns the window), and a 4-hour frozen soak is W's two-platform job.

The plan asks for the **last two hours**; startup allocation in the first
minutes is not a leak, so the slope is fitted on the tail window only.
"""
from __future__ import annotations

import json
import os
import subprocess

import uv_stats

LAST_WINDOW_SECONDS = 2 * 3600.0


def _run_revision(ctx, rev) -> dict:
    out = ctx.out_dir / "uv4" / rev.label
    out.mkdir(parents=True, exist_ok=True)
    runner = rev.path / "scripts" / "runtime_baseline_runner.py"
    command = [
        str(ctx.python), str(runner),
        "--scenario", "S4",
        "--seconds", str(ctx.hours * 3600.0),
        "--offscreen",
        "--out", str(out),
        "--data-dir", str(out / "data"),
        "--log-dir", str(out / "logs"),
        "--s4-sample-seconds", str(ctx.sample_seconds),
        "--s4-idle-seconds", str(ctx.idle_seconds),
    ]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(rev.path) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    log_path = out / "runner.log"
    with log_path.open("wb") as handle:
        completed = subprocess.run(command, cwd=str(rev.path), env=env,
                                   stdout=handle, stderr=subprocess.STDOUT,
                                   timeout=ctx.worker_timeout)
    report_path = out / "runtime-baseline.json"
    report = {}
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    endurance = report.get("endurance") or {}
    samples = endurance.get("rss_samples_mb") or []
    cycles = int(endurance.get("cycles") or len(report.get("cycles") or []))
    tail = uv_stats.window_slope(samples, ctx.sample_seconds, LAST_WINDOW_SECONDS)
    per_round = uv_stats.mb_per_round(samples, cycles)
    idle = endurance.get("idle_rss_mb") or []
    return {
        "ok": completed.returncode == 0 and bool(report),
        "returncode": completed.returncode,
        "revision": {"label": rev.label, "rev": rev.rev, "sha": rev.sha},
        "cycles": cycles,
        "crashes": endurance.get("crashes"),
        "not_responding": endurance.get("not_responding"),
        "samples": len(samples),
        "last_2h_slope": tail,
        "mb_per_round": per_round,
        "idle_rss_growth_mb": endurance.get("idle_rss_growth_mb"),
        "idle_rss_mb": idle[-20:],
        "verdict": endurance.get("verdict"),
        "report_path": str(report_path),
        "worker_log": str(log_path),
    }


def run(ctx) -> dict:
    base = _run_revision(ctx, ctx.base)
    head = _run_revision(ctx, ctx.head)
    base_slope = (base.get("last_2h_slope") or {}).get("slope_mb_per_hour")
    head_slope = (head.get("last_2h_slope") or {}).get("slope_mb_per_hour")
    if base_slope is None or head_slope is None:
        verdict = "unknown"
    elif abs(head_slope) <= 1.0 and abs(head_slope) < abs(base_slope):
        verdict = "improved"
    elif abs(head_slope) <= 1.0:
        verdict = "flat"
    else:
        verdict = "regressed"
    return {
        "uv": 4,
        "ok": bool(base.get("ok") and head.get("ok")),
        "hours": ctx.hours,
        "sample_seconds": ctx.sample_seconds,
        "base": base,
        "head": head,
        "summary": {
            "last_2h_slope_mb_per_hour": {"base": base_slope, "head": head_slope},
            "mb_per_round": {"base": (base.get("mb_per_round") or {}).get("mb_per_round"),
                             "head": (head.get("mb_per_round") or {}).get("mb_per_round")},
        },
        "verdict": verdict,
    }
