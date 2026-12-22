"""Core-only installation: PySide6 is optional (`folith[gui]`), CLI still runs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_BLOCK_PYSIDE = r"""
import builtins, sys
real_import = builtins.__import__
def blocked(name, *args, **kwargs):
    if name == "PySide6" or name.startswith("PySide6."):
        raise ImportError("PySide6 is deliberately unavailable")
    return real_import(name, *args, **kwargs)
builtins.__import__ = blocked
from folith.qt.app import main
code = main(sys.argv[1:])
assert "PySide6" not in sys.modules
raise SystemExit(code)
"""

_HELP_WITHOUT_PYSIDE = r"""
import builtins, sys
real_import = builtins.__import__
def blocked(name, *args, **kwargs):
    if name == "PySide6" or name.startswith("PySide6."):
        raise ImportError("PySide6 is deliberately unavailable")
    return real_import(name, *args, **kwargs)
builtins.__import__ = blocked
from folith.qt.app import main
try:
    code = main(sys.argv[1:])
except SystemExit as exc:
    code = exc.code
raise SystemExit(0 if code is None else code)
"""


def _env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    env["TMPDIR"] = str(tmp_path)
    env["FOLITH_DESKTOP_DATA_DIR"] = str(tmp_path / "fresh-data")
    env["FOLITH_DESKTOP_LOG_DIR"] = str(tmp_path / "fresh-logs")
    env["FOLITH_OUTPUT_DIR"] = str(tmp_path / "fresh-output")
    return env


def _run_app(args: list[str], tmp_path: Path, script: str = _BLOCK_PYSIDE):
    return subprocess.run(
        [sys.executable, "-c", script, *args], cwd=str(ROOT), env=_env(tmp_path),
        capture_output=True, text=True, encoding="utf-8", check=False)


def _single_json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (lines, result.stderr)
    return json.loads(lines[0])


def test_core_dependencies_omit_pyside_and_gui_extra_carries_it():
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    active = [line.strip() for line in requirements.splitlines()
              if line.strip() and not line.lstrip().startswith("#")]
    assert not any("pyside" in line.lower() for line in active), active
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'gui = ["PySide6>=6.11"]' in pyproject
    assert 'folith = "folith.qt.app:main"' in pyproject
    assert 'foliothread = "folith.qt.app:main"' in pyproject


def test_desktop_packaging_keeps_its_explicit_pyside6_install():
    workflow = (ROOT / ".github" / "workflows" / "release-validation.yml").read_text(
        encoding="utf-8")
    assert "requirements-desktop-build.txt" in workflow
    assert "PySide6==6.11.2" in workflow
    build = (ROOT / "requirements-desktop-build.txt").read_text(encoding="utf-8")
    assert "pyinstaller==" in build


def test_schema_doctor_and_bench_succeed_without_pyside6(tmp_path):
    for args, command in (
        (["schema", "--json"], "schema"),
        (["doctor", "--json"], "doctor"),
        (["bench", "--suite", "smoke", "--json"], "bench"),
    ):
        result = _run_app(args, tmp_path)
        assert result.returncode == 0, (args, result.stdout, result.stderr)
        payload = _single_json(result)
        assert payload["command"] == command
        assert payload["schema_version"] == 1
    # The clean environment must not have created a default data directory just
    # to run the read-only diagnostics; doctor reports it as unavailable.
    assert not (tmp_path / "fresh-data").exists()
    assert not (tmp_path / "fresh-logs").exists()
    assert not (tmp_path / "fresh-output").exists()


def test_desktop_without_pyside_prints_gui_extra_hint_without_traceback(tmp_path):
    for args in (["--smoke"], []):
        extra = ["--data-dir", str(tmp_path / "desktop-data"),
                 "--log-dir", str(tmp_path / "desktop-logs")]
        result = _run_app([*args, *extra], tmp_path)
        assert result.returncode != 0, (args, result.stdout, result.stderr)
        assert "folith[gui]" in result.stderr
        assert "pip install" in result.stderr
        assert "PySide6" in result.stderr
        assert "Traceback" not in result.stderr


def test_help_still_works_without_pyside6(tmp_path):
    result = _run_app(["--help"], tmp_path, script=_HELP_WITHOUT_PYSIDE)
    assert result.returncode == 0, result.stderr
    assert "usage: folith" in result.stdout
    assert "folith-qt" not in result.stdout
    assert "connections" in result.stdout and "schema" in result.stdout
    assert "init" in result.stdout
    assert "--version" in result.stdout
    version = _run_app(["--version"], tmp_path, script=_HELP_WITHOUT_PYSIDE)
    assert version.returncode == 0, version.stderr
    assert version.stdout.strip().startswith("folith ")
    assert "PySide6" not in version.stderr


def test_core_wheel_ships_the_offline_bench_modules_and_sample():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "namespaces = true" in pyproject
    assert '"benchmark.small_sample*"' in pyproject
    assert '"eval.metrics*"' in pyproject
    assert ('"benchmark.small_sample" = ["sample.json", '
            '"entity_consistency_sample.json"]') in pyproject
    assert (ROOT / "benchmark" / "small_sample" / "sample.json").is_file()
    assert (ROOT / "benchmark" / "small_sample" /
            "entity_consistency_sample.json").is_file()
    assert (ROOT / "eval" / "metrics" / "offline_bench.py").is_file()


def test_clean_env_ci_job_installs_core_without_qt_and_runs_cli():
    workflow = (ROOT / ".github" / "workflows" / "pr-checks.yml").read_text(
        encoding="utf-8")
    job = workflow.split("  cli-core:", 1)[1].split("\n  linux:", 1)[0]
    assert 'python -m venv "$RUNNER_TEMP/folith-core"' in job
    assert '"$RUNNER_TEMP/folith-core/bin/python" -m pip install .' in job
    assert "PySide6 must not be installed" in job
    assert "PySide6==" not in job and "pip install PySide6" not in job
    assert 'export PATH="$RUNNER_TEMP/folith-core/bin:$PATH"' in job
    assert "folith schema --json" in job
    assert "folith doctor --json" in job
    assert "folith bench --suite smoke --json" in job
    assert "cli-core" in workflow.split("  gate:", 1)[1].split("needs:", 1)[1].splitlines()[0]
