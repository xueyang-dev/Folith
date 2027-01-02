"""#486 slice 1: CLI entry routing, read-only command contract and guardrails.

Acceptance covered here:

* ``folith/cli/`` never imports ``core`` or PySide6 (static + blocked-import
  subprocess);
* the entry branches to the CLI before Qt for subcommands, while ``folith``,
  ``folith 书.epub``, internal self-check and engine-host arguments keep their
  desktop behaviour; a file literally named ``run`` is passed as ``./run``;
* every command result carries ``schema_version: 1`` and is covered by a
  schema snapshot;
* ``job_not_found`` and ``data_dir_unusable`` both exit 2 with ``hint`` and
  ``next_command``; a blocked job's ``status`` still exits 0;
* usage separates provider-reported numbers from estimates and keeps unknown
  values ``null``;
* a synthetic key never appears on stdout/stderr;
* Chinese and space-containing paths work and output survives a pipe;
* read-only commands leave the data directory file list and hashes unchanged.

Every test uses temporary data directories; no test touches the real Folith
data or log directories.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import usage as usage_module  # noqa: E402
from folith.cli import IMPLEMENTED_COMMANDS, is_cli_invocation  # noqa: E402
from folith.storage import job_repository  # noqa: E402

SNAPSHOT_PATH = ROOT / "tests" / "fixtures" / "cli" / "contract_snapshot.json"
SYNTHETIC_KEY = "SYNTHETIC-CLI-SCAN-7f3a9c"
URL_PASSWORD_AUTH = "URLSECRETPW999"
URL_QUERY_AUTH = "QUERYAUTH123456"
STATE_URL_PASSWORD = "STATEURLPW777"
STATE_URL_QUERY = "STATEQUERY888"
FIXED_STAMP = "2026-12-15T00:00:00+00:00"
CONTRACT_PROJECT_ID = "00000000-0000-4000-8000-000000000486"


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old


def _env(data_dir: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    # Never let a subprocess fall back to the real per-user Folith directory.
    if data_dir is not None:
        env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
        env.pop("FOLITH_OUTPUT_DIR", None)
    for name in ("FOLITH_QT_SELFTEST_BASE_URL",):
        env.pop(name, None)
    return env


def _run_cli(args: list[str], *, data_dir: Path | None = None,
             cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(cwd or ROOT), env=_env(data_dir), capture_output=True,
        text=True, encoding="utf-8", check=False)


def _json_stdout(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (
        f"stdout must carry exactly one JSON object, got {lines!r} "
        f"(stderr={result.stderr!r})")
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


def _split_platform_command(command: str, *, platform: str) -> list[str]:
    if platform == "nt":
        tokens = shlex.split(command, posix=False)
        return [
            token[1:-1]
            if len(token) >= 2 and token[0] == token[-1] == '"'
            else token
            for token in tokens
        ]
    return shlex.split(command)


def _normalize_run_command(command: str, *, platform: str,
                           source: str, data_dir: str) -> str:
    replacements = {source: "<SOURCE>", data_dir: "<DATA_DIR>"}
    tokens = [
        replacements.get(token, token)
        for token in _split_platform_command(command, platform=platform)
    ]
    return " ".join(shlex.quote(token) for token in tokens)


def _normalize_run_snapshot(payload: dict, *, platform: str,
                            source: str, data_dir: str) -> dict:
    normalized = dict(payload)
    plan = dict(normalized.get("plan") or {})
    if plan.get("source"):
        plan["source"] = "<SOURCE>"
    normalized["plan"] = plan
    if normalized.get("data_dir"):
        normalized["data_dir"] = "<DATA_DIR>"
    if isinstance(normalized.get("next_command"), str) and normalized["next_command"]:
        normalized["next_command"] = _normalize_run_command(
            normalized["next_command"], platform=platform,
            source=source, data_dir=data_dir)
    error = normalized.get("error")
    if isinstance(error, dict) and isinstance(error.get("next_command"), str):
        error = dict(error)
        error["next_command"] = _normalize_run_command(
            error["next_command"], platform=platform,
            source=source, data_dir=data_dir)
        normalized["error"] = error
    return normalized


def _ledger_with_mixed_calls() -> dict:
    ledger = usage_module.empty_usage()
    usage_module.record_call(
        ledger, role="translation", provider="OpenAI", model="gpt-5",
        system_prompt="system", user_prompt="user", completion="译文",
        usage={"prompt_tokens": 100, "completion_tokens": 20,
               "total_tokens": 120, "cached_tokens": 40,
               "reasoning_tokens": 7},
        latency_seconds=0.25, success=True)
    usage_module.record_call(
        ledger, role="review", provider="OpenAI", model="gpt-5",
        system_prompt="审校提示词" * 8, user_prompt="原文", completion="通过",
        usage=None, latency_seconds=0.5, success=True)
    return ledger


def _make_job(data_dir: Path, job_id: str, *, filename: str = "样书 第一章.docx",
              state_overrides: dict | None = None,
              ledger: dict | None = None) -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(filename)
    state.update({
        "project_id": "project-cli-fixture",
        "target_lang": "English",
        "created_at": FIXED_STAMP,
        "updated_at": FIXED_STAMP,
        "paras": ["你好，世界。", "第二段。"],
        "pairs": [
            {"source": "你好，世界。", "target": "Hello, world."},
            {"source": "第二段。", "target": "Second paragraph."},
        ],
        "p1_done": True,
        "p2_done": True,
    })
    if ledger is not None:
        state["llm_usage"] = ledger
    if state_overrides:
        state.update(state_overrides)
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    return job_repository.load_job_state_view(
        job_id, output_dir=data_dir, include_layout=False) or state


def _write_provider_config(data_dir: Path, key: str = SYNTHETIC_KEY,
                           base_url: str | None = None) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    if base_url is None:
        base_url = (f"https://relay-user:{URL_PASSWORD_AUTH}@relay.invalid/v1"
                    f"?key={URL_QUERY_AUTH}")
    payload = {
        "provider": "OpenAI",
        "model": "gpt-5",
        "api_key": key,
        "base_url": base_url,
        "reasoning_effort": "medium",
        "reviewer": {
            "provider": "OpenAI",
            "model": "gpt-5-mini",
            "api_key": key + "-reviewer",
            "base_url": "https://relay.invalid/v1",
        },
    }
    (data_dir / "provider_config.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _build_contract_fixture(root: Path) -> Path:
    """Deterministic data directory used by the command contract snapshot."""
    data_dir = root / "data dir 数据"
    data_dir.mkdir(parents=True, exist_ok=True)
    _write_provider_config(data_dir)
    _make_job(
        data_dir, "job-001", ledger=_ledger_with_mixed_calls(),
        state_overrides={
            "findings": [{
                "type": "check", "severity": "blocking",
                "segment_index": 1, "summary": "第二段需要人工确认",
                "resolved": False,
            }],
            "pipeline_config": {
                "provider": "OpenAI", "model": "gpt-5",
                "api_key": SYNTHETIC_KEY,
                "reviewer_api_key": SYNTHETIC_KEY + "-reviewer",
            },
        })
    from folith import project as project_mod  # noqa: PLC0415
    from folith import project_style  # noqa: PLC0415
    from folith.translation_memory import tm_scope_key  # noqa: PLC0415

    record = project_mod.empty_project(CONTRACT_PROJECT_ID, "契约项目")
    record["source_lang"] = "English"
    record["target_lang"] = "简体中文"
    record["glossary"] = [
        {"source": "quantum", "preferred": "量子", "status": "locked",
         "domain": "物理"},
        {"source": "flux", "preferred": "通量", "status": "provisional"},
    ]
    record["term_origins"] = {
        "quantum": {"how": "manual", "job_id": "job-001",
                    "job_name": "样书 第一章.docx", "at": FIXED_STAMP},
    }
    record["style_guide"] = project_style.normalize_style_guide({
        "register": "正式", "banned_words": ["进行"],
    })
    record["style_rules"] = [{"rule": "保持短句", "status": "confirmed"}]
    project_mod.save_project(data_dir, record)
    core.save_tm({
        tm_scope_key("简体中文", "Quantum flux is observed."): {
            "target": "观测到量子通量。", "reviewed": True,
            "target_lang": "简体中文", "updated_at": FIXED_STAMP,
        },
    }, CONTRACT_PROJECT_ID)
    return data_dir


def _build_wait_fixture(root: Path) -> Path:
    """Clean completed job so the snapshot locks wait's success shape."""
    data_dir = root / "wait data"
    _make_job(data_dir, "wait-job", filename="等待 样书.docx")
    return data_dir


