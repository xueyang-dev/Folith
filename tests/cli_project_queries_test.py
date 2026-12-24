"""#1060: read-only CLI project queries (glossary list / tm search / style show)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_SKIP_ONBOARDING", "1")

import core  # noqa: E402
from folith import concordance  # noqa: E402
from folith import project as project_mod  # noqa: E402
from folith import project_style  # noqa: E402
from folith.translation_memory import tm_scope_key  # noqa: E402

PROJECT_A = "00000000-0000-4000-8000-000000000101"
PROJECT_B = "00000000-0000-4000-8000-000000000102"
STAMP = "2026-12-15T00:00:00+00:00"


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


def _run_cli(args: list[str], *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    assert result.returncode == 0, (result.stdout, result.stderr)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (lines, result.stderr)
    payload = json.loads(lines[0])
    assert payload["schema_version"] == 1
    return payload


def _tree_snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        out[rel] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _save_project(data_dir: Path, project_id: str, name: str, *,
                  glossary: list[dict] | None = None,
                  style_guide: dict | None = None,
                  style_rules: list[dict] | None = None) -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    record = project_mod.empty_project(project_id, name)
    record["source_lang"] = "English"
    record["target_lang"] = "简体中文"
    record["glossary"] = list(glossary or [])
    record["term_origins"] = {
        "quantum": {"how": "manual", "job_id": "job-1", "job_name": "book",
                    "at": STAMP},
    }
    if style_guide is not None:
        record["style_guide"] = project_style.normalize_style_guide(style_guide)
    if style_rules is not None:
        record["style_rules"] = list(style_rules)
    return project_mod.save_project(data_dir, record)


def _seed_projects(data_dir: Path) -> None:
    _save_project(data_dir, PROJECT_A, "项目甲", glossary=[
        {"source": "quantum", "preferred": "量子", "status": "locked",
         "domain": "物理", "note": "确认译名"},
        {"source": "flux", "preferred": "通量", "status": "provisional"},
    ], style_guide={
        "register": "正式、克制", "person": "第三人称",
        "numbers_units": "千分位", "banned_words": ["进行"],
        "free_notes": "保留作者原注。",
    }, style_rules=[
        {"rule": "保持短句", "status": "confirmed"},
        {"rule": "术语全书统一", "status": "confirmed"},
    ])
    _save_project(data_dir, PROJECT_B, "项目乙", glossary=[
        {"source": "quantum", "preferred": "量子化", "status": "locked"},
    ], style_guide={"register": "口语", "banned_words": ["进行"]})

    core.OUTPUT_DIR = data_dir
    core.save_tm({
        tm_scope_key("简体中文", "Quantum flux is observed."): {
            "target": "观测到量子通量。", "reviewed": True,
            "target_lang": "简体中文", "updated_at": STAMP,
        },
        tm_scope_key("Français", "Quantum flux is observed."): {
            "target": "On observe un flux quantique.", "reviewed": True,
            "target_lang": "Français", "updated_at": STAMP,
            "source": "tmx_import",
        },
    }, PROJECT_A)
    core.save_tm({
        tm_scope_key("简体中文", "Quantum flux is observed."): {
            "target": "观测到量子的通量。", "reviewed": True,
            "target_lang": "简体中文", "updated_at": STAMP,
        },
    }, PROJECT_B)


def test_schema_lists_project_query_commands_and_error(tmp_path):
    schema = _json(_run_cli(["schema", "--json"], data_dir=tmp_path))
    by_name = {entry["name"]: entry for entry in schema["commands"]}
    assert {"glossary", "tm", "style"} <= set(by_name)
    for name in ("glossary", "tm", "style"):
        args = [arg["name"] for arg in by_name[name]["arguments"]]
        assert "--project" in args
        assert "--query" in args
        assert "--limit" in args
        assert "--source-lang" in args and "--target-lang" in args
        assert isinstance(by_name[name]["result_schema"], dict)
    assert schema["errors"]["project_not_found"]["exit_code"] == 2


def test_glossary_list_is_project_scoped_and_distinguishes_status(tmp_path):
    data_dir = tmp_path / "data"
    _seed_projects(data_dir)
    first = _json(_run_cli(
        ["glossary", "list", "--project", PROJECT_A, "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir))
    assert first["command"] == "glossary" and first["action"] == "list"
    assert first["project_id"] == PROJECT_A
    assert first["project_name"] == "项目甲"
    assert first["direction"] == {
        "source_lang": "English", "target_lang": "简体中文", "inferred": False}
    rows = first["entries"]
    assert first["terms"] == rows
    assert first["total"] == 2 and first["count"] == 2
    by_source = {row["source"]: row for row in rows}
    assert set(by_source) == {"quantum", "flux"}
    assert by_source["quantum"]["target"] == "量子"
    assert by_source["quantum"]["status"] == "locked"
    assert by_source["quantum"]["approved"] is True
    assert by_source["quantum"]["locked"] is True
    assert by_source["quantum"]["origin"] == {
        "how": "manual", "job_id": "job-1", "job_name": "book", "at": STAMP}
    assert by_source["flux"]["status"] == "provisional"
    assert by_source["flux"]["approved"] is False
    assert by_source["flux"]["locked"] is False

    second = _json(_run_cli(
        ["glossary", "list", "--project", PROJECT_B, "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir))
    assert second["project_id"] == PROJECT_B
    assert second["entries"][0]["target"] == "量子化"
    assert [row["target"] for row in second["entries"]] == ["量子化"]

    filtered = _json(_run_cli(
        ["glossary", "list", "--project", PROJECT_A, "--query", "quant",
         "--source-lang", "English", "--target-lang", "简体中文", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir))
    assert [row["source"] for row in filtered["entries"]] == ["quantum"]
    limited = _json(_run_cli(
        ["glossary", "list", "--project", PROJECT_A, "--limit", "1", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir))
    assert limited["count"] == 1 and limited["total"] == 2
    assert limited["truncated"] is True

    mismatch = _json(_run_cli(
        ["glossary", "list", "--project", PROJECT_A, "--target-lang", "Français",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert mismatch["count"] == 0 and mismatch["total"] == 0
    empty = _json(_run_cli(
        ["glossary", "list", "--project", PROJECT_A, "--query", "no-such-term",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert empty["count"] == 0 and empty["total"] == 0

    missing = _run_cli(
        ["glossary", "list", "--project", "missing-project", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir)
    assert missing.returncode == 2
    payload = json.loads(missing.stdout)
    assert payload["error"]["code"] == "project_not_found"
    assert payload["error"]["hint"] and payload["error"]["next_command"]


def test_tm_search_matches_desktop_concordance_and_isolates_projects(tmp_path):
    data_dir = tmp_path / "data"
    _seed_projects(data_dir)
    core.OUTPUT_DIR = data_dir
    desktop = concordance.search_concordance_report(
        "quantum", direction="source", project_id=PROJECT_A)
    cli_payload = _json(_run_cli(
        ["tm", "search", "--project", PROJECT_A, "--query", "quantum",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert cli_payload["command"] == "tm" and cli_payload["action"] == "search"
    assert cli_payload["project_id"] == PROJECT_A
    assert cli_payload["direction"] == "source"
    expected = json.loads(json.dumps(
        [item.as_dict() for item in desktop.items], ensure_ascii=False))
    assert cli_payload["results"] == expected
    assert cli_payload["items"] == cli_payload["results"]
    assert cli_payload["total"] == desktop.total == cli_payload["count"] == 2
    assert cli_payload["results"][0]["origin_type"] == "tm_reviewed"
    assert cli_payload["results"][0]["review_status"] == "reviewed"
    assert cli_payload["project_direction"]["target_lang"] == "简体中文"

    other = _json(_run_cli(
        ["tm", "search", "--project", PROJECT_B, "--query", "quantum",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert [row["target"] for row in other["results"]] == ["观测到量子的通量。"]

    by_target_lang = _json(_run_cli(
        ["tm", "search", "--project", PROJECT_A, "--query", "quantum",
         "--target-lang", "Français", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert [row["target"] for row in by_target_lang["results"]] == [
        "On observe un flux quantique."]
    assert by_target_lang["results"][0]["origin_type"] == "tm_import"

    target_side = _json(_run_cli(
        ["tm", "search", "--project", PROJECT_A, "--query", "量子",
         "--direction", "target", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert target_side["count"] == 1
    assert target_side["results"][0]["source_highlights"] == []
    assert target_side["results"][0]["target_highlights"] == [[3, 5]]

    empty = _json(_run_cli(
        ["tm", "search", "--project", PROJECT_A, "--query", "no-such-text",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert empty["count"] == 0 and empty["total"] == 0 and empty["warnings"] == []

    missing = _run_cli(
        ["tm", "search", "--project", "missing-project", "--query", "quantum",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert missing.returncode == 2
    assert json.loads(missing.stdout)["error"]["code"] == "project_not_found"


def test_tm_search_events_omit_document_text(tmp_path):
    data_dir = tmp_path / "data"
    _seed_projects(data_dir)
    result = _run_cli(
        ["tm", "search", "--project", PROJECT_A, "--query", "quantum",
         "--events", "jsonl", "--data-dir", str(data_dir)], data_dir=data_dir)
    payload = _json(result)
    assert payload["count"] == 2
    events = [json.loads(line) for line in result.stderr.splitlines() if line.strip()]
    assert [event["type"] for event in events] == ["started", "finished"]
    assert "Quantum flux is observed." not in result.stderr
    assert "观测到量子通量。" not in result.stderr


def test_style_show_matches_project_guide_and_reports_missing_project(tmp_path):
    data_dir = tmp_path / "data"
    _seed_projects(data_dir)
    payload = _json(_run_cli(
        ["style", "show", "--project", PROJECT_A, "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir))
    core.OUTPUT_DIR = data_dir
    stored = core.load_project(PROJECT_A)
    assert payload["command"] == "style" and payload["action"] == "show"
    assert payload["project_id"] == PROJECT_A
    assert payload["applicable"] is True
    assert payload["style_guide"] == stored["style_guide"]
    assert payload["guide"] == payload["style_guide"]
    assert payload["style_guide"]["register"] == "正式、克制"
    assert payload["style_guide"]["banned_words"] == ["进行"]
    assert payload["style_rules"] == [
        {"rule": "保持短句", "status": "confirmed"},
        {"rule": "术语全书统一", "status": "confirmed"},
    ]
    assert payload["style_rule_count"] == 2 and payload["count"] == 2
    assert "保持短句" in payload["effective_rules"]
    assert "【项目风格指南】" in payload["effective_rules"]

    other = _json(_run_cli(
        ["style", "show", "--project", PROJECT_B, "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir))
    assert other["style_guide"]["register"] == "口语"

    filtered = _json(_run_cli(
        ["style", "show", "--project", PROJECT_A, "--query", "短句",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert [rule["rule"] for rule in filtered["style_rules"]] == ["保持短句"]

    mismatch = _json(_run_cli(
        ["style", "show", "--project", PROJECT_A, "--target-lang", "Français",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert mismatch["applicable"] is False
    assert mismatch["style_rules"] == []
    assert mismatch["style_guide"]["register"] == ""

    missing = _run_cli(
        ["style", "show", "--project", "missing-project", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir)
    assert missing.returncode == 2
    assert json.loads(missing.stdout)["error"]["code"] == "project_not_found"


def test_project_queries_are_read_only_and_never_call_a_model(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _seed_projects(data_dir)
    before = _tree_snapshot(data_dir)

    def forbidden_model_call(*args, **kwargs):
        raise AssertionError("project query must not call a model")

    monkeypatch.setattr(core, "call_llm", forbidden_model_call)
    commands = [
        ["glossary", "list", "--project", PROJECT_A, "--json"],
        ["glossary", "list", "--project", PROJECT_A, "--query", "flux"],
        ["tm", "search", "--project", PROJECT_A, "--query", "quantum", "--json"],
        ["tm", "search", "--project", PROJECT_A, "--query", "量子",
         "--direction", "target", "--json"],
        ["style", "show", "--project", PROJECT_A, "--json"],
        ["style", "show", "--project", "missing", "--json"],
    ]
    for command in commands:
        _run_cli([*command, "--data-dir", str(data_dir)], data_dir=data_dir)

    from folith.application import cli_project_queries

    cli_project_queries.glossary_list_view(data_dir, project=PROJECT_A)
    cli_project_queries.tm_search_view(
        data_dir, project=PROJECT_A, query="quantum")
    cli_project_queries.style_show_view(data_dir, project=PROJECT_A)
    assert _tree_snapshot(data_dir) == before


def test_tm_without_query_returns_no_hits_and_says_why(tmp_path):
    data_dir = tmp_path / "data"
    _seed_projects(data_dir)
    for side in ("source", "both"):
        payload = _json(_run_cli(
            ["tm", "--project", PROJECT_A, "--direction", side,
             "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
        assert payload["total"] == 0 and payload["results"] == []
        assert any("--query" in warning for warning in payload["warnings"])
