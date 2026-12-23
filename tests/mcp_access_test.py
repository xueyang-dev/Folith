"""MCP access gate (#487): closed-by-default config, privacy and ownership."""
from __future__ import annotations

import ast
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


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    directory = tmp_path / "data"
    directory.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", directory)
    monkeypatch.setattr(privacy_mode, "_OVERRIDE", None)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(directory))
    return directory


def _project(data_dir: Path, name: str = "项目名不可泄露"):
    record = project_model.empty_project(project_model.new_project_id(), name)
    return project_model.save_project(data_dir, record)


def _task(data_dir: Path, project_id: str | None, *, filename: str = "book.docx"):
    job_id = f"mcpjob{uuid.uuid4().hex[:12]}"
    state = core.new_job_state(filename)
    if project_id is not None:
        state["project_id"] = project_id
    core.save_job_state(job_id, state)
    return job_id


def _write_access(data_dir: Path, payload) -> None:
    path = data_dir / access.ACCESS_FILENAME
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _valid_payload(project_ids, *, allow_suggestions=False, export_dir=""):
    return {
        "enabled": True,
        "project_ids": list(project_ids),
        "allow_suggestions": allow_suggestions,
        "export_dir": export_dir,
    }


def test_missing_unreadable_or_incomplete_access_file_is_closed(data_dir):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    assert access.load_access(data_dir) == access.AccessConfig.closed()
    with pytest.raises(access.AccessDenied) as denied:
        access.authorize_project(data_dir, project["project_id"])
    assert denied.value.code == access.ERROR_DISABLED

    cases = [
        "not json",
        "[]",
        "null",
        {"enabled": True},
    ]
    valid = _valid_payload([project["project_id"]])
    for field in access.REQUIRED_FIELDS:
        missing = dict(valid)
        missing.pop(field)
        cases.append(missing)
    for case in cases:
        _write_access(data_dir, case)
        assert access.load_access(data_dir) == access.AccessConfig.closed()
        with pytest.raises(access.AccessDenied) as denied:
            access.authorize_task(data_dir, job_id)
        assert denied.value.code == access.ERROR_DISABLED

    # Wrong types are closed just like missing fields.
    for field, bad in (
            ("enabled", "true"), ("enabled", 1),
            ("allow_suggestions", "false"),
            ("project_ids", "project-id"),
            ("project_ids", [""]), ("project_ids", [123]),
            ("export_dir", None), ("export_dir", 12)):
        broken = dict(valid)
        broken[field] = bad
        _write_access(data_dir, broken)
        assert not access.load_access(data_dir).enabled, (field, bad)


def test_access_file_is_reloaded_on_every_call_and_disable_is_immediate(data_dir):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    access.save_access(data_dir, access.AccessConfig(
        enabled=True,
        project_ids=(project["project_id"],),
        allow_suggestions=False,
        export_dir="",
    ))
    assert access.authorize_task(data_dir, job_id).project_id == project["project_id"]
    assert access.visible_project_ids(data_dir) == (project["project_id"],)

    # flip off on disk without any process restart
    _write_access(data_dir, _valid_payload([project["project_id"]]) | {"enabled": False})
    assert not access.load_access(data_dir).enabled
    with pytest.raises(access.AccessDenied) as denied:
        access.authorize_task(data_dir, job_id)
    assert denied.value.code == access.ERROR_DISABLED
    assert access.visible_project_ids(data_dir) == ()

    # changing the allowed project list takes effect immediately too
    other = _project(data_dir, "第二个项目")
    _write_access(data_dir, _valid_payload([other["project_id"]]))
    assert access.visible_project_ids(data_dir) == (other["project_id"],)
    with pytest.raises(access.AccessDenied) as denied:
        access.authorize_task(data_dir, job_id)
    assert denied.value.code == access.ERROR_TASK

    # deleting the file closes access immediately
    (data_dir / access.ACCESS_FILENAME).unlink()
    assert not access.load_access(data_dir).enabled


