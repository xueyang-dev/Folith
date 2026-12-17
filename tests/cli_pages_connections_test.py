"""#1023: PDF page range on CLI run and CLI-created model connections.

The API key is read from the environment variable named on the command line and
must never appear in argv, CLI output, events, task state, or job logs.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

KEY = "SYNTHETIC-OC180-CONN-SECRET-5e91c2"
KEY_ENV = "OC180_TEST_API_KEY"
FIXED_STAMP = "2026-12-17T00:00:00+00:00"

_FAKE_PAGES_RUN = r'''
import json
import sys
import pymupdf
import core
from folith.application import cli_run
from folith.cli import main

def fake_start(job_id, values, **kwargs):
    state = core.load_job_state(job_id) or core.new_job_state(kwargs.get("filename") or "book.pdf")
    data = core.load_source(job_id)
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        texts = [page.get_text().strip() for page in doc]
    state.update({
        "target_lang": state.get("target_lang") or "English",
        "report_enabled": False, "enable_annotate": False,
        "p1_done": True, "p2_done": True, "delivery_status": "draft",
        "paras": texts,
        "pairs": [{"source": text, "target": "translated " + text,
                   "reviewed": True, "target_provenance": "reviewed"}
                  for text in texts],
        "findings": [],
    })
    cfg = {k: False for k in core.DELIVERY_CONFIG_DEFAULTS}
    cfg.update({"deliver_tbx": True, "deliver_jsonl": True})
    state["delivery_config"] = core.normalize_delivery_config(cfg, enable_report=False)
    core.save_job_state(job_id, state)
    try:
        (core.job_dir(job_id) / "runtime_state.json").unlink()
    except OSError:
        pass
    print(json.dumps({"source_pages": len(texts), "source_texts": texts}, ensure_ascii=False), file=sys.stderr)
    return True

cli_run.start_job = fake_start
sys.exit(main(sys.argv[1:]))
'''


def _env(data_dir: Path, *, key: str | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env["FOLITH_OUTPUT_DIR"] = str(data_dir)
    env.pop(KEY_ENV, None)
    if key is not None:
        env[KEY_ENV] = key
    return env


def _run_cli(args: list[str], *, data_dir: Path,
             script: str | None = None, key: str | None = None
             ) -> subprocess.CompletedProcess[str]:
    env = _env(data_dir, key=key)
    command = ([sys.executable, "-m", "folith.cli", *args] if script is None
               else [sys.executable, "-c", script, *args])
    return subprocess.run(
        command, cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json_stdout(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


def _events(result: subprocess.CompletedProcess[str]) -> list[dict]:
    rows = []
    for line in result.stderr.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        assert isinstance(event, dict)
        assert "type" in event and "job_id" in event
        rows.append(event)
    assert rows and rows[0]["type"] == "started"
    assert rows[-1]["type"] == "finished"
    return rows


def _make_pdf(path: Path, pages: int = 4) -> Path:
    import pymupdf

    doc = pymupdf.open()
    try:
        for index in range(1, pages + 1):
            page = doc.new_page()
            page.insert_text((72, 72), f"Unique page {index} source sentence.")
        doc.save(str(path))
    finally:
        doc.close()
    return path


def _assert_no_secret(root: Path, secret: str, *,
                      skip_provider_config: bool = True) -> None:
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if skip_provider_config and path.name == "provider_config.json":
            continue
        assert secret.encode("utf-8") not in path.read_bytes(), path


def _add_connection(data_dir: Path, *, name: str = "译者",
                    provider: str = "OpenAI", model: str = "gpt-5",
                    env_name: str = KEY_ENV, extra: list[str] | None = None,
                    key: str | None = KEY,
                    events: bool = False) -> subprocess.CompletedProcess[str]:
    args = ["connections", "add", "--name", name, "--provider", provider,
            "--model", model, "--api-key-env", env_name, "--json",
            "--data-dir", str(data_dir), *(extra or [])]
    if events:
        args += ["--events", "jsonl"]
    return _run_cli(args, data_dir=data_dir, key=key)


def test_connections_add_saves_connection_without_leaking_key_or_writing_it_elsewhere(tmp_path):
    data_dir = tmp_path / "clean data"
    data_dir.mkdir()
    result = _add_connection(data_dir, events=True)
    assert result.returncode == 0, (result.stdout, result.stderr)
    stream = result.stdout + "\n" + result.stderr
    assert KEY not in stream
    payload = _json_stdout(result)
    assert payload["schema_version"] == 1 and payload["command"] == "connections"
    assert payload["count"] == 1 and len(payload["connections"]) == 1
    row = payload["connections"][0]
    assert set(row) == {"id", "name", "model", "reasoning_effort"}
    assert row["name"] == "译者" and row["model"] == "gpt-5"
    assert row["id"]
    events = _events(result)
    assert all(event["type"] in {"started", "finished"} for event in events)
    assert KEY not in result.stderr

    saved = json.loads((data_dir / "provider_config.json").read_text(encoding="utf-8"))
    assert saved["connections"][0]["api_key"] == KEY
    assert saved["connection_roles"]["translation"] == row["id"]
    if os.name != "nt":
        assert stat.S_IMODE((data_dir / "provider_config.json").stat().st_mode) == 0o600

    for flags in (["--json"], []):
        listed = _run_cli(["connections", "--data-dir", str(data_dir), *flags],
                          data_dir=data_dir)
        assert listed.returncode == 0, listed.stderr
        assert KEY not in listed.stdout + listed.stderr
        if flags:
            assert _json_stdout(listed)["connections"] == [row]
        else:
            assert "译者" in listed.stdout and "gpt-5" in listed.stdout

    doctor = _run_cli(["doctor", "--json", "--data-dir", str(data_dir)],
                      data_dir=data_dir)
    assert doctor.returncode == 0, doctor.stderr
    assert KEY not in doctor.stdout + doctor.stderr
    doctor_payload = _json_stdout(doctor)
    assert doctor_payload["checks"]["connections"]["ok"] is True
    assert doctor_payload["checks"]["connections"]["default"]["label"] == "译者"

    pdf = _make_pdf(tmp_path / "book.pdf", pages=3)
    dry = _run_cli(
        ["run", str(pdf), "--pages", "2-3", "--dry-run", "--json",
         "--events", "jsonl", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    assert KEY not in dry.stdout + dry.stderr
    dry_payload = _json_stdout(dry)
    plan = dry_payload["plan"]
    assert plan["connection"] == "译者" and plan["provider"] == "OpenAI"
    assert plan["model"] == "gpt-5" and plan["page_range"] == "2-3"
    dry_events = _events(dry)
    assert [event["type"] for event in dry_events][0] == "started"
    assert dry_events[-1]["type"] == "finished" and KEY not in dry.stderr
    _assert_no_secret(data_dir, KEY)
    # No task files were written by dry-run.
    assert not any(path.is_dir() for path in data_dir.iterdir()
                   if path.name != "provider_config.json")


def test_connections_add_failures_never_write_config_or_leak_secret(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    missing = _add_connection(data_dir, key=None)
    assert missing.returncode == 2
    assert KEY not in missing.stdout + missing.stderr
    assert _json_stdout(missing)["error"]["code"] == "connection_missing"
    assert not (data_dir / "provider_config.json").exists()

    for args, code in (
        (["--provider", "OpenAI", "--model", "gpt-5", "--api-key-env", KEY_ENV], "invalid_arguments"),
        (["--name", "x", "--model", "gpt-5", "--api-key-env", KEY_ENV], "invalid_arguments"),
        (["--name", "x", "--provider", "OpenAI", "--api-key-env", KEY_ENV], "invalid_arguments"),
        (["--name", "x", "--provider", "Not A Provider", "--model", "m",
          "--api-key-env", KEY_ENV], "invalid_arguments"),
    ):
        result = _run_cli(["connections", "add", *args, "--json", "--data-dir", str(data_dir)],
                          data_dir=data_dir, key=KEY)
        assert result.returncode == 2, (args, result.stdout, result.stderr)
        assert _json_stdout(result)["error"]["code"] == code
        assert KEY not in result.stdout + result.stderr
        assert not (data_dir / "provider_config.json").exists()


def test_run_pages_imports_only_range_records_it_and_reuses_same_task(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    added = _add_connection(data_dir)
    assert added.returncode == 0, added.stderr
    pdf = _make_pdf(tmp_path / "book.pdf", pages=4)
    out_dir = tmp_path / "export"

    dry = _run_cli(["run", str(pdf), "--pages", "2-3", "--dry-run", "--json",
                    "--data-dir", str(data_dir)], data_dir=data_dir)
    assert dry.returncode == 0, dry.stderr
    planned_job = _json_stdout(dry)["job_id"]
    assert not (data_dir / planned_job).exists()

    first = _run_cli(
        ["run", str(pdf), "--pages", "2-3", "--json", "--events", "jsonl",
         "--data-dir", str(data_dir)], data_dir=data_dir, script=_FAKE_PAGES_RUN)
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert KEY not in first.stdout + first.stderr
    payload = _json_stdout(first)
    assert payload["job_id"] == planned_job
    assert payload["reused"] is False
    # The fake start reports the cropped source's pages as JSON on stderr.
    page_report = next(json.loads(line) for line in first.stderr.splitlines()
                       if line.startswith("{") and '"source_pages"' in line)
    assert page_report["source_pages"] == 2
    assert page_report["source_texts"] == [
        "Unique page 2 source sentence.", "Unique page 3 source sentence."]

    job_dir = data_dir / payload["job_id"]
    state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    assert state["page_range"] == "2-3"
    assert state["paras"] == ["Unique page 2 source sentence.",
                              "Unique page 3 source sentence."]
    _assert_no_secret(job_dir, KEY)

    shown = _run_cli(["show", payload["job_id"], "--json", "--data-dir", str(data_dir)],
                     data_dir=data_dir)
    assert shown.returncode == 0, shown.stderr
    assert KEY not in shown.stdout + shown.stderr
    show_payload = _json_stdout(shown)
    assert show_payload["page_range"] == "2-3"
    shown_human = _run_cli(["show", payload["job_id"], "--data-dir", str(data_dir)],
                           data_dir=data_dir)
    assert shown_human.returncode == 0, shown_human.stderr
    assert "2-3" in shown_human.stdout and KEY not in shown_human.stdout + shown_human.stderr

    exported = _run_cli(
        ["export", payload["job_id"], "--working", "--dry-run", "--json",
         "--output", str(out_dir), "--data-dir", str(data_dir)], data_dir=data_dir)
    assert exported.returncode == 0, (exported.stdout, exported.stderr)
    assert KEY not in exported.stdout + exported.stderr
    assert _json_stdout(exported)["dry_run"] is True

    again = _run_cli(
        ["run", str(pdf), "--pages", "2-3", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir, script=_FAKE_PAGES_RUN)
    assert again.returncode == 0, (again.stdout, again.stderr)
    second = _json_stdout(again)
    assert second["reused"] is True and second["job_id"] == payload["job_id"]
    assert KEY not in again.stdout + again.stderr


@pytest.mark.parametrize("pages,source_kind", [
    ("3-2", "pdf"), ("2-9", "pdf"), ("0-2", "pdf"), ("abc", "pdf"),
    ("1-2", "txt"),
])
def test_run_pages_rejects_invalid_ranges_and_non_pdf_before_writing(tmp_path, pages, source_kind):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    added = _add_connection(data_dir)
    assert added.returncode == 0, added.stderr
    source = (_make_pdf(tmp_path / "book.pdf", pages=4) if source_kind == "pdf"
              else (tmp_path / "book.txt"))
    if source_kind == "txt":
        source.write_text("hello\n", encoding="utf-8")
    before = sorted(p.name for p in data_dir.iterdir())
    result = _run_cli(
        ["run", str(source), "--pages", pages, "--dry-run", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 2, (pages, source_kind, result.stdout, result.stderr)
    assert KEY not in result.stdout + result.stderr
    assert _json_stdout(result)["error"]["code"] == "invalid_arguments"
    assert sorted(p.name for p in data_dir.iterdir()) == before


def test_connections_add_does_not_accept_secret_in_argv_and_supports_local_gateway(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    help_result = _run_cli(["connections", "add", "--help"], data_dir=data_dir)
    assert help_result.returncode == 0
    assert "--api-key-env" in help_result.stdout
    assert "--api-key " not in help_result.stdout
    added = _add_connection(
        data_dir, name="local", provider="Local Gateway", model="local-model",
        env_name="SHOULD_BE_IGNORED",
        extra=["--base-url", "http://127.0.0.1:1234/v1"], key=None)
    # Passing --api-key-env with an unset variable is rejected rather than
    # silently saving a keyless local connection.
    assert added.returncode == 2
    assert not (data_dir / "provider_config.json").exists()
    added = _run_cli(
        ["connections", "add", "--name", "local", "--provider", "Local Gateway",
         "--model", "local-model", "--base-url", "http://127.0.0.1:1234/v1",
         "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert added.returncode == 0, (added.stdout, added.stderr)
    row = _json_stdout(added)["connections"][0]
    assert row["name"] == "local" and row["model"] == "local-model"
    saved = json.loads((data_dir / "provider_config.json").read_text(encoding="utf-8"))
    assert saved["connections"][0]["api_key"] == ""
    assert saved["connections"][0]["base_url"] == "http://127.0.0.1:1234/v1"


# ---------------------------------------------------------------------------
# OC-190 B1: secret/argparse leaks
# ---------------------------------------------------------------------------

def _assert_no_file(data_dir: Path, name: str = "provider_config.json") -> None:
    assert not (data_dir / name).exists()


def test_api_key_flag_abbreviation_and_parse_errors_never_echo_secret(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    common = ["connections", "add", "--name", "c", "--provider", "OpenAI",
              "--model", "gpt-5", "--api-key", KEY, "--data-dir", str(data_dir)]
    for tail in (["--json"], []):
        result = _run_cli([*common, *tail], data_dir=data_dir)
        assert result.returncode == 2
        assert KEY not in result.stdout + result.stderr
        assert not (data_dir / "provider_config.json").exists()
        if tail:
            assert _json_stdout(result)["error"]["code"] == "invalid_arguments"

    events_result = _run_cli(
        [*common, "--events", "jsonl"], data_dir=data_dir)
    assert events_result.returncode == 2
    assert KEY not in events_result.stdout + events_result.stderr
    assert _json_stdout(events_result)["error"]["code"] == "invalid_arguments"
    events = _events(events_result)
    assert {event["type"] for event in events} == {"started", "finished"}
    assert events[-1]["error_code"] == "invalid_arguments"
    assert not (data_dir / "provider_config.json").exists()


def test_api_key_env_rejects_invalid_names_and_never_echoes_input(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    for env_name, code in (
        (KEY, "invalid_arguments"),  # hyphens make this a secret, not an env name
        ("SYNTHETIC_OC190_SECRET_123", "connection_missing"),  # valid-looking secret, unset
        ("OC190_UNSET_ENV_NAME", "connection_missing"),  # ordinary unset variable
    ):
        result = _run_cli(
            ["connections", "add", "--name", "c", "--provider", "OpenAI",
             "--model", "gpt-5", "--api-key-env", env_name, "--json",
             "--data-dir", str(data_dir)], data_dir=data_dir)
        assert result.returncode == 2, (env_name, result.stdout, result.stderr)
        assert env_name not in result.stdout + result.stderr
        assert _json_stdout(result)["error"]["code"] == code
        assert not (data_dir / "provider_config.json").exists()


# ---------------------------------------------------------------------------
# OC-190 B2: connections add must not overwrite existing/legacy/corrupt config
# ---------------------------------------------------------------------------

def test_connections_add_preserves_legacy_top_level_defaults_and_unknown_keys(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    legacy = {
        "provider": "OpenAI",
        "model": "legacy-model",
        "api_key": "LEGACY-SYNTH-KEY-OC190",
        "base_url": "https://legacy.invalid/v1",
        "reasoning_effort": "high",
        "extra_top": {"keep": True, "note": "legacy"},
        "reviewer": {
            "provider": "DeepSeek", "model": "reviewer-model",
            "api_key": "LEGACY-REVIEWER-KEY-OC190",
            "base_url": "https://reviewer.invalid/v1",
            "extra_reviewer": "keep",
        },
    }
    config_path = data_dir / "provider_config.json"
    config_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    added = _add_connection(data_dir, name="新连接")
    assert added.returncode == 0, (added.stdout, added.stderr)
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    for key, value in legacy.items():
        assert saved[key] == value, key
    assert len(saved["connections"]) == 1
    assert saved["connections"][0]["name"] == "新连接"
    assert "connection_roles" not in saved or \
        saved["connection_roles"].get("translation") != saved["connections"][0]["id"]

    dry = _run_cli(["run", "book.txt", "--dry-run", "--json",
                    "--data-dir", str(data_dir)], data_dir=data_dir)
    # Dry-run may reject missing source before connection resolution only if
    # path missing; create a tiny source file so the legacy default is planned.
    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    dry = _run_cli(["run", str(book), "--dry-run", "--json",
                    "--data-dir", str(data_dir)], data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    assert _json_stdout(dry)["plan"]["provider"] == "OpenAI"
    assert _json_stdout(dry)["plan"]["model"] == "legacy-model"
    assert "LEGACY-SYNTH-KEY-OC190" not in dry.stdout + dry.stderr


def test_connections_add_preserves_existing_connection_and_roles_unknown_fields(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    original = {
        "provider": "OpenAI",
        "model": "old-model",
        "api_key": "OLD-TOP-KEY-OC190",
        "base_url": "https://old.invalid/v1",
        "extra_top": "keep-me",
        "connections": [{
            "id": "old1", "name": "旧连接", "provider": "OpenAI",
            "model": "old-model", "api_key": "OLD-CONN-KEY-OC190",
            "base_url": "https://old.invalid/v1", "extra_conn": {"nested": 1},
        }],
    }
    config_path = data_dir / "provider_config.json"
    config_path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
    added = _add_connection(data_dir, name="新连接")
    assert added.returncode == 0, (added.stdout, added.stderr)
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["provider"] == original["provider"]
    assert saved["model"] == original["model"]
    assert saved["api_key"] == original["api_key"]
    assert saved["base_url"] == original["base_url"]
    assert saved["extra_top"] == "keep-me"
    assert saved["connections"][0] == original["connections"][0]
    assert len(saved["connections"]) == 2
    assert saved["connections"][1]["name"] == "新连接"
    assert "connection_roles" not in saved

    book = tmp_path / "book.txt"
    book.write_text("Hello world.\n", encoding="utf-8")
    default_plan = _run_cli(
        ["run", str(book), "--dry-run", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert default_plan.returncode == 0, (default_plan.stdout, default_plan.stderr)
    assert _json_stdout(default_plan)["plan"]["model"] == "old-model"
    named_plan = _run_cli(
        ["run", str(book), "--connection", "新连接", "--dry-run", "--json",
         "--data-dir", str(data_dir)], data_dir=data_dir)
    assert named_plan.returncode == 0, (named_plan.stdout, named_plan.stderr)
    assert _json_stdout(named_plan)["plan"]["connection"] == "新连接"


def test_connections_add_preserves_valid_roles_reviewer_and_unknown_fields(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    existing = {
        "provider": "OpenAI", "model": "old-model", "api_key": "OLD-KEY-OC190",
        "base_url": "https://old.invalid/v1", "reasoning_effort": "medium",
        "connections": [{
            "id": "old1", "name": "旧连接", "provider": "OpenAI",
            "model": "old-model", "api_key": "OLD-KEY-OC190",
            "base_url": "https://old.invalid/v1", "models": ["old-model"],
            "extra_conn": ["keep"],
        }],
        "connection_roles": {"translation": "old1", "reviewer": "old1"},
        "connection_models": {"translation": "old-model"},
        "connection_levels": {"translation": "medium"},
        "reviewer": {"provider": "DeepSeek", "model": "reviewer",
                     "api_key": "OLD-REV-OC190", "base_url": "https://rev.invalid/v1"},
        "extra_top": {"keep": "yes"},
    }
    config_path = data_dir / "provider_config.json"
    config_path.write_text(json.dumps(existing, ensure_ascii=False), encoding="utf-8")
    added = _add_connection(data_dir, name="新连接")
    assert added.returncode == 0, (added.stdout, added.stderr)
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    for key in ("provider", "model", "api_key", "base_url", "reasoning_effort",
                "connection_roles", "connection_models", "connection_levels",
                "reviewer", "extra_top"):
        assert saved[key] == existing[key], key
    assert saved["connections"][0] == existing["connections"][0]
    assert saved["connections"][1]["name"] == "新连接"


@pytest.mark.parametrize("content", [
    b'{"provider": "OpenAI", "api_key": "SYNTHETIC-BROKEN-SECRET-OC190", "broken": ',
    json.dumps({"ocr_settings": {"keep": True}, "extra": "untouched"}).encode("utf-8"),
    b"[]",
    b"{}",
])
def test_connections_add_refuses_corrupt_or_unknown_config_without_rewriting(tmp_path, content):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    config_path = data_dir / "provider_config.json"
    config_path.write_bytes(content)
    result = _add_connection(data_dir, name="new")
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "SYNTHETIC-BROKEN-SECRET-OC190" not in result.stdout + result.stderr
    payload = _json_stdout(result)
    assert payload["error"]["code"] == "invalid_arguments"
    assert config_path.read_bytes() == content


# ---------------------------------------------------------------------------
# OC-190 B3: partial page range must be explicit in gate/export/manifest/snapshot
# ---------------------------------------------------------------------------

def test_run_pages_partial_scope_is_explicit_in_views_export_manifest_and_freeze(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    added = _add_connection(data_dir)
    assert added.returncode == 0, added.stderr
    pdf = _make_pdf(tmp_path / "book.pdf", pages=4)
    result = _run_cli(
        ["run", str(pdf), "--pages", "2-3", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir, script=_FAKE_PAGES_RUN)
    assert result.returncode == 0, (result.stdout, result.stderr)
    run_payload = _json_stdout(result)
    job_id = run_payload["job_id"]
    assert run_payload["page_scope"]["partial"] is True
    assert run_payload["page_range"] == "2-3"
    job_dir = data_dir / job_id
    state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    assert state["page_range"] == "2-3"
    assert state["source_total_pages"] == 4
    assert state["omitted_page_ranges"] == ["1", "4"]
    assert state["omitted_page_count"] == 2

    for command in ("show", "status", "validate"):
        viewed = _run_cli([command, job_id, "--json", "--data-dir", str(data_dir)],
                          data_dir=data_dir)
        assert viewed.returncode == 0, (command, viewed.stdout, viewed.stderr)
        payload = _json_stdout(viewed)
        assert payload["page_range"] == "2-3"
        assert payload["source_total_pages"] == 4
        assert payload["omitted_page_ranges"] == ["1", "4"]
        assert payload["partial_page_range"] is True
        scope = payload["page_scope"]
        assert scope["partial"] is True
        assert scope["omitted_page_count"] == 2
        assert scope["omitted_pages"] == [1, 4]
        assert "2-3" in scope["note"] and "未进入" in scope["note"]
        if command != "status":
            human = _run_cli([command, job_id, "--data-dir", str(data_dir)],
                             data_dir=data_dir)
            assert human.returncode == 0, (command, human.stderr)
            assert "2-3" in human.stdout and "部分范围" in human.stdout
        if command == "show":
            delivery = payload["delivery"]
            assert delivery["page_scope"]["partial"] is True
            assert delivery["partial_page_range"] is True
            assert delivery.get("warnings")
        if command == "validate":
            assert any("2-3" in issue for issue in payload["issues"])
            assert payload["can_deliver"] is True
            assert payload["status"] == "pass"

    out_dir = tmp_path / "export"
    dry = _run_cli(
        ["export", job_id, "--working", "--dry-run", "--json",
         "--output", str(out_dir), "--data-dir", str(data_dir)], data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    dry_payload = _json_stdout(dry)
    assert dry_payload["page_range"] == "2-3"
    assert dry_payload["partial_page_range"] is True
    assert dry_payload["page_scope"]["omitted_page_ranges"] == ["1", "4"]
    dry_human = _run_cli(
        ["export", job_id, "--working", "--dry-run",
         "--output", str(out_dir), "--data-dir", str(data_dir)], data_dir=data_dir)
    assert dry_human.returncode == 0, dry_human.stderr
    assert "2-3" in dry_human.stdout and "部分范围" in dry_human.stdout
    assert not out_dir.exists()

    exported = _run_cli(
        ["export", job_id, "--working", "--json", "--output", str(out_dir),
         "--data-dir", str(data_dir)], data_dir=data_dir)
    assert exported.returncode == 0, (exported.stdout, exported.stderr)
    export_payload = _json_stdout(exported)
    assert export_payload["page_scope"]["partial"] is True
    manifest_path = next(Path(item["path"]) for item in export_payload["files"]
                         if item["name"].endswith("delivery_manifest.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["page_range"] == "2-3"
    assert manifest["source_total_pages"] == 4
    assert manifest["omitted_page_ranges"] == ["1", "4"]
    assert manifest["partial_page_range"] is True
    assert manifest["page_scope"]["partial"] is True
    assert manifest["extraction_status"] == "partial"
    omissions = [item for item in manifest["known_omissions"]
                 if item.get("kind") == "page_range"]
    assert omissions and omissions[0]["count"] == 2
    assert omissions[0]["ranges"] == ["1", "4"]
    assert "2-3" in omissions[0]["detail"]

    freeze_script = r"""
