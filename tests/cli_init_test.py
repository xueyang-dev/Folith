"""OC-239: explicit ``folith init`` for CLI-only installs and directory semantics."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import core  # noqa: E402
from cli_contract_test import _assert_matches_schema  # noqa: E402
from folith.cli.schema import COMMANDS  # noqa: E402
from folith.storage import job_repository  # noqa: E402

FIXED_STAMP = "2026-12-18T00:00:00+00:00"


def _clean_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    for name in ("FOLITH_DESKTOP_DATA_DIR", "FOLITH_OUTPUT_DIR", "FOLITH_DESKTOP_LOG_DIR",
                 "XDG_DATA_HOME", "LOCALAPPDATA", "APPDATA"):
        env.pop(name, None)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    return env


def _run(args: list[str], env: dict[str, str], *, script: str | None = None
         ) -> subprocess.CompletedProcess[str]:
    command = ([sys.executable, "-m", "folith.cli", *args] if script is None
               else [sys.executable, "-c", script, *args])
    return subprocess.run(
        command, cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


def _tree_hash(root: Path) -> dict[str, str]:
    return {path.relative_to(root).as_posix(): (
        "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(root.rglob("*"))}


def _assert_init_schema(payload: dict) -> None:
    _assert_matches_schema(payload, COMMANDS["init"]["result_schema"], path="$.init")


def _default_data_dir_hint(env: dict[str, str]) -> Path:
    doctor = _run(["doctor", "--json"], env)
    assert doctor.returncode == 0, (doctor.stdout, doctor.stderr)
    payload = _json(doctor)
    assert payload["checks"]["data_dir"]["ok"] is False
    return Path(payload["data_dir"])


def test_init_creates_default_dir_without_qt_and_preserves_existing_state(tmp_path):
    home = tmp_path / "空白 home 用户"
    env = _clean_env(home)
    default_dir = _default_data_dir_hint(env)
    assert not default_dir.exists(), "doctor must stay read-only and not create it"

    script = r"""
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
    first = _run(["init", "--json", "--events", "jsonl"], env, script=script)
    assert first.returncode == 0, (first.stdout, first.stderr)
    payload = _json(first)
    _assert_init_schema(payload)
    assert payload["command"] == "init" and payload["created"] is True
    assert payload["data_dir"] == str(default_dir)
    assert default_dir.is_dir()
    events = [json.loads(line) for line in first.stderr.splitlines() if line.strip()]
    assert [event["type"] for event in events] == ["started", "finished"]

    added = _run(
        ["connections", "add", "--name", "本地 模拟", "--provider", "Local Gateway",
         "--model", "demo", "--base-url", "http://127.0.0.1:9/v1", "--json"], env)
    assert added.returncode == 0, (added.stdout, added.stderr)
    assert _json(added)["connections"][0]["name"] == "本地 模拟"

    old_output = core.OUTPUT_DIR
    core.OUTPUT_DIR = default_dir
    try:
        state = core.new_job_state("已有 书.pdf")
        state.update({
            "target_lang": "English", "report_enabled": False,
            "created_at": FIXED_STAMP, "updated_at": FIXED_STAMP,
            "paras": ["Hello world."], "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        })
        job_repository.save_job_state_atomic("existing-job", state, output_dir=default_dir)
    finally:
        core.OUTPUT_DIR = old_output
    before = _tree_hash(default_dir)

    second = _run(["init", "--json"], env)
    assert second.returncode == 0, (second.stdout, second.stderr)
    again = _json(second)
    _assert_init_schema(again)
    assert again["created"] is False and again["data_dir"] == str(default_dir)
    assert _tree_hash(default_dir) == before
    listed = _run(["connections", "--json"], env)
    assert listed.returncode == 0, (listed.stdout, listed.stderr)
    assert [row["name"] for row in _json(listed)["connections"]] == ["本地 模拟"]
    jobs = _run(["jobs", "--json"], env)
    assert jobs.returncode == 0, (jobs.stdout, jobs.stderr)
    assert [row["job_id"] for row in _json(jobs)["jobs"]] == ["existing-job"]


def test_init_explicit_chinese_space_path_is_exact_and_idempotent(tmp_path):
    home = tmp_path / "另一个 home 用户"
    env = _clean_env(home)
    default_dir = _default_data_dir_hint(env)
    explicit = tmp_path / "显式 目录" / "数据 库"
    first = _run(["init", "--data-dir", str(explicit), "--json"], env)
    assert first.returncode == 0, (first.stdout, first.stderr)
    payload = _json(first)
    _assert_init_schema(payload)
    assert payload["created"] is True and payload["data_dir"] == str(explicit.resolve())
    assert explicit.is_dir() and not default_dir.exists()
    marker = explicit / "保留 文件.txt"
    marker.write_text("keep me", encoding="utf-8")
    before = _tree_hash(explicit)

    second = _run(["init", "--data-dir", str(explicit)], env)
    assert second.returncode == 0, (second.stdout, second.stderr)
    assert "数据目录：" in second.stdout and "未改动任何文件" in second.stdout
    assert _tree_hash(explicit) == before and marker.read_text(encoding="utf-8") == "keep me"
    assert not default_dir.exists()


def test_init_bad_explicit_dir_never_falls_back_and_hints_repair(tmp_path):
    home = tmp_path / "错误目录 home"
    env = _clean_env(home)
    default_dir = _default_data_dir_hint(env)
    occupied = tmp_path / "占用 文件"
    occupied.write_text("plain file", encoding="utf-8")
    for bad in (occupied, occupied / "子目录"):
        result = _run(["init", "--data-dir", str(bad), "--json"], env)
        assert result.returncode == 2, (bad, result.stdout, result.stderr)
        payload = _json(result)
        assert payload["error"]["code"] == "data_dir_unusable"
        assert "folith init" in payload["error"]["hint"]
        assert "不会" in payload["error"]["hint"]
        assert payload["error"]["next_command"].startswith("folith init")
        assert not default_dir.exists(), "explicit bad dir must not fall back to default"
    assert occupied.read_text(encoding="utf-8") == "plain file"

    missing = tmp_path / "显式 缺失"
    added = _run(
        ["connections", "add", "--name", "x", "--provider", "Local Gateway",
         "--model", "m", "--base-url", "http://127.0.0.1:9/v1",
         "--data-dir", str(missing), "--json"], env)
    assert added.returncode == 2, (added.stdout, added.stderr)
    error = _json(added)["error"]
    assert error["code"] == "data_dir_unusable"
    assert "folith init" in error["hint"] and "不会" in error["hint"]
    assert not missing.exists() and not default_dir.exists()


def test_first_connections_add_initializes_only_default_data_dir(tmp_path):
    home = tmp_path / "自动 初始化 home 用户"
    env = _clean_env(home)
    default_dir = _default_data_dir_hint(env)
    added = _run(
        ["connections", "add", "--name", "local", "--provider", "Local Gateway",
         "--model", "demo", "--base-url", "http://127.0.0.1:9/v1", "--json"], env)
    assert added.returncode == 0, (added.stdout, added.stderr)
    payload = _json(added)
    assert payload["data_dir"] == str(default_dir) and default_dir.is_dir()
    assert (default_dir / "provider_config.json").is_file()
    before = _tree_hash(default_dir)
    reinit = _run(["init", "--json"], env)
    assert reinit.returncode == 0 and _json(reinit)["created"] is False
    assert _tree_hash(default_dir) == before
