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
OPENAI_SECRET = "sk-" + "fake-scan-0000000000000001"
PLAIN_CONN_SECRET = "plainConnFake-NoPrefix-778899"
REVIEWER_SECRET = "AIza" + "FakeReviewer0000000000000000000000001"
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
        # Logs use their dedicated boundary; sanitize_output never guesses.
        "logs": sanitize.sanitize_log_lines(
            data_dir, LOG_LINES, task_id=seeded["job_id"]),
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
    log_text = sanitize.sanitize_log_lines(
        data_dir, [f"api_key={LOG_LABEL_SECRET} log"], task_id=job_id)[0]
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
        "entries": [{"line": 1, "text": log_text}],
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


# ---------------- OC-377 B2 rework: no guessed words in body -----------------

def test_body_is_unchanged_by_free_text_secret_guesses(seeded):
    data_dir, job_id = seeded["data_dir"], seeded["job_id"]
    body_source = "The password: love. She spoke the basic truth."
    body_target = "Use a basic tone; password: river."
    payload = {
        "segments": [
            {"source": body_source, "target": body_target},
            {"source": "The secret is safe; token: the.",
             "target": "Basic grammar stays."},
        ],
        "text": body_source,
        "reason": "token: the",
        "message": "basic grammar error",
        "records": [{"source": body_source, "target": body_target,
                     "reason": "token: the", "text": body_target}],
        "lines": [body_target],
        "secret": "truth",
        "token": "the",
    }
    clean = sanitize.sanitize_output(data_dir, payload, task_id=job_id)
    collected = sanitize.collect_secrets(data_dir, payload, task_id=job_id)
    assert {"truth", "the", "love", "grammar"}.isdisjoint(collected)
    assert clean["segments"] == payload["segments"]
    assert clean["text"] == payload["text"]
    assert clean["secret"] == "truth" and clean["token"] == "the"
    assert clean["records"][0]["source"] == body_source
    assert clean["records"][0]["target"] == body_target
    assert clean["records"][0]["reason"] == "token: the"
    assert clean["records"][0]["text"] == body_target
    # sanitize_output never guesses from free text, even under keys that look
    # like error/message/reason fields.
    assert clean["message"] == "basic grammar error"
    assert clean["reason"] == "token: the"
    assert _echo_body(clean) == _echo_body(payload)


def _echo_body(payload):
    return [row["source"] + "|" + row["target"] for row in payload["segments"]]


