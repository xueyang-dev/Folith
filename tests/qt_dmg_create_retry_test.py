"""Verify the macOS DMG build retries only hdiutil "Resource busy" failures."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_qt_dmg.sh"
needs_posix = pytest.mark.skipif(
    os.name != "posix" or shutil.which("bash") is None or not Path("/usr/bin/python3").exists(),
    reason="the DMG build script needs POSIX bash and /usr/bin/python3",
)


def _fake_hdiutil() -> str:
    return r"""#!/usr/bin/python3
import json
import os
import sys
from pathlib import Path

state = Path(os.environ["FAKE_HDIUTIL_STATE"])
mode = os.environ["FAKE_HDIUTIL_MODE"]
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "create":
    target = Path(sys.argv[-1])
    args = sys.argv[2:]
    for idx, value in enumerate(args):
        if value == "-srcfolder" and idx + 1 < len(args):
            readme = Path(args[idx + 1]) / "请先阅读.txt"
            if readme.exists():
                state.with_suffix(".readme").write_text(
                    readme.read_text(encoding="utf-8"), encoding="utf-8"
                )
            break
    attempts = int(state.with_suffix(".count").read_text()) if state.with_suffix(".count").exists() else 0
    attempts += 1
    state.with_suffix(".count").write_text(str(attempts))
    existed = "present" if target.exists() else "absent"
    state.with_suffix(".preexisting").open("a").write(existed + "\n")
    target.write_bytes(b"partial")
    if mode == "busy-then-ok" and attempts == 1:
        print("hdiutil: create failed - Resource busy", file=sys.stderr)
        raise SystemExit(1)
    if mode == "always-busy":
        print("hdiutil: create failed - Resource busy", file=sys.stderr)
        raise SystemExit(1)
    if mode == "other-error":
        print("hdiutil: create failed - No space left on device", file=sys.stderr)
        raise SystemExit(1)
    raise SystemExit(0)
if cmd == "verify":
    raise SystemExit(0)
if cmd == "attach":
    mount = None
    args = sys.argv[2:]
    for idx, value in enumerate(args):
        if value == "-mountpoint":
            mount = Path(args[idx + 1])
            break
    assert mount is not None
    plist = mount / "Folith.app" / "Contents" / "Info.plist"
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_text(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" "
        "\"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
        "<plist version=\"1.0\"><dict>"
        "<key>CFBundleIdentifier</key><string>dev.folith.qt</string>"
        "<key>LSMinimumSystemVersion</key><string>15.0</string>"
        "</dict></plist>\n",
        encoding="utf-8",
    )
    raise SystemExit(0)
if cmd == "detach":
    raise SystemExit(0)