import json, sys
from pathlib import Path
import core
core.OUTPUT_DIR = Path(sys.argv[1])
approved, ok, errors = core.approve_delivery(
    sys.argv[2], note="OC-190 range freeze", actor="tester")
out = {"ok": bool(ok), "errors": list(errors),
       "status": (approved or {}).get("delivery_status")}
if ok:
    snaps = core.list_delivery_snapshots(sys.argv[2])
    out["snapshots"] = snaps
    out["delivery_manifest"] = json.loads(
        core.delivery_snapshot_assets(sys.argv[2], 1)["delivery_manifest.json"])
print(json.dumps(out, ensure_ascii=False))
"""
    frozen = subprocess.run(
        [sys.executable, "-c", freeze_script, str(data_dir), job_id],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    frozen_payload = json.loads(frozen.stdout)
    assert frozen_payload["ok"] is True, frozen_payload
    assert frozen_payload["status"] == "final"
    snapshot = frozen_payload["snapshots"][0]
    identity = snapshot["source_identity"]
    assert identity["page_range"] == "2-3"
    assert identity["source_total_pages"] == 4
    assert identity["omitted_page_ranges"] == ["1", "4"]
    assert identity["partial_page_range"] is True
    assert identity["page_scope"]["partial"] is True
    assert snapshot["page_scope"]["partial"] is True
    snap_manifest = frozen_payload["delivery_manifest"]
    assert snap_manifest["page_range"] == "2-3"
    assert any(item.get("kind") == "page_range"
               for item in snap_manifest["known_omissions"])
    preview = _run_cli(
        ["export", job_id, "--snapshot", "1", "--dry-run", "--json",
         "--output", str(tmp_path / "snap-out"), "--data-dir", str(data_dir)],
        data_dir=data_dir)
    assert preview.returncode == 0, (preview.stdout, preview.stderr)
    assert _json_stdout(preview)["page_scope"]["partial"] is True