def test_state_free_text_fields_are_not_global_secret_sources(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    body = "The password: love. She spoke the basic truth."
    known = "known-long-secret-OC377"
    state = {
        "api_key": known,
        "text": body,
        "reason": "token: the",
        "message": "basic grammar error",
        "records": [{"text": body, "secret": "truth"}],
        "lines": [body],
    }
    collected = sanitize.collect_secrets(data_dir, state=state)
    assert collected == {known}
    payload = {
        "segments": [{"source": body + " " + known,
                      "target": "Use a basic tone; password: river."}],
        "secret": "truth", "token": "the",
    }
    clean = sanitize.sanitize_output(data_dir, payload, state=state)
    assert clean["segments"][0]["source"] == body + " ***"
    assert clean["segments"][0]["target"] == payload["segments"][0]["target"]
    assert clean["secret"] == "truth" and clean["token"] == "the"


def test_free_text_guesses_stay_inside_their_error_or_log_string(seeded):
    data_dir, job_id = seeded["data_dir"], seeded["job_id"]
    assert sanitize.sanitize_error_text(
        data_dir, "password: river", task_id=job_id) == "password: ***"
    logs = sanitize.sanitize_log_lines(
        data_dir, ["password: river", "river flows."], task_id=job_id)
    assert logs == ["password: ***", "river flows."]
    error = sanitize.sanitize_error(
        data_dir, {"message": "basic grammar error",
                   "hint": "grammar rules"}, task_id=job_id)
    assert error["message"] == "basic *** error"
    assert error["hint"] == "grammar rules"


def test_short_and_placeholder_secrets_leave_body_but_scrub_errors_and_logs(seeded):
    data_dir, job_id = seeded["data_dir"], seeded["job_id"]
    (data_dir / "provider_config.json").write_text(
        json.dumps({"provider": "OpenAI", "model": "fake-model",
                    "api_key": "test", "base_url": ""}), encoding="utf-8")
    (data_dir / "ocr_online_config.json").write_text(
        json.dumps({"provider": "OnlineOCR", "model": "fake-ocr",
                    "api_key": "EMPTY", "base_url": ""}), encoding="utf-8")
    state = core.load_job_state(job_id)
    state["reviewer_api_key"] = "ollama"
    core.save_job_state(job_id, state)
    body = "Please test ollama EMPTY and testing."
    payload = {"segments": [{"source": body,
                             "target": "Keep test ollama EMPTY."}]}
    clean = sanitize.sanitize_output(data_dir, payload, task_id=job_id)
    assert clean["segments"] == payload["segments"]
    assert sanitize.sanitize_error_text(
        data_dir, "test ollama EMPTY failed", task_id=job_id) == (
            "*** *** *** failed")
    assert sanitize.sanitize_log_lines(
        data_dir, ["test", "ollama", "EMPTY"], task_id=job_id) == [
            "***", "***", "***"]


def test_path_fields_and_windows_roots_are_redacted(seeded):
    data_dir, job_id = seeded["data_dir"], seeded["job_id"]
    win_home = str(Path.home()).replace("/", "\\").upper()
    win_data = str(data_dir).replace("/", "\\").lower()
    payload = {
        "docx_path": "/Volumes/My Private Books/Secret Novel.docx",
        "original_file": "/Volumes/My Private Books/Secret Novel.docx",
        "folder": "/tmp/My Private Books",
        "directory": "C:\\My Private Books\\Secret",
        "report_file": "C:/My Private Books/report.docx",
        "source_path": win_data + "\\My Private Books\\book.docx",
        "relative_path": "docs/My Notes.txt",
        "notes": "Keep /Volumes/My Private Books/Secret Novel.docx as ordinary text.",
        "segments": [
            {"source": "See " + win_home + "\\private.txt",
             "target": "Path " + win_data + "/private.txt"},
        ],
    }
    clean = sanitize.sanitize_output(data_dir, payload, task_id=job_id)
    for key in ("docx_path", "original_file", "folder", "directory",
                "report_file", "source_path"):
        assert clean[key] == sanitize.PATH_PLACEHOLDER, (key, clean[key])
    assert clean["relative_path"] == payload["relative_path"]
    assert clean["notes"] == payload["notes"]
    assert clean["segments"][0]["source"] == "See <local-path>"
    assert clean["segments"][0]["target"] == "Path <local-path>"

    windows_data = "C:\\Users\\Alice\\My Data"
    win_clean = sanitize.sanitize_output(windows_data, {
        "segments": [{
            "source": "see c:\\users\\alice\\my data\\notes.txt",
            "target": "see C:/USERS/ALICE/MY DATA/notes.txt",
        }],
    })
    assert win_clean["segments"] == [{
        "source": "see <local-path>",
        "target": "see <local-path>",
    }]


def test_findings_message_and_reason_are_not_guessed_in_sanitize_output(seeded):
    data_dir, job_id = seeded["data_dir"], seeded["job_id"]
    payload = {
        "findings": [
            {"message": "basic grammar error", "reason": "token: the"},
            {"message": "token: the", "reason": "basic grammar error"},
        ],
        "message": "basic grammar error",
        "reason": "token: the",
        "text": "basic grammar error",
    }
    clean = sanitize.sanitize_output(data_dir, payload, task_id=job_id)
    assert clean == payload

    # Guesses remain limited to the explicit error/log string cleaners and
    # never bleed into the rest of a payload.
    assert sanitize.sanitize_error(
        data_dir, {"message": "basic grammar error", "reason": "token: the"},
        task_id=job_id) == {
            "message": "basic *** error", "reason": "token: ***"}
    assert sanitize.sanitize_log_lines(
        data_dir, ["basic grammar error", "token: the"],
        task_id=job_id) == ["basic *** error", "token: ***"]
    # Raw log fields are not guessed by sanitize_output; tools returning logs
    # must route them through sanitize_log_lines.
    logs_payload = {"logs": ["basic grammar error", "token: the"]}
    assert sanitize.sanitize_output(
        data_dir, logs_payload, task_id=job_id) == logs_payload
