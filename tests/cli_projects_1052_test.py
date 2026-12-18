"""#1052: CLI project selectors reject invalid IDs and expose real ownership."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import project as project_model  # noqa: E402
from folith.application.commands import import_document  # noqa: E402
from folith.storage import job_repository  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old


@contextmanager
def _core_root(data_dir: Path):
    old = core.OUTPUT_DIR
    core.OUTPUT_DIR = data_dir
    try:
        yield
    finally:
        core.OUTPUT_DIR = old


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
        [sys.executable, "-m", "folith.cli", *args, "--data-dir", str(data_dir)],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


_RUN_STUB = r'''
import sys
import core
import folith.application.cli_run as cli_run
from folith.cli import main

def fake_start(job_id, values, **kwargs):
    state = core.load_job_state(job_id) or core.new_job_state(
        kwargs.get("filename") or "book.txt")
    state.update({
        "p1_done": True, "p2_done": True, "report_enabled": False,
        "enable_annotate": False,
        "target_lang": state.get("target_lang") or "English",
        "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        "pipeline_config": {
            "target_lang": "English", "auto_term": True, "enable_review": False,
            "strict_terminology_governance": False, "use_tm": True,
            "enable_understanding": True, "translation_concurrency": 4,
            "batch_size": 4, "max_batch_chars": 2400,
            "segmentation_mode": "sentence", "knowledge_feedback": True,
        },
    })
    core.save_job_state(job_id, state)
    try:
        (core.job_dir(job_id) / "runtime_state.json").unlink()
    except OSError:
        pass
    return True

def fake_resume(job_id, values):
    return fake_start(job_id, values)

cli_run.start_job = fake_start
cli_run.resume_job_command = fake_resume
sys.exit(main(sys.argv[1:]))
'''


def _run_cli_stub(args: list[str], data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _RUN_STUB, *args, "--data-dir", str(data_dir)],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    return json.loads(result.stdout)


def _tree_snapshot(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): (
            "dir" if path.is_dir()
            else hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(root.rglob("*"))
    }


def _write_provider(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "OpenAI", "model": "gpt-5", "api_key": "test-key-1052",
        "base_url": "http://127.0.0.1:9/v1",
    }), encoding="utf-8")


def _seed_job(data_dir: Path, job_id: str, project_id, filename: str = "book.txt"):
    with _core_root(data_dir):
        state = core.new_job_state(filename)
        state.update({
            "project_id": project_id,
            "target_lang": "English",
            "report_enabled": False,
            "p1_done": True,
            "p2_done": True,
            "paras": ["Hello world."],
            "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        })
        job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
        return job_id


def _create_project(data_dir: Path, name: str, **kwargs):
    with _core_root(data_dir):
        return core.create_project(name, **kwargs)


def test_projects_list_show_expose_real_ids_names_and_job_ownership(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    project_a = _create_project(data_dir, "项目 甲", description="甲项目")
    project_b = _create_project(data_dir, "项目 乙")
    p_a, p_b = project_a["project_id"], project_b["project_id"]
    system_id = core.system_project_id()
    _seed_job(data_dir, "job-a", p_a)
    _seed_job(data_dir, "job-b", p_b)
    _seed_job(data_dir, "job-system", None)
    before = _tree_snapshot(data_dir)

    listed = _run_cli(["projects", "list", "--json"], data_dir)
    assert listed.returncode == 0, (listed.stdout, listed.stderr)
    payload = _json(listed)
    assert payload["schema_version"] == 1
    assert payload["command"] == "projects" and payload["action"] == "list"
    assert payload["count"] == 3
    rows = {row["project_id"]: row for row in payload["projects"]}
    assert set(rows) == {system_id, p_a, p_b}
    assert rows[p_a]["name"] == "项目 甲"
    assert rows[p_a]["description"] == "甲项目"
    assert rows[p_a]["is_system"] is False and rows[p_a]["archived"] is False
    assert rows[p_a]["job_count"] == 1 and rows[p_a]["job_ids"] == ["job-a"]
    assert rows[p_a]["jobs"][0]["job_id"] == "job-a"
    assert rows[p_b]["job_count"] == 1 and rows[p_b]["job_ids"] == ["job-b"]
    assert rows[system_id]["is_system"] is True
    assert rows[system_id]["name"] == core.SYSTEM_PROJECT_NAME
    assert rows[system_id]["job_ids"] == ["job-system"]

    shown = _run_cli(["projects", "show", p_a, "--json"], data_dir)
    assert shown.returncode == 0, (shown.stdout, shown.stderr)
    detail = _json(shown)
    assert detail["action"] == "show" and detail["count"] == 1
    assert detail["project_id"] == p_a and detail["name"] == "项目 甲"
    assert detail["project"]["project_id"] == p_a
    assert detail["projects"][0]["project_id"] == p_a
    assert detail["job_ids"] == ["job-a"]
    assert detail["jobs"][0]["project_id"] == p_a

    sys_shown = _run_cli(["projects", "show", system_id, "--json"], data_dir)
    assert sys_shown.returncode == 0, (sys_shown.stdout, sys_shown.stderr)
    sys_detail = _json(sys_shown)
    assert sys_detail["project_id"] == system_id
    assert sys_detail["is_system"] is True
    assert sys_detail["job_ids"] == ["job-system"]

    human = _run_cli(["projects", "list"], data_dir)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert p_a in human.stdout and "项目 甲" in human.stdout
    assert p_b in human.stdout and "项目 乙" in human.stdout
    human_show = _run_cli(["projects", "show", p_a], data_dir)
    assert human_show.returncode == 0, (human_show.stdout, human_show.stderr)
    assert p_a in human_show.stdout and "job-a" in human_show.stdout

    missing = _run_cli(["projects", "show", "missing-project-id", "--json"], data_dir)
    assert missing.returncode == 2
    error = _json(missing)["error"]
    assert error["code"] == "project_not_found"
    assert error["hint"] and "projects list" in error["next_command"]

    # List and show are pure reads: no system project file, job summary or
    # project timestamp is written by the queries themselves.
    assert _tree_snapshot(data_dir) == before


def test_run_rejects_missing_and_deleted_projects_before_reuse_or_writes(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    with _core_root(data_dir):
        existing_job = core.resolve_task_id(
            book.read_bytes(), project_id=None, target_lang="English")
    _seed_job(data_dir, existing_job, None, filename=book.name)
    dead = _create_project(data_dir, "已删项目")
    dead_id = dead["project_id"]
    with _core_root(data_dir):
        core.delete_project(dead_id, confirm_name="已删项目")
    before = _tree_snapshot(data_dir)

    for project_arg, extra in (
        ("missing-project-id", ["--dry-run"]),
        ("missing-project-id", []),
        (dead_id, ["--dry-run"]),
        (dead_id, []),
    ):
        result = _run_cli(
            ["run", str(book), "--target", "English", "--project", project_arg,
             *extra, "--json"], data_dir)
        assert result.returncode == 2, (project_arg, extra, result.stdout, result.stderr)
        error = _json(result)["error"]
        assert error["code"] == "project_not_found"
        assert error["hint"] and "projects list" in error["next_command"]
        assert _tree_snapshot(data_dir) == before
        with _core_root(data_dir):
            state = core.load_job_state(existing_job)
            assert state["project_id"] is None, "invalid selector must not rewrite ownership"

    # Omitting --project or naming the real system workspace keeps the
    # historical unclassified semantics and can resolve the existing job.
    system_results = []
    for project_args in ([], ["--project", core.system_project_id()],
                         ["--project", "default"]):
        result = _run_cli(
            ["run", str(book), "--target", "English", *project_args,
             "--dry-run", "--json"], data_dir)
        assert result.returncode == 0, (project_args, result.stdout, result.stderr)
        payload = _json(result)
        assert payload["plan"]["project_id"] is None
        assert payload["job_id"] == existing_job
        system_results.append(payload["job_id"])
    assert len(set(system_results)) == 1
    assert _tree_snapshot(data_dir) == before


def test_same_source_in_two_projects_has_distinct_identity_and_ownership(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    p1 = _create_project(data_dir, "项目一")
    p2 = _create_project(data_dir, "项目二")
    id1, id2 = p1["project_id"], p2["project_id"]
    with _core_root(data_dir):
        core.set_project_term(id1, "device", "设备")
        core.set_project_term(id2, "device", "装置")
    before = _tree_snapshot(data_dir)

    dry_ids = {}
    for project_id in (id1, id2):
        result = _run_cli(
            ["run", str(book), "--target", "English", "--project", project_id,
             "--dry-run", "--json"], data_dir)
        assert result.returncode == 0, (result.stdout, result.stderr)
        payload = _json(result)
        assert payload["plan"]["project_id"] == project_id
        dry_ids[project_id] = payload["job_id"]
    assert dry_ids[id1] != dry_ids[id2]
    assert _tree_snapshot(data_dir) == before

    # The import path used by run stores each project ID on its own task.
    imported = {}
    with _core_root(data_dir):
        for project_id in (id1, id2):
            result = import_document(
                book.name, book.read_bytes(), {"target_lang": "English"},
                project_id=project_id, source_path=str(book))
            imported[project_id] = result.job_id
            state = core.load_job_state(result.job_id)
            assert state["project_id"] == project_id
            assert core.project_for_job(result.job_id)["project_id"] == project_id
            assert core.resolved_project_id(state) == project_id
    assert imported[id1] != imported[id2]

    # Mark both tasks complete without any model request, then compare the CLI
    # show, jobs --project and projects view against the same stored ownership.
    for project_id, job_id in imported.items():
        with _core_root(data_dir):
            state = core.load_job_state(job_id)
            state.update({
                "p1_done": True, "p2_done": True, "report_enabled": False,
                "paras": ["Hello world."],
                "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
            })
            job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    for project_id, job_id in imported.items():
        shown = _run_cli(["show", job_id, "--json"], data_dir)
        assert shown.returncode == 0, (shown.stdout, shown.stderr)
        shown_payload = _json(shown)
        assert shown_payload["summary"]["project_id"] == project_id
        jobs = _run_cli(["jobs", "--project", project_id, "--json"], data_dir)
        assert jobs.returncode == 0, (jobs.stdout, jobs.stderr)
        rows = _json(jobs)["jobs"]
        assert [row["job_id"] for row in rows] == [job_id]
        project = _run_cli(["projects", "show", project_id, "--json"], data_dir)
        assert project.returncode == 0, (project.stdout, project.stderr)
        assert _json(project)["job_ids"] == [job_id]

    # Each project returned its own glossary target; nothing leaked across.
    with _core_root(data_dir):
        assert core.load_project(id1)["glossary"][0]["target"] == "设备"
        assert core.load_project(id2)["glossary"][0]["target"] == "装置"
        assert core.project_injection(id1, target_lang="English")["glossary"][0]["target"] == "设备"
        assert core.project_injection(id2, target_lang="English")["glossary"][0]["target"] == "装置"
    assert project_model.is_system_project_id(core.system_project_id())


def test_two_projects_same_source_run_separately_with_consistent_views(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    p1 = _create_project(data_dir, "运行项目一")
    p2 = _create_project(data_dir, "运行项目二")
    id1, id2 = p1["project_id"], p2["project_id"]

    jobs = {}
    for project_id in (id1, id2):
        result = _run_cli_stub(
            ["run", str(book), "--target", "English", "--project", project_id,
             "--json"], data_dir)
        assert result.returncode == 0, (result.stdout, result.stderr)
        payload = _json(result)
        assert payload["dry_run"] is False and payload["reused"] is False
        jobs[project_id] = payload["job_id"]
        with _core_root(data_dir):
            state = core.load_job_state(payload["job_id"])
            assert state["project_id"] == project_id
            assert core.project_for_job(payload["job_id"])["project_id"] == project_id
    assert jobs[id1] != jobs[id2]

    for project_id, job_id in jobs.items():
        shown = _run_cli(["show", job_id, "--json"], data_dir)
        assert shown.returncode == 0, (shown.stdout, shown.stderr)
        shown_payload = _json(shown)
        assert shown_payload["summary"]["project_id"] == project_id
        filtered = _run_cli(["jobs", "--project", project_id, "--json"], data_dir)
        assert filtered.returncode == 0, (filtered.stdout, filtered.stderr)
        assert [row["job_id"] for row in _json(filtered)["jobs"]] == [job_id]
        project_view = _run_cli(["projects", "show", project_id, "--json"], data_dir)
        assert project_view.returncode == 0, (project_view.stdout, project_view.stderr)
        view = _json(project_view)
        assert view["job_ids"] == [job_id]
        assert view["jobs"][0]["project_id"] == project_id

    from folith.qt import adapter
    with _core_root(data_dir):
        gui_rows = {row.job_id: row for row in adapter.list_jobs()}
        for project_id, job_id in jobs.items():
            assert gui_rows[job_id].project_id == project_id
        gui_counts = {
            row["project_id"]: row["job_count"] for row in adapter.project_rows()
        }
        assert gui_counts[id1] == 1 and gui_counts[id2] == 1
        overview = adapter.projects_overview()
        assert {row["project_id"] for row in overview["projects"]} == {id1, id2}

    # Running project one again reuses only its own completed task.
    again = _run_cli_stub(
        ["run", str(book), "--target", "English", "--project", id1, "--json"],
        data_dir)
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _json(again)["job_id"] == jobs[id1]
    assert _json(again)["reused"] is True
    with _core_root(data_dir):
        core.set_project_term(id1, "device", "设备")
        core.set_project_term(id2, "device", "装置")
        assert core.project_injection(id1, target_lang="English")["glossary"][0]["target"] == "设备"
        assert core.project_injection(id2, target_lang="English")["glossary"][0]["target"] == "装置"
