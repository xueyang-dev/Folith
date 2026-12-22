"""OC-373 / #1062 C2: `folith projects create` on the command registry."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)
    return env


def _run_cli(args: list[str], data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (result.stdout, result.stderr)
    payload = json.loads(lines[0])
    assert payload["schema_version"] == 1
    return payload


def _tree_snapshot(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): (
            "dir" if path.is_dir()
            else hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(root.rglob("*"))
    }


def _create_args(name: str, *, source: str = "English",
                 target: str = "简体中文", extra: list[str] | None = None
                 ) -> list[str]:
    return [
        "projects", "create", "--name", name,
        "--source", source, "--target", target,
        *(extra or []), "--json",
    ]


def test_projects_create_works_in_empty_library_and_returns_stable_uuid(tmp_path):
    data_dir = tmp_path / "empty-data"
    data_dir.mkdir()
    result = _run_cli(
        [*_create_args("新项目", extra=["--data-dir", str(data_dir)])],
        data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    project_id = payload["project_id"]
    assert UUID_RE.match(project_id)
    assert payload["command"] == "projects"
    assert payload["action"] == "create"
    assert payload["created"] is True
    assert payload["preview"] is False and payload["dry_run"] is False
    assert payload["name"] == "新项目"
    assert payload["source_lang"] == "English"
    assert payload["target_lang"] == "简体中文"
    assert payload["count"] == 1
    assert payload["project"]["project_id"] == project_id
    assert payload["projects"][0]["project_id"] == project_id
    record_path = data_dir / "projects" / project_id / "project.json"
    assert record_path.is_file()
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["project_id"] == project_id
    assert record["name"] == "新项目"
    assert record["source_lang"] == "English"
    assert record["target_lang"] == "简体中文"
    assert record["is_system"] is False

    # A second project gets its own stable UUID; listing and showing see both.
    second = _json(_run_cli(
        [*_create_args("第二项目", extra=["--data-dir", str(data_dir)])],
        data_dir))
    assert second["project_id"] != project_id
    assert UUID_RE.match(second["project_id"])
    listed = _json(_run_cli(
        ["projects", "list", "--data-dir", str(data_dir), "--json"], data_dir))
    ids = {row["project_id"] for row in listed["projects"]}
    assert {project_id, second["project_id"]} <= ids
    shown = _json(_run_cli(
        ["projects", "show", project_id, "--data-dir", str(data_dir), "--json"],
        data_dir))
    assert shown["project_id"] == project_id and shown["name"] == "新项目"

    human = _run_cli(
        ["projects", "create", "--name", "人工输出项目",
         "--source", "简体中文", "--target", "English",
         "--data-dir", str(data_dir)], data_dir)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "人工输出项目" in human.stdout
    assert "已创建项目" in human.stdout
    assert re.search(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        human.stdout)


def test_projects_create_duplicate_name_reports_existing_id_without_writing(tmp_path):
    data_dir = tmp_path / "dup-data"
    data_dir.mkdir()
    first = _json(_run_cli(
        [*_create_args("重名项目", extra=["--data-dir", str(data_dir)])],
        data_dir))
    existing_id = first["project_id"]
    before = _tree_snapshot(data_dir)
    duplicate = _run_cli(
        [*_create_args("重名项目", extra=["--data-dir", str(data_dir)])],
        data_dir)
    assert duplicate.returncode == 2
    error_payload = _json(duplicate)
    assert error_payload["command"] == "projects"
    error = error_payload["error"]
    assert error["code"] == "invalid_arguments"
    assert existing_id in error["message"]
    assert existing_id in error["hint"]
    assert existing_id in error["next_command"]
    assert error["details"]["existing_project_id"] == existing_id
    assert error_payload["existing_project_id"] == existing_id
    assert _tree_snapshot(data_dir) == before
    human_dup = _run_cli(
        ["projects", "create", "--name", "重名项目",
         "--source", "English", "--target", "简体中文",
         "--data-dir", str(data_dir)], data_dir)
    assert human_dup.returncode == 2
    assert existing_id in human_dup.stderr


def test_projects_create_preview_flags_do_not_write(tmp_path):
    data_dir = tmp_path / "preview-data"
    data_dir.mkdir()
    # Empty library preview: no projects directory is created either.
    before = _tree_snapshot(data_dir)
    for flag in ("--preview", "--dry-run"):
        preview = _run_cli(
            [*_create_args("仅预览项目", extra=[flag, "--data-dir", str(data_dir)])],
            data_dir)
        assert preview.returncode == 0, (preview.stdout, preview.stderr)
        payload = _json(preview)
        assert payload["action"] == "create"
        assert payload["created"] is False
        assert payload["preview"] is True and payload["dry_run"] is True
        assert payload["name"] == "仅预览项目"
        assert UUID_RE.match(payload["project_id"])
        assert not (data_dir / "projects").exists()
        assert _tree_snapshot(data_dir) == before
    human = _run_cli(
        ["projects", "create", "--name", "仅预览项目",
         "--source", "English", "--target", "简体中文",
         "--preview", "--data-dir", str(data_dir)], data_dir)
    assert human.returncode == 0
    assert "预览" in human.stdout and "未写入" in human.stdout
    assert _tree_snapshot(data_dir) == before


def test_projects_create_rejects_missing_or_invalid_arguments(tmp_path):
    data_dir = tmp_path / "bad-data"
    data_dir.mkdir()
    before = _tree_snapshot(data_dir)
    cases = (
        ["projects", "create", "--json"],
        ["projects", "create", "--name", "缺语言", "--json"],
        ["projects", "create", "--name", "缺目标", "--source", "English", "--json"],
        ["projects", "create", "--name", "缺原文", "--target", "简体中文", "--json"],
        ["projects", "create", "--name", "未分类", "--source", "English",
         "--target", "简体中文", "--json"],
    )
    for args in cases:
        result = _run_cli([*args, "--data-dir", str(data_dir)], data_dir)
        assert result.returncode == 2, (args, result.stdout, result.stderr)
        error = _json(result)["error"]
        assert error["code"] == "invalid_arguments"
    assert _tree_snapshot(data_dir) == before


def test_projects_schema_documents_create_arguments_and_result():
    schema_result = _run_cli(["schema", "projects", "--json"], Path("/tmp"))
    assert schema_result.returncode == 0, schema_result.stderr
    payload = _json(schema_result)
    (entry,) = payload["commands"]
    assert entry["name"] == "projects"
    names = [arg["name"] for arg in entry["arguments"]]
    for expected in ("ACTION", "PROJECT", "--name", "--source", "--target",
                     "--preview", "--dry-run", "--json", "--data-dir"):
        assert expected in names
    props = entry["result_schema"]["properties"]
    assert {"created", "preview", "dry_run"} <= set(props)
