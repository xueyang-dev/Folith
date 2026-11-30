#!/usr/bin/env python3
# Draft probe (F-3): one-line comment only, to exercise macOS Shared Qt. Do not merge.
"""Unified entry point for the 0.8.5 user-visible (UV) measurements.

    venv/bin/python scripts/uv/run_uv.py --uv 1 --base v0.8.4 --head origin/main
    venv/bin/python scripts/uv/run_uv.py --uv 2 --segments 10000 --terms 2000
    venv/bin/python scripts/uv/run_uv.py --uv 5 --chapters 20 --per-chapter 1000

Every run creates two isolated worktrees under the system temporary directory,
one per revision, with separate data / Qt settings / log directories.  The
operator's checkout is never modified.  Results are a JSON payload and a
Markdown table; the frozen app paths can be supplied explicitly so a build is
not repeated for every measurement.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parent
if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))

import report  # noqa: E402
import uv_revisions  # noqa: E402


@dataclass
class Context:
    repo: Path
    base: uv_revisions.Worktree
    head: uv_revisions.Worktree
    python: Path
    temp_root: Path
    out_dir: Path
    runs_dir: Path
    uv: int
    rounds: int = 10
    offscreen: bool = True
    frozen: bool = False
    timeout: float = 600.0
    probe_timeout: float = 1800.0
    worker_timeout: float = 3600.0
    idle_settle: float = 8.0
    idle_window: float = 4.0
    segments: int = 10_000
    terms: int = 2_000
    batch_size: int = 4
    chapters: int = 20
    per_chapter: int = 1_000
    strategy: str = "default"
    review: bool = False
    knowledge: bool = False
    hours: float = 4.0
    sample_seconds: float = 30.0
    idle_seconds: float = 120.0
    extra: dict = field(default_factory=dict)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="0.8.5 user-visible before/after measurement kit")
    parser.add_argument("--uv", type=int, required=True, choices=(1, 2, 3, 4, 5, 6))
    parser.add_argument("--base", default="v0.8.4")
    parser.add_argument("--head", default="origin/main")
    parser.add_argument("--out", default=None,
                        help="output directory (default: a fresh temp directory)")
    parser.add_argument("--python", default=None,
                        help="interpreter that can import PySide6/core")
    parser.add_argument("--no-fetch", action="store_true")
    parser.add_argument("--keep-worktrees", action="store_true")
    parser.add_argument("--rounds", type=int, default=10, help="UV1 alternating rounds")
    parser.add_argument("--native", action="store_true",
                        help="use the native Qt platform instead of offscreen")
    parser.add_argument("--frozen", action="store_true",
                        help="also build/measure frozen apps (UV1)")
    parser.add_argument("--frozen-app-base", default=None)
    parser.add_argument("--frozen-app-head", default=None)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--probe-timeout", type=float, default=1800.0)
    parser.add_argument("--worker-timeout", type=float, default=3600.0)
    parser.add_argument("--idle-settle", type=float, default=8.0)
    parser.add_argument("--idle-window", type=float, default=4.0)
    parser.add_argument("--segments", type=int, default=10_000)
    parser.add_argument("--terms", type=int, default=2_000)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--chapters", type=int, default=20)
    parser.add_argument("--per-chapter", type=int, default=1_000)
    parser.add_argument("--strategy", default="default",
                        choices=("default", "sentence", "paragraph"))
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--knowledge", action="store_true")
    parser.add_argument("--hours", type=float, default=4.0)
    parser.add_argument("--sample-seconds", type=float, default=30.0)
    parser.add_argument("--idle-seconds", type=float, default=120.0)
    return parser


def _frozen_executable(path: str | Path) -> Path:
    candidate = Path(path).expanduser().resolve()
    if candidate.is_dir() and candidate.suffix == ".app":
        return candidate / "Contents" / "MacOS" / "Folith"
    return candidate


def _build_frozen(ctx: Context, rev: uv_revisions.Worktree) -> Path | None:
    if sys.platform == "win32":
        return None
    script = rev.path / "scripts" / "build_qt_desktop.sh"
    if not script.is_file():
        return None
    out = ctx.temp_root / f"build-{rev.label}"
    env = dict(os.environ)
    env.update({
        "FOLITH_BUILD_PYTHON": str(ctx.python),
        "FOLITH_QT_OUT_DIR": str(out / "work"),
        "FOLITH_QT_DIST_DIR": str(out / "dist"),
    })
    log_path = out / "build.log"
    out.mkdir(parents=True, exist_ok=True)
    with log_path.open("wb") as handle:
        completed = subprocess.run([str(script), "--no-ocr"], cwd=str(rev.path),
                                   env=env, stdout=handle,
                                   stderr=subprocess.STDOUT)
    if completed.returncode != 0:
        print(f"warning: frozen build failed for {rev.label} "
              f"(see {log_path})", file=sys.stderr)
        return None
    app = out / "dist" / "Folith.app"
    return _frozen_executable(app) if app.exists() else None


def _context(args: argparse.Namespace, repo: Path,
             temp_root: Path) -> Context:
    out_dir = (Path(args.out).expanduser().resolve() if args.out
               else Path(tempfile.mkdtemp(prefix=f"folith-uv{args.uv}-out-")))
    out_dir.mkdir(parents=True, exist_ok=True)
    runs_dir = temp_root / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    python = (Path(args.python).expanduser().resolve() if args.python
              else uv_revisions.python_for(repo))
    ctx = Context(
        repo=repo, base=None, head=None, python=python,  # type: ignore[arg-type]
        temp_root=temp_root, out_dir=out_dir, runs_dir=runs_dir,
        uv=args.uv, rounds=args.rounds, offscreen=not args.native,
        frozen=bool(args.frozen or args.frozen_app_base or args.frozen_app_head),
        timeout=args.timeout, probe_timeout=args.probe_timeout,
        worker_timeout=args.worker_timeout, idle_settle=args.idle_settle,
        idle_window=args.idle_window, segments=args.segments, terms=args.terms,
        batch_size=args.batch_size, chapters=args.chapters,
        per_chapter=args.per_chapter, strategy=args.strategy,
        review=args.review, knowledge=args.knowledge, hours=args.hours,
        sample_seconds=args.sample_seconds, idle_seconds=args.idle_seconds,
    )
    return ctx


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    repo = uv_revisions.repo_root(KIT_DIR)
    if not args.no_fetch:
        uv_revisions.fetch(repo)
    temp = uv_revisions.TempRoot(keep=args.keep_worktrees)
    ctx = _context(args, repo, temp.path)
    worktrees: list[Path] = []
    started = time.time()
    try:
        base = uv_revisions.create_worktree(repo, args.base, temp.path, "base")
        head = uv_revisions.create_worktree(repo, args.head, temp.path, "head")
        worktrees = [base.path, head.path]
        ctx.base, ctx.head = base, head
        if args.frozen_app_base:
            base.frozen_app = _frozen_executable(args.frozen_app_base)
        elif args.frozen:
            base.frozen_app = _build_frozen(ctx, base)
        if args.frozen_app_head:
            head.frozen_app = _frozen_executable(args.frozen_app_head)
        elif args.frozen:
            head.frozen_app = _build_frozen(ctx, head)

        if args.uv == 1:
            import uv1
            payload = uv1.run(ctx)
        elif args.uv == 2:
            import uv2
            payload = uv2.run(ctx)
        elif args.uv in (3, 6):
            import uv3
            payload = uv3.run(ctx)
        elif args.uv == 4:
            import uv4
            payload = uv4.run(ctx)
        elif args.uv == 5:
            import uv5
            payload = uv5.run(ctx)
        else:  # pragma: no cover - argparse constrains this
            raise SystemExit(f"unsupported UV: {args.uv}")

        payload["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        payload["elapsed_s"] = round(time.time() - started, 1)
        payload["command"] = [sys.executable, *sys.argv]
        payload["repo"] = str(repo)
        json_path, md_path = report.write(ctx.out_dir, payload, ctx)
        print(json.dumps({"ok": bool(payload.get("ok", True)),
                          "uv": args.uv, "json": str(json_path),
                          "markdown": str(md_path),
                          "verdict": payload.get("verdict")},
                         ensure_ascii=False))
        return 0 if payload.get("ok", True) else 1
    finally:
        for path in worktrees:
            uv_revisions.remove_worktree(repo, path)
        temp.cleanup()


if __name__ == "__main__":
    sys.exit(main())
