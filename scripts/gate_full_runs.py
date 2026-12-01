#!/usr/bin/env python3
"""Sequential Main Full Regression gate (0.8.5, F-4).

Triggers ``Main Full Regression`` five times, one run at a time, and records
what happened.  It deliberately uses only the documented ``gh`` CLI:

    python scripts/gate_full_runs.py --ref main --runs 5

Each run is triggered with ``gh workflow run full-regression.yml --ref <ref>``,
located in ``gh run list`` by its creation time and head SHA, polled until it
finishes, then the next one starts.  Per-run job conclusions and failed test
names are extracted from the job logs (``[FAIL]`` and ``FAILED`` lines).

``--resume`` continues an interrupted gate from ``gate-full-runs/state.json``;
a run that was already triggered is adopted instead of triggered twice.

``workflow_dispatch`` only accepts a branch or a tag.  Passing a raw commit SHA
is refused with instructions: the supervisor creates a temporary branch at that
commit and passes the branch name.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = "full-regression.yml"
DEFAULT_OUT = Path("gate-full-runs")
DEFAULT_FLAKY = ROOT / "tests" / "flaky_watch.txt"
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_FAIL_LINE_RE = re.compile(r"\[FAIL\]\s+(?:pytest\s+|script\s+)?(\S+)")
_FAILED_NODE_RE = re.compile(r"\bFAILED\s+(\S+?)(?:\s+-\s+.*)?$")


class GateError(RuntimeError):
    """A gate-level refusal or failure with a message meant for the operator."""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return number


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Main Full Regression N times, sequentially, and summarize")
    parser.add_argument("--ref", default="main",
                        help="branch or tag to dispatch (not a raw commit SHA)")
    parser.add_argument("--runs", type=positive_int, default=5)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--resume", action="store_true",
                        help="continue an interrupted gate from <out>/state.json")
    parser.add_argument("--overwrite", action="store_true",
                        help="discard an existing state file instead of refusing")
    parser.add_argument("--poll-seconds", type=float, default=30.0)
    parser.add_argument("--trigger-timeout", type=float, default=120.0)
    parser.add_argument("--run-timeout", type=float, default=6 * 3600.0)
    parser.add_argument("--flaky", type=Path, default=DEFAULT_FLAKY)
    parser.add_argument("--gh", default="gh", help="gh executable (default: gh)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the commands without calling gh")
    args = parser.parse_args(argv)
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be > 0")
    if args.trigger_timeout <= 0 or args.run_timeout <= 0:
        parser.error("timeouts must be > 0")
    return args


# --------------------------------------------------------------------------- #
# pure helpers (unit-tested; no gh, no network)
# --------------------------------------------------------------------------- #
def looks_like_sha(ref: str) -> bool:
    return bool(_SHA_RE.fullmatch(ref.strip().lower()))


def load_flaky_tests(path: Path) -> set[str]:
    """Read ``nodeid | evidence | owner | date`` lines into a set of nodeids."""
    if not path.is_file():
        return set()
    nodeids: set[str] = set()
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("|", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        nodeids.add(line)
    return nodeids


def parse_failed_tests(log_text: str) -> list[str]:
    """Extract failed test identifiers from runner output.

    ``run_regression.py`` prints a per-file line ``[FAIL] pytest <file> ...``
    and pytest prints ``FAILED <nodeid> - ...``.  Both are kept: a nodeid is
    precise, a bare file is the fallback when the log excerpt was truncated.
    """
    nodeids: list[str] = []
    files: list[str] = []
    for raw in log_text.splitlines():
        line = raw.replace("\r", "").strip()
        match = _FAILED_NODE_RE.search(line)
        if match:
            candidate = match.group(1).strip()
            if candidate and candidate not in nodeids:
                nodeids.append(candidate)
            continue
        match = _FAIL_LINE_RE.search(line)
        if match:
            candidate = match.group(1).strip().strip(",;")
            if candidate and candidate != "pytest" and candidate not in files:
                files.append(candidate)
    # A per-file "[FAIL] pytest foo_test.py" line duplicates the precise
    # "FAILED tests/foo_test.py::test_x" line; keep only the precise one.
    covered = [nodeid.split("::", 1)[0] for nodeid in nodeids]
    remaining = [
        name for name in files
        if not any(path == name or path.endswith("/" + name) for path in covered)
    ]
    return nodeids + remaining


def classify_failures(failed: Iterable[str], flaky: set[str]) -> dict[str, list[str]]:
    """Split failed identifiers into known flakes and new regressions."""
    flaky_hits: list[str] = []
    new_regressions: list[str] = []
    for item in failed:
        if item in flaky:
            flaky_hits.append(item)
        else:
            new_regressions.append(item)
    return {"flaky": sorted(flaky_hits), "new": sorted(new_regressions)}


def summarize(runs: list[dict], requested: int) -> dict:
    """Apply the gate rule: 5/5 green, or >=4/5 with zero new regressions."""
    completed = [run for run in runs if run.get("conclusion")]
    green = [run for run in completed if run.get("conclusion") == "success"]
    cancelled = [run for run in completed if run.get("conclusion") == "cancelled"]
    failed = [run for run in completed if run.get("conclusion") not in ("success", "cancelled")]
    new_regressions: list[str] = []
    flaky_hits: list[str] = []
    unexplained: list[int] = []
    for run in completed:
        new_regressions.extend(run.get("new_regressions") or [])
        flaky_hits.extend(run.get("flaky_tests") or [])
        if run.get("conclusion") not in ("success", "cancelled") and not run.get("failed_tests"):
            unexplained.append(int(run.get("index") or 0))
    new_regressions = sorted(set(new_regressions))
    flaky_hits = sorted(set(flaky_hits))
    enough_green = len(green) == requested or (
        requested > 0 and len(green) >= math.ceil(requested * 0.8))
    gate_pass = (
        len(completed) == requested
        and enough_green
        and not new_regressions
        and not unexplained
        and (len(green) == requested or requested - len(green) <= 1)
    )
    if len(green) == requested and len(completed) == requested:
        verdict = "PASS：5/5 绿" if requested == 5 else f"PASS：{requested}/{requested} 绿"
    elif gate_pass:
        if cancelled and not failed:
            extra = f"{len(cancelled)} 次取消（无失败用例）"
        else:
            extra = "失败均在 flaky_watch.txt"
        verdict = f"PASS：{len(green)}/{requested} 绿，{extra}，0 新产品回归"
    else:
        reasons = []
        if len(completed) != requested:
            reasons.append(f"只完成 {len(completed)}/{requested}")
        if not enough_green:
            reasons.append(f"只有 {len(green)}/{requested} 绿")
        if new_regressions:
            reasons.append("新产品回归：" + "、".join(new_regressions))
        if unexplained:
            reasons.append("失败但无法从日志抽到用例的 run：" + "、".join(map(str, unexplained)))
        verdict = "FAIL：" + "；".join(reasons)
    return {
        "requested": requested,
        "completed": len(completed),
        "green": len(green),
        "cancelled": len(cancelled),
        "failed": len(failed),
        "flaky_hits": flaky_hits,
        "new_regressions": new_regressions,
        "unexplained_runs": unexplained,
        "gate_pass": gate_pass,
        "verdict": verdict,
    }


def select_run(candidates: list[dict], *, since: datetime,
               ref: str, sha: str | None, kind: str) -> int | None:
    """Pick the run this script triggered (newest first, filtered by identity)."""
    matches = []
    for run in candidates:
        created = run.get("createdAt")
        if not created:
            continue
        try:
            created_at = parse_iso(created)
        except ValueError:
            continue
        if created_at < since:
            continue
        if kind == "tag":
            if sha and run.get("headSha") != sha:
                continue
        elif run.get("headBranch") != ref:
            continue
        matches.append((created_at, int(run["databaseId"])))
    if not matches:
        return None
    return min(matches)[1]


def render_tsv(runs: list[dict]) -> str:
    header = ["run", "run_id", "conclusion", "started_at", "finished_at", "url",
              "jobs", "failed_tests", "flaky_tests", "new_regressions"]
    lines = ["\t".join(header)]
    for run in runs:
        jobs = "; ".join(
            f"{job.get('name')}={job.get('conclusion')}"
            for job in run.get("jobs") or [])
        row = [
            str(run.get("index") or ""),
            str(run.get("run_id") or ""),
            str(run.get("conclusion") or ""),
            str(run.get("started_at") or ""),
            str(run.get("finished_at") or ""),
            str(run.get("url") or ""),
            jobs,
            "; ".join(run.get("failed_tests") or []),
            "; ".join(run.get("flaky_tests") or []),
            "; ".join(run.get("new_regressions") or []),
        ]
        lines.append("\t".join(field.replace("\t", " ").replace("\n", " ") for field in row))
    return "\n".join(lines) + "\n"


def render_summary(runs: list[dict], summary: dict, *, ref: str, sha: str,
                   runs_requested: int) -> str:
    lines = [
        "# 0.8.5 Main Full Regression gate",
        "",
        f"- ref: `{ref}` (`{sha[:12]}`)",
        f"- requested: {runs_requested}",
        f"- completed: {summary['completed']}",
        f"- green: {summary['green']}",
        f"- cancelled: {summary['cancelled']}",
        f"- failed: {summary['failed']}",
        "",
        f"**{summary['verdict']}**",
        "",
        "| run | run id | conclusion | started | finished | failed tests |",
        "|---:|---:|---|---|---|---|",
    ]
    for run in runs:
        failed = "<br>".join(run.get("failed_tests") or []) or "—"
        lines.append(
            f"| {run.get('index')} | {run.get('run_id')} | {run.get('conclusion')} | "
            f"{run.get('started_at') or '—'} | {run.get('finished_at') or '—'} | {failed} |")
    if summary["flaky_hits"]:
        lines += ["", "## 已知 flake（不计入新回归）", ""]
        lines += [f"- `{item}`" for item in summary["flaky_hits"]]
    if summary["new_regressions"]:
        lines += ["", "## 新产品回归", ""]
        lines += [f"- `{item}`" for item in summary["new_regressions"]]
    if summary["unexplained_runs"]:
        lines += ["", "## 失败但没有可解析的用例名", "",
                  "- runs: " + ", ".join(map(str, summary["unexplained_runs"]))]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# gh / git boundary
# --------------------------------------------------------------------------- #
class Gh:
    """Small wrapper so the unit tests can inject a fake runner."""

    def __init__(self, executable: str = "gh", *,
                 runner: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
                 cwd: Path = ROOT) -> None:
        self.executable = executable
        self.cwd = cwd
        self._runner = runner or self._default_runner

    def _default_runner(self, command: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            command, cwd=str(self.cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace")

    def run(self, *args: str, check: bool = True) -> str:
        command = [self.executable, *args]
        try:
            result = self._runner(command)
        except OSError as exc:
            raise GateError(f"cannot run {self.executable!r}: {exc}") from exc
        if check and result.returncode != 0:
            raise GateError(
                f"`{' '.join(command)}` exited {result.returncode}: "
                f"{(result.stderr or result.stdout or '').strip()[:800]}")
        return result.stdout or ""

    def json(self, *args: str) -> Any:
        text = self.run(*args)
        try:
            return json.loads(text)
        except ValueError as exc:
            raise GateError(f"`gh {' '.join(args)}` did not return JSON: {exc}") from exc


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
    return result.stdout.strip() if result.returncode == 0 else ""


def resolve_ref(ref: str) -> tuple[str, str, str]:
    """Return ``(kind, resolved_sha, branch_or_tag_name)``.

    ``workflow_dispatch`` accepts a branch or a tag, never a raw commit SHA.
    """
    if looks_like_sha(ref):
        if not (git("rev-parse", "--verify", f"refs/heads/{ref}") or
                git("rev-parse", "--verify", f"refs/tags/{ref}")):
            raise GateError(
                f"--ref {ref!r} is a commit SHA. GitHub's workflow_dispatch only "
                "accepts a branch or a tag.\n"
                "Ask the supervisor to create and push a temporary branch at that "
                "commit, then pass the branch name:\n"
                f"  git branch gate/0.8.5-{ref[:8]} {ref}\n"
                f"  git push origin gate/0.8.5-{ref[:8]}\n"
                f"  python scripts/gate_full_runs.py --ref gate/0.8.5-{ref[:8]} --runs 5")
    sha = git("rev-parse", "--verify", f"{ref}^{{commit}}")
    if not sha:
        raise GateError(f"cannot resolve --ref {ref!r} to a commit")
    if git("rev-parse", "--verify", f"refs/heads/{ref}"):
        return "branch", sha, ref
    if git("rev-parse", "--verify", f"refs/tags/{ref}"):
        return "tag", sha, ref
    # A remote-only branch (origin/xxx) is not a dispatchable ref name.
    if ref.startswith("origin/"):
        raise GateError(
            f"--ref {ref!r} is a remote-tracking name; pass the branch name "
            f"without the remote prefix ({ref.split('/', 1)[1]!r})")
    return "branch", sha, ref


def trigger_and_find(gh: Gh, ref: str, *, kind: str, sha: str,
                     trigger_timeout: float) -> int:
    before = datetime.now(timezone.utc)
    gh.run("workflow", "run", WORKFLOW, "--ref", ref)
    deadline = time.monotonic() + trigger_timeout
    # GitHub timestamps are second precision; allow a small clock/rounding gap
    # so the run we just created is not filtered out as "too old".
    since = before - timedelta(seconds=5)
    while time.monotonic() < deadline:
        candidates = gh.json(
            "run", "list", "--workflow", WORKFLOW, "--event", "workflow_dispatch",
            "--limit", "20", "--json",
            "databaseId,headBranch,headSha,createdAt,status,conclusion,url")
        run_id = select_run(candidates, since=since, ref=ref, sha=sha, kind=kind)
        if run_id is not None:
            return run_id
        time.sleep(2.0)
    raise GateError(
        f"triggered `{WORKFLOW}` on {ref!r} but no matching run appeared within "
        f"{trigger_timeout:.0f}s; check `gh run list --workflow {WORKFLOW}`")


def wait_for_run(gh: Gh, run_id: int, *, poll_seconds: float,
                 run_timeout: float) -> dict:
    deadline = time.monotonic() + run_timeout
    while time.monotonic() < deadline:
        data = gh.json("run", "view", str(run_id), "--json",
                       "status,conclusion,jobs,url,createdAt,updatedAt,headSha")
        if data.get("status") == "completed":
            return data
        time.sleep(poll_seconds)
    raise GateError(f"run {run_id} did not complete within {run_timeout:.0f}s")


def collect_run(gh: Gh, index: int, data: dict, flaky: set[str]) -> dict:
    jobs = data.get("jobs") or []
    failed_jobs = [
        job for job in jobs
        if job.get("conclusion") not in ("success", "skipped", None)]
    failed_tests: list[str] = []
    log_errors: list[str] = []
    for job in failed_jobs:
        job_id = job.get("databaseId")
        if not job_id:
            continue
        log = gh.run("run", "view", "--job", str(job_id), "--log", check=False)
        if not log:
            log_errors.append(f"job {job_id}: empty log")
            continue
        failed_tests.extend(parse_failed_tests(log))
    failed_tests = sorted(set(failed_tests))
    classified = classify_failures(failed_tests, flaky)
    return {
        "index": index,
        "run_id": data.get("run_id") or index,
        "conclusion": data.get("conclusion"),
        "started_at": data.get("createdAt") or data.get("started_at"),
        "finished_at": data.get("updatedAt") or data.get("finished_at"),
        "url": data.get("url") or "",
        "jobs": [{"name": job.get("name"), "conclusion": job.get("conclusion")}
                 for job in jobs],
        "failed_tests": failed_tests,
        "flaky_tests": classified["flaky"],
        "new_regressions": classified["new"],
        "log_errors": log_errors,
    }


# --------------------------------------------------------------------------- #
# state / main
# --------------------------------------------------------------------------- #
def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    os.replace(temporary, path)


def _load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GateError(f"cannot read {path}: {exc}") from exc


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    out = args.out.expanduser().resolve()
    state_path = out / "state.json"
    flaky = load_flaky_tests(args.flaky.expanduser())

    # Validate the ref even for --dry-run: a raw SHA must fail with the
    # temporary-branch recipe, and an unknown branch must not look runnable.
    kind, sha, _ = resolve_ref(args.ref)

    state: dict | None = None
    if state_path.exists():
        if args.resume:
            state = _load_state(state_path)
            if state.get("ref") != args.ref:
                raise GateError(
                    f"--resume state is for ref {state.get('ref')!r}, not {args.ref!r}")
        elif not args.overwrite:
            raise GateError(
                f"{state_path} already exists; pass --resume to continue it or "
                "--overwrite to start over")
    if state is None:
        state = {"ref": args.ref, "sha": sha, "requested": args.runs,
                 "created_at": now_iso(), "entries": {}}
    entries: dict[str, dict] = state.setdefault("entries", {})
    out.mkdir(parents=True, exist_ok=True)

    gh = Gh(args.gh)
    runs: list[dict] = []
    for index in range(1, args.runs + 1):
        entry = entries.get(str(index)) or {}
        if entry.get("status") == "completed" and entry.get("result"):
            print(f"[{index}/{args.runs}] skip completed run "
                  f"{entry['result'].get('run_id')}")
            runs.append(entry["result"])
            continue

        if args.dry_run:
            print(f"[dry-run] gh workflow run {WORKFLOW} --ref {args.ref} "
                  f"# run {index}/{args.runs}")
            continue

        run_id = entry.get("run_id")
        if not run_id and entry.get("triggered_at"):
            # A previous attempt was interrupted between trigger and discovery.
            since = parse_iso(entry["triggered_at"])
            candidates = gh.json(
                "run", "list", "--workflow", WORKFLOW, "--event", "workflow_dispatch",
                "--limit", "20", "--json",
                "databaseId,headBranch,headSha,createdAt,status,conclusion,url")
            run_id = select_run(candidates, since=since, ref=args.ref,
                                sha=sha, kind=kind)
        if not run_id:
            entry["triggered_at"] = now_iso()
            entries[str(index)] = entry
            _write_json(state_path, state)
            run_id = trigger_and_find(
                gh, args.ref, kind=kind, sha=sha,
                trigger_timeout=args.trigger_timeout)
            entry["run_id"] = run_id
            entries[str(index)] = entry
            _write_json(state_path, state)
        print(f"[{index}/{args.runs}] watching run {run_id}")
        data = wait_for_run(gh, run_id, poll_seconds=args.poll_seconds,
                            run_timeout=args.run_timeout)
        data["run_id"] = run_id
        run_sha = data.get("headSha")
        if run_sha:
            state["sha"] = run_sha
        result = collect_run(gh, index, data, flaky)
        entry.update(status="completed", result=result)
        entries[str(index)] = entry
        _write_json(state_path, state)
        runs.append(result)
        print(f"[{index}/{args.runs}] {result['conclusion']} "
              f"({len(result['failed_tests'])} failed tests)")

    if args.dry_run:
        return 0

    runs.sort(key=lambda run: int(run.get("index") or 0))
    summary = summarize(runs, args.runs)
    state["summary"] = summary
    _write_json(state_path, state)
    (out / "gate-full-runs.tsv").write_text(render_tsv(runs), encoding="utf-8")
    (out / "summary.md").write_text(
        render_summary(runs, summary, ref=args.ref, sha=state.get("sha") or sha,
                       runs_requested=args.runs), encoding="utf-8")
    (out / "summary.json").write_text(
        json.dumps({"ref": args.ref, "sha": state.get("sha") or sha,
                    "runs": runs, "summary": summary},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(summary["verdict"])
    print(f"wrote {out / 'gate-full-runs.tsv'} and {out / 'summary.md'}")
    return 0 if summary["gate_pass"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GateError as exc:
        print(f"gate_full_runs: {exc}", file=sys.stderr)
        sys.exit(2)
