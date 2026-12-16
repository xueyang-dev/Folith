"""OC-79: CLI output encoding on non-UTF-8 (GBK) and UTF-8 streams."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.cli import entry  # noqa: E402
from folith.storage import job_repository  # noqa: E402

ARABIC_NAME = "كتاب عربي.txt"
ARABIC_JOB = "وظيفة-عربية"
ARABIC_CONNECTION = "وصلة عربية"
SYNTHETIC_DOCTOR_KEY = "SYNTH-ENCODING-DOCTOR-KEY-7c1"
FIXED_STAMP = "2026-12-16T00:00:00+00:00"
NL = os.linesep


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old


def _seed_arabic_job(data_dir: Path, job_id: str = "job-arabic") -> str:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(ARABIC_NAME)
    state.update({
        "project_id": "project-encoding", "target_lang": "English",
        "created_at": FIXED_STAMP, "updated_at": FIXED_STAMP,
        "paras": ["مرحبا بالعالم"], "pairs": [{"source": "مرحبا بالعالم", "target": "Hello world"}],
        "p1_done": True, "p2_done": True,
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    return job_id


def _write_arabic_connection_config(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "connections": [{
            "id": "conn-ar", "name": ARABIC_CONNECTION, "provider": "OpenAI",
            "model": "gpt-5", "api_key": SYNTHETIC_DOCTOR_KEY,
            "base_url": "http://127.0.0.1:9/v1", "reasoning_effort": "medium",
        }],
        "connection_roles": {"translation": "conn-ar"},
    }, ensure_ascii=False), encoding="utf-8")


def _env(data_dir: Path, *, encoding: str | None,
         extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)
    env.pop("PYTHONIOENCODING", None)
    env["PYTHONUTF8"] = "0"
    if encoding is not None:
        env["PYTHONIOENCODING"] = encoding
    if encoding == "utf-8":
        env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


def _run_cli_bytes(args: list[str], data_dir: Path, *, encoding: str | None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_env(data_dir, encoding=encoding),
        capture_output=True, check=False)


def test_gbk_jobs_json_is_ascii_and_parses_to_same_content(tmp_path):
    data_dir = tmp_path / "data"
    job_id = _seed_arabic_job(data_dir)
    assert job_id == "job-arabic"
    gbk = _run_cli_bytes(["jobs", "--json", "--data-dir", str(data_dir)],
                         data_dir, encoding="gbk")
    assert gbk.returncode == 0, (gbk.stdout, gbk.stderr)
    assert all(byte < 128 for byte in gbk.stdout), gbk.stdout
    assert b"Traceback" not in gbk.stderr
    payload_gbk = json.loads(gbk.stdout.decode("ascii"))
    assert payload_gbk["jobs"][0]["filename"] == ARABIC_NAME
    assert payload_gbk["data_dir"] == str(data_dir.resolve())

    utf8 = _run_cli_bytes(["jobs", "--json", "--data-dir", str(data_dir)],
                          data_dir, encoding="utf-8")
    assert utf8.returncode == 0, (utf8.stdout, utf8.stderr)
    assert payload_gbk == json.loads(utf8.stdout.decode("utf-8"))


def test_gbk_stderr_json_event_is_ascii_and_parses(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    script = r"""
import sys
from folith.cli import entry
from folith.application import cli_run

def fake_run_job(source, data_dir, *, on_started=None, **kwargs):
    on_started("job-عربي", False)
    return {"job_id": "job-عربي", "status": "paused", "status_label": "paused",
            "stage": "", "progress": {"done": None, "total": None, "percent": None},
            "active": False, "blocking_count": 0, "can_deliver": False,
            "next_action": "gui:job-عربي/workbench", "error": "", "usage": {}}

cli_run.run_job = fake_run_job
raise SystemExit(entry.main(["run", "book.txt", "--json", "--data-dir", sys.argv[1]]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(data_dir)], cwd=str(ROOT),
        env=_env(data_dir, encoding="gbk"), capture_output=True, check=False)
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert result.stderr and all(byte < 128 for byte in result.stderr)
    event = json.loads(result.stderr.decode("ascii").splitlines()[0])
    assert event == {"type": "started", "job_id": "job-عربي", "reused": False}
    assert all(byte < 128 for byte in result.stdout)
    assert json.loads(result.stdout.decode("ascii"))["job_id"] == "job-عربي"