def test_only_allowed_existing_projects_and_their_tasks_are_authorized(data_dir):
    allowed = _project(data_dir, "机密项目甲")
    other = _project(data_dir, "机密项目乙")
    allowed_task = _task(data_dir, allowed["project_id"])
    other_task = _task(data_dir, other["project_id"])
    unclassified_task = _task(data_dir, None)
    missing_task = "mcpjob-does-not-exist"
    _write_access(data_dir, _valid_payload([
        allowed["project_id"], project_model.SYSTEM_PROJECT_ID]))

    grant = access.authorize_project(data_dir, allowed["project_id"])
    assert grant.project_id == allowed["project_id"]
    task_grant = access.authorize_task(data_dir, allowed_task)
    assert task_grant.project_id == allowed["project_id"]
    assert task_grant.task_id == allowed_task

    with pytest.raises(access.AccessDenied) as project_denied:
        access.authorize_project(data_dir, other["project_id"])
    with pytest.raises(access.AccessDenied) as missing_project:
        access.authorize_project(data_dir, "00000000-0000-0000-0000-000000000000")
    assert project_denied.value.code == missing_project.value.code == access.ERROR_PROJECT
    assert str(project_denied.value) == str(missing_project.value) == "项目不存在或未授权访问。"
    rendered = json.dumps([project_denied.value.as_error(),
                           missing_project.value.as_error()], ensure_ascii=False)
    assert "机密项目" not in rendered

    # Unauthorized task, missing task and unclassified task share one answer.
    messages = set()
    for job_id in (other_task, missing_task, unclassified_task, allowed_task + "x"):
        with pytest.raises(access.AccessDenied) as denied:
            access.authorize_task(data_dir, job_id)
        assert denied.value.code == access.ERROR_TASK
        messages.add(str(denied.value))
    assert messages == {"任务不存在或未授权访问。"}
    assert "机密项目" not in next(iter(messages))

    # System workspace and deleted projects stay refused even if listed.
    with pytest.raises(access.AccessDenied) as system_denied:
        access.authorize_project(data_dir, project_model.SYSTEM_PROJECT_ID)
    assert system_denied.value.code == access.ERROR_PROJECT
    _write_access(data_dir, _valid_payload([missing_task]))
    with pytest.raises(access.AccessDenied) as gone:
        access.authorize_project(data_dir, missing_task)
    assert gone.value.code == access.ERROR_PROJECT
    assert access.visible_project_ids(data_dir) == ()


def test_privacy_mode_always_refuses_with_reason_and_zero_body(data_dir):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    _write_access(data_dir, _valid_payload([project["project_id"]]))
    calls = []

    def handler(_grant):
        calls.append("called")
        return {"segments": [{"source": "should never be read"}]}

    privacy_mode.set_enabled(True, persist=True)
    try:
        with pytest.raises(access.AccessDenied) as denied:
            access.authorize_task(data_dir, job_id)
        assert denied.value.code == access.ERROR_PRIVACY
        assert "隐私模式" in str(denied.value)
        assert access.visible_project_ids(data_dir) == ()
        result = access.guarded_tool_call(data_dir, handler, task_id=job_id)
        assert result["ok"] is False
        assert result["error"]["code"] == access.ERROR_PRIVACY
        assert "隐私模式" in result["error"]["message"]
        assert set(result) == {"ok", "error"}
        assert "result" not in result and "content" not in result
        assert calls == []
    finally:
        privacy_mode.set_enabled(False, persist=True)
    assert access.authorize_task(data_dir, job_id).project_id == project["project_id"]


def test_privacy_mode_file_in_explicit_data_dir_is_honoured(tmp_path, monkeypatch):
    other = tmp_path / "other-data"
    other.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", elsewhere)
    monkeypatch.setattr(privacy_mode, "_OVERRIDE", None)
    project = _project(other)
    job_id = _task(other, project["project_id"])
    _write_access(other, _valid_payload([project["project_id"]]))
    (other / privacy_mode.PRIVACY_CONFIG_FILE).write_text(
        json.dumps({"enabled": True, "disable_id": "test"}),
        encoding="utf-8")
    with pytest.raises(access.AccessDenied) as denied:
        access.authorize_task(other, job_id)
    assert denied.value.code == access.ERROR_PRIVACY
    assert "隐私模式" in str(denied.value)


def test_suggestions_and_export_require_their_own_switches(data_dir, tmp_path):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    _write_access(data_dir, _valid_payload([project["project_id"]]))
    with pytest.raises(access.AccessDenied) as suggestions:
        access.authorize_project(data_dir, project["project_id"],
                                 require_suggestions=True)
    assert suggestions.value.code == access.ERROR_SUGGESTIONS
    with pytest.raises(access.AccessDenied) as export:
        access.authorize_task(data_dir, job_id, require_export=True)
    assert export.value.code == access.ERROR_EXPORT

    export_dir = str(tmp_path / "exports")
    _write_access(data_dir, _valid_payload(
        [project["project_id"]], allow_suggestions=True, export_dir=export_dir))
    grant = access.authorize_tool(data_dir, task_id=job_id,
                                  require_suggestions=True,
                                  require_export=True)
    assert grant.project_id == project["project_id"]
    assert grant.allow_suggestions is True
    assert grant.config.export_directory == Path(export_dir)


