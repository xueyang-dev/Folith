"""OC-373 / #1062 C2: `folith projects create` on the command registry."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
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


def _run_cli(args: list[str], data_dir: Path,
             extra_env: dict[str, str] | None = None
             ) -> subprocess.CompletedProcess[str]:
    env = _env(data_dir)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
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
    assert payload["dry_run"] is False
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
    assert error["code"] == "project_exists"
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
    preview = _run_cli(
        [*_create_args("仅预览项目", extra=["--dry-run", "--data-dir", str(data_dir)])],
        data_dir)
    assert preview.returncode == 0, (preview.stdout, preview.stderr)
    payload = _json(preview)
    assert payload["action"] == "create"
    assert payload["created"] is False
    assert payload["dry_run"] is True
    assert payload["name"] == "仅预览项目"
    assert payload["project_id"] is None
    assert payload["project"]["project_id"] is None
    assert payload["projects"][0]["project_id"] is None
    assert not (data_dir / "projects").exists()
    assert _tree_snapshot(data_dir) == before
    # --preview was removed; it must not be silently accepted.
    old_flag = _run_cli(
        [*_create_args("旧参数项目", extra=["--preview", "--data-dir", str(data_dir)])],
        data_dir)
    assert old_flag.returncode == 2
    assert _tree_snapshot(data_dir) == before
    human = _run_cli(
        ["projects", "create", "--name", "仅预览项目",
         "--source", "English", "--target", "简体中文",
         "--dry-run", "--data-dir", str(data_dir)], data_dir)
    assert human.returncode == 0
    assert "预览" in human.stdout and "未写入" in human.stdout
    assert _tree_snapshot(data_dir) == before


def test_projects_create_rejects_missing_or_invalid_arguments(tmp_path):
    data_dir = tmp_path / "bad-data"
    data_dir.mkdir()
    before = _tree_snapshot(data_dir)
    for args in (
        ["projects", "create", "--json"],
        ["projects", "create", "--name", "缺语言", "--json"],
        ["projects", "create", "--name", "缺目标", "--source", "English", "--json"],
        ["projects", "create", "--name", "缺原文", "--target", "简体中文", "--json"],
        ["projects", "create", "--name", "未分类", "--source", "English",
         "--target", "简体中文", "--json"],
    ):
        result = _run_cli([*args, "--data-dir", str(data_dir)], data_dir)
        assert result.returncode == 2, (args, result.stdout, result.stderr)
        error = _json(result)["error"]
        assert error["code"] == "invalid_arguments"
    assert _tree_snapshot(data_dir) == before


def test_projects_create_normalizes_languages_and_rejects_unknown_or_same(tmp_path):
    data_dir = tmp_path / "lang-data"
    data_dir.mkdir()
    created = _json(_run_cli(
        [*_create_args("语言规范化", source="en", target="zh-CN",
                       extra=["--data-dir", str(data_dir)])], data_dir))
    assert created["source_lang"] == "English"
    assert created["target_lang"] == "简体中文"
    record = json.loads(
        (data_dir / "projects" / created["project_id"] / "project.json")
        .read_text(encoding="utf-8"))
    assert record["source_lang"] == "English"
    assert record["target_lang"] == "简体中文"
    before = _tree_snapshot(data_dir)
    for source, target in (("klingon", "简体中文"), ("English", "???")):
        result = _run_cli(
            [*_create_args("坏语言", source=source, target=target,
                           extra=["--data-dir", str(data_dir)])], data_dir)
        assert result.returncode == 2
        error = _json(result)["error"]
        assert error["code"] == "invalid_arguments"
        assert "可用写法" in error["message"]
        assert "English" in error["message"] and "简体中文" in error["message"]
    same = _run_cli(
        [*_create_args("同语言", source="en", target="English",
                       extra=["--data-dir", str(data_dir)])], data_dir)
    assert same.returncode == 2
    same_error = _json(same)["error"]
    assert same_error["code"] == "invalid_arguments"
    assert "相同" in same_error["message"]
    assert _tree_snapshot(data_dir) == before


def test_project_list_and_show_reject_create_only_arguments(tmp_path):
    data_dir = tmp_path / "reject-data"
    data_dir.mkdir()
    created = _json(_run_cli(
        [*_create_args("已有项目", extra=["--data-dir", str(data_dir)])], data_dir))
    before = _tree_snapshot(data_dir)
    for args in (
        ["projects", "list", "--name", "X"],
        ["projects", "list", "--source", "English"],
        ["projects", "list", "--target", "简体中文"],
        ["projects", "list", "--dry-run"],
        ["projects", "show", created["project_id"], "--name", "X"],
        ["projects", "show", created["project_id"], "--dry-run"],
    ):
        result = _run_cli([*args, "--data-dir", str(data_dir), "--json"], data_dir)
        assert result.returncode == 2, (args, result.stdout, result.stderr)
        error = _json(result)["error"]
        assert error["code"] == "invalid_arguments"
        assert "不接受创建参数" in error["message"]
    assert _tree_snapshot(data_dir) == before


def test_projects_schema_documents_create_arguments_and_result():
    schema_result = _run_cli(["schema", "projects", "--json"], Path("/tmp"))
    assert schema_result.returncode == 0, schema_result.stderr
    payload = _json(schema_result)
    (entry,) = payload["commands"]
    assert entry["name"] == "projects"
    names = [arg["name"] for arg in entry["arguments"]]
    for expected in ("ACTION", "PROJECT", "--name", "--source", "--target",
                     "--dry-run", "--json", "--data-dir"):
        assert expected in names
    assert "--preview" not in names
    props = entry["result_schema"]["properties"]
    assert {"created", "dry_run"} <= set(props)
    assert "preview" not in props
    assert "null" in props["project_id"]["type"]
    assert "null" in props["project"]["properties"]["project_id"]["type"]


def test_four_processes_creating_same_project_name_create_exactly_one(tmp_path):
    data_dir = tmp_path / "race-data"
    data_dir.mkdir()
    go = tmp_path / "go"
    ready = [tmp_path / f"ready-{index}" for index in range(4)]
    worker = r"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import core
data_dir = Path(sys.argv[2])
core.OUTPUT_DIR = data_dir
Path(sys.argv[3]).write_text("ready", encoding="utf-8")
while not Path(sys.argv[4]).exists():
    time.sleep(0.002)
try:
    project = core.create_project("并发同名项目", source_lang="English",
                                  target_lang="简体中文")
    print(json.dumps({"ok": True, "project_id": project["project_id"]}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
"""
    env = _env(data_dir)
    env["FOLITH_OUTPUT_DIR"] = str(data_dir)
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", worker, str(ROOT), str(data_dir),
             str(ready[index]), str(go)],
            cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8")
        for index in range(4)
    ]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not all(item.exists() for item in ready):
        time.sleep(0.01)
    assert all(item.exists() for item in ready), "worker processes did not start"
    go.write_text("go", encoding="utf-8")
    results = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=60)
        assert process.returncode == 0, (stdout, stderr)
        results.append(json.loads(stdout.strip().splitlines()[-1]))
    winners = [item for item in results if item["ok"]]
    losers = [item for item in results if not item["ok"]]
    assert len(winners) == 1, results
    assert len(losers) == 3, results
    assert all("已存在同名项目" in item["error"] for item in losers)
    projects = sorted(
        path for path in (data_dir / "projects").iterdir()
        if path.is_dir() and path.name != ".locks")
    assert [path.name for path in projects] == [winners[0]["project_id"]]