def test_gbk_human_text_with_arabic_exits_0(tmp_path):
    data_dir = tmp_path / "data"
    _seed_arabic_job(data_dir)
    result = _run_cli_bytes(["jobs", "--data-dir", str(data_dir)],
                            data_dir, encoding="gbk")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert b"Traceback" not in result.stderr
    text = result.stdout.decode("gbk")
    assert "任务数：1" in text
    # GBK cannot encode Arabic; backslashreplace keeps the output valid GBK.
    assert "\\u" in text
    assert ARABIC_NAME not in text

    help_result = _run_cli_bytes(["--help"], data_dir, encoding="gbk")
    assert help_result.returncode == 0, (help_result.stdout, help_result.stderr)
    assert "Folith CLI" in help_result.stdout.decode("gbk")


def test_utf8_output_bytes_unchanged(tmp_path):
    data_dir = tmp_path / "data"
    _seed_arabic_job(data_dir)
    result = _run_cli_bytes(["jobs", "--json", "--data-dir", str(data_dir)],
                            data_dir, encoding="utf-8")
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = json.loads(result.stdout.decode("utf-8"))
    expected_json = (json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")) + NL).encode("utf-8")
    assert result.stdout == expected_json
    assert ARABIC_NAME.encode("utf-8") in result.stdout
    assert b"\\u" not in result.stdout

    human = _run_cli_bytes(["jobs", "--data-dir", str(data_dir)],
                           data_dir, encoding="utf-8")
    assert human.returncode == 0, (human.stdout, human.stderr)
    row = payload["jobs"][0]
    expected = (
        f"数据目录：{data_dir.resolve()}{NL}任务数：1{NL}"
        f"{row['job_id']}  {row['status']}  {row['status_label']}  "
        f"{row['filename']}  更新于 {row['updated_at'] or '-'}{NL}"
    ).encode("utf-8")
    assert human.stdout == expected

    # UTF-8 stderr JSON events keep unescaped Unicode bytes too.
    script = r"""
import sys
from folith.cli import entry
from folith.application import cli_run

def fake_run_job(source, data_dir, *, on_started=None, **kwargs):
    on_started("job-عربي", False)
    return {"job_id": "job-عربي", "status": "paused", "status_label": "paused",
            "stage": "", "progress": {"done": None, "total": None, "percent": None},
            "active": False, "blocking_count": 0, "can_deliver": False,
            "next_action": "gui:job-عربي/workbench", "error": "", "usage": {}}

cli_run.run_job = fake_run_job
raise SystemExit(entry.main(["run", "book.txt", "--json", "--data-dir", sys.argv[1]]))
"""
    event_run = subprocess.run(
        [sys.executable, "-c", script, str(data_dir)], cwd=str(ROOT),
        env=_env(data_dir, encoding="utf-8"), capture_output=True, check=False)
    assert event_run.returncode == 3, (event_run.stdout, event_run.stderr)
    expected_event = (json.dumps(
        {"type": "started", "job_id": "job-عربي", "reused": False},
        ensure_ascii=False, sort_keys=True, separators=(",", ":")) + NL).encode("utf-8")
    assert event_run.stderr == expected_event


class _FakeStream:
    def __init__(self, *, tty: bool = False) -> None:
        self._tty = tty
        self.calls: list[dict] = []

    def isatty(self) -> bool:
        return self._tty

    def reconfigure(self, **kwargs) -> None:
        self.calls.append(dict(kwargs))


def test_codepage_helpers_are_mapped_and_stubbed(monkeypatch):
    assert entry._encoding_for_codepage(936) == "cp936"
    assert entry._encoding_for_codepage(65001) == "utf-8"
    assert entry._encoding_for_codepage(0) == "utf-8"
    assert entry._encoding_for_codepage(-1) == "utf-8"
    assert entry._encoding_for_codepage(999999) == "utf-8"

    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.setattr(entry, "_is_windows", lambda: True)
    monkeypatch.setattr(entry, "_console_output_codepage", lambda: 936)
    assert entry._cli_stream_encoding(_FakeStream(tty=False)) == "cp936"
    assert entry._cli_stream_encoding(_FakeStream(tty=True)) is None

    monkeypatch.setattr(entry, "_console_output_codepage", lambda: 65001)
    assert entry._cli_stream_encoding(_FakeStream(tty=False)) == "utf-8"
    monkeypatch.setattr(entry, "_console_output_codepage", lambda: 0)
    assert entry._cli_stream_encoding(_FakeStream(tty=False)) == "utf-8"

    def unavailable():
        raise OSError("no console")

    monkeypatch.setattr(entry, "_console_output_codepage", unavailable)
    assert entry._cli_stream_encoding(_FakeStream(tty=False)) == "utf-8"

    monkeypatch.setenv("PYTHONIOENCODING", "gbk")
    assert entry._cli_stream_encoding(_FakeStream(tty=False)) is None
    monkeypatch.delenv("PYTHONIOENCODING")
    monkeypatch.setenv("PYTHONUTF8", "1")
    assert entry._cli_stream_encoding(_FakeStream(tty=False)) is None

    monkeypatch.delenv("PYTHONUTF8")
    monkeypatch.setattr(entry, "_is_windows", lambda: False)
    assert entry._cli_stream_encoding(_FakeStream(tty=False)) is None


def test_configure_cli_streams_uses_redirected_codepage_and_respects_env(monkeypatch):
    out, err = _FakeStream(tty=False), _FakeStream(tty=False)
    monkeypatch.setattr(entry.sys, "stdout", out)
    monkeypatch.setattr(entry.sys, "stderr", err)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.setattr(entry, "_is_windows", lambda: True)
    monkeypatch.setattr(entry, "_console_output_codepage", lambda: 936)
    entry._configure_cli_streams()
    assert out.calls == [{"errors": "backslashreplace", "encoding": "cp936"}]
    assert err.calls == [{"errors": "backslashreplace", "encoding": "cp936"}]

    out2, err2 = _FakeStream(tty=False), _FakeStream(tty=False)
    monkeypatch.setattr(entry.sys, "stdout", out2)
    monkeypatch.setattr(entry.sys, "stderr", err2)
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    entry._configure_cli_streams()
    assert out2.calls == [{"errors": "backslashreplace"}]
    assert err2.calls == [{"errors": "backslashreplace"}]

    out3 = _FakeStream(tty=True)
    monkeypatch.setattr(entry.sys, "stdout", out3)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    entry._configure_cli_streams()
    assert out3.calls == [{"errors": "backslashreplace"}]


def test_import_does_not_touch_streams_and_cli_entry_configures(monkeypatch):
    script = r"""
import sys
before = (sys.stdout.encoding, sys.stdout.errors, sys.stderr.encoding, sys.stderr.errors)
import folith.cli
after = (sys.stdout.encoding, sys.stdout.errors, sys.stderr.encoding, sys.stderr.errors)
assert before == after, (before, after)
sys.stdout.write("OK\n")
"""
    env = _env(Path("."), encoding="gbk")
    result = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT),
                            env=env, capture_output=True, check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.decode("gbk") == f"OK{NL}"

    calls: list[bool] = []
    monkeypatch.setattr(entry, "_configure_cli_streams", lambda: calls.append(True))
    with pytest.raises(SystemExit) as stopped:
        entry.main(["--help"])
    assert stopped.value.code == 0
    assert calls == [True]


