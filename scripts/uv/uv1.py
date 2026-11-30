"""UV1 — cold/warm start, time-to-interactive and idle RSS.

The measurement follows the 0.8.3 performance table
(``docs/evidence/0.8.3-perf-table-macos.md``): ``--smoke`` wall clock for
"startup to window", the probe's ``imported`` step for "time to interactive",
and RSS sampled from the real process.  Base and head are run **alternately**
so a warming page cache cannot favour one side, and the median of the rounds is
what the table reports.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import uv_rss
import uv_stats

METRICS = {
    "smoke_ms": {"lower_is_better": True, "improvement_pct": 30.0,
                 "regression_floor": 50.0, "unit": "ms",
                 "label": "启动到窗口（--smoke 墙钟）"},
    "interactive_ms": {"lower_is_better": True, "improvement_pct": 20.0,
                       "regression_floor": 30.0, "unit": "ms",
                       "label": "启动到可交互（probe imported）"},
    "idle_rss_mb": {"lower_is_better": True, "improvement_pct": 20.0,
                    "regression_floor": 8.0, "unit": "MB",
                    "label": "空闲 RSS"},
    "smoke_peak_mb": {"lower_is_better": True, "improvement_pct": 20.0,
                      "regression_floor": 8.0, "unit": "MB",
                      "label": "smoke 峰值 RSS"},
}


def _env(rev, *, settings: Path, data: Path, logs: Path, offscreen: bool,
         extra: dict | None = None) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(rev.path) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["FOLITH_QT_NONINTERACTIVE"] = "1"
    env["FOLITH_EXIT_FORCE_PROMPT"] = "0"
    env["FOLITH_QT_SETTINGS_DIR"] = str(settings)
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data)
    env["FOLITH_DESKTOP_LOG_DIR"] = str(logs)
    env["FOLITH_OUTPUT_DIR"] = str(data)
    if offscreen:
        env["QT_QPA_PLATFORM"] = "offscreen"
    else:
        env.pop("QT_QPA_PLATFORM", None)
    if extra:
        env.update(extra)
    return env


def _round_dir(ctx, rev, metric: str, round_number: int) -> Path:
    path = ctx.runs_dir / rev.label / metric / f"round-{round_number:02d}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _smoke_command(ctx, rev) -> list[str]:
    if rev.frozen_app:
        return [str(rev.frozen_app), "--smoke"]
    return [str(ctx.python), "-m", "folith.qt.app", "--smoke"]


def _app_command(ctx, rev) -> list[str]:
    if rev.frozen_app:
        return [str(rev.frozen_app)]
    return [str(ctx.python), "-m", "folith.qt.app"]


def measure_smoke(ctx, rev, round_number: int) -> dict:
    out = _round_dir(ctx, rev, "smoke", round_number)
    data, logs, settings = out / "data", out / "logs", out / "settings"
    for path in (data, logs, settings):
        path.mkdir(parents=True, exist_ok=True)
    result_path = out / "smoke.json"
    command = _smoke_command(ctx, rev) + [
        "--data-dir", str(data), "--log-dir", str(logs),
        "--result", str(result_path)]
    env = _env(rev, settings=settings, data=data, logs=logs,
               offscreen=ctx.offscreen)
    log_path = out / "process.log"
    started = time.perf_counter()
    with log_path.open("wb") as handle:
        process = subprocess.Popen(command, cwd=str(rev.path), env=env,
                                   stdout=handle, stderr=subprocess.STDOUT)
        sampler = uv_rss.RssSampler(process.pid, interval=0.02).start()
        try:
            returncode = process.wait(timeout=ctx.timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            returncode = -9
        peak = sampler.stop()
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    report = {}
    try:
        report = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {
        "ok": returncode == 0 and bool(report.get("ok")),
        "returncode": returncode,
        "ms": round(elapsed_ms, 1),
        "peak": peak,
        "platform": report.get("platform"),
        "app_version": (report.get("identity") or {}).get("app_version"),
        "build_id": (report.get("identity") or {}).get("build_id"),
        "log_tail": _tail(log_path),
    }


def measure_idle(ctx, rev, round_number: int) -> dict:
    out = _round_dir(ctx, rev, "idle", round_number)
    data, logs, settings = out / "data", out / "logs", out / "settings"
    for path in (data, logs, settings):
        path.mkdir(parents=True, exist_ok=True)
    command = _app_command(ctx, rev) + [
        "--data-dir", str(data), "--log-dir", str(logs)]
    env = _env(rev, settings=settings, data=data, logs=logs,
               offscreen=ctx.offscreen)
    log_path = out / "process.log"
    with log_path.open("wb") as handle:
        process = subprocess.Popen(command, cwd=str(rev.path), env=env,
                                   stdout=handle, stderr=subprocess.STDOUT)
        ready = _wait_for_ready(logs / "qt-client.log", process, ctx.idle_settle)
        try:
            idle = uv_rss.idle_rss_mb(process.pid,
                                      settle_seconds=2.0 if ready else ctx.idle_settle,
                                      sample_seconds=ctx.idle_window)
        finally:
            _terminate(process)
    return {"ok": idle.get("median_mb") is not None, "ready": ready, **idle,
            "log_tail": _tail(log_path)}


def measure_interactive(ctx, rev, round_number: int) -> dict:
    out = _round_dir(ctx, rev, "interactive", round_number)
    data, logs, settings = out / "data", out / "logs", out / "settings"
    for path in (data, logs, settings):
        path.mkdir(parents=True, exist_ok=True)
    report_path = out / "probe.json"
    probe = rev.path / "scripts" / "qt_desktop_probe.py"
    command = [str(ctx.python), str(probe), "--data-dir", str(data),
               "--out", str(report_path), "--fixture", "docx"]
    if rev.frozen_app:
        command += ["--frozen-app", str(rev.frozen_app)]
    env = _env(rev, settings=settings, data=data, logs=logs,
               offscreen=ctx.offscreen)
    log_path = out / "probe.log"
    started = time.perf_counter()
    timed_out = False
    with log_path.open("wb") as handle:
        try:
            result = subprocess.run(command, cwd=str(rev.path), env=env,
                                    stdout=handle, stderr=subprocess.STDOUT,
                                    timeout=ctx.probe_timeout)
            returncode = result.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            returncode = -9
    total_ms = (time.perf_counter() - started) * 1000.0
    report = {}
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    imported = next((step for step in report.get("steps") or []
                     if step.get("step") == "imported"), None)
    return {
        "ok": (not timed_out and returncode == 0 and bool(report.get("ok"))
               and imported is not None),
        "returncode": returncode,
        "timed_out": timed_out,
        "ms": None if imported is None else round(float(imported["at"]) * 1000.0, 1),
        "probe_total_ms": round(total_ms, 1),
        "probe_ok": report.get("ok"),
        "platform": report.get("platform"),
        "log_tail": _tail(log_path),
    }


def _wait_for_ready(log_path: Path, process: subprocess.Popen,
                    timeout: float) -> bool:
    """Wait for the window's own "qt client started" line, not a bare sleep."""
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            if "qt client started" in log_path.read_text(
                    encoding="utf-8", errors="replace"):
                return True
        except OSError:
            pass
        time.sleep(0.2)
    return False