def test_three_refusals_return_zero_body_and_never_call_the_handler(data_dir):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    other_job = _task(data_dir, _project(data_dir, "未授权项目")["project_id"])
    calls = []

    def handler(_grant):
        calls.append("called")
        return {"body": "正文"}

    def check(result):
        assert result["ok"] is False
        assert set(result) == {"ok", "error"}
        assert "body" not in result and "result" not in result and "content" not in result
        assert "正文" not in json.dumps(result, ensure_ascii=False)
        assert "未授权项目" not in json.dumps(result, ensure_ascii=False)

    # 1) closed (no file)
    check(access.guarded_tool_call(data_dir, handler, task_id=job_id))
    # 2) unauthorized task
    _write_access(data_dir, _valid_payload([project["project_id"]]))
    check(access.guarded_tool_call(data_dir, handler, task_id=other_job))
    # 3) privacy mode
    privacy_mode.set_enabled(True, persist=True)
    try:
        check(access.guarded_tool_call(data_dir, handler, task_id=job_id))
    finally:
        privacy_mode.set_enabled(False, persist=True)
    assert calls == []


def test_guarded_tool_call_runs_and_sanitizes_the_handler(data_dir):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    _write_access(data_dir, _valid_payload([project["project_id"]]))
    grant_box = []

    def handler(grant):
        grant_box.append(grant.project_id)
        return {"segments": [{"source": "原文", "target": "译文"}],
                "data_dir": str(data_dir),
                "next_command": f"folith jobs --json --data-dir {data_dir}"}

    result = access.guarded_tool_call(data_dir, handler, task_id=job_id)
    assert result["ok"] is True
    assert grant_box == [project["project_id"]]
    clean = result["result"]
    assert clean["segments"] == [{"source": "原文", "target": "译文"}]
    assert "data_dir" not in clean and "next_command" not in clean


