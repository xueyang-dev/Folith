"""OC-356c: task-state read/corrupt errors are translated on start and continue."""
# ruff: noqa: F811 - pytest fixtures imported from the window suite
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from qt_client_window_test import _pump, client, qt_app  # noqa: E402,F401

from folith import i18n  # noqa: E402
from folith.storage import atomic_file  # noqa: E402
from folith.storage.job_repository import (  # noqa: E402
    JOB_STATE_CORRUPT_MESSAGE,
    JOB_STATE_UNREADABLE_MESSAGE,
)

CJK = re.compile(r"[\u4e00-\u9fff]")


def _write_corrupt(job_id: str, data_dir: Path) -> Path:
    job_dir = data_dir / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    path = job_dir / "state.json"
    path.write_bytes(b'{"snapshot_revision": 2, "pairs": [')
    return path


@pytest.mark.parametrize("code", [code for code, _label in i18n.available_languages()])
def test_state_error_messages_exist_and_translate_in_every_locale(code):
    i18n.set_language(code)
    try:
        for key in (JOB_STATE_CORRUPT_MESSAGE, JOB_STATE_UNREADABLE_MESSAGE):
            assert i18n.has_entry(code, key), (code, key)
            rendered = i18n.tr_dynamic(key)
            if code == "zh-CN":
                assert rendered == key
            else:
                assert rendered != key, (code, rendered)
                assert not CJK.search(rendered), (code, rendered)
    finally:
        i18n.set_language("zh-CN")


def test_start_path_shows_translated_corrupt_state_error(client):
    data_dir = client["data_dir"]
    window, app = client["window"], client["app"]
    job_id = "i18n-corrupt-start"
    path = _write_corrupt(job_id, data_dir)
    before = path.read_bytes()

    i18n.set_language("en")
    try:
        window._current_job_id = job_id
        failures_before = len(window.failures)
        window.start_or_resume()
        assert _pump(app, 5, lambda: len(window.failures) > failures_before), \
            window.failures
        assert window.failures[-1]["title"] == i18n.tr("无法启动任务")
        message = window.failures[-1]["message"]
        assert message == i18n.tr_dynamic(JOB_STATE_CORRUPT_MESSAGE), message
        assert not CJK.search(message), message
        assert path.read_bytes() == before
    finally:
        i18n.set_language("zh-CN")


def test_continue_path_shows_translated_corrupt_state_error(client):
    data_dir = client["data_dir"]
    window = client["window"]
    job_id = "i18n-corrupt-continue"
    path = _write_corrupt(job_id, data_dir)
    before = path.read_bytes()

    i18n.set_language("en")
    try:
        window._current_job_id = job_id
        window.continue_job()
        assert window.failures, "continue must report the corrupt state"
        message = window.failures[-1]["message"]
        assert message == i18n.tr_dynamic(JOB_STATE_CORRUPT_MESSAGE), message
        assert not CJK.search(message), message
        assert path.read_bytes() == before
    finally:
        i18n.set_language("zh-CN")


def test_start_path_shows_translated_unreadable_state_error(client, monkeypatch):
    data_dir = client["data_dir"]
    window, app = client["window"], client["app"]
    job_id = "i18n-unreadable-start"
    job_dir = data_dir / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    path = job_dir / "state.json"
    path.write_bytes(b'{"filename": "book.docx"}')

    def denied(_path):
        raise PermissionError("simulated read denial")

    i18n.set_language("en")
    try:
        with monkeypatch.context() as m:
            m.setattr(atomic_file, "read_shared_bytes", denied)
            window._current_job_id = job_id
            failures_before = len(window.failures)
            window.start_or_resume()
            assert _pump(app, 5, lambda: len(window.failures) > failures_before), \
                window.failures
        assert window.failures[-1]["title"] == i18n.tr("无法启动任务")
        message = window.failures[-1]["message"]
        assert message == i18n.tr_dynamic(JOB_STATE_UNREADABLE_MESSAGE), message
        assert not CJK.search(message), message
        assert path.read_bytes() == b'{"filename": "book.docx"}'
    finally:
        i18n.set_language("zh-CN")


def test_continue_path_shows_translated_unreadable_state_error(client, monkeypatch):
    data_dir = client["data_dir"]
    window = client["window"]
    job_id = "i18n-unreadable-continue"
    job_dir = data_dir / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    path = job_dir / "state.json"
    path.write_bytes(b'{"filename": "book.docx"}')

    def denied(_path):
        raise PermissionError("simulated read denial")

    i18n.set_language("en")
    try:
        with monkeypatch.context() as m:
            m.setattr(atomic_file, "read_shared_bytes", denied)
            window._current_job_id = job_id
            window.continue_job()
        assert window.failures, "continue must report the unreadable state"
        message = window.failures[-1]["message"]
        assert message == i18n.tr_dynamic(JOB_STATE_UNREADABLE_MESSAGE), message
        assert not CJK.search(message), message
        assert path.read_bytes() == b'{"filename": "book.docx"}'
    finally:
        i18n.set_language("zh-CN")
