#!/usr/bin/env python3
"""Discover a Folith app entry and run repeated selftest rounds on it.

Shared by ``shared-qt.yml`` (short discovery smoke on both platforms) and by
``release-validation.yml`` (nightly multi-round stress on the frozen package).
Discovery never hardcodes a runner image or a build number: it uses
``--frozen-app`` when supplied, otherwise the packaged candidate the current
checkout produced, otherwise the source entry.  The script prints what it found
and fails when any round fails, so both workflows can use the same exit code.

All data is synthetic, created by ``selftest.build_fixtures`` inside ``--out``;
no user data directory or credential is read.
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

from folith.qt import selftest_rounds  # noqa: E402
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen-app", default=None,
                        help="explicit frozen binary; auto-discovered if omitted")
    parser.add_argument("--rounds", type=int, default=2)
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

    # The entry must actually expose the long-run flag; a stale bundle would
    # otherwise be mistaken for a passing stress run.
    help_text = subprocess.run(
        [*prefix, "--help"], cwd=str(ROOT), capture_output=True,
        text=True, encoding="utf-8", errors="replace")
    exposed = "--selftest-rounds" in (help_text.stdout or "")
    print(json.dumps({"discovered": description, "prefix": prefix,
                      "selftest_rounds_flag": exposed}, ensure_ascii=False),
          flush=True)
    if not exposed:
        print("discovered entry has no --selftest-rounds flag", file=sys.stderr)
        return 2
    if args.discover_only:
        return 0

    data = out / "data"
    data.mkdir(parents=True, exist_ok=True)
    stub = StubEndpoint(out)
    env = dict(
        os.environ,
        FOLITH_QT_SELFTEST_BASE_URL=stub.start(),
        FOLITH_QT_SELFTEST_PROVIDER="自定义中转站",
        FOLITH_QT_SELFTEST_MODEL="stub-model",
        FOLITH_QT_SELFTEST_API_KEY="stub-key",
        FOLITH_DESKTOP_DATA_DIR=str(data),
        FOLITH_DESKTOP_LOG_DIR=str(out / "logs"),
        FOLITH_OUTPUT_DIR=str(data),
        FOLITH_QT_SETTINGS_DIR=str(out / "settings"),
        QT_QPA_PLATFORM="offscreen")
    summary_path = out / "summary.json"
    try:
        summary = selftest_rounds.run_rounds(
            rounds=args.rounds, out_dir=out,
            argv=["--selftest", "--data-dir", str(data),
                  "--selftest-fixture", args.fixture],
            env=env, command_prefix=prefix, report_path=summary_path)
    finally:
        stub.stop()
    summary["discovered"] = description
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
