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
        "pairs": [{"source": text, "target": "translated " + text} for text in texts],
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
