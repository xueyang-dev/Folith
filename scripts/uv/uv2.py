"""UV2 — long-book pipeline cost: total CPU and late-batch commit time.

The worker runs one real ``translate_stage`` against the deterministic offline
provider (no network, zero latency).  It records the product's own
``_batch_timing`` phases, so "batch 10" and "batch 2400" are the same hook the
runtime uses, not a stopwatch around a reimplementation.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import uv_stats

WORKER = Path(__file__).resolve().parent / "uv_worker.py"


def _run_revision(ctx, rev) -> dict:
    out = ctx.out_dir / "uv2" / rev.label
    out.mkdir(parents=True, exist_ok=True)
    result_path = out / "result.json"
    command = [
        str(ctx.python), str(WORKER), "uv2",
        "--target", str(rev.path),
        "--out", str(result_path),
        "--out-dir", str(out / "data"),
        "--segments", str(ctx.segments),
        "--terms", str(ctx.terms),
        "--batch-size", str(ctx.batch_size),
    ]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(rev.path) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    log_path = out / "worker.log"
    with log_path.open("wb") as handle:
        completed = subprocess.run(command, cwd=str(rev.path), env=env,
                                   stdout=handle, stderr=subprocess.STDOUT,
                                   timeout=ctx.worker_timeout)
    payload = {}
    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if completed.returncode != 0 or not payload.get("ok"):
        payload = {
            "ok": False,
            "returncode": completed.returncode,
            "error": _tail(log_path),
        }
    payload["revision"] = {"label": rev.label, "rev": rev.rev, "sha": rev.sha}
    payload["worker_log"] = str(log_path)
    return payload


def _tail(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


def run(ctx) -> dict:
    results = {rev.label: _run_revision(ctx, rev) for rev in (ctx.base, ctx.head)}
    base = results[ctx.base.label]
    head = results[ctx.head.label]
    if not base.get("ok") or not head.get("ok"):
        return {"uv": 2, "ok": False, "base": base, "head": head,
                "error": "one revision did not complete"}

    commit_base = base["commit"]
    commit_head = head["commit"]
    summary = {
        "cpu_s": {
            **uv_stats.verdict([base["cpu_s"]], [head["cpu_s"]],
                               lower_is_better=True, improvement_pct=10.0,
                               regression_floor=1.0),
            "label": "本地流水线 CPU 总时长", "unit": "s",
            "base": base["cpu_s"], "head": head["cpu_s"],
        },
        "wall_s": {
            **uv_stats.verdict([base["wall_s"]], [head["wall_s"]],
                               lower_is_better=True, improvement_pct=10.0,
                               regression_floor=1.0),
            "label": "墙钟总时长", "unit": "s",
            "base": base["wall_s"], "head": head["wall_s"],
        },
        "commit_batch_10": {
            "label": "第 10 批提交耗时", "unit": "ms",
            "base": commit_base["batch_10_ms"],
            "head": commit_head["batch_10_ms"],
        },
        "commit_target_batch": {
            "label": f"第 {commit_head['target_batch']} 批提交耗时", "unit": "ms",
            "base": commit_base["target_batch_ms"],
            "head": commit_head["target_batch_ms"],
        },
        "commit_late_vs_early": {
            "label": "后段/前段提交耗时比",
            "base": _ratio(commit_base["late_median_ms"],
                           commit_base["early_median_ms"]),
            "head": _ratio(commit_head["late_median_ms"],
                           commit_head["early_median_ms"]),
        },
    }
    # UV2's acceptance is "the late batch does not grow with segment count".
    growth_head = summary["commit_late_vs_early"]["head"]
    growth_base = summary["commit_late_vs_early"]["base"]
    if growth_head is None:
        verdict = "unknown"
    elif growth_head <= 1.5 and (growth_base is None or growth_head <= growth_base):
        verdict = "improved" if (growth_base is not None and growth_base > 1.5) else "flat"
    elif growth_head > 2.0:
        verdict = "regressed"
    else:
        verdict = "flat"
    summary["verdict"] = verdict
    return {
        "uv": 2,
        "ok": True,
        "segments": ctx.segments,
        "terms": ctx.terms,
        "batch_size": ctx.batch_size,
        "base": base,
        "head": head,
        "summary": summary,
        "verdict": verdict,
    }


def _ratio(late: float | None, early: float | None) -> float | None:
    if late is None or early in (None, 0):
        return None
    return round(late / early, 3)
