"""CLI scan text-layer choice: same question, samples and a runnable next step."""
from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pymupdf
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.application import cli_background, cli_run  # noqa: E402
from folith.application.settings import resolve_effective_settings  # noqa: E402

LINE = "The morning light fell across the quiet valley and the river moved slowly."


def _scan_pdf() -> bytes:
    source = pymupdf.open()
    page = source.new_page(width=595, height=842)
    page.insert_text((60, 120), LINE, fontsize=14)
    result = pymupdf.open()
    scan = result.new_page(width=595, height=842)
    scan.insert_image(scan.rect,
                      stream=page.get_pixmap(dpi=100, alpha=False).tobytes("png"))
    scan.insert_text((60, 120), LINE, fontsize=14, render_mode=3)
    data = result.tobytes()
    source.close()
    result.close()
    return data


def _digital_pdf() -> bytes:
    document = pymupdf.open()
    page = document.new_page(width=595, height=842)
    page.insert_text((60, 120), LINE, fontsize=14)
    data = document.tobytes()
    document.close()
    return data


def _setup(tmp_path, monkeypatch, data: bytes):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "OpenAI", "model": "gpt-5", "api_key": "sk-test",
        "base_url": "http://127.0.0.1:9/v1",
    }), encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    monkeypatch.setattr(core, "_find_tesseract", lambda: "")
    source = tmp_path / "scan.pdf"
    source.write_bytes(data)
    return data_dir, source


def test_cli_uncertain_scan_asks_with_samples_and_runnable_next_step(
        tmp_path, monkeypatch):
    data_dir, source = _setup(tmp_path, monkeypatch, _scan_pdf())
    with pytest.raises(cli_run.CliCommandError) as caught:
        cli_run.run_job(str(source), data_dir, target_lang="简体中文")
    error = caught.value
    assert error.code == "needs_human" and error.exit_code == 3
    assert "内嵌文字：" in str(error)
    assert "无法生成对照" in str(error)
    assert "--ocr-mode force" in error.hint
    # Windows paths keep their backslashes, so POSIX escaping rules do not apply there.
    tokens = [token.strip('"') for token in shlex.split(error.next_command, posix=sys.platform != "win32")]
    assert tokens[0:3] == ["folith", "run", str(source)]
    assert "--ocr-mode" in tokens
    assert tokens[tokens.index("--ocr-mode") + 1] == "force"
    assert "--json" in tokens
    # Asking must not create a task before the user chooses.
    assert [path.name for path in data_dir.iterdir()] == ["provider_config.json"]


def test_cli_detached_run_asks_before_spawning_a_worker(tmp_path, monkeypatch):
    data_dir, source = _setup(tmp_path, monkeypatch, _scan_pdf())
    with pytest.raises(cli_run.CliCommandError) as caught:
        cli_background.detached_run_job(str(source), data_dir,
                                        target_lang="简体中文")
    assert caught.value.code == "needs_human"
    assert "--ocr-mode force" in caught.value.next_command


def test_cli_explicit_ocr_mode_skips_the_question(tmp_path, monkeypatch):
    data_dir, source = _setup(tmp_path, monkeypatch, _scan_pdf())

    class _StopStart(Exception):
        pass

    captured: dict = {}

    def fake_start(job_id, values, **kwargs):
        captured["values"] = values
        captured["state"] = core.load_job_state(job_id)
        raise _StopStart()

    monkeypatch.setattr(cli_run, "start_job", fake_start)
    with pytest.raises(_StopStart):
        cli_run.run_job(str(source), data_dir, target_lang="简体中文",
                        ocr_mode="force")
    assert captured["values"].explicit["ocr_mode"] == "force"
    contract = resolve_effective_settings(
        captured["values"].with_state(captured["state"]))
    assert contract.winner("ocr_mode") in {"explicit", "job_state"}     # kept with the task
    assert contract.to_job_config().ocr_mode == "force"


def test_cli_normal_digital_pdf_is_not_asked_and_bad_mode_is_rejected(
        tmp_path, monkeypatch):
    data_dir, source = _setup(tmp_path, monkeypatch, _digital_pdf())
    result = cli_run.run_job(str(source), data_dir, target_lang="简体中文",
                             dry_run=True)
    assert result["plan"]["target_lang"] == "简体中文"
    assert result["plan"]["connection"] == "OpenAI · gpt-5"
    with pytest.raises(cli_run.CliCommandError) as caught:
        cli_run.run_job(str(source), data_dir, target_lang="简体中文",
                        dry_run=True, ocr_mode="sometimes")
    assert caught.value.code == "invalid_arguments"
    assert caught.value.exit_code == 2