def _tool_module_owns_no_exit(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            imported.add(module)
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            called.add(node.func.id)
    assert not any(item.endswith("access") or item.endswith("sanitize")
                   for item in imported), path.name
    assert "print" not in called, path.name
    assert "guarded_tool_call" not in called, path.name


def test_tool_modules_are_pure_and_service_registry_owns_the_guard():
    mcp_dir = ROOT / "folith" / "mcp"
    infrastructure = {
        "access.py", "sanitize.py", "__init__.py", "__main__.py",
        "protocol.py", "server.py", "call_log.py",
    }
    for path in sorted(mcp_dir.glob("*.py")):
        if path.name in infrastructure:
            continue
        _tool_module_owns_no_exit(path)
    server_source = (mcp_dir / "server.py").read_text(encoding="utf-8")
    assert "call_log.logged_guarded_tool_call(" in server_source
    assert "tools_read.READ_TOOLS" in server_source
    assert "tools_export.EXPORT_TOOLS" in server_source
    assert "tools_suggest.SUGGEST_TOOLS" in server_source
    from folith.mcp import tools_export, tools_read, tools_suggest

    assert [tool.name for tool in tools_read.READ_TOOLS] == [
        "list_projects", "list_tasks", "get_task_status",
        "get_segments", "get_findings",
        "lookup_terms", "search_memory", "get_style_guide",
    ]
    assert [tool.name for tool in tools_export.EXPORT_TOOLS] == [
        "export_review_copy",
    ]
    assert [tool.name for tool in tools_suggest.SUGGEST_TOOLS] == [
        "submit_suggestions",
    ]


def test_removed_aliases_are_absent():
    assert not hasattr(access, "run_tool_call")
    assert "run_tool_call" not in access.__all__
    for name in ("sanitize_for_agent", "sanitize_tool_result",
                 "sanitize_tool_error"):
        assert not hasattr(sanitize, name), name
        assert name not in sanitize.__all__, name


@pytest.mark.parametrize("payload", [
    "not json",
    "[]",
    "null",
    "{}",
    '{"enabled": "true"}',
    '{"enabled": 1}',
])
def test_corrupt_privacy_file_refuses_mcp_access(data_dir, payload):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    _write_access(data_dir, _valid_payload([project["project_id"]]))
    privacy_path = data_dir / privacy_mode.PRIVACY_CONFIG_FILE
    privacy_path.write_text(payload, encoding="utf-8")
    calls = []

    def handler(_grant):
        calls.append("called")
        return {"segments": [{"source": "must not escape"}]}

    with pytest.raises(access.AccessDenied) as denied:
        access.authorize_task(data_dir, job_id)
    assert denied.value.code == access.ERROR_PRIVACY
    result = access.guarded_tool_call(data_dir, handler, task_id=job_id)
    assert result["ok"] is False
    assert result["error"]["code"] == access.ERROR_PRIVACY
    assert set(result) == {"ok", "error"}
    assert "must not escape" not in json.dumps(result, ensure_ascii=False)
    assert calls == []

    # Only a missing privacy file counts as disabled.
    privacy_path.unlink()
    assert access.authorize_task(data_dir, job_id).project_id == project["project_id"]


def test_unreadable_privacy_file_refuses_mcp_access(data_dir, monkeypatch):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    _write_access(data_dir, _valid_payload([project["project_id"]]))
    privacy_path = data_dir / privacy_mode.PRIVACY_CONFIG_FILE
    privacy_path.write_text(json.dumps({"enabled": False}), encoding="utf-8")
    original_read_text = Path.read_text

    def failing_read_text(self, *args, **kwargs):
        if Path(self) == privacy_path:
            raise PermissionError("privacy config unreadable")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", failing_read_text)
    with pytest.raises(access.AccessDenied) as denied:
        access.authorize_task(data_dir, job_id)
    assert denied.value.code == access.ERROR_PRIVACY


def test_disabling_access_during_handler_refuses_result(data_dir):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    _write_access(data_dir, _valid_payload([project["project_id"]]))

    def handler(_grant):
        _write_access(data_dir, _valid_payload(
            [project["project_id"]]) | {"enabled": False})
        return {"segments": [{"source": "secret result body"}]}

    result = access.guarded_tool_call(data_dir, handler, task_id=job_id)
    assert result["ok"] is False
    assert result["error"]["code"] == access.ERROR_DISABLED
    assert set(result) == {"ok", "error"}
    rendered = json.dumps(result, ensure_ascii=False)
    assert "secret result body" not in rendered and "result" not in result


def test_privacy_enabled_during_handler_refuses_error_or_result(data_dir):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    _write_access(data_dir, _valid_payload([project["project_id"]]))

    def handler(_grant):
        privacy_mode.set_enabled(True, persist=True)
        raise RuntimeError("late handler error after switch")

    try:
        result = access.guarded_tool_call(data_dir, handler, task_id=job_id)
        assert result["ok"] is False
        assert result["error"]["code"] == access.ERROR_PRIVACY
        assert "late handler error" not in json.dumps(result, ensure_ascii=False)
    finally:
        privacy_mode.set_enabled(False, persist=True)


def test_memory_privacy_false_cannot_override_saved_enabled(data_dir):
    project = _project(data_dir)
    job_id = _task(data_dir, project["project_id"])
    _write_access(data_dir, _valid_payload([project["project_id"]]))
    privacy_path = data_dir / privacy_mode.PRIVACY_CONFIG_FILE
    privacy_path.write_text(
        json.dumps({"enabled": True, "disable_id": "saved"}),
        encoding="utf-8")

    # An in-memory temporary False must not clear the persisted enabled flag.
    with privacy_mode.privacy_mode_override(False):
        with pytest.raises(access.AccessDenied) as denied:
            access.authorize_task(data_dir, job_id)
        assert denied.value.code == access.ERROR_PRIVACY
        assert access.visible_project_ids(data_dir) == ()

    # The temporary value may only tighten: True refuses even without a file.
    privacy_path.unlink()
    with privacy_mode.privacy_mode_override(True):
        with pytest.raises(access.AccessDenied) as denied:
            access.authorize_task(data_dir, job_id)
        assert denied.value.code == access.ERROR_PRIVACY


def test_save_access_rejects_export_dir_overlapping_data_dir(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    project = _project(data_dir)
    valid_dir = tmp_path / "exports"
    valid_dir.mkdir()
    saved = access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project["project_id"],),
        allow_suggestions=False, export_dir=str(valid_dir)))
    assert saved.export_dir == str(valid_dir)
    access_path = data_dir / access.ACCESS_FILENAME
    before = access_path.read_bytes()

    link = tmp_path / "data-link"
    link.symlink_to(data_dir, target_is_directory=True)
    for bad in (data_dir, data_dir / "nested", tmp_path, link):
        with pytest.raises(access.AccessConfigError) as rejected:
            access.save_access(data_dir, access.AccessConfig(
                enabled=True, project_ids=(project["project_id"],),
                allow_suggestions=False, export_dir=str(bad)))
        message = str(rejected.value)
        assert "数据目录" in message
        assert "上级" in message or "内" in message
        assert str(tmp_path) not in message
        assert access_path.read_bytes() == before
        assert access.load_access(data_dir).export_dir == str(valid_dir)

    # Mapping form goes through the same validation.
    with pytest.raises(access.AccessConfigError):
        access.save_access(data_dir, {
            "enabled": True,
            "project_ids": [project["project_id"]],
            "allow_suggestions": False,
            "export_dir": str(path_dir := data_dir / "inside"),
        })
    assert not path_dir.exists()
    assert access_path.read_bytes() == before
