"""UV3 / UV6 — the same chapter as a new task on both revisions.

The worker records every model request (system + user) and every produced
target.  This module turns the two captures into a side-by-side diff for B and
E: identical requests are counted, changed requests are shown as unified
diffs, and the translation pairs are compared for empty/duplicate targets.
"""
from __future__ import annotations

import difflib
import json
import os
import subprocess
from pathlib import Path

WORKER = Path(__file__).resolve().parent / "uv_worker.py"


def _run_revision(ctx, rev, uv: int) -> dict:
    out = ctx.out_dir / f"uv{uv}" / rev.label
    out.mkdir(parents=True, exist_ok=True)
    result_path = out / "result.json"
    requests_path = out / "requests.jsonl"
    command = [
        str(ctx.python), str(WORKER), "uv3",
        "--target", str(rev.path),
        "--out", str(result_path),
        "--requests", str(requests_path),
        "--out-dir", str(out / "data"),
        "--uv", str(uv),
        "--batch-size", str(ctx.batch_size),
        "--strategy", ctx.strategy,
    ]
    if ctx.review:
        command.append("--review")
    if ctx.knowledge:
        command.append("--knowledge")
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
    calls = _read_jsonl(requests_path)
    if completed.returncode != 0 or not payload.get("ok"):
        payload = {"ok": False, "returncode": completed.returncode,
                   "error": _tail(log_path)}
    payload["revision"] = {"label": rev.label, "rev": rev.rev, "sha": rev.sha}
    payload["calls"] = calls
    payload["requests_path"] = str(requests_path)
    payload["worker_log"] = str(log_path)
    return payload


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    calls = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            calls.append(json.loads(line))
        except ValueError:
            continue
    return calls


def _tail(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


def compare_calls(base: list[dict], head: list[dict], *, limit: int = 20) -> dict:
    """Compare two request captures without caring about the response body."""
    changed = []
    identical = 0
    for index in range(max(len(base), len(head))):
        left = base[index] if index < len(base) else None
        right = head[index] if index < len(head) else None
        if left is None or right is None:
            changed.append({"index": index, "kind": "added" if left is None else "removed",
                            "role": (right or left or {}).get("role")})
            continue
        if (left.get("role") == right.get("role")
                and left.get("system") == right.get("system")
                and left.get("user") == right.get("user")):
            identical += 1
            continue
        entry = {"index": index, "kind": "changed",
                 "role": right.get("role") or left.get("role"),
                 "system_changed": left.get("system") != right.get("system"),
                 "user_changed": left.get("user") != right.get("user")}
        if len(changed) < limit:
            entry["diff"] = _unified(left, right)
        changed.append(entry)
    return {
        "base_requests": len(base),
        "head_requests": len(head),
        "identical": identical,
        "changed": len(changed),
        "changed_details": changed,
    }


def _unified(left: dict, right: dict, *, context: int = 2) -> str:
    lines = []
    if left.get("system") != right.get("system"):
        lines.extend(difflib.unified_diff(
            str(left.get("system") or "").splitlines(),
            str(right.get("system") or "").splitlines(),
            fromfile="base/system", tofile="head/system", lineterm="",
            n=context))
    if left.get("user") != right.get("user"):
        lines.extend(difflib.unified_diff(
            str(left.get("user") or "").splitlines(),
            str(right.get("user") or "").splitlines(),
            fromfile="base/user", tofile="head/user", lineterm="",
            n=context))
    return "\n".join(lines)


def run(ctx) -> dict:
    uv = int(ctx.uv)
    base = _run_revision(ctx, ctx.base, uv)
    head = _run_revision(ctx, ctx.head, uv)
    if not base.get("ok") or not head.get("ok"):
        return {"uv": uv, "ok": False, "base": base, "head": head,
                "error": "one revision did not complete"}
    comparison = compare_calls(base.get("calls") or [], head.get("calls") or [])
    pairs = {
        "base": {"pairs": base.get("pairs"), "empty": base.get("empty_targets"),
                 "duplicate": base.get("duplicate_targets"),
                 "wall_s": base.get("wall_s")},
        "head": {"pairs": head.get("pairs"), "empty": head.get("empty_targets"),
                 "duplicate": head.get("duplicate_targets"),
                 "wall_s": head.get("wall_s")},
    }
    verdict = "flat"
    if comparison["changed"] == 0:
        verdict = "identical"
    elif comparison["changed"] > 0:
        verdict = "differs"
    return {
        "uv": uv,
        "ok": True,
        "strategy": ctx.strategy,
        "review": bool(ctx.review),
        "knowledge": bool(ctx.knowledge),
        "base": base,
        "head": head,
        "comparison": comparison,
        "pairs": pairs,
        "verdict": verdict,
    }
