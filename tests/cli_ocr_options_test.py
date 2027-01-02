"""CLI OCR mode/engine options: parsing, plan, persistence, resume and errors."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

import core
from folith.application import cli_background, cli_run
from folith.application.job_config import JobConfig
from folith.application.settings import SettingsSources, resolve_effective_settings
from folith.cli import entry
from folith.cli.schema import COMMANDS
from folith.engine import source_quality


@pytest.fixture(autouse=True)
def _isolate_output(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")


def _write_provider(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "OpenAI", "model": "gpt-5", "api_key": "sk-test",
        "base_url": "http://127.0.0.1:9/v1",
    }), encoding="utf-8")


def _book(tmp_path: Path, name: str = "scan.pdf", text: str = "Hello world.\n") -> Path:
    path = tmp_path / name
    if path.suffix.lower() == ".pdf":
        path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    else:
        path.write_text(text, encoding="utf-8")
    return path


def _fake_tesseract(monkeypatch, present: bool = True) -> None:
    monkeypatch.setattr(core, "_find_tesseract",
                        lambda: "/usr/bin/tesseract" if present else "")


class _StopStart(Exception):
    pass


def _capture_start(monkeypatch):
    captured = {}

    def fake_start(job_id, values, **kwargs):
        state = core.load_job_state(job_id) or {}
        captured["job_id"] = job_id
        captured["state"] = state
        captured["explicit"] = dict(values.explicit)
        captured["contract"] = JobConfig.from_settings(
            resolve_effective_settings(values.with_state(state)))
        raise _StopStart()

    monkeypatch.setattr(cli_run, "start_job", fake_start)
    return captured


def test_parser_and_help_list_ocr_options_and_allowed_values(capsys):
    parser = entry.build_parser()
    ns = parser.parse_args(["run", "book.pdf", "--ocr-mode", "force",
                            "--ocr-engine", "tesseract"])
    assert ns.ocr_mode == "force"
    assert ns.ocr_engine == "tesseract"

    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout), pytest.raises(SystemExit):
        parser.parse_args(["run", "--help"])
    help_text = stdout.getvalue()
    assert "--ocr-mode" in help_text and "auto" in help_text and "force" in help_text
    assert "--ocr-engine" in help_text
    for value in ("auto", "tesseract", "paddle", "online"):
        assert value in help_text

    args = {arg["name"]: arg for arg in COMMANDS["run"]["arguments"]}
    assert "--ocr-mode" in args and "--ocr-engine" in args
    assert "force" in args["--ocr-mode"]["description"]
    for value in ("auto", "tesseract", "paddle", "online"):
        assert value in args["--ocr-engine"]["description"]


@pytest.mark.parametrize("source_lang,expected", [
    ("English", "eng"),
    ("简体中文", "chi_sim"),
    ("日本語", "jpn"),
    ("Français", "fra"),
    ("Deutsch", "deu"),
    ("العربية", "ara"),
])
def test_plan_and_text_output_show_ocr_settings_and_source_language_default(
        tmp_path, monkeypatch, source_lang, expected):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _fake_tesseract(monkeypatch)
    book = _book(tmp_path, "book.txt")
    result = cli_run.run_job(
        str(book), data_dir, target_lang="简体中文", dry_run=True,
        source_lang=source_lang, ocr_mode="force", ocr_engine="tesseract")
    plan = result["plan"]
    assert plan["ocr_mode"] == "force"
    assert plan["ocr_engine"] == "tesseract"
    assert plan["ocr_language"] == expected
    assert plan["effective_config"]["ocr_mode"] == "force"
    assert plan["effective_config"]["ocr_backend"] == "tesseract"
    assert plan["effective_config"]["ocr_language"] == expected

    text = entry._render_run(result)
    assert "OCR 模式：force" in text
    assert "引擎：tesseract" in text
    assert f"语言：{expected}" in text


def test_plan_without_ocr_options_keeps_defaults_and_omitted_language(tmp_path,
                                                                      monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = _book(tmp_path, "book.txt")
    result = cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                             dry_run=True)
    plan = result["plan"]
    assert plan["ocr_mode"] == "auto"
    assert plan["ocr_engine"] == "online"
    assert plan["ocr_language"] == ""
    assert "OCR 模式：auto" in entry._render_run(result)


def test_invalid_mode_and_engine_report_choices_and_hint(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = _book(tmp_path, "book.txt")
    with pytest.raises(cli_run.CliCommandError) as bad_mode:
        cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                        dry_run=True, ocr_mode="sometimes")
    err = bad_mode.value
    assert err.code == "invalid_arguments"
    assert "auto / force / off" in str(err)
    assert err.hint and err.next_command

    with pytest.raises(cli_run.CliCommandError) as bad_engine:
        cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                        dry_run=True, ocr_engine="vision")
    err = bad_engine.value
    assert err.code == "invalid_arguments"
    assert "auto / tesseract / paddle / online" in str(err)
    assert err.hint and err.next_command


def test_unavailable_engine_is_a_clear_error_with_hint(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = _book(tmp_path, "book.txt")
    _fake_tesseract(monkeypatch, present=False)
    with pytest.raises(cli_run.CliCommandError) as missing_tesseract:
        cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                        dry_run=True, ocr_engine="tesseract")
    err = missing_tesseract.value
    assert err.code == "invalid_arguments"
    assert "tesseract" in str(err) and "不可用" in str(err)
    assert "auto / tesseract / paddle / online" in err.hint
    assert "folith doctor" in err.hint
    assert err.next_command.startswith("folith doctor")

    monkeypatch.setattr(core, "ocr_engine_status", lambda *a, **k: {
        "ok": False, "state": "runtime_missing", "message": "PaddleOCR 未安装"})
    with pytest.raises(cli_run.CliCommandError) as missing_paddle:
        cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                        dry_run=True, ocr_engine="paddle")
    err = missing_paddle.value
    assert err.code == "invalid_arguments"
    assert "paddle" in str(err) and "PaddleOCR 未安装" in str(err)
    assert err.hint


def test_ocr_options_reach_imported_task_and_start_contract(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _fake_tesseract(monkeypatch)
    book = _book(tmp_path, "scan.pdf")
    captured = _capture_start(monkeypatch)
    with pytest.raises(_StopStart):
        cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                        source_lang="English", ocr_mode="force",
                        ocr_engine="tesseract")
    state = captured["state"]
    assert state["ocr_mode"] == "force"
    assert state["ocr_backend"] == "tesseract"
    assert state["ocr_language"] == "eng"
    assert state["ocr_config"]["ocr_mode"] == "force"
    assert state["ocr_config"]["ocr_backend"] == "tesseract"
    assert state["ocr_config"]["ocr_language"] == "eng"
    assert captured["explicit"]["ocr_mode"] == "force"
    assert captured["explicit"]["ocr_backend"] == "tesseract"
    assert captured["explicit"]["ocr_language"] == "eng"
    contract = captured["contract"]
    assert (contract.ocr_mode, contract.ocr_backend, contract.ocr_language) == (
        "force", "tesseract", "eng")


def test_non_pdf_input_accepts_and_persists_ocr_options(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _fake_tesseract(monkeypatch)
    book = _book(tmp_path, "notes.txt")
    plan = cli_run.run_job(
        str(book), data_dir, target_lang="简体中文", dry_run=True,
        source_lang="English", ocr_mode="off", ocr_engine="tesseract")
    assert plan["plan"]["ocr_mode"] == "off"
    assert plan["plan"]["ocr_engine"] == "tesseract"
    assert plan["plan"]["ocr_language"] == "eng"

    captured = _capture_start(monkeypatch)
    with pytest.raises(_StopStart):
        cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                        source_lang="English", ocr_mode="off",
                        ocr_engine="tesseract")
    assert captured["state"]["ocr_mode"] == "off"
    assert captured["state"]["ocr_backend"] == "tesseract"
    assert captured["state"]["ocr_language"] == "eng"
    assert captured["contract"].ocr_mode == "off"


def test_resume_keeps_original_ocr_settings(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _fake_tesseract(monkeypatch)
    book = _book(tmp_path, "scan.pdf")
    captured = _capture_start(monkeypatch)
    with pytest.raises(_StopStart):
        cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                        source_lang="English", ocr_mode="force",
                        ocr_engine="tesseract")
    job_id = captured["job_id"]

    resumed = {}

    def fake_resume(job_id_arg, values):
        state = core.load_job_state(job_id_arg) or {}
        resumed["contract"] = JobConfig.from_settings(
            resolve_effective_settings(values.with_state(state)))
        raise _StopStart()

    monkeypatch.setattr(cli_run, "resume_job_command", fake_resume)
    with pytest.raises(_StopStart):
        cli_run.resume_job(job_id, data_dir)
    contract = resumed["contract"]
    assert (contract.ocr_mode, contract.ocr_backend, contract.ocr_language) == (
        "force", "tesseract", "eng")

    # Re-running without OCR options must not conflict and keeps the task.
    result = cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                             source_lang="English", dry_run=True)
    assert result["plan"]["resolution"]["action"] in {"continue", "reuse"}
    assert result["plan"]["resolution"]["differences"] == []


def test_conflicting_ocr_option_on_existing_task_follows_conflict_convention(
        tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _fake_tesseract(monkeypatch)
    book = _book(tmp_path, "scan.pdf")
    _capture_start(monkeypatch)
    with pytest.raises(_StopStart):
        cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                        source_lang="English", ocr_mode="force",
                        ocr_engine="tesseract")

    with pytest.raises(cli_run.CliCommandError) as conflict:
        cli_run.run_job(str(book), data_dir, target_lang="简体中文",
                        ocr_mode="off")
    err = conflict.value
    assert err.code == "config_conflict"
    assert err.hint and ("--new-task" in err.hint or "--reuse-existing" in err.hint)
    assert "ocr_mode" in (err.extra.get("conflict_fields") or [])


def test_existing_task_with_saved_legacy_language_is_not_changed(tmp_path):
    state = core.new_job_state("legacy.pdf")
    state["p1_done"] = True
    state["pipeline_config"] = {
        "ocr_language": "chi_sim+eng",
        "ocr_mode": "auto",
        "ocr_backend": "online",
    }
    sources = SettingsSources(
        explicit={"ocr_language": "eng", "ocr_mode": "force",
                  "ocr_backend": "tesseract"},
        job_state=state)
    contract = JobConfig.from_settings(
        resolve_effective_settings(sources.with_state(state)))
    assert contract.ocr_language == "chi_sim+eng"
    assert contract.ocr_mode == "auto"
    assert contract.ocr_backend == "online"


def test_detached_dry_run_forwards_ocr_options(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    _fake_tesseract(monkeypatch)
    book = _book(tmp_path, "book.txt")
    result = cli_background.detached_run_job(
        str(book), data_dir, target_lang="简体中文", source_lang="English",
        ocr_mode="force", ocr_engine="tesseract", dry_run=True)
    assert result["plan"]["ocr_mode"] == "force"
    assert result["plan"]["ocr_engine"] == "tesseract"
    assert result["plan"]["ocr_language"] == "eng"


def test_force_ocr_advice_includes_runnable_command():
    _use, trigger, warning = source_quality._text_layer_decision(
        {"status": "uncertain"}, "auto", "scan.pdf")
    assert trigger == "text_layer_uncertain"
    assert "folith run scan.pdf --ocr-mode force" in warning
    assert "强制 OCR" in warning
    _use, _trigger, generic = source_quality._text_layer_decision(
        {"status": "uncertain"}, "auto")
    assert "folith run" in generic and "--ocr-mode force" in generic
