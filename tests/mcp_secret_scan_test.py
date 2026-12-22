"""MCP secret scan (#487): no known fake credential survives any egress path.

The fake secrets deliberately use several shapes (including values with no
recognizable prefix); collection is by exact known value, never by guessing a
key's shape with a regex.
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import privacy_mode  # noqa: E402
from folith import project as project_model  # noqa: E402
from folith.mcp import access, sanitize  # noqa: E402

# Four deliberately different shapes; only the first looks like an OpenAI key.
OPENAI_SECRET = "sk-fake-scan-0000000000000001"
PLAIN_CONN_SECRET = "plainConnFake-NoPrefix-778899"
REVIEWER_SECRET = "AIzaFakeReviewer0000000000000000000000001"
URL_PASSWORD_RAW = "Pa55%2Ffake-FAKE-2211"
URL_PASSWORD_DECODED = "Pa55/fake-FAKE-2211"
QUERY_SECRET = "queryFakeNoPrefix-445566"
CONN_PARAM_SECRET = "connParamFake-3344"
AUTH_SECRET = "authOpaqueFake-NoPrefix-9753"
STATE_SECRET = "stateFakePlain-112233"
STATE_PASSWORD = "statePass-FAKE-3344"
STATE_QUERY = "stateQueryFake-5566"
STATE_PARAM_SECRET = "stateParamFake-7788"
STATE_REVIEWER_SECRET = "stateReviewerFake-9911"
OCR_SECRET = "ocrFakePlain-9900"
OCR_PASSWORD = "ocrPass-FAKE-1234"
OCR_QUERY = "ocrQueryFake-5678"
LOG_LABEL_SECRET = "logLabelFake-NoPrefix-2468"
LOG_URL_PASSWORD = "logPass-FAKE-1357"
LOG_QUERY_SECRET = "logQueryFake-8642"

ALL_SECRETS = (
    OPENAI_SECRET, PLAIN_CONN_SECRET, REVIEWER_SECRET, URL_PASSWORD_RAW,
    URL_PASSWORD_DECODED, QUERY_SECRET, CONN_PARAM_SECRET, AUTH_SECRET,
    STATE_SECRET, STATE_PASSWORD, STATE_QUERY, STATE_PARAM_SECRET,
    STATE_REVIEWER_SECRET, OCR_SECRET, OCR_PASSWORD, OCR_QUERY,
    LOG_LABEL_SECRET, LOG_URL_PASSWORD, LOG_QUERY_SECRET,
    f"url-user-1:{URL_PASSWORD_RAW}",
)

CONFIG = {
    "provider": "OpenAI",
    "model": "fake-model",
    "api_key": OPENAI_SECRET,
    "base_url": (f"https://url-user-1:{URL_PASSWORD_RAW}@api.example.test/v1"
                 f"?api_key={QUERY_SECRET}&route=fast"),
    "reviewer": {
        "provider": "Gemini",
        "model": "fake-reviewer",
        "api_key": REVIEWER_SECRET,
        "base_url": "https://review.example.test/v1",
    },
    "connections": [{
        "id": "conn-1",
        "name": "Fake connection",
        "provider": "DeepSeek",
        "model": "fake-conn-model",
        "api_key": PLAIN_CONN_SECRET,
        "base_url": f"https://plain-user:{URL_PASSWORD_RAW}@relay.example/v1",
        "headers": {"Authorization": f"Bearer {AUTH_SECRET}"},
        "parameters": {"token": CONN_PARAM_SECRET},
    }],
}

OCR_CONFIG = {
    "provider": "OnlineOCR",
    "model": "fake-ocr",
    "api_key": OCR_SECRET,
    "base_url": f"https://ocr-user:{OCR_PASSWORD}@ocr.example/v1?token={OCR_QUERY}",
}

LOG_LINES = [
    f"[2026-12-22T00:00:00Z] start with {OPENAI_SECRET}",
    f"[2026-12-22T00:00:01Z] Authorization: Bearer {AUTH_SECRET}",
    ("[2026-12-22T00:00:02Z] retry "
     f"https://loguser:{LOG_URL_PASSWORD}@log.example/v1?token={LOG_QUERY_SECRET}&x=1"),
    f"[2026-12-22T00:00:03Z] api_key={LOG_LABEL_SECRET} path={Path('/tmp')}/job/state.json",
]


@pytest.fixture()
def seeded(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    monkeypatch.setattr(privacy_mode, "_OVERRIDE", None)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    project = project_model.save_project(
        data_dir, project_model.empty_project(
            project_model.new_project_id(), "私密项目名"))
    (data_dir / "provider_config.json").write_text(
        json.dumps(CONFIG, ensure_ascii=False), encoding="utf-8")
    (data_dir / "ocr_online_config.json").write_text(
        json.dumps(OCR_CONFIG, ensure_ascii=False), encoding="utf-8")
    job_id = f"mcpjob{uuid.uuid4().hex[:12]}"
    state = core.new_job_state("book.docx")
    state["project_id"] = project["project_id"]
    state["pipeline_config"] = {
        "api_key": STATE_SECRET,
        "base_url": (f"https://state-user:{STATE_PASSWORD}@state.example/v1"
                     f"?api_key={STATE_QUERY}&route=slow"),
        "connection_params": {"token": STATE_PARAM_SECRET},
    }
    state["reviewer_api_key"] = STATE_REVIEWER_SECRET
    core.save_job_state(job_id, state)
    log_path = data_dir / job_id / "runtime_technical.log"
    log_path.write_text("\n".join(LOG_LINES) + "\n", encoding="utf-8")
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project["project_id"],),
        allow_suggestions=True, export_dir=str(tmp_path / "exports")))
    return {"data_dir": data_dir, "job_id": job_id, "project": project,
            "state": state, "log_path": log_path}


def _assert_no_secrets(text: str) -> None:
    for value in ALL_SECRETS:
        assert value not in text, f"secret leaked: {value!r}"


def _assert_no_data_dir_keys(value) -> None:
    if isinstance(value, dict):
        assert "data_dir" not in value
        for item in value.values():
            _assert_no_data_dir_keys(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_data_dir_keys(item)


def _echo_payload(seeded, data_dir):
    return {
        "data_dir": str(data_dir),
        "next_command": f"folith jobs --json --data-dir {data_dir}",
        "connection": CONFIG,
        "ocr": OCR_CONFIG,
        "state": seeded["state"],
        "logs": LOG_LINES,
        "error": {
            "message": (f"boom {OPENAI_SECRET} {AUTH_SECRET} {URL_PASSWORD_RAW} "
                        f"at {data_dir}/job/state.json"),
            "path": str(data_dir / "job" / "state.json"),
        },
        "records": [{
            "code": "scan",
            "message": f"echo {STATE_SECRET} at {Path.home()}/private/file.txt",
        }],
    }


def test_no_known_fake_secret_survives_any_sanitized_surface(seeded):
    data_dir = seeded["data_dir"]
    job_id = seeded["job_id"]
    # The fixture really exercises multiple shapes, not just sk- keys.
    assert len({OPENAI_SECRET, PLAIN_CONN_SECRET, AUTH_SECRET}) == 3
    assert any(not value.startswith("sk-") for value in ALL_SECRETS)

    clean = sanitize.sanitize_output(
        data_dir, _echo_payload(seeded, data_dir), task_id=job_id)
    rendered = json.dumps(clean, ensure_ascii=False)
    _assert_no_secrets(rendered)
    assert str(data_dir) not in rendered
    assert str(Path.home()) not in rendered
    _assert_no_data_dir_keys(clean)
    assert "next_command" not in clean
    assert "route=fast" in rendered and "route=slow" in rendered

    text = (f"request failed {OPENAI_SECRET} {AUTH_SECRET} {URL_PASSWORD_RAW} "
            f"api_key={LOG_LABEL_SECRET} path={data_dir}/job/state.json")
    cleaned_error = sanitize.sanitize_error_text(data_dir, text, task_id=job_id)
    _assert_no_secrets(cleaned_error)
    assert str(data_dir) not in cleaned_error
    assert "request failed" in cleaned_error

    error_payload = sanitize.sanitize_error(
        data_dir, RuntimeError(text), task_id=job_id)
    _assert_no_secrets(json.dumps(error_payload, ensure_ascii=False))
    mapped_error = sanitize.sanitize_error(
        data_dir, {"message": text, "path": str(data_dir / "x.json")},
        task_id=job_id)
    _assert_no_secrets(json.dumps(mapped_error, ensure_ascii=False))
    assert str(data_dir) not in json.dumps(mapped_error, ensure_ascii=False)

    lines = sanitize.sanitize_log_lines(
        data_dir, LOG_LINES, task_id=job_id)
    _assert_no_secrets("\n".join(lines))
    assert all(str(data_dir) not in line for line in lines)


def test_task_and_connection_secret_values_are_collected_exactly(seeded):
    data_dir = seeded["data_dir"]
    job_id = seeded["job_id"]
    collected = sanitize.collect_secrets(data_dir, task_id=job_id)
    for value in (
            OPENAI_SECRET, PLAIN_CONN_SECRET, REVIEWER_SECRET,
            URL_PASSWORD_RAW, URL_PASSWORD_DECODED, QUERY_SECRET,
            CONN_PARAM_SECRET, AUTH_SECRET, STATE_SECRET, STATE_PASSWORD,
            STATE_QUERY, STATE_PARAM_SECRET, STATE_REVIEWER_SECRET,
            OCR_SECRET, OCR_PASSWORD, OCR_QUERY):
        assert value in collected, value
    assert LOG_LABEL_SECRET not in collected  # only structural text exposes it
    log_collected = sanitize.collect_secrets(
        data_dir, "\n".join(LOG_LINES), task_id=job_id)
    for value in (LOG_LABEL_SECRET, LOG_URL_PASSWORD, LOG_QUERY_SECRET):
        assert value in log_collected, value


def test_guard_tool_reply_and_error_and_stderr_never_leak(seeded, capsys):
    data_dir = seeded["data_dir"]
    job_id = seeded["job_id"]
    capsys.readouterr()

    def success_handler(_grant):
        return _echo_payload(seeded, data_dir)

    replied = access.guarded_tool_call(
        data_dir, success_handler, task_id=job_id)
    assert replied["ok"] is True
    _assert_no_secrets(json.dumps(replied, ensure_ascii=False))
    assert str(data_dir) not in json.dumps(replied, ensure_ascii=False)
    captured = capsys.readouterr()
    _assert_no_secrets(captured.out + captured.err)

    def failing_handler(_grant):
        raise RuntimeError(
            f"failed with {STATE_SECRET} and {AUTH_SECRET} at "
            f"{data_dir}/job/state.json")

    failed = access.guarded_tool_call(data_dir, failing_handler, task_id=job_id)
    assert failed["ok"] is False
    _assert_no_secrets(json.dumps(failed, ensure_ascii=False))
    assert str(data_dir) not in json.dumps(failed, ensure_ascii=False)
    captured = capsys.readouterr()
    _assert_no_secrets(captured.out + captured.err)

    # A denied call also never echoes secrets, paths or the project name.
    access.save_access(data_dir, access.AccessConfig.closed())
    denied = access.guarded_tool_call(data_dir, success_handler, task_id=job_id)
    assert denied["ok"] is False and set(denied) == {"ok", "error"}
    text = json.dumps(denied, ensure_ascii=False)
    _assert_no_secrets(text)
    assert str(data_dir) not in text
    assert "私密项目名" not in text
    captured = capsys.readouterr()
    _assert_no_secrets(captured.out + captured.err)


def test_paths_and_data_dir_args_are_removed_but_ordinary_text_survives(seeded, tmp_path):
    data_dir = seeded["data_dir"]
    job_id = seeded["job_id"]
    harmless_source = (
        "请在 https://example.com/docs/api/v1/users、/api/v1/items、"
        "docs/guide.md 与第 3/4 段，日期 2026/12/22 中查看说明。")
    harmless_target = "Use /v1/messages?x=1 or C:/notes/draft.txt or a/b/c."
    payload = {
        "data_dir": str(data_dir),
        "next_command": f"folith status {job_id} --json --data-dir {data_dir}",
        "next_command_ok": "folith jobs --json",
        "path": str(data_dir / job_id / "state.json"),
        "error": {"message": f"cannot read {data_dir}/job/state.txt",
                  "hint": f"see {Path.home()}/notes.txt"},
        "segments": [
            {"source": harmless_source, "target": harmless_target},
            {"source": f"echo {OPENAI_SECRET}", "target": "clean"},
        ],
        "entries": [{"line": 1, "text": f"api_key={LOG_LABEL_SECRET} log"}],
    }

    clean = sanitize.sanitize_output(data_dir, payload, task_id=job_id)

    assert clean["segments"][0]["source"] == harmless_source
    assert clean["segments"][0]["target"] == harmless_target
    assert clean["segments"][1]["source"] == "echo ***"
    assert clean["next_command_ok"] == "folith jobs --json"
    assert "data_dir" not in clean and "next_command" not in clean
    assert clean["path"] == sanitize.PATH_PLACEHOLDER
    rendered = json.dumps(clean, ensure_ascii=False)
    assert str(data_dir) not in rendered
    assert str(Path.home()) not in rendered
    _assert_no_secrets(rendered)
    assert LOG_LABEL_SECRET not in rendered