def test_desktop_entry_does_not_configure_cli_streams(monkeypatch):
    from folith.qt import app as qt_app

    calls: list[bool] = []
    monkeypatch.setattr(entry, "_configure_cli_streams", lambda: calls.append(True))
    monkeypatch.setattr(qt_app, "_main", lambda argv=None: 0)
    assert qt_app.main([]) == 0
    assert calls == []


def test_gbk_wait_and_doctor_outputs_are_ascii_or_escaped(tmp_path):
    data_dir = tmp_path / "data"
    _seed_arabic_job(data_dir, ARABIC_JOB)
    _write_arabic_connection_config(data_dir)
    wait_json = _run_cli_bytes(
        ["wait", ARABIC_JOB, "--json", "--data-dir", str(data_dir)],
        data_dir, encoding="gbk")
    assert wait_json.returncode == 0, (wait_json.stdout, wait_json.stderr)
    assert all(byte < 128 for byte in wait_json.stdout), wait_json.stdout
    payload = json.loads(wait_json.stdout.decode("ascii"))
    assert payload["job_id"] == ARABIC_JOB
    assert payload["summary"]["filename"] == ARABIC_NAME
    assert payload["reached"] == "done"

    wait_text = _run_cli_bytes(
        ["wait", ARABIC_JOB, "--data-dir", str(data_dir)], data_dir, encoding="gbk")
    assert wait_text.returncode == 0, (wait_text.stdout, wait_text.stderr)
    assert b"Traceback" not in wait_text.stderr
    decoded_wait = wait_text.stdout.decode("gbk")
    assert f"任务：{ARABIC_JOB}" not in decoded_wait
    assert "\\u" in decoded_wait
    assert "任务：" in decoded_wait

    doctor_json = _run_cli_bytes(
        ["doctor", "--json", "--data-dir", str(data_dir)], data_dir, encoding="gbk")
    assert doctor_json.returncode == 0, (doctor_json.stdout, doctor_json.stderr)
    assert all(byte < 128 for byte in doctor_json.stdout), doctor_json.stdout
    doctor_payload = json.loads(doctor_json.stdout.decode("ascii"))
    assert doctor_payload["checks"]["connections"]["default"]["label"] == ARABIC_CONNECTION
    assert SYNTHETIC_DOCTOR_KEY not in (doctor_json.stdout + doctor_json.stderr).decode("ascii")

    doctor_text = _run_cli_bytes(
        ["doctor", "--data-dir", str(data_dir)], data_dir, encoding="gbk")
    assert doctor_text.returncode == 0, (doctor_text.stdout, doctor_text.stderr)
    assert b"Traceback" not in doctor_text.stderr
    decoded_doctor = doctor_text.stdout.decode("gbk")
    assert ARABIC_CONNECTION not in decoded_doctor
    assert "\\u" in decoded_doctor and "数据目录" in decoded_doctor
    assert SYNTHETIC_DOCTOR_KEY not in decoded_doctor

    missing = _run_cli_bytes(
        ["wait", "absent", "--json", "--data-dir", str(data_dir)],
        data_dir, encoding="gbk")
    assert missing.returncode == 2
    assert all(byte < 128 for byte in missing.stdout)
    assert json.loads(missing.stdout.decode("ascii"))["error"]["code"] == "job_not_found"
    missing_text = _run_cli_bytes(
        ["wait", "absent", "--data-dir", str(data_dir)], data_dir, encoding="gbk")
    assert missing_text.returncode == 2
    assert "job_not_found" in missing_text.stderr.decode("gbk")
    bad_dir = _run_cli_bytes(
        ["doctor", "--json", "--data-dir", str(tmp_path / "不存在")],
        data_dir, encoding="gbk")
    assert bad_dir.returncode == 2
    assert all(byte < 128 for byte in bad_dir.stdout)
    assert json.loads(bad_dir.stdout.decode("ascii"))["error"]["code"] == "data_dir_unusable"