def _terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def _tail(path: Path, limit: int = 1200) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:]


def run(ctx) -> dict:
    """Run UV1 for base and head, alternating the order each round."""
    per_round: dict[str, dict[str, list]] = {
        rev.label: {"smoke_ms": [], "interactive_ms": [], "idle_rss_mb": [],
                    "smoke_peak_mb": [], "details": []}
        for rev in (ctx.base, ctx.head)
    }
    for round_number in range(1, ctx.rounds + 1):
        order = (ctx.base, ctx.head) if round_number % 2 else (ctx.head, ctx.base)
        for rev in order:
            record = {"round": round_number, "revision": rev.label}
            smoke = measure_smoke(ctx, rev, round_number)
            record["smoke"] = smoke
            if smoke["ms"] is not None and smoke["ok"]:
                per_round[rev.label]["smoke_ms"].append(smoke["ms"])
            if smoke["peak"].get("peak_mb") is not None:
                per_round[rev.label]["smoke_peak_mb"].append(
                    smoke["peak"]["peak_mb"])
            idle = measure_idle(ctx, rev, round_number)
            record["idle"] = idle
            if idle.get("median_mb") is not None:
                per_round[rev.label]["idle_rss_mb"].append(idle["median_mb"])
            interactive = measure_interactive(ctx, rev, round_number)
            record["interactive"] = interactive
            if interactive.get("ms") is not None and interactive["ok"]:
                per_round[rev.label]["interactive_ms"].append(interactive["ms"])
            per_round[rev.label]["details"].append(record)

    summary = {}
    for metric, rule in METRICS.items():
        base_values = per_round[ctx.base.label][metric]
        head_values = per_round[ctx.head.label][metric]
        summary[metric] = {
            **uv_stats.verdict(
                base_values, head_values,
                lower_is_better=rule["lower_is_better"],
                improvement_pct=rule["improvement_pct"],
                regression_floor=rule["regression_floor"]),
            "label": rule["label"],
            "unit": rule["unit"],
            "base_values": [round(value, 2) for value in base_values],
            "head_values": [round(value, 2) for value in head_values],
        }
    return {
        "uv": 1,
        "rounds": ctx.rounds,
        "mode": ("frozen" if (ctx.base.frozen_app and ctx.head.frozen_app)
                 else "source"),
        "platform": "offscreen" if ctx.offscreen else "native",
        "rss_method": uv_rss.method_name(),
        "base": {"rev": ctx.base.rev, "sha": ctx.base.sha},
        "head": {"rev": ctx.head.rev, "sha": ctx.head.sha},
        "summary": summary,
        "details": {rev.label: per_round[rev.label]["details"]
                    for rev in (ctx.base, ctx.head)},
    }
