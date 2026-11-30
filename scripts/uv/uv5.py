"""UV5 — 20k-segment export: stray spaces, lost quotes, broken TOC links.

The worker builds a synthetic 20k-paragraph EPUB, exports it through the real
``build_translation_epub`` path, then parses the result.  The three counts are
the ones the release note needs; the raw EPUB and the exported report are kept
beside the JSON so a reviewer can inspect a failure instead of trusting a
number.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

WORKER = Path(__file__).resolve().parent / "uv_worker.py"

METRICS = (
    ("extra_space_before_punctuation", "标点前多余空格"),
    ("dropped_quotes", "丢引号"),
    ("broken_links", "目录链接失效"),
)


def _run_revision(ctx, rev) -> dict:
    out = ctx.out_dir / "uv5" / rev.label
    out.mkdir(parents=True, exist_ok=True)
    result_path = out / "result.json"
    command = [
        str(ctx.python), str(WORKER), "uv5",
        "--target", str(rev.path),
        "--out", str(result_path),
        "--out-dir", str(out / "data"),
        "--chapters", str(ctx.chapters),
        "--per-chapter", str(ctx.per_chapter),
        "--epub-out", str(out / "exported.epub"),
        "--source-out", str(out / "source.epub"),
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
        payload = {"ok": False, "returncode": completed.returncode,
                   "error": _tail(log_path)}
    payload["revision"] = {"label": rev.label, "rev": rev.rev, "sha": rev.sha}
    payload["worker_log"] = str(log_path)
    payload["exported_epub"] = str(out / "exported.epub")
    return payload


def _tail(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


def run(ctx) -> dict:
    base = _run_revision(ctx, ctx.base)
    head = _run_revision(ctx, ctx.head)
    if not base.get("ok") or not head.get("ok"):
        return {"uv": 5, "ok": False, "base": base, "head": head,
                "error": "one revision did not complete"}
    summary = {}
    for key, label in METRICS:
        base_value = base.get(key)
        head_value = head.get(key)
        if base_value is None or head_value is None:
            verdict = "unknown"
        elif head_value < base_value:
            verdict = "improved"
        elif head_value > base_value:
            verdict = "regressed"
        else:
            verdict = "flat"
        summary[key] = {"label": label, "base": base_value, "head": head_value,
                        "delta": (None if base_value is None or head_value is None
                                  else head_value - base_value),
                        "verdict": verdict}
    verdicts = [item["verdict"] for item in summary.values()]
    overall = ("improved" if "improved" in verdicts and "regressed" not in verdicts
               else "regressed" if "regressed" in verdicts
               else "flat")
    return {
        "uv": 5,
        "ok": True,
        "chapters": ctx.chapters,
        "per_chapter": ctx.per_chapter,
        "base": base,
        "head": head,
        "summary": summary,
        "verdict": overall,
    }