def _tree_snapshot(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            files[rel + "/"] = "dir"
        else:
            files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def _assert_matches_schema(value, schema: dict, path: str = "$") -> None:
    """Small JSON-Schema subset validator for our own contract snapshots."""
    if not schema:
        return
    expected = schema.get("type")
    if expected is not None:
        allowed = expected if isinstance(expected, list) else [expected]
        checks = {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
            "boolean": lambda v: isinstance(v, bool),
            "null": lambda v: v is None,
        }
        assert any(checks.get(item, lambda _v: False)(value) for item in allowed), (
            f"{path}: {value!r} does not match type {allowed!r}")
    if "const" in schema:
        assert value == schema["const"], f"{path}: {value!r} != const {schema['const']!r}"
    if isinstance(value, dict):
        for name in schema.get("required") or []:
            assert name in value, f"{path}: missing required key {name!r}"
        properties = schema.get("properties") or {}
        for name, item in value.items():
            if name in properties:
                _assert_matches_schema(item, properties[name], f"{path}.{name}")
            elif isinstance(schema.get("additionalProperties"), dict):
                _assert_matches_schema(
                    item, schema["additionalProperties"], f"{path}.{name}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            _assert_matches_schema(item, schema["items"], f"{path}[{index}]")


# ---------------------------------------------------------------------------
# guards and entry routing
# ---------------------------------------------------------------------------

def test_cli_package_does_not_import_core_or_qt():
    offenders = []
    cli_files = sorted((ROOT / "folith" / "cli").rglob("*.py"))
    assert cli_files
    for path in cli_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                names = [node.module]
            for name in names:
                if (name == "core" or name.startswith("core.")
                        or name == "PySide6" or name.startswith("PySide6.")
                        or name == "folith.qt" or name.startswith("folith.qt.")):
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}: {name}")
    assert not offenders, "CLI 只能调用 folith.application：\n" + "\n".join(offenders)


def test_entry_reserves_subcommands_but_keeps_desktop_file_opening():
    for name in IMPLEMENTED_COMMANDS:
        assert is_cli_invocation([name])
    assert is_cli_invocation(["run"])
    assert is_cli_invocation(["resume"])
    # A file literally named `run` must be passed as `./run`.
    assert not is_cli_invocation(["./run"])
    assert not is_cli_invocation(["/tmp/book/run"])
    assert not is_cli_invocation(["书.epub"])
    assert not is_cli_invocation([str(ROOT / "book.epub")])
    assert not is_cli_invocation([])
    assert not is_cli_invocation(["--selfcheck-lazy-imports"])
    assert not is_cli_invocation(["--engine-host"])
    assert not is_cli_invocation(["--selftest"])
    assert not is_cli_invocation(["--smoke"])


def test_desktop_main_branches_before_qt_and_preserves_arguments(monkeypatch, tmp_path):
    from folith.qt import app as qt_app

    calls: list[tuple[str, list[str] | None]] = []
    monkeypatch.setattr(
        qt_app, "_main",
        lambda argv=None: calls.append(("desktop", argv)) or 0)
    monkeypatch.setattr(
        "folith.cli.main",
        lambda argv=None: calls.append(("cli", list(argv or []))) or 0)

    book = tmp_path / "书.epub"
    book.write_bytes(b"x")
    qt_app.main([])
    qt_app.main([str(book)])
    qt_app.main(["--selfcheck-lazy-imports"])
    qt_app.main(["--engine-host"])
    qt_app.main(["--data-dir", str(tmp_path), "--smoke"])
    assert all(kind == "desktop" for kind, _ in calls)
    assert calls[1][1] == [str(book)]

    calls.clear()
    qt_app.main(["jobs", "--json", "--data-dir", str(tmp_path)])
    qt_app.main(["run"])
    assert [kind for kind, _ in calls] == ["cli", "cli"]
    assert calls[0][1] == ["jobs", "--json", "--data-dir", str(tmp_path)]


def test_commands_run_without_pyside6_importable(tmp_path):
    data_dir = _build_contract_fixture(tmp_path)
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
    env = _env(data_dir)
    for args in (
        ["jobs", "--json", "--data-dir", str(data_dir)],
        ["show", "job-001", "--json", "--data-dir", str(data_dir)],
        ["status", "job-001", "--json", "--data-dir", str(data_dir)],
        ["usage", "job-001", "--json", "--data-dir", str(data_dir)],
        ["schema", "--json", "--data-dir", str(data_dir)],
        ["doctor", "--json", "--data-dir", str(data_dir)],
        ["segments", "job-001", "--json", "--data-dir", str(data_dir)],
        ["findings", "job-001", "--json", "--data-dir", str(data_dir)],
        ["consistency", "job-001", "--json", "--data-dir", str(data_dir)],
        ["names", "job-001", "--json", "--data-dir", str(data_dir)],
        ["validate", "job-001", "--json", "--data-dir", str(data_dir)],
        ["snapshots", "job-001", "--json", "--data-dir", str(data_dir)],
        ["glossary", "list", "--project", CONTRACT_PROJECT_ID, "--json",
         "--data-dir", str(data_dir)],
        ["tm", "search", "--project", CONTRACT_PROJECT_ID, "--query", "quantum",
         "--json", "--data-dir", str(data_dir)],
        ["style", "show", "--project", CONTRACT_PROJECT_ID, "--json",
         "--data-dir", str(data_dir)],
        ["bible", "preview", "job-001", "--json", "--data-dir", str(data_dir)],
    ):
        result = subprocess.run(
            [sys.executable, "-c", script, *args], cwd=str(ROOT), env=env,
            capture_output=True, text=True, encoding="utf-8", check=False)
        assert result.returncode == 0, (args, result.stdout, result.stderr)
        payload = _json_stdout(result)
        assert payload["schema_version"] == 1


# ---------------------------------------------------------------------------
# schema snapshot and contract compliance
# ---------------------------------------------------------------------------

def test_schema_snapshot_covers_every_command(tmp_path):
    data_dir = _build_contract_fixture(tmp_path)
    # Schema without --data-dir must not touch or resolve any real data directory.
    root_schema_result = _run_cli(["schema", "--json"])
    assert root_schema_result.returncode == 0
    schema_payload = _json_stdout(root_schema_result)
    assert schema_payload["data_dir"] is None
    names = [entry["name"] for entry in schema_payload["commands"]]
    assert names == ["init", "formats", "batch", "mcp", "jobs", "show", "status", "usage",
                     "schema", "run", "resume", "export", "snapshots", "bench",
                     "connections", "projects", "wait", "doctor", "segments",
                     "findings", "consistency", "names", "validate", "propose",
                     "candidates", "pause", "cancel", "retry", "watch", "logs",
                     "bible", "glossary", "tm", "style", "approval"]
    for entry in schema_payload["commands"]:
        assert entry["summary"]
        arg_names = [arg["name"] for arg in entry["arguments"]]
        assert "--json" in arg_names and "--data-dir" in arg_names
        assert isinstance(entry["result_schema"], dict)
    assert schema_payload["errors"]["job_not_found"]["exit_code"] == 2
    assert schema_payload["errors"]["data_dir_unusable"]["exit_code"] == 2
    assert schema_payload["errors"]["internal_error"]["exit_code"] == 1

    selected_result = _run_cli(["schema", "usage", "--json"])
    assert selected_result.returncode == 0
    selected = _json_stdout(selected_result)
    assert [entry["name"] for entry in selected["commands"]] == ["usage"]

    wait_data = _build_wait_fixture(tmp_path)
    changes_path = tmp_path / "changes-941.jsonl"
    changes_path.write_text(json.dumps({
        "segment_id": "seg-job-001-0000",
        "base_hash": hashlib.sha256(b"Hello, world.").hexdigest(),
        "target": "Hello, snapshot.",
        "rationale": "snapshot proposal",
        "author": "agent:snapshot",
    }, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    dry_book = tmp_path / "dry-run 样书.txt"
    # 任务 id 由源文件字节哈希派生；Windows 的 write_text 默认把 LF
    # 翻译成 CRLF，会让 run 快照里的 job_id 随平台变化。
    dry_book.write_text("Hello world.\nThis is the second sentence.\n",
                        encoding="utf-8", newline="\n")
    dry_output = tmp_path / "dry export"
    result_by_command = {
        "init": _run_cli(["init", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "formats": _run_cli(["formats", "--json"], data_dir=data_dir),
        "jobs": _run_cli(["jobs", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "show": _run_cli(["show", "job-001", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "status": _run_cli(["status", "job-001", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "usage": _run_cli(["usage", "job-001", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "connections": _run_cli(["connections", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "projects": _run_cli(["projects", "list", "--json", "--data-dir", str(data_dir)],
                             data_dir=data_dir),
        "schema": root_schema_result,
        "wait": _run_cli(["wait", "wait-job", "--json", "--data-dir", str(wait_data)],
                         data_dir=wait_data),
        "doctor": _run_cli(["doctor", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "segments": _run_cli(["segments", "job-001", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "findings": _run_cli(["findings", "job-001", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "consistency": _run_cli(["consistency", "job-001", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "names": _run_cli(["names", "job-001", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "validate": _run_cli(["validate", "job-001", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "propose": _run_cli(
            ["propose", "job-001", "--changes", str(changes_path),
             "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "candidates": _run_cli(
            ["candidates", "job-001", "--json", "--data-dir", str(data_dir)],
            data_dir=data_dir),
        "bible": _run_cli(
            ["bible", "preview", "job-001", "--json", "--data-dir",
             str(data_dir)], data_dir=data_dir),
        "run": _run_cli(["run", str(dry_book), "--target", "English", "--preset", "standard",
                         "--dry-run", "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "export": _run_cli(["export", "job-001", "--working", "--dry-run", "--json",
                            "--output", str(dry_output), "--data-dir", str(data_dir)],
                           data_dir=data_dir),
        "snapshots": _run_cli(["snapshots", "job-001", "--json",
                               "--data-dir", str(data_dir)], data_dir=data_dir),
        "glossary": _run_cli(
            ["glossary", "list", "--project", CONTRACT_PROJECT_ID, "--json",
             "--data-dir", str(data_dir)], data_dir=data_dir),
        "tm": _run_cli(
            ["tm", "search", "--project", CONTRACT_PROJECT_ID, "--query", "quantum",
             "--json", "--data-dir", str(data_dir)], data_dir=data_dir),
        "style": _run_cli(
            ["style", "show", "--project", CONTRACT_PROJECT_ID, "--json",
             "--data-dir", str(data_dir)], data_dir=data_dir),
    }
    actual: dict[str, dict] = {}
    schemas = {entry["name"]: entry["result_schema"] for entry in schema_payload["commands"]}
    for command, result in result_by_command.items():
        expected_code = 3 if command == "propose" else 0
        assert result.returncode == expected_code, (command, result.stdout, result.stderr)
        payload = _json_stdout(result)
        assert payload["schema_version"] == 1
        assert payload["command"] == command
        _assert_matches_schema(payload, schemas[command], path=f"$.{command}")
        normalized = json.loads(json.dumps(payload, ensure_ascii=False))
        normalized["data_dir"] = "<DATA_DIR>" if normalized.get("data_dir") else None
        if command == "propose":
            if isinstance(normalized.get("validation"), dict):
                normalized["validation"]["data_dir"] = "<DATA_DIR>"
            for row in (normalized.get("created") or []) + (
                    normalized.get("accepted") or []) + (
                    normalized.get("would_create") or []):
                row["generated_at"] = "<TIMESTAMP>"
        if command == "candidates":
            for row in normalized.get("candidates") or []:
                row["generated_at"] = "<TIMESTAMP>"
        if command == "projects":
            rows = list(normalized.get("projects") or [])
            if isinstance(normalized.get("project"), dict):
                rows.append(normalized["project"])
            for row in rows:
                for key in ("created_at", "updated_at", "archived_at"):
                    if row.get(key):
                        row[key] = "<TIMESTAMP>"
            for key in ("created_at", "updated_at", "archived_at"):
                if normalized.get(key):
                    normalized[key] = "<TIMESTAMP>"
        if command == "doctor":
            normalized["checks"]["data_dir"]["path"] = "<DATA_DIR>"
            # OCR availability depends on the host (installed Tesseract/Paddle);
            # schema validation above locks the shape, values are host facts.
            normalized["ok"] = "<HOST>"
            normalized["checks"]["ocr"] = {
                "ok": "<HOST>", "local_available": "<HOST>",
                "remote_available": "<HOST>", "backends": "<HOST>",
            }
        if command == "run":
            normalized = _normalize_run_snapshot(
                normalized, platform=os.name,
                source=str(dry_book), data_dir=str(data_dir))
        if command == "export":
            normalized["output_dir"] = "<OUTPUT_DIR>"
            for item in normalized["files"]:
                item["path"] = f"<OUTPUT_DIR>/{item['name']}"
            for item in normalized.get("file_plan") or []:
                item["path"] = f"<OUTPUT_DIR>/{item['name']}"
        actual[command] = normalized

    assert SNAPSHOT_PATH.is_file(), (
        "缺少 schema 快照 fixture：tests/fixtures/cli/contract_snapshot.json")
    expected = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    assert actual == expected


def test_run_snapshot_normalizes_windows_paths_and_list2cmdline_quoting():
    source_posix = "/tmp/数据 目录/dry-run 样书.txt"
    data_posix = "/tmp/数据 目录/data dir 数据"
    source_nt = r"C:\工作区\张三\dry-run 样书.txt"
    data_nt = r"C:\工作区\张三\数据 目录"

    def payload(source: str, data_dir: str, command: str) -> dict:
        return {
            "command": "run",
            "data_dir": data_dir,
            "job_id": "9df74025d258ac39",
            "next_action": "gui:9df74025d258ac39/workbench",
            "plan": {"source": source, "segment_count": 2},
            "error": {"next_command": command},
        }

    posix_command = " ".join([
        "folith", "run", shlex.quote(source_posix),
        "--data-dir", shlex.quote(data_posix),
    ])
    nt_command = subprocess.list2cmdline([
        "folith", "run", source_nt, "--data-dir", data_nt,
    ])
    assert '"' in nt_command and "\\" in nt_command

    posix_norm = _normalize_run_snapshot(
        payload(source_posix, data_posix, posix_command),
        platform="posix", source=source_posix, data_dir=data_posix)
    nt_norm = _normalize_run_snapshot(
        payload(source_nt, data_nt, nt_command),
        platform="nt", source=source_nt, data_dir=data_nt)
    assert nt_norm == posix_norm
    assert nt_norm["plan"]["source"] == "<SOURCE>"
    assert nt_norm["data_dir"] == "<DATA_DIR>"
    assert nt_norm["error"]["next_command"] == (
        "folith run '<SOURCE>' --data-dir '<DATA_DIR>'")
    assert nt_norm["job_id"] == "9df74025d258ac39"
    assert nt_norm["next_action"] == "gui:9df74025d258ac39/workbench"


# ---------------------------------------------------------------------------
# errors and blocked status
# ---------------------------------------------------------------------------

def test_degraded_job_without_state_returns_schema_runtime(tmp_path):
    data_dir = tmp_path / "data"
    _make_job(data_dir, "job-degraded")
    (data_dir / "job-degraded" / "state.json").unlink()

    schema_payload = _json_stdout(_run_cli(["schema", "--json"]))
    schemas = {entry["name"]: entry["result_schema"]
               for entry in schema_payload["commands"]}
    runtime_required = schemas["status"]["properties"]["runtime"]["required"]
    assert set(runtime_required) == {
        "status", "status_label", "stage", "progress_done", "progress_total",
        "message", "detail", "available_actions", "primary_action", "error",
        "retryable", "updated_at",
    }

    for command in ("status", "show"):
        result = _run_cli(
            [command, "job-degraded", "--json", "--data-dir", str(data_dir)],
            data_dir=data_dir)
        assert result.returncode == 0, (command, result.stdout, result.stderr)
        payload = _json_stdout(result)
        _assert_matches_schema(payload, schemas[command], path=f"$.{command}")
        assert payload["summary"]["job_id"] == "job-degraded"
        assert payload["runtime"] == {
            "status": "",
            "status_label": "",
            "stage": "",
            "progress_done": None,
            "progress_total": None,
            "message": "",
            "detail": "",
            "available_actions": [],
            "primary_action": None,
            "error": "",
            "retryable": False,
            "updated_at": None,
        }
        assert payload["can_deliver"] is False


@pytest.mark.parametrize("command", ["show", "status", "usage"])
def test_job_not_found_exits_2_with_stable_error(tmp_path, command):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    result = _run_cli(
        [command, "missing-job-id", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert result.returncode == 2
    payload = _json_stdout(result)
    error = payload["error"]
    assert error["code"] == "job_not_found"
    assert error["hint"]
    assert error["next_command"].startswith("folith ")
    assert payload["schema_version"] == 1


def test_data_dir_unusable_exits_2_and_never_switches_or_creates(tmp_path):
    missing = tmp_path / "不存在 的目录"
    result = _run_cli(["jobs", "--json", "--data-dir", str(missing)],
                      data_dir=tmp_path / "other-temp")
    assert result.returncode == 2
    payload = _json_stdout(result)
    assert payload["error"]["code"] == "data_dir_unusable"
    assert payload["error"]["hint"]
    assert payload["error"]["next_command"].startswith("folith ")
    assert not missing.exists(), "unusable data dir must not be silently created"

    not_a_dir = tmp_path / "file.txt"
    not_a_dir.write_text("plain file", encoding="utf-8")
    file_result = _run_cli(["jobs", "--json", "--data-dir", str(not_a_dir)],
                           data_dir=tmp_path / "other-temp")
    assert file_result.returncode == 2
    file_payload = _json_stdout(file_result)
    assert file_payload["error"]["code"] == "data_dir_unusable"
    assert not_a_dir.read_text(encoding="utf-8") == "plain file"


def test_blocked_job_status_still_exits_0_and_points_to_gui_review(tmp_path):
    data_dir = tmp_path / "data"
    _make_job(data_dir, "job-blocked", state_overrides={
        "findings": [{
            "type": "check", "severity": "blocking", "segment_index": 0,
            "summary": "必须处理的问题", "resolved": False,
        }],
    })
    result = _run_cli(
        ["status", "job-blocked", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert result.returncode == 0
    payload = _json_stdout(result)
    assert payload["blocking_count"] >= 1
    assert payload["can_deliver"] is False
    assert payload["next_action"] == "gui:job-blocked/review"


def test_delivery_label_and_reason_codes_agree_when_cannot_deliver(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider_config(data_dir)
    _make_job(data_dir, "job-review", state_overrides={
        "paras": ["Crown", "Crown", "Untranslated"],
        "pairs": [
            {"source": "Crown", "target": "皇冠"},
            {"source": "Crown", "target": "皇冠社"},
            {"source": "Untranslated", "target": ""},
        ],
        "delivery_status": "review_required",
        "delivery_validation": {
            "status": "review_required",
            "blocking": False,
            "issues": [{
                "code": "empty_target", "message": "该段尚无译文，导出时译文留空",
                "severity": "actionable", "segment_index": 2,
            }],
        },
        "entity_registry": [{
            "source_form": "Crown", "preferred_target": "皇冠",
            "entity_type": "organization", "status": "observed", "confidence": 0.8,
            "observations": [
                {"target": "皇冠", "segment_id": "s0", "provenance": "model_suggested"},
                {"target": "皇冠社", "segment_id": "s1", "provenance": "model_suggested"},
            ],
        }],
    })
    shown = _json_stdout(_run_cli(
        ["show", "job-review", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    delivery = shown["delivery"]
    assert shown["can_deliver"] is False and delivery["can_deliver"] is False
    assert delivery["status_label"] != "可以冻结交付"
    assert delivery["status_label"] == "待审校"
    assert shown["reason_codes"] == delivery["reason_codes"]
    assert {"empty_target", "validation_blocked", "unresolved_blocking_findings",
            "entity_conflicts", "review_required"} <= set(
        delivery["reason_codes"])
    assert delivery["issues"]
    assert any("尚无译文" in item or "实体冲突" in item for item in delivery["issues"])

    status = _json_stdout(_run_cli(
        ["status", "job-review", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert status["can_deliver"] is False
    assert status["reason_codes"] == delivery["reason_codes"]
    assert status["delivery"]["status_label"] == delivery["status_label"]
    assert status["delivery"]["issues"] == delivery["issues"]
    for command in ("show", "status"):
        human = _run_cli([command, "job-review", "--data-dir", str(data_dir)],
                         data_dir=data_dir)
        assert human.returncode == 0, (command, human.stdout, human.stderr)
        assert "不可交付原因：" in human.stdout
        assert ("尚无译文" in human.stdout or "实体冲突" in human.stdout
                or "审校" in human.stdout)


# ---------------------------------------------------------------------------
# commands and usage semantics
# ---------------------------------------------------------------------------

def test_jobs_show_status_and_filters(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider_config(data_dir)
    _make_job(data_dir, "job-a", filename="第一本.docx", state_overrides={
        "project_id": "project-a",
    })
    _make_job(data_dir, "job-b", filename="第二本.epub", state_overrides={
        "project_id": "project-b",
        "findings": [{
            "type": "check", "severity": "blocking", "segment_index": 0,
            "summary": "阻断", "resolved": False,
        }],
    })
    all_jobs = _json_stdout(_run_cli(
        ["jobs", "--json", "--data-dir", str(data_dir)], data_dir=data_dir))
    assert all_jobs["count"] == 2
    assert {row["job_id"] for row in all_jobs["jobs"]} == {"job-a", "job-b"}

    project_jobs = _json_stdout(_run_cli(
        ["jobs", "--json", "--project", "project-a", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert [row["job_id"] for row in project_jobs["jobs"]] == ["job-a"]

    show = _json_stdout(_run_cli(
        ["show", "job-b", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert show["job_id"] == "job-b"
    assert show["summary"]["filename"] == "第二本.epub"
    assert show["blockers"] and show["blockers"][0]["severity"] == "blocking"
    assert show["available_actions"] == show["runtime"]["available_actions"]
    assert show["effective_settings"]["target_lang"]["source"] == "job_state"
    assert show["effective_settings"]["target_lang"]["value"] == "English"
    assert show["effective_settings"]["provider"]["source"] == "provider_profile"
    assert show["effective_settings"]["api_key"]["value"] == "***"
    assert show["next_action"] == "gui:job-b/review"


def test_usage_separates_reported_and_estimated_and_keeps_unknown_null(tmp_path):
    data_dir = tmp_path / "data"
    ledger = _ledger_with_mixed_calls()
    state = _make_job(data_dir, "job-usage", ledger=ledger)
    payload = _json_stdout(_run_cli(
        ["usage", "job-usage", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert payload["available"] is True
    assert payload["calls"] == 2
    reported = payload["reported"]
    estimated = payload["estimated"]
    assert reported["calls"] == 1
    assert reported["prompt_tokens"] == 100
    assert reported["completion_tokens"] == 20
    assert reported["total_tokens"] == 120
    assert reported["cached_tokens"] == 40
    assert reported["reasoning_tokens"] == 7
    assert estimated["calls"] == 1
    assert estimated["prompt_tokens"] > 0
    assert estimated["completion_tokens"] > 0
    assert estimated["total_tokens"] > 0
    # Same record as #878: task_usage.usage_view classification agrees.
    from folith import task_usage

    view = task_usage.usage_view(state["llm_usage"])
    assert payload["calls"] == view["calls"]
    assert reported["calls"] == view["exact_calls"]
    assert estimated["calls"] == view["estimated_calls"]
    assert payload["roles"] == view["roles"]
    assert payload["models"] == view["models"]

    # A job without any usage ledger: every unknown token count is null, not 0.
    _make_job(data_dir, "job-no-usage")
    empty = _json_stdout(_run_cli(
        ["usage", "job-no-usage", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert empty["available"] is False
    assert empty["calls"] == 0
    for field in ("prompt_tokens", "completion_tokens", "total_tokens",
                  "cached_tokens", "reasoning_tokens"):
        assert empty["reported"][field] is None
    assert empty["estimated"]["calls"] == 0
    for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
        assert empty["estimated"][field] is None


def test_usage_optional_provider_fields_stay_null_when_unreported(tmp_path):
    data_dir = tmp_path / "data"
    ledger = usage_module.empty_usage()
    usage_module.record_call(
        ledger, role="translation", provider="OpenAI", model="gpt-5",
        system_prompt="s", user_prompt="u", completion="ok",
        usage={"prompt_tokens": 50, "completion_tokens": 10},
        success=True)
    _make_job(data_dir, "job-partial", ledger=ledger)
    payload = _json_stdout(_run_cli(
        ["usage", "job-partial", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir))
    assert payload["reported"]["prompt_tokens"] == 50
    assert payload["reported"]["completion_tokens"] == 10
    assert payload["reported"]["total_tokens"] == 60  # derived from prompt + completion
    assert payload["reported"]["cached_tokens"] is None
    assert payload["reported"]["reasoning_tokens"] is None


# ---------------------------------------------------------------------------
# secret scanning
# ---------------------------------------------------------------------------

def test_show_redacts_url_credentials_in_json_and_human_output(tmp_path):
    cases = [
        ("userinfo", f"https://relay-user:{URL_PASSWORD_AUTH}@relay.invalid/v1",
         (URL_PASSWORD_AUTH,)),
        ("query_key", f"https://relay.invalid/v1?key={URL_QUERY_AUTH}",
         (URL_QUERY_AUTH,)),
        ("query_api_key", f"https://relay.invalid/v1?api_key={URL_QUERY_AUTH}",
         (URL_QUERY_AUTH,)),
    ]
    for label, base_url, tokens in cases:
        data_dir = tmp_path / f"data-{label}"
        _write_provider_config(data_dir, base_url=base_url)
        job_id = f"job-url-{label}"
        _make_job(data_dir, job_id)
        invocations = [
            ["show", job_id, "--json", "--data-dir", str(data_dir)],
            ["show", job_id, "--data-dir", str(data_dir)],
            ["status", job_id, "--json", "--data-dir", str(data_dir)],
        ]
        results = []
        for args in invocations:
            result = _run_cli(args, data_dir=data_dir)
            assert result.returncode == 0, (args, result.stdout, result.stderr)
            stream = result.stdout + "\n" + result.stderr
            for token in tokens:
                assert token not in stream, f"{token} leaked by {args}"
            results.append((args, result))

        json_payload = _json_stdout(results[0][1])
        settings = json_payload["effective_settings"]
        assert settings["translator_base_url"] == {
            "value": "https://relay.invalid/v1", "source": "provider_profile"}
        human = results[1][1].stdout
        assert "translator_base_url" in human
        assert "https://relay.invalid/v1" in human
        assert URL_PASSWORD_AUTH not in human and URL_QUERY_AUTH not in human


def test_show_redacts_legacy_state_base_url_credentials(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "OpenAI", "model": "gpt-5", "api_key": SYNTHETIC_KEY,
    }), encoding="utf-8")
    _make_job(data_dir, "job-state-url", state_overrides={
        "pipeline_config": {
            "provider": "OpenAI", "model": "gpt-5",
            "translator_base_url": (f"https://legacy-user:{STATE_URL_PASSWORD}"
                                    f"@legacy.invalid/v1?token={STATE_URL_QUERY}"),
        },
    })
    for args in (
        ["show", "job-state-url", "--json", "--data-dir", str(data_dir)],
        ["show", "job-state-url", "--data-dir", str(data_dir)],
    ):
        result = _run_cli(args, data_dir=data_dir)
        assert result.returncode == 0, (args, result.stdout, result.stderr)
        stream = result.stdout + "\n" + result.stderr
        for token in (STATE_URL_PASSWORD, STATE_URL_QUERY):
            assert token not in stream, f"{token} leaked by {args}"
    json_result = _run_cli(
        ["show", "job-state-url", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    settings = _json_stdout(json_result)["effective_settings"]
    assert settings["translator_base_url"]["value"] == "https://legacy.invalid/v1"


def test_connections_only_lists_public_fields(tmp_path):
    row = {"id": "c1", "name": "翻译", "model": "gpt-5", "reasoning_effort": "high"}
    profile = {"reasoning_effort": "low", "connections": [
        {**row, "api_key": SYNTHETIC_KEY, "base_url": "https://private.invalid"},
        {"id": "c2", "name": "备用", "model": "gpt-5"},
    ]}
    (tmp_path / "provider_config.json").write_text(json.dumps(profile), encoding="utf-8")
    before = _tree_snapshot(tmp_path)
    for flags in (["--json"], []):
        result = _run_cli(["connections", "--data-dir", str(tmp_path), *flags], data_dir=tmp_path)
        assert result.returncode == 0, result.stderr
        assert SYNTHETIC_KEY not in result.stdout + result.stderr
        assert "private.invalid" not in result.stdout + result.stderr
        if flags:
            payload = _json_stdout(result)
            assert payload["count"] == 2
            assert payload["connections"] == [
                row, {**row, "id": "c2", "name": "备用", "reasoning_effort": "low"}]
        else:
            assert "翻译" in result.stdout and "high" in result.stdout
    assert _tree_snapshot(tmp_path) == before


def test_wait_and_doctor_are_implemented(tmp_path):
    assert "wait" in IMPLEMENTED_COMMANDS and "doctor" in IMPLEMENTED_COMMANDS
    missing = _run_cli(["wait", "absent", "--json"], data_dir=tmp_path)
    assert missing.returncode == 2
    assert _json_stdout(missing)["error"]["code"] == "job_not_found"
    doctor = _run_cli(["doctor", "--json"], data_dir=tmp_path)
    assert doctor.returncode == 0
    payload = _json_stdout(doctor)
    assert payload["command"] == "doctor"
    assert set(payload["checks"]) == {"data_dir", "connections", "privacy", "ocr"}


def test_synthetic_key_scan_is_zero_on_stdout_and_stderr(tmp_path):
    data_dir = _build_contract_fixture(tmp_path)
    secrets = {SYNTHETIC_KEY, SYNTHETIC_KEY + "-reviewer",
               URL_PASSWORD_AUTH, URL_QUERY_AUTH}
    invocations = [
        ["jobs", "--json", "--data-dir", str(data_dir)],
        ["show", "job-001", "--json", "--data-dir", str(data_dir)],
        ["status", "job-001", "--json", "--data-dir", str(data_dir)],
        ["usage", "job-001", "--json", "--data-dir", str(data_dir)],
        ["schema", "--json", "--data-dir", str(data_dir)],
        ["segments", "job-001", "--json", "--data-dir", str(data_dir)],
        ["findings", "job-001", "--json", "--data-dir", str(data_dir)],
        ["consistency", "job-001", "--json", "--data-dir", str(data_dir)],
        ["names", "job-001", "--json", "--data-dir", str(data_dir)],
        ["validate", "job-001", "--json", "--data-dir", str(data_dir)],
        ["show", "missing", "--json", "--data-dir", str(data_dir)],
        ["jobs", "--json", "--data-dir", str(tmp_path / "missing")],
    ]
    for args in invocations:
        result = _run_cli(args, data_dir=data_dir)
        stream = result.stdout + "\n" + result.stderr
        for secret in secrets:
            assert secret not in stream, f"{secret} leaked by {args}"


# ---------------------------------------------------------------------------
# Unicode, spaces and pipes
# ---------------------------------------------------------------------------

def test_chinese_and_space_paths_work_through_a_pipe(tmp_path):
    data_dir = tmp_path / "数据 目录 with space"
    _write_provider_config(data_dir)
    _make_job(data_dir, "job-zh", filename="中文 书名.epub")
    resolved = str(data_dir.resolve())
    result = _run_cli(
        ["show", "job-zh", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert result.returncode == 0
    payload = _json_stdout(result)
    assert payload["data_dir"] == resolved
    assert "数据 目录" in payload["data_dir"]
    assert payload["summary"]["filename"] == "中文 书名.epub"
    assert payload["job_id"] == "job-zh"

    # stdout piped into another process is still one complete JSON object.
    first = subprocess.Popen(
        [sys.executable, "-m", "folith.cli", "status", "job-zh", "--json",
         "--data-dir", str(data_dir)],
        cwd=str(ROOT), env=_env(data_dir), stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8")
    second = subprocess.Popen(
        [sys.executable, "-c",
         "import json, sys; data = json.load(sys.stdin); "
         "print(data['schema_version'], data['job_id'])"],
        cwd=str(ROOT), env=_env(data_dir), stdin=first.stdout,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8")
    assert first.stdout is not None
    first.stdout.close()
    out, err = second.communicate(timeout=60)
    first.wait(timeout=60)
    assert first.returncode == 0, err
    assert second.returncode == 0, err
    assert out.strip() == "1 job-zh"


# ---------------------------------------------------------------------------
# read-only guarantee
# ---------------------------------------------------------------------------

def test_read_only_commands_leave_data_dir_files_and_hashes_unchanged(tmp_path):
    data_dir = _build_contract_fixture(tmp_path)
    before = _tree_snapshot(data_dir)
    commands = [
        ["jobs", "--json", "--data-dir", str(data_dir)],
        ["jobs", "--status", "idle", "--json", "--data-dir", str(data_dir)],
        ["show", "job-001", "--json", "--data-dir", str(data_dir)],
        ["status", "job-001", "--json", "--data-dir", str(data_dir)],
        ["usage", "job-001", "--json", "--data-dir", str(data_dir)],
        ["schema", "--json", "--data-dir", str(data_dir)],
        ["show", "does-not-exist", "--json", "--data-dir", str(data_dir)],
        ["segments", "job-001", "--json", "--data-dir", str(data_dir)],
        ["segments", "job-001", "--jsonl", "--data-dir", str(data_dir)],
        ["findings", "job-001", "--json", "--data-dir", str(data_dir)],
        ["consistency", "job-001", "--json", "--data-dir", str(data_dir)],
        ["findings", "job-001", "--jsonl", "--data-dir", str(data_dir)],
        ["names", "job-001", "--json", "--data-dir", str(data_dir)],
        ["validate", "job-001", "--json", "--data-dir", str(data_dir)],
        ["snapshots", "job-001", "--json", "--data-dir", str(data_dir)],
        ["snapshots", "job-001", "--version", "99", "--json", "--data-dir", str(data_dir)],
    ]
    for args in commands:
        result = _run_cli(args, data_dir=data_dir)
        assert result.returncode in (0, 2, 5), (args, result.stdout, result.stderr)
    assert _tree_snapshot(data_dir) == before


def test_read_only_commands_on_empty_dir_create_nothing(tmp_path):
    data_dir = tmp_path / "empty 数据"
    data_dir.mkdir()
    before = _tree_snapshot(data_dir)
    for args in (
        ["jobs", "--json", "--data-dir", str(data_dir)],
        ["status", "absent", "--json", "--data-dir", str(data_dir)],
        ["show", "absent", "--json", "--data-dir", str(data_dir)],
        ["usage", "absent", "--json", "--data-dir", str(data_dir)],
        ["schema", "--json", "--data-dir", str(data_dir)],
    ):
        result = _run_cli(args, data_dir=data_dir)
        assert result.returncode in (0, 2)
    assert _tree_snapshot(data_dir) == before


def test_human_and_error_output_are_key_free(tmp_path):
    data_dir = _build_contract_fixture(tmp_path)
    for args in (
        ["jobs", "--data-dir", str(data_dir)],
        ["status", "job-001", "--data-dir", str(data_dir)],
        ["show", "job-001", "--data-dir", str(data_dir)],
        ["usage", "job-001", "--data-dir", str(data_dir)],
        ["schema"],
        ["segments", "job-001", "--data-dir", str(data_dir)],
        ["findings", "job-001", "--data-dir", str(data_dir)],
        ["consistency", "job-001", "--data-dir", str(data_dir)],
        ["names", "job-001", "--data-dir", str(data_dir)],
        ["validate", "job-001", "--data-dir", str(data_dir)],
        ["snapshots", "job-001", "--data-dir", str(data_dir)],
        ["status", "missing", "--data-dir", str(data_dir)],
    ):
        result = _run_cli(args, data_dir=data_dir)
        assert result.returncode in (0, 2)
        stream = result.stdout + "\n" + result.stderr
        for token in (SYNTHETIC_KEY, URL_PASSWORD_AUTH, URL_QUERY_AUTH):
            assert token not in stream
    err_result = _run_cli(
        ["status", "missing", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert err_result.returncode == 2
    assert "job_not_found" in err_result.stderr
    assert err_result.stdout == ""


def test_product_never_imports_the_fitz_alias():
    """``import fitz`` prints a deprecation line on stdout and breaks ``--json`` output."""
    root = Path(__file__).resolve().parents[1]
    pattern = re.compile(r"^\s*(?:import fitz\b|from fitz\b)|LazyModule\(['\"]fitz", re.MULTILINE)
    sources = [root / "core.py", *(root / "folith").rglob("*.py")]
    assert [str(path.relative_to(root)) for path in sources
            if pattern.search(path.read_text(encoding="utf-8"))] == []
