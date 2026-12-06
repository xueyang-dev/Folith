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
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.qt_desktop_probe import StubEndpoint  # noqa: E402

CANDIDATES = (
    ROOT / "dist" / "qt-desktop" / "Folith.app" / "Contents" / "MacOS" / "Folith",
    ROOT / "dist" / "qt-windows" / "Folith" / "Folith.exe",
)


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
    # the aggregate --result file is the authoritative evidence.
    help_text = subprocess.run(
        [*prefix, "--help"], cwd=str(ROOT), capture_output=True,
        text=True, encoding="utf-8", errors="replace")
    exposed = "--selftest-rounds" in (help_text.stdout or "")
    print(json.dumps({"discovered": description, "prefix": prefix,
                      "selftest_rounds_flag": exposed}, ensure_ascii=False),
          flush=True)
    if not exposed:
        # A windowed frozen build has no console stdout; executing the entry
        # below and validating --result is the authoritative check.
        print("--help output did not show --selftest-rounds (windowed build?)",
              file=sys.stderr)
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
        completed = subprocess.run(
            command, cwd=str(ROOT), env=env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=5400)
    finally:
        stub.stop()
    print(json.dumps({"command": command, "exit_code": completed.returncode,
                      "stdout_tail": (completed.stdout or "")[-2000:],
                      "stderr_tail": (completed.stderr or "")[-2000:]},
                     ensure_ascii=False), flush=True)
    if not summary_path.is_file():
        print(f"the application did not write {summary_path}", file=sys.stderr)
        return 1
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    verdict = validate_summary(summary, rounds=args.rounds, out=out,
                               require_rss=args.rounds >= 5)
    verdict["discovered"] = description
    (out / "ci-verdict.json").write_text(
        json.dumps(verdict, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if completed.returncode == 0 and verdict["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