def test_utf8_wait_and_doctor_outputs_stay_byte_identical(tmp_path):
    data_dir = tmp_path / "data"
    _seed_arabic_job(data_dir, ARABIC_JOB)
    _write_arabic_connection_config(data_dir)
    wait_json = _run_cli_bytes(
        ["wait", ARABIC_JOB, "--json", "--data-dir", str(data_dir)],
        data_dir, encoding="utf-8")
    assert wait_json.returncode == 0, (wait_json.stdout, wait_json.stderr)
    payload = json.loads(wait_json.stdout.decode("utf-8"))
    expected_json = (json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")) + NL).encode("utf-8")
    assert wait_json.stdout == expected_json
    assert ARABIC_JOB.encode("utf-8") in wait_json.stdout
    assert b"\\u" not in wait_json.stdout

    wait_text = _run_cli_bytes(
        ["wait", ARABIC_JOB, "--data-dir", str(data_dir)], data_dir, encoding="utf-8")
    assert wait_text.returncode == 0, (wait_text.stdout, wait_text.stderr)
    expected_text = (
        entry._render_status(payload) + "\n").replace("\n", NL).encode("utf-8")
    assert wait_text.stdout == expected_text
    assert ARABIC_JOB.encode("utf-8") in wait_text.stdout
    assert b"\\u" not in wait_text.stdout

    doctor_json = _run_cli_bytes(
        ["doctor", "--json", "--data-dir", str(data_dir)], data_dir, encoding="utf-8")
    assert doctor_json.returncode == 0, (doctor_json.stdout, doctor_json.stderr)
    doctor_payload = json.loads(doctor_json.stdout.decode("utf-8"))
    expected_doctor_json = (json.dumps(
        doctor_payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":")) + NL).encode("utf-8")
    assert doctor_json.stdout == expected_doctor_json
    assert ARABIC_CONNECTION.encode("utf-8") in doctor_json.stdout
    assert b"\\u" not in doctor_json.stdout
    assert SYNTHETIC_DOCTOR_KEY not in doctor_json.stdout.decode("utf-8")

    doctor_text = _run_cli_bytes(
        ["doctor", "--data-dir", str(data_dir)], data_dir, encoding="utf-8")
    assert doctor_text.returncode == 0, (doctor_text.stdout, doctor_text.stderr)
    expected_doctor_text = (
        entry._render_doctor(doctor_payload) + "\n").replace("\n", NL).encode("utf-8")
    assert doctor_text.stdout == expected_doctor_text
    assert ARABIC_CONNECTION.encode("utf-8") in doctor_text.stdout
    assert b"\\u" not in doctor_text.stdout