raise SystemExit(2)
"""


def _run_build(tmp_path: Path, mode: str, minimum="15.0"):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(SCRIPT, repo / "scripts" / "build_qt_dmg.sh")
    app = repo / "dist" / "qt-desktop" / "Folith.app"
    (app / "Contents").mkdir(parents=True)
    info = repo / "build" / "qt-desktop" / "desktop_build_info.json"
    info.parent.mkdir(parents=True)
    info.write_text(json.dumps({
        "app_version": "1.2.3", "build_id": "test-build",
        "minimum_system_version": minimum, "python_version": "3.11",
        "pyside6_version": "6.11.2", "qt_version": "6.11.2",
        "pyinstaller_version": "6.0",
    }), encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "hdiutil").write_text(_fake_hdiutil(), encoding="utf-8")
    (bin_dir / "ditto").write_text(
        "#!/usr/bin/env bash\nmkdir -p \"$2\"\n", encoding="utf-8")
    (bin_dir / "sleep").write_text(
        "#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> \"$FAKE_SLEEP_STATE\"\n",
        encoding="utf-8")
    (bin_dir / "stat").write_text(
        "#!/usr/bin/env bash\nif [[ \"${1:-}\" == \"-f%z\" ]]; then "
        "wc -c < \"$2\" | tr -d ' '; else exec /usr/bin/stat \"$@\"; fi\n",
        encoding="utf-8")
    (bin_dir / "shasum").write_text(
        "#!/usr/bin/env bash\nprintf '0000000000000000000000000000000000000000000000000000000000000000  %s\\n' \"${3:-}\"\n",
        encoding="utf-8")
    for name in ("hdiutil", "ditto", "sleep", "stat", "shasum"):
        (bin_dir / name).chmod(0o755)
    state = tmp_path / "hdiutil-state"
    sleep_state = tmp_path / "sleep-state"
    env = dict(os.environ)
    env.update({
        "PATH": str(bin_dir) + os.pathsep + env.get("PATH", "/usr/bin:/bin"),
        "TMPDIR": str(tmp_path / "tmp"),
        "FAKE_HDIUTIL_STATE": str(state),
        "FAKE_HDIUTIL_MODE": mode,
        "FAKE_SLEEP_STATE": str(sleep_state),
    })
    (tmp_path / "tmp").mkdir()
    result = subprocess.run(
        ["bash", str(repo / "scripts" / "build_qt_dmg.sh"), "--skip-verify"],
        cwd=repo, env=env, capture_output=True, text=True, timeout=30,
    )
    attempts = int(state.with_suffix(".count").read_text()) if state.with_suffix(".count").exists() else 0
    preexisting = (state.with_suffix(".preexisting").read_text().splitlines()
                   if state.with_suffix(".preexisting").exists() else [])
    sleeps = sleep_state.read_text().splitlines() if sleep_state.exists() else []
    return result, attempts, preexisting, sleeps, repo


@needs_posix
def test_hdiutil_create_retries_after_resource_busy_then_succeeds(tmp_path):
    result, attempts, preexisting, sleeps, repo = _run_build(tmp_path, "busy-then-ok")
    assert result.returncode == 0, result.stderr
    assert attempts == 2
    assert sleeps == ["3"]
    assert preexisting == ["absent", "absent"], "partial target must be removed before retry"
    assert "Resource busy" in result.stderr
    assert (repo / "build" / "qt-desktop" / "dmg_record.json").exists()


@needs_posix
def test_hdiutil_create_gives_up_after_three_resource_busy_attempts(tmp_path):
    result, attempts, preexisting, sleeps, repo = _run_build(tmp_path, "always-busy")
    assert result.returncode != 0
    assert attempts == 3
    assert sleeps == ["3", "3"]
    assert preexisting == ["absent", "absent", "absent"]
    assert result.stderr.count("Resource busy") >= 3
    assert not (repo / "build" / "qt-desktop" / "dmg_record.json").exists()


@needs_posix
def test_hdiutil_create_other_errors_fail_immediately_without_retry(tmp_path):
    result, attempts, preexisting, sleeps, repo = _run_build(tmp_path, "other-error")
    assert result.returncode != 0
    assert attempts == 1
    assert sleeps == []
    assert "No space left on device" in result.stderr
    assert "Resource busy" not in result.stderr
    assert not (repo / "build" / "qt-desktop" / "dmg_record.json").exists()


@needs_posix
def test_dmg_readme_matches_release_install_instructions(tmp_path):
    result, attempts, _preexisting, _sleeps, _repo = _run_build(tmp_path, "ok")
    assert result.returncode == 0, result.stderr
    assert attempts == 1
    readme_path = tmp_path / "hdiutil-state.readme"
    assert readme_path.exists()
    text = readme_path.read_text(encoding="utf-8")
    assert "Private Beta" not in text
    assert "受邀" not in text
    assert "右键点 Folith" not in text
    assert "系统设置 › 隐私与安全性 › 仍要打开" in text
    assert "不要全局关闭" in text
    assert "Gatekeeper" in text
    assert "macOS 15.8.2" in text
    assert "Apple 芯片" in text


@needs_posix
def test_dmg_readme_discloses_newer_native_minimum(tmp_path):
    result, *_ = _run_build(tmp_path, "ok", minimum="27.0.0")
    assert result.returncode == 0, result.stderr
    text = (tmp_path / "hdiutil-state.readme").read_text(encoding="utf-8")
    assert "macOS 27.0.0" in text
    assert "macOS 15.8.2" not in text


@needs_posix
def test_dmg_empty_minimum_uses_support_floor(tmp_path):
    result, *_ = _run_build(tmp_path, "ok", minimum="")
    assert result.returncode == 0, result.stderr
    assert "macOS 15.8.2" in (tmp_path / "hdiutil-state.readme").read_text(encoding="utf-8")
