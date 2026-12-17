"""#486: `--events jsonl` structured stderr progress contract and safety."""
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
from folith.storage import job_repository  # noqa: E402
from folith.cli.schema import EVENT_TYPES  # noqa: E402

ALLOWED_TYPES = set(EVENT_TYPES)
SECRET_KEY = "SYNTHETIC-EVENTS-KEY-4f7b9c"
URL_PASSWORD = "EVENTS-URL-PW-88c2"
URL_QUERY = "EVENTS-URL-QUERY-55d"
SOURCE_SENTENCE = "TOP-SECRET-SOURCE-SENTENCE-EVENTS-9f3a。"
FIXED_STAMP = "2026-12-17T00:00:00+00:00"

_FAKE_RUN = r'''
import sys
from folith.cli import entry
from folith.application import cli_run

USAGE = {
    "available": True, "calls": 2, "failures": 0, "latency_seconds": 1.5,
    "reported": {"calls": 1, "prompt_tokens": 10, "completion_tokens": 5,
                 "total_tokens": 15, "cached_tokens": None, "reasoning_tokens": None},
    "estimated": {"calls": 1, "prompt_tokens": 8, "completion_tokens": 4,
                  "total_tokens": 12},
    "roles": [], "models": [],
}

def fake_run_job(source, data_dir, *, on_started=None, on_progress=None, **kwargs):
    on_started("job-events-1", False)
    if on_progress is not None:
        on_progress({
            "job_id": "job-events-1", "status": "running", "stage": "TRANSLATING",
            "progress": {"done": 1, "total": 4, "percent": 25},
            "blocking_count": 0, "next_action": "gui:job-events-1/workbench",
            "usage": USAGE,
        })
        on_progress({
            "job_id": "job-events-1", "status": "paused", "stage": "WAITING",
            "progress": {"done": 2, "total": 4, "percent": 50},
            "blocking_count": 1, "next_action": "gui:job-events-1/review",
            "usage": USAGE,
        })
    return {
        "job_id": "job-events-1", "status": "paused", "status_label": "paused",
        "stage": "WAITING", "progress": {"done": 2, "total": 4, "percent": 50},
        "active": False, "blocking_count": 1, "can_deliver": False,
        "next_action": "gui:job-events-1/review", "error": "", "usage": USAGE,
        "reused": False, "dry_run": False, "plan": None,
        "warnings": ["operation warning"],
    }

cli_run.run_job = fake_run_job
raise SystemExit(entry.main(sys.argv[1:]))
'''


def _env(data_dir: Path | None = None, *, encoding: str = "utf-8") -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    env["QT_QPA_PLATFORM"] = "offscreen"
    if encoding == "utf-8":
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
    else:
        env["PYTHONUTF8"] = "0"
        env["PYTHONIOENCODING"] = encoding
    if data_dir is not None:
        env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
        env["FOLITH_OUTPUT_DIR"] = str(data_dir)
    return env


def _run_cli(args: list[str], *, data_dir: Path | None = None,
             script: str | None = None,
             encoding: str = "utf-8") -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "folith.cli", *args] if script is None else [
        sys.executable, "-c", script, *args]
    return subprocess.run(
        command, cwd=str(ROOT), env=_env(data_dir, encoding=encoding),
        capture_output=True, text=True, encoding="utf-8", check=False)


def _json_stdout(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (
        f"stdout must carry exactly one JSON object, got {lines!r} "
        f"(stderr={result.stderr!r})")
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


def _events(result: subprocess.CompletedProcess[str]) -> list[dict]:
    events = []
    for line in result.stderr.splitlines():
        assert line.strip(), f"empty line in event stream: {result.stderr!r}"
        event = json.loads(line)
        assert isinstance(event, dict), (line, event)
        assert event.get("type") in ALLOWED_TYPES, event
        assert set(event) >= {"type", "job_id"}
        events.append(event)
    assert events, f"no event lines on stderr: {result.stderr!r}"
    assert events[0]["type"] == "started", events
    assert events[-1]["type"] == "finished", events
    return events


def _write_provider_config(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "OpenAI", "model": "gpt-5", "api_key": SECRET_KEY,
        "base_url": (f"https://relay-user:{URL_PASSWORD}@relay.invalid/v1"
                     f"?key={URL_QUERY}"),
    }, ensure_ascii=False), encoding="utf-8")