def test_projects_create_failure_uses_create_specific_hint(tmp_path, monkeypatch,
                                                           capsys):
    from folith.application import cli_projects
    from folith.cli import project_admin

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(cli_projects, "create_project_view", boom)
    ns = argparse.Namespace(
        command="projects", action="create", data_dir=str(tmp_path),
        name="失败项目", source="English", target="简体中文",
        dry_run=False, json=True)
    code = project_admin.dispatch(ns, True, None)
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    error = payload["error"]
    assert error["code"] == "internal_error"
    assert "创建项目失败" in error["hint"]
    assert "读取失败" not in error["hint"]


def test_projects_create_lock_timeout_is_retriable_lock_timeout(tmp_path):
    import threading

    from folith import project as project_model
    from folith import store_lock

    data_dir = tmp_path / "locked-data"
    data_dir.mkdir()
    lock_path = store_lock.project_lock_path(
        project_model.projects_root(data_dir.resolve()), "create")
    held = threading.Event()
    release = threading.Event()

    def hold_lock():
        with store_lock.mutation_lock(lock_path, timeout=5.0):
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert held.wait(5)
    try:
        result = _run_cli(
            [*_create_args("等锁项目", extra=["--data-dir", str(data_dir)])],
            data_dir,
            extra_env={
                "FOLIOTHREAD_STATE_LOCK_TIMEOUT": "0.05",
                "FOLITH_OUTPUT_DIR": str(data_dir),
            })
    finally:
        release.set()
        holder.join(10)
    assert result.returncode == 1, (result.stdout, result.stderr)
    payload = _json(result)
    error = payload["error"]
    assert payload["command"] == "projects"
    assert error["code"] == "lock_timeout"
    assert "稍后" in error["hint"]
    assert "检查数据目录" not in error["hint"]
    projects_root = data_dir / "projects"
    assert not projects_root.exists() or not [
        path for path in projects_root.iterdir()
        if path.is_dir() and path.name != ".locks"]
