"""#1056: CLI discloses actual reuse source/config differences on model switch."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import project as project_model  # noqa: E402

SYNTHETIC_KEY = "SYNTHETIC-CLI-1056-b7e1"
PROJECT_ID = "00000000-0000-4000-8000-000000000251"

_FAKE_SCRIPT = r'''
import sys
import core
import folith.application.cli_run as cli_run
from folith.cli import main

def _mark(job_id, values, filename="book.txt"):
    state = core.load_job_state(job_id) or core.new_job_state(filename)
    explicit = dict(getattr(values, "explicit", {}) or {})
    profile = dict(getattr(values, "provider_profile", {}) or {})
    provider = str(profile.get("provider") or "")
    model = str(profile.get("model") or "")
    target = str(explicit.get("target_lang") or state.get("target_lang") or "English")
    reviewer_provider = str(explicit.get("reviewer_provider") or provider)
    reviewer_model = str(explicit.get("reviewer_model") or model)
    translator = {
        "provider": provider, "model": model,
        "base_url": str(profile.get("translator_base_url") or ""),
        "configured": bool(provider and model),
    }
    reviewer = {
        "provider": reviewer_provider, "model": reviewer_model,
        "base_url": str(explicit.get("reviewer_base_url") or ""),
        "configured": bool(reviewer_provider and reviewer_model),
    }
    cfg = {
        "target_lang": target,
        "auto_term": bool(explicit.get("auto_term", True)),
        "use_tm": bool(explicit.get("use_tm", True)),
        "enable_understanding": bool(explicit.get("enable_understanding", True)),
        "enable_review": bool(explicit.get("enable_review", False)),
        "strict_terminology_governance": bool(
            explicit.get("strict_terminology_governance", False)),
        "segmentation_mode": str(explicit.get("segmentation_mode") or "sentence"),
        "translation_concurrency": int(explicit.get("translation_concurrency") or 4),
        "batch_size": int(explicit.get("batch_size") or 4),
        "max_batch_chars": int(explicit.get("max_batch_chars") or 2400),
        "knowledge_feedback": bool(explicit.get("knowledge_feedback", True)),
        "batch_strategy": "paragraph",
        "translation_theory": str(explicit.get("translation_theory") or ""),
        "style_rules": str(explicit.get("style_rules") or ""),
        "reasoning_effort": str(profile.get("reasoning_effort") or ""),
        "translator": translator,
        "reviewer": reviewer,
    }
    state.update({
        "p1_done": True, "p2_done": True, "report_enabled": False,
        "enable_annotate": False, "target_lang": target,
        "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"}],
        "pipeline_config": cfg, "provider": provider, "model": model,
        "style_rules": cfg["style_rules"], "auto_term": cfg["auto_term"],
        "use_tm": cfg["use_tm"], "enable_review": cfg["enable_review"],
        "theory": cfg["translation_theory"],
        "segmentation_mode": cfg["segmentation_mode"],
    })
    core.save_job_state(job_id, state)
    try:
        (core.job_dir(job_id) / "runtime_state.json").unlink()
    except OSError:
        pass
    return True

def fake_start(job_id, values, **kwargs):
    return _mark(job_id, values, kwargs.get("filename") or "book.txt")

def fake_resume(job_id, values):
    state = core.load_job_state(job_id) or core.new_job_state("book.txt")
    state.update(p1_done=True, p2_done=True)
    core.save_job_state(job_id, state)
    return True

if "--no-start" in sys.argv:
    sys.argv.remove("--no-start")
    def fake_start(*args, **kwargs):
        raise AssertionError("start_job must not be called")

cli_run.start_job = fake_start
cli_run.resume_job_command = fake_resume
raise SystemExit(main(sys.argv[1:]))
'''


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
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


def _run_cli(args: list[str], *, data_dir: Path, stub: bool = True,
             json_mode: bool = True) -> subprocess.CompletedProcess[str]:
    command = ([sys.executable, "-c", _FAKE_SCRIPT] if stub
               else [sys.executable, "-m", "folith.cli"])
    extra = ["--json"] if json_mode else []
    return subprocess.run(
        [*command, *args, *extra, "--data-dir", str(data_dir)],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json_result(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    return json.loads(lines[0])


def _write_provider(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    connections = [
        {"id": "conn-a", "name": "A", "provider": "OpenAI", "model": "gpt-5",
         "api_key": SYNTHETIC_KEY, "base_url": "https://relay.invalid/v1"},
        {"id": "conn-b", "name": "B", "provider": "OpenAI", "model": "gpt-5-mini",
         "api_key": SYNTHETIC_KEY, "base_url": "https://relay.invalid/v1"},
    ]
    payload = {
        "provider": "OpenAI", "model": "gpt-5", "api_key": SYNTHETIC_KEY,
        "base_url": "https://relay.invalid/v1",
        "connections": connections,
        "connection_roles": {"translation": "conn-a"},
    }
    (data_dir / "provider_config.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): (
            "dir" if path.is_dir()
            else hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(root.rglob("*"))
    }


def _book(tmp_path: Path) -> Path:
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    return book


def _first_run(tmp_path: Path, *, extra: list[str] | None = None) -> tuple[Path, Path, dict]:
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = _book(tmp_path)
    args = ["run", str(book), "--target", "English", *list(extra or [])]
    result = _run_cli(args, data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    return data_dir, book, _json_result(result)


def test_dry_run_and_same_config_reuse_disclose_resolution_without_new_calls(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = _book(tmp_path)
    fresh = _run_cli(["run", str(book), "--target", "English", "--dry-run"],
                     data_dir=data_dir)
    assert fresh.returncode == 0, (fresh.stdout, fresh.stderr)
    fresh_plan = _json_result(fresh)["plan"]["resolution"]
    assert fresh_plan["action"] == "new"
    assert fresh_plan["will_call_model"] is True
    assert fresh_plan["existing_task"] is None and fresh_plan["differences"] == []

    first = _run_cli(["run", str(book), "--target", "English"], data_dir=data_dir)
    assert first.returncode == 0, (first.stdout, first.stderr)
    first_payload = _json_result(first)
    job_id = first_payload["job_id"]
    assert first_payload["reused"] is False
    assert first_payload["resolution"]["action"] == "new"
    assert first_payload["resolution"]["will_call_model"] is True

    before = _tree_hash(data_dir)
    second = _run_cli(["run", str(book), "--target", "English", "--no-start"],
                      data_dir=data_dir)
    assert second.returncode == 0, (second.stdout, second.stderr)
    payload = _json_result(second)
    resolution = payload["resolution"]
    assert payload["reused"] is True and payload["job_id"] == job_id
    assert resolution["action"] == "reuse"
    assert resolution["source_job_id"] == job_id
    assert resolution["will_call_model"] is False
    assert resolution["differences"] == []
    assert resolution["existing_task"]["model"] == "gpt-5"
    assert _tree_hash(data_dir) == before

    human = _run_cli(["run", str(book), "--target", "English", "--no-start"],
                     data_dir=data_dir, json_mode=False)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "复用已有结果" in human.stdout
    assert "本次调用模型：否" in human.stdout
    assert f"历史任务：{job_id}" in human.stdout


def test_model_switch_dry_run_shows_conflict_and_actual_run_exits_2(tmp_path):
    data_dir, book, first = _first_run(tmp_path)
    job_id = first["job_id"]
    base = ["run", str(book), "--target", "English", "--connection", "B"]
    before = _tree_hash(data_dir)

    dry = _run_cli([*base, "--dry-run"], data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    plan = _json_result(dry)["plan"]
    assert plan["model"] == "gpt-5-mini"
    assert "model" in plan["conflict_fields"]
    resolution = plan["resolution"]
    assert resolution["action"] == "conflict"
    assert resolution["requires_choice"] is True
    assert resolution["will_call_model"] is False
    assert resolution["existing_complete"] is True
    assert resolution["existing_task"]["job_id"] == job_id
    assert resolution["existing_task"]["model"] == "gpt-5"
    assert resolution["choices"] == ["--reuse-existing", "--new-task"]
    diff = next(item for item in resolution["differences"] if item["field"] == "model")
    assert diff["history"] == "gpt-5" and diff["requested"] == "gpt-5-mini"

    human_dry = _run_cli([*base, "--dry-run"], data_dir=data_dir, json_mode=False)
    assert human_dry.returncode == 0, (human_dry.stdout, human_dry.stderr)
    assert "配置冲突" in human_dry.stdout
    assert "历史模型：OpenAI · gpt-5" in human_dry.stdout
    assert "历史与请求的有效差异" in human_dry.stdout
    assert "gpt-5 → 请求 gpt-5-mini" in human_dry.stdout
    assert "--reuse-existing" in human_dry.stdout and "--new-task" in human_dry.stdout
    assert "本次调用模型：否" in human_dry.stdout

    actual = _run_cli([*base, "--no-start"], data_dir=data_dir)
    assert actual.returncode == 2, (actual.stdout, actual.stderr)
    error = _json_result(actual)["error"]
    assert error["code"] == "config_conflict"
    assert error["existing_job_id"] == job_id
    assert "model" in error["conflict_fields"]
    assert error["choices"] == ["--reuse-existing", "--new-task"]
    assert error["differences"][0]["field"] == "model"
    assert "--reuse-existing" in error["hint"] and "--new-task" in error["hint"]
    assert error["next_command"]
    assert _tree_hash(data_dir) == before

    human_actual = _run_cli([*base, "--no-start"], data_dir=data_dir, json_mode=False)
    assert human_actual.returncode == 2
    assert "config_conflict" in human_actual.stderr
    assert "模型" in human_actual.stderr
    assert "--reuse-existing" in human_actual.stderr
    assert _tree_hash(data_dir) == before

    both = _run_cli([*base, "--reuse-existing", "--new-task", "--no-start"],
                    data_dir=data_dir)
    assert both.returncode == 2
    assert _json_result(both)["error"]["code"] == "invalid_arguments"
    assert _tree_hash(data_dir) == before


def test_explicit_reuse_discloses_source_model_and_never_retranslates(tmp_path):
    data_dir, book, first = _first_run(tmp_path)
    job_id = first["job_id"]
    base = ["run", str(book), "--target", "English", "--connection", "B",
            "--reuse-existing", "--no-start"]
    before = _tree_hash(data_dir)

    dry = _run_cli([*base, "--dry-run"], data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    plan_resolution = _json_result(dry)["plan"]["resolution"]
    assert plan_resolution["action"] == "reuse"
    assert plan_resolution["will_call_model"] is False
    assert plan_resolution["differences"][0]["field"] == "model"

    actual = _run_cli(base, data_dir=data_dir)
    assert actual.returncode == 0, (actual.stdout, actual.stderr)
    payload = _json_result(actual)
    resolution = payload["resolution"]
    assert payload["reused"] is True and payload["job_id"] == job_id
    assert resolution["action"] == "reuse"
    assert resolution["source_job_id"] == job_id
    assert resolution["target_job_id"] == job_id
    assert resolution["will_call_model"] is False
    assert resolution["existing_task"]["model"] == "gpt-5"
    assert resolution["requested"]["model"] == "gpt-5-mini"
    diff = next(item for item in resolution["differences"] if item["field"] == "model")
    assert diff["history"] == "gpt-5" and diff["requested"] == "gpt-5-mini"
    assert _tree_hash(data_dir) == before

    human = _run_cli(base, data_dir=data_dir, json_mode=False)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "复用已有结果" in human.stdout
    assert "本次不调用模型" in human.stdout
    assert "已有结果不会被重译或替换" in human.stdout
    assert "历史模型：OpenAI · gpt-5" in human.stdout
    assert "请求模型 gpt-5-mini 未执行重译" in human.stdout
    assert "0 次模型调用" in human.stdout
    assert "gpt-5 → 请求 gpt-5-mini" in human.stdout
    assert _tree_hash(data_dir) == before


def test_different_preset_or_style_dry_run_conflicts_and_actual_exits_2(tmp_path):
    data_dir, book, first = _first_run(tmp_path)
    job_id = first["job_id"]
    before = _tree_hash(data_dir)

    for extra, expected_field, expected_history, expected_requested in (
        (["--preset", "precise"], "preset", "standard", "precise"),
        (["--style", "literary"], "style", "", "literary"),
    ):
        args = ["run", str(book), "--target", "English", *extra]
        dry = _run_cli([*args, "--dry-run"], data_dir=data_dir)
        assert dry.returncode == 0, (dry.stdout, dry.stderr)
        plan = _json_result(dry)["plan"]
        resolution = plan["resolution"]
        assert resolution["action"] == "conflict"
        assert resolution["requires_choice"] is True
        assert resolution["existing_task"]["job_id"] == job_id
        diff = next(item for item in resolution["differences"]
                    if item["field"] == expected_field)
        assert diff["history"] == expected_history
        assert diff["requested"] == expected_requested
        assert expected_field in plan["conflict_fields"]
        if expected_field == "style":
            assert "style_rules" in plan["conflict_fields"]

        human_dry = _run_cli([*args, "--dry-run"], data_dir=data_dir, json_mode=False)
        assert human_dry.returncode == 0, (human_dry.stdout, human_dry.stderr)
        assert "配置冲突" in human_dry.stdout
        assert "历史与请求的有效差异" in human_dry.stdout

        actual = _run_cli([*args, "--no-start"], data_dir=data_dir)
        assert actual.returncode == 2, (actual.stdout, actual.stderr)
        error = _json_result(actual)["error"]
        assert error["code"] == "config_conflict"
        assert expected_field in error["conflict_fields"]
        assert _tree_hash(data_dir) == before


def test_explicit_new_task_runs_with_new_model_and_preserves_old_task(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    project_model.save_project(
        data_dir, project_model.empty_project(PROJECT_ID, "保留项目"))
    book = _book(tmp_path)
    first = _run_cli(["run", str(book), "--target", "English",
                      "--project", PROJECT_ID], data_dir=data_dir)
    assert first.returncode == 0, (first.stdout, first.stderr)
    old_id = _json_result(first)["job_id"]

    core.OUTPUT_DIR = data_dir
    old_state = core.load_job_state(old_id)
    old_state["pairs"][0].update({
        "target": "人工锁定译文。", "user_locked": True, "readonly": True,
        "reviewed": True, "review_status": "approved",
    })
    old_state["delivery_status"] = "final"
    core.save_job_state(old_id, old_state)
    old_state = core.load_job_state(old_id)
    core.create_delivery_snapshot(old_id, old_state, target_lang="English")
    core.save_job_state(old_id, old_state)
    core.OUTPUT_DIR = data_dir
    assert core.list_delivery_snapshots(old_id), "test fixture snapshot missing"

    old_dir = data_dir / old_id
    old_before = _tree_hash(old_dir)
    project_before = _tree_hash(data_dir / "projects")

    result = _run_cli(["run", str(book), "--target", "English",
                       "--project", PROJECT_ID, "--connection", "B",
                       "--new-task"], data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json_result(result)
    new_id = payload["job_id"]
    resolution = payload["resolution"]
    assert new_id != old_id
    assert payload["reused"] is False
    assert resolution["action"] == "new"
    assert resolution["will_call_model"] is True
    assert resolution["preserved_job_id"] == old_id
    assert resolution["existing_task"]["job_id"] == old_id
    assert resolution["existing_task"]["model"] == "gpt-5"
    assert any(item["field"] == "model" and item["history"] == "gpt-5"
               and item["requested"] == "gpt-5-mini"
               for item in resolution["differences"])
    assert _tree_hash(old_dir) == old_before
    assert _tree_hash(data_dir / "projects") == project_before

    new_state = core.load_job_state(new_id)
    assert new_state["pipeline_config"]["translator"]["model"] == "gpt-5-mini"
    assert new_state["project_id"] == PROJECT_ID
    preserved = core.load_job_state(old_id)
    old_pair = preserved["pairs"][0]
    assert old_pair["target"] == "人工锁定译文。"
    assert old_pair["user_locked"] is True and old_pair["readonly"] is True
    assert preserved["project_id"] == PROJECT_ID
    assert core.list_delivery_snapshots(old_id)

    human = _run_cli(["run", str(book), "--target", "English",
                      "--project", PROJECT_ID, "--connection", "B",
                      "--style", "literary", "--new-task"],
                     data_dir=data_dir, json_mode=False)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "新翻译" in human.stdout
    assert f"旧任务 {old_id} 保持不变" in human.stdout
    assert "gpt-5 → 请求 gpt-5-mini" in human.stdout
    assert _tree_hash(old_dir) == old_before


def test_unfinished_existing_task_is_disclosed_as_continue_not_reuse(tmp_path):
    data_dir, book, first = _first_run(tmp_path)
    job_id = first["job_id"]
    core.OUTPUT_DIR = data_dir
    state = core.load_job_state(job_id)
    state["p2_done"] = False
    state["pairs"] = []
    core.save_job_state(job_id, state)
    core.OUTPUT_DIR = data_dir

    dry = _run_cli(["run", str(book), "--target", "English", "--dry-run"],
                   data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    plan_resolution = _json_result(dry)["plan"]["resolution"]
    assert plan_resolution["action"] == "continue"
    assert plan_resolution["will_call_model"] is True
    assert plan_resolution["existing_complete"] is False
    assert plan_resolution["differences"] == []

    human_dry = _run_cli(["run", str(book), "--target", "English", "--dry-run"],
                         data_dir=data_dir, json_mode=False)
    assert human_dry.returncode == 0, (human_dry.stdout, human_dry.stderr)
    assert "继续未完成任务" in human_dry.stdout
    assert "本次调用模型：是" in human_dry.stdout

    actual = _run_cli(["run", str(book), "--target", "English"], data_dir=data_dir)
    assert actual.returncode == 0, (actual.stdout, actual.stderr)
    payload = _json_result(actual)
    assert payload["job_id"] == job_id
    assert payload["resolution"]["action"] == "continue"
    assert payload["resolution"]["will_call_model"] is True
    assert payload["resolution"]["source_job_id"] == job_id
    assert payload["status"] == "completed"