def _seed_job(data_dir: Path, job_id: str, *, blocking: bool = False) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    state = core.new_job_state("秘 密 源书.docx")
    state.update({
        "project_id": "project-events", "target_lang": "English",
        "created_at": FIXED_STAMP, "updated_at": FIXED_STAMP,
        "paras": [SOURCE_SENTENCE],
        "pairs": [{"source": SOURCE_SENTENCE, "target": "safe translation"}],
        "p1_done": True, "p2_done": True,
    })
    if blocking:
        state["findings"] = [{
            "type": "check", "severity": "blocking", "segment_index": 0,
            "summary": "needs a human", "resolved": False,
        }]
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)


def test_schema_advertises_events_and_emits_started_finished(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider_config(data_dir)
    result = _run_cli(["schema", "--json", "--events", "jsonl",
                       "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json_stdout(result)
    assert payload["schema_version"] == 1
    for entry in payload["commands"]:
        names = [arg["name"] for arg in entry["arguments"]]
        assert "--events" in names, entry["name"]
        event_arg = next(arg for arg in entry["arguments"] if arg["name"] == "--events")
        for event_type in EVENT_TYPES:
            assert event_type in event_arg["description"]
    events = _events(result)
    assert [event["type"] for event in events] == ["started", "finished"]
    assert events[-1]["status"] == "ok" and events[-1]["exit_code"] == 0
    skill = (ROOT / "skills" / "folith-cli" / "SKILL.md").read_text(encoding="utf-8")
    assert "--events jsonl" in skill
    for event_type in EVENT_TYPES:
        assert event_type in skill


@pytest.mark.parametrize("with_json", [True, False])
def test_run_events_stream_fixed_types_and_stdout_single_json(tmp_path, with_json):
    data_dir = tmp_path / "data"
    _write_provider_config(data_dir)
    args = ["run", "book.txt", "--events", "jsonl", "--data-dir", str(data_dir)]
    if with_json:
        args.insert(-2, "--json")
    result = _run_cli(args, data_dir=data_dir, script=_FAKE_RUN)
    assert result.returncode == 3, (result.stdout, result.stderr)
    payload = _json_stdout(result)
    assert payload["command"] == "run"
    assert payload["job_id"] == "job-events-1" and payload["status"] == "paused"
    events = _events(result)
    assert {event["type"] for event in events} == ALLOWED_TYPES
    started = events[0]
    assert started == {"type": "started", "job_id": "job-events-1", "reused": False}
    progresses = [event for event in events if event["type"] == "progress"]
    assert progresses[-1]["progress"] == {"done": 2, "total": 4, "percent": 50}
    assert progresses[-1]["done"] == 2 and progresses[-1]["percent"] == 50
    stages = [event["stage"] for event in events if event["type"] == "stage"]
    assert "TRANSLATING" in stages and "WAITING" in stages
    waiting = [event for event in events if event["type"] == "waiting_human"][-1]
    assert waiting["status"] == "paused"
    assert waiting["next_action"] == "gui:job-events-1/review"
    usage = [event for event in events if event["type"] == "usage"][-1]
    assert usage["usage"]["reported"]["prompt_tokens"] == 10
    assert usage["calls"] == 2
    warning = [event for event in events if event["type"] == "warning"][-1]
    assert warning["code"] == "operation_warning"
    finished = events[-1]
    assert finished["job_id"] == "job-events-1"
    assert finished["status"] == "paused" and finished["exit_code"] == 3


def test_real_status_and_wait_events_never_leak_keys_source_or_paths(tmp_path):
    data_dir = tmp_path / "private events data dir 数据"
    _write_provider_config(data_dir)
    _seed_job(data_dir, "job-events-safe", blocking=True)
    for args, expected_rc in (
        (["status", "job-events-safe", "--json", "--events", "jsonl",
          "--data-dir", str(data_dir)], 0),
        (["wait", "job-events-safe", "--json", "--events", "jsonl",
          "--data-dir", str(data_dir)], 3),
    ):
        result = _run_cli(args, data_dir=data_dir)
        assert result.returncode == expected_rc, (args, result.stdout, result.stderr)
        payload = _json_stdout(result)
        assert payload["command"] == args[0]
        assert payload["job_id"] == "job-events-safe"
        events = _events(result)
        assert events[0]["job_id"] == "job-events-safe"
        assert events[-1]["exit_code"] == expected_rc
        assert any(event["type"] == "usage" for event in events)
        stream = result.stdout + "\n" + result.stderr
        for token in (SECRET_KEY, URL_PASSWORD, URL_QUERY, SOURCE_SENTENCE,
                      str(data_dir.resolve())):
            assert token not in result.stderr, f"{token!r} leaked into event stream"
        for token in (SECRET_KEY, URL_PASSWORD, URL_QUERY, SOURCE_SENTENCE):
            assert token not in stream, f"{token!r} leaked into CLI output"
    wait_events = _events(_run_cli(
        ["wait", "job-events-safe", "--json", "--events", "jsonl",
         "--data-dir", str(data_dir)], data_dir=data_dir))
    assert any(event["type"] == "waiting_human" for event in wait_events)
    assert any(event["type"] == "progress" for event in wait_events)
    assert any(event["type"] == "stage" for event in wait_events)


def test_run_error_still_has_clean_event_stream_without_absolute_path(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider_config(data_dir)
    missing = tmp_path / "missing private book.txt"
    result = _run_cli(
        ["run", str(missing), "--json", "--events", "jsonl",
         "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 2, (result.stdout, result.stderr)
    payload = _json_stdout(result)
    assert payload["error"]["code"] == "invalid_source"
    events = _events(result)
    assert [event["type"] for event in events] == ["started", "finished"]
    assert events[-1]["status"] == "error"
    assert events[-1]["exit_code"] == 2 and events[-1]["error_code"] == "invalid_source"
    assert str(tmp_path) not in result.stderr
    assert "missing private book.txt" not in result.stderr


def test_gbk_events_are_ascii_and_parse_without_breaking_stdout(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    script = _FAKE_RUN.replace("job-events-1", "وظيفة-عربية").replace(
        '"operation warning"', '"تحذير"')
    env = _env(data_dir, encoding="gbk")
    result = subprocess.run(
        [sys.executable, "-c", script, "run", "book.txt", "--json",
         "--events", "jsonl", "--data-dir", str(data_dir)],
        cwd=str(ROOT), env=env, capture_output=True, check=False)
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert all(byte < 128 for byte in result.stdout)
    assert all(byte < 128 for byte in result.stderr)
    stdout = json.loads(result.stdout.decode("ascii"))
    assert stdout["job_id"] == "وظيفة-عربية"
    events = [json.loads(line.decode("ascii"))
              for line in result.stderr.splitlines() if line.strip()]
    assert {event["type"] for event in events} == ALLOWED_TYPES


def test_events_redact_absolute_paths_with_spaces_and_windows_shapes(tmp_path):
    from folith.cli import entry

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    unix_spaced = "/" + "/".join((
        "Users", "alice", "Library", "Application Support", "Folit",
        "data", "book.txt"))
    win_spaced = "C:" + "\\" + "\\".join((
        "Users", "Alice", "My Documents", "book.txt"))
    unc_spaced = "\\\\" + "\\".join((
        "fileserver", "Shared Books", "My Documents", "book.txt"))
    mac_temp = "/private/var/folders/" + "Ab" + "/My Book/data.txt"
    paths = [
        unix_spaced,
        win_spaced,
        unc_spaced,
    ]
    for bad_path in paths:
        result = _run_cli(
            ["status", bad_path, "--events", "jsonl",
             "--data-dir", str(data_dir)], data_dir=data_dir)
        assert result.returncode == 2, (bad_path, result.stdout, result.stderr)
        payload = _json_stdout(result)
        assert payload["error"]["code"] == "job_not_found"
        events = _events(result)
        assert [event["type"] for event in events] == ["started", "finished"]
        assert all(event["job_id"] == "<path>" for event in events)
        for fragment in (bad_path, "alice", "Application Support",
                         "Folit", "Alice", "My Documents", "fileserver",
                         "Shared Books"):
            assert fragment not in result.stderr

    cleaned = entry._event_clean({
        "job_id": unix_spaced,
        "stage": win_spaced + " trailing",
        "next_action": "gui:/" + "/".join(("Users", "alice", "My Job", "review")),
        "status": "prefix " + mac_temp + " suffix",
    })
    assert cleaned["job_id"] == "<path>"
    assert cleaned["stage"] == "<path>"
    assert cleaned["next_action"] == "gui:<path>"
    assert cleaned["status"] == "prefix <path>"


def test_events_redact_arbitrary_root_chinese_paths_and_keep_ordinary_text(tmp_path):
    from folith.cli import entry

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    path_cases = [
        "/中文目录/我的书.txt",
        "/中文 目录/我的 书.docx",
        "/Users/张三/我的 文档/书.docx",
        "C:\\用户\\张三\\My Documents\\书.docx",
        "\\\\服务器\\共享 书\\我的 文档\\书.docx",
    ]
    for raw_path in path_cases:
        assert entry._event_text(raw_path) == "<path>", raw_path
        assert entry._event_text("前缀 " + raw_path + " 后缀") == "前缀 <path>"
        assert entry._event_text("路径：" + raw_path) == "路径：<path>"
        result = _run_cli(
            ["status", raw_path, "--events", "jsonl",
             "--data-dir", str(data_dir)], data_dir=data_dir)
        assert result.returncode == 2, (raw_path, result.stdout, result.stderr)
        payload = _json_stdout(result)
        assert payload["error"]["code"] == "job_not_found"
        events = _events(result)
        assert [event["type"] for event in events] == ["started", "finished"]
        assert all(event["job_id"] == "<path>" for event in events)
        assert raw_path not in result.stderr
        assert "中文目录" not in result.stderr and "我的书" not in result.stderr
        assert "张三" not in result.stderr and "共享 书" not in result.stderr

    ordinary = {
        "job_id": "job-events-1",
        "stage": "TRANSLATING",
        "status": "running/section",
        "next_action": "gui:job-events-1/review",
        "url": "https://example.com/a/b?x=1&y=2",
        "progress": "进度 50%：翻译/审校 和/or 1/2，普通 / 文本",
        "relative": "dir/file.txt",
        "slash": "/",
    }
    assert entry._event_clean(ordinary) == ordinary


@pytest.mark.parametrize("args_tail", [
    ["status", "--events", "jsonl"],
    ["status", "job-x", "--events", "bad"],
    ["run", "--events", "jsonl"],
])
def test_argparse_errors_with_events_emit_final_json_and_event_stream(
        tmp_path, args_tail):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    result = _run_cli([*args_tail, "--data-dir", str(data_dir)], data_dir=data_dir)
    assert result.returncode == 2, (result.stdout, result.stderr)
    payload = _json_stdout(result)
    assert payload["schema_version"] == 1
    error = payload["error"]
    assert error["code"] == "invalid_arguments"
    assert error["hint"] and error["next_command"].startswith("folith ")
    assert "usage:" not in result.stderr and "error:" not in result.stderr
    events = _events(result)
    assert [event["type"] for event in events] == ["started", "finished"]
    assert events[-1]["status"] == "error"
    assert events[-1]["exit_code"] == 2
    assert events[-1]["error_code"] == "invalid_arguments"
    assert str(data_dir) not in result.stderr
