"""Settings › CLI & MCP: switch, scope, permissions, setup, recent calls."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton, QApplication, QCheckBox, QLabel, QPushButton, QWidget,
)

import core  # noqa: E402
from folith import privacy_mode, project as project_model  # noqa: E402
from folith.mcp import access, call_log  # noqa: E402
from folith.qt import adapter, i18n, style  # noqa: E402
from folith.qt.agent_access_page import (  # noqa: E402
    AgentAccessPage, _is_transient_location, _result_text, config_payload,
    program_invocation,
)
from folith.qt.dialogs import EngineDialog  # noqa: E402
from folith.qt.layout_direction import set_layout_direction  # noqa: E402
from folith.qt.style import ElideLabel  # noqa: E402
from folith.qt.workers import TaskRunner  # noqa: E402

LEGACY = "2025-11-25"
TODAY = "2026-12-24T12:34:00+00:00"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    logs = tmp_path / "logs"
    logs.mkdir()
    settings = tmp_path / "settings"
    settings.mkdir()
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(logs))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(settings))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    monkeypatch.setattr(privacy_mode, "_OVERRIDE", None)
    yield data_dir


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance


@pytest.fixture(autouse=True)
def _restore_language(app):
    yield
    i18n.set_language("zh-CN")
    i18n._catalog.cache_clear()
    set_layout_direction(app, Qt.LayoutDirection.LeftToRight)


def _settle(app, rounds: int = 8) -> None:
    for _ in range(rounds):
        app.processEvents()


def _project(data_dir: Path, name: str) -> str:
    record = project_model.save_project(
        data_dir, project_model.empty_project(project_model.new_project_id(), name))
    return str(record["project_id"])


def _task_summary(data_dir: Path, job_id: str, project_id: str) -> None:
    folder = data_dir / job_id
    folder.mkdir()
    (folder / "summary.json").write_text(json.dumps({
        "job_id": job_id, "filename": f"{job_id}.docx", "project_id": project_id,
        "status_label": "待审校", "target_lang": "English",
    }), encoding="utf-8")


def _recent(data_dir: Path, *, project_id: str = "", rows: int = 2) -> None:
    entries = [
        ("submit_suggestions", "denied", 0, "Claude Desktop", "1.0", "2026-12-24T10:32:00+00:00"),
        ("get_segments", "ok", 40, "Claude Desktop", "1.0", "2026-12-24T10:31:00+00:00"),
        ("lookup_terms", "ok", 12, "Cursor", "0.50", "2026-12-23T21:08:00+00:00"),
        ("list_tasks", "ok", 3, "Cursor", "0.50", "2026-12-23T21:07:00+00:00"),
        ("get_findings", "ok", 7, "Claude Desktop", "1.0", "2026-12-23T21:06:00+00:00"),
        ("search_memory", "ok", 5, "Claude Desktop", "1.0", "2026-12-23T21:05:00+00:00"),
    ]
    selected = entries[:rows]
    for index, (tool, code, count, client, version, stamp) in enumerate(reversed(selected)):
        call_log.record_call(
            data_dir, tool=tool, result_code=code, count=count,
            project_id=project_id, task_id="", client={"name": client, "version": version},
            timestamp=stamp, extra_secrets=())


def _page(app, data_dir: Path, **extra) -> AgentAccessPage:
    page = AgentAccessPage(data_dir=data_dir, **extra)
    page.resize(720, 760)
    page.show()
    _settle(app)
    return page


def _dialog(app, data_dir: Path) -> EngineDialog:
    dialog = EngineDialog(
        adapter.EngineConfig(target_lang="简体中文", provider="", model="", api_key=""),
        TaskRunner())
    dialog.resize(860, 640)
    dialog.show_page("agent")
    dialog.show()
    _settle(app)
    return dialog


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update({
        "QT_QPA_PLATFORM": "offscreen",
        "FOLITH_SKIP_ONBOARDING": "1",
        "CI": "1",
        "FOLITH_OUTPUT_DIR": str(data_dir),
        "FOLITH_DESKTOP_DATA_DIR": str(data_dir),
    })
    return env


def test_page_is_closed_by_default_and_shows_only_switch_and_note(app, _isolated):
    data_dir = _isolated
    project_id = _project(data_dir, "海港来信")
    page = _page(app, data_dir)
    try:
        assert page.master_switch.isChecked() is False
        assert page.content.isVisible() is False
        assert page.master_note.isVisible() is True
        assert "密钥" in page.master_note.text()
        assert access.load_access(data_dir) == access.AccessConfig.closed()
        assert not (data_dir / access.ACCESS_FILENAME).exists()
        assert project_id
    finally:
        page.close()
        page.deleteLater()


def test_cli_example_copies_only_the_command_without_enabling_access(app, _isolated):
    page = _page(app, _isolated)
    try:
        example = page.command_example
        example.copy_button.click()
        assert QApplication.clipboard().text() == "folith --help"
        assert example.copy_button.toolTip() == i18n.tr('已复制')
        assert not page.master_switch.isChecked()
        assert not (_isolated / access.ACCESS_FILENAME).exists()
    finally:
        page.close()
        page.deleteLater()


def test_master_switch_and_choices_write_immediately(app, _isolated):
    data_dir = _isolated
    first = _project(data_dir, "海港来信")
    second = _project(data_dir, "田野笔记")
    _task_summary(data_dir, "job-0000000000000001", first)
    page = _page(app, data_dir)
    try:
        QTest.keyClick(page.master_switch, Qt.Key.Key_Space)
        _settle(app)
        assert page.master_switch.isChecked() is True
        assert page.content.isVisible() is True
        assert QApplication.activeModalWidget() is None, "turning access on must not ask for confirmation"
        saved = access.load_access(data_dir)
        assert saved == access.AccessConfig(
            enabled=True, project_ids=(), allow_suggestions=False, export_dir="")
        assert page.projects_count.text() == "还没有勾选"
        assert "1 个任务" in page._project_choices[first].meta.text()

        page.project_checks[first].setChecked(True)
        _settle(app)
        assert access.load_access(data_dir).project_ids == (first,)
        assert page.projects_count.text() == "1 / 2"
        page.project_checks[second].setChecked(True)
        _settle(app)
        assert set(access.load_access(data_dir).project_ids) == {first, second}

        page.suggestions_switch.setChecked(True)
        _settle(app)
        assert access.load_access(data_dir).allow_suggestions is True

        export_dir = data_dir.parent / "review exports"
        export_dir.mkdir()
        assert page.set_export_dir(str(export_dir)) is True
        _settle(app)
        assert access.load_access(data_dir).export_dir == str(export_dir)
        assert page.export_path_label.fullText() == str(export_dir)
        assert page.change_export_button.isVisible() is True
        assert page.choose_export_button.isVisible() is False
        assert "不覆盖旧文件" in page.export_row.hint_label.text()

        before = access.load_access(data_dir)
        bad = data_dir / "inside"
        bad.mkdir()
        assert page.set_export_dir(str(bad)) is False
        assert access.load_access(data_dir) == before
        assert page.status_label.isVisible() is True

        page.master_switch.setChecked(False)
        _settle(app)
        assert access.load_access(data_dir).enabled is False
        assert page.content.isVisible() is False
    finally:
        page.close()
        page.deleteLater()


def test_privacy_mode_explains_whole_page_and_links_to_general(app, _isolated):
    data_dir = _isolated
    _project(data_dir, "海港来信")
    access.save_access(data_dir, access.AccessConfig(enabled=True))
    with privacy_mode.privacy_mode_override(True):
        page = _page(app, data_dir)
        try:
            assert page.privacy_banner.isVisible() is True
            assert "隐私模式开着" in page.privacy_banner.text()
            assert page.master_switch.isEnabled() is False
            assert page.content.isVisible() is False
            reached = []
            page.openGeneralRequested.connect(lambda: reached.append(True))
            action = page.privacy_banner.action_button()
            assert action.isVisible() is True and action.text() == i18n.tr('去「通用」关闭')
            action.click()
            assert reached == [True]
        finally:
            page.close()
            page.deleteLater()

    with privacy_mode.privacy_mode_override(True):
        dialog = _dialog(app, data_dir)
        try:
            page = dialog.agent_page
            assert dialog.current_page() == "agent"
            assert page.privacy_banner.isVisible() is True
            page.privacy_banner.action_button().click()
            _settle(app)
            assert dialog.current_page() == "general"
        finally:
            dialog.close()
            dialog.deleteLater()


def test_recent_access_renders_safe_rows_and_expands_in_page(app, _isolated):
    data_dir = _isolated
    project_id = _project(data_dir, "海港来信")
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project_id,)))
    _recent(data_dir, project_id=project_id, rows=6)
    page = _page(app, data_dir)
    try:
        assert page.recent_empty.isVisible() is False
        assert page.view_all_button.isVisible() is True
        assert page.view_all_button.text() == i18n.tr('查看全部')
        labels = [label.text() for label in page.recent_holder.findChildren(QLabel)]
        assert "Claude Desktop" in labels
        assert "提交修改建议" in labels and "读取段落" in labels
        assert "已拒绝" in labels and "40 段" in labels
        assert "海港来信" in labels
        assert "1.0" not in " ".join(labels), "client version is not a separate visible column"
        assert len(labels) == 4 * 5
        page.view_all_button.click()
        _settle(app)
        assert page.view_all_button.text() == i18n.tr('收起')
        assert page.recent_limit_label.isVisible() is True
        assert page.recent_limit_label.text() == i18n.tr('只显示最近 100 条')
        assert len(page.recent_holder.findChildren(QLabel)) == 6 * 5
        page.view_all_button.click()
        _settle(app)
        assert page.view_all_button.text() == i18n.tr('查看全部')
        assert page.recent_limit_label.isVisible() is False
    finally:
        page.close()
        page.deleteLater()


def test_privacy_and_transient_location_replace_copy_config(app, _isolated):
    data_dir = _isolated
    project_id = _project(data_dir, "海港来信")
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project_id,)))
    home = data_dir.parent / "home"
    home.mkdir()
    app_bundle = data_dir.parent / "Downloads" / "Folith.app"
    exe = app_bundle / "Contents" / "MacOS" / "Folith"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert _is_transient_location(
        platform="darwin", frozen=True, executable=exe, home=home) is True
    page = _page(app, data_dir, platform="darwin", frozen=True,
                 executable=exe, home=home)
    try:
        assert page.transient_banner.isVisible() is True
        assert "临时位置" in page.transient_banner.text()
        assert page.copy_row.isVisible() is False
    finally:
        page.close()
        page.deleteLater()


def test_explicit_data_dir_privacy_file_also_blocks_the_page(app, _isolated):
    data_dir = _isolated
    (data_dir / "privacy_mode.json").write_text(
        json.dumps({"enabled": True, "disable_id": "x"}), encoding="utf-8")
    page = _page(app, data_dir)
    try:
        assert page.privacy_banner.isVisible() is True
        assert page.master_switch.isEnabled() is False
    finally:
        page.close()
        page.deleteLater()


def test_app_path_alone_marks_a_packaged_transient_app(_isolated):
    data_dir = _isolated
    home = data_dir.parent / "home"
    home.mkdir()
    bundle = data_dir.parent / "Downloads" / "Folith.app"
    exe = bundle / "Contents" / "MacOS" / "Folith"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert _is_transient_location(
        platform="darwin", app_path=str(bundle), home=home) is True
    command, args = program_invocation(
        platform="darwin", app_path=str(bundle), executable=str(exe))
    assert command == str(exe) and args == ["mcp", "serve"]


def test_copy_config_launches_a_real_mcp_handshake(tmp_path, app, _isolated):
    data_dir = _isolated
    page = _page(app, data_dir)
    try:
        text = page.copy_config()
        assert QApplication.clipboard().text() == text
        assert page.copy_button.text() == i18n.tr('已复制')
        payload = json.loads(text)
        server = payload["mcpServers"]["folith"]
        assert Path(server["command"]).is_absolute()
        assert server["args"][-2:] == ["mcp", "serve"]
        handshake = "".join(json.dumps(message) + "\n" for message in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": LEGACY, "capabilities": {},
                "clientInfo": {"name": "copy-config-test", "version": "1.0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ))
        completed = subprocess.run(
            [server["command"], *server["args"]], input=handshake,
            capture_output=True, text=True, encoding="utf-8",
            cwd=str(tmp_path), env=_env(data_dir), timeout=30, check=False)
        assert completed.returncode == 0, (completed.stdout, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()
                     if line.strip()]
        assert [item.get("id") for item in responses] == [1, 2]
        for message in responses:
            assert message["jsonrpc"] == "2.0"
            assert "result" in message and "error" not in message
        assert responses[0]["result"]["protocolVersion"] == LEGACY
        assert "list_projects" in [
            tool["name"] for tool in responses[1]["result"]["tools"]]
    finally:
        page.close()
        page.deleteLater()


def test_copied_paths_are_absolute_for_packaged_platforms(tmp_path):
    windows = program_invocation(
        platform="win32", frozen=True,
        executable=str(tmp_path / "Apps" / "Folith" / "Folith.exe"))
    assert windows == (
        str(tmp_path / "Apps" / "Folith" / "bin" / "folith.exe"), ["mcp", "serve"])
    bundle = tmp_path / "Applications" / "Folith.app"
    exe = bundle / "Contents" / "MacOS" / "Folith"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    (bundle / "Contents" / "Info.plist").write_text(
        "<plist><dict><key>CFBundleExecutable</key><string>Folith</string></dict></plist>",
        encoding="utf-8")
    mac = program_invocation(
        platform="darwin", frozen=True, executable=str(exe), app_path=str(bundle))
    assert mac == (str(exe), ["mcp", "serve"])
    payload = config_payload(*mac)
    assert payload["mcpServers"]["folith"]["command"] == str(exe)
    assert payload["mcpServers"]["folith"]["args"] == ["mcp", "serve"]


def test_100_projects_render_quickly_with_search(app, _isolated):
    data_dir = _isolated
    for index in range(100):
        _project(data_dir, f"项目 {index:03d}")
    page = None
    started = time.monotonic()
    try:
        page = AgentAccessPage(data_dir=data_dir)
        access.save_access(data_dir, access.AccessConfig(enabled=True))
        page.refresh()
        page.resize(760, 760)
        page.show()
        _settle(app, 4)
        elapsed = time.monotonic() - started
        assert len(page.project_checks) == 100
        assert page.project_search.isVisible() is True
        assert page.projects_scroll.verticalScrollBar().maximum() > 0
        assert page.projects_scroll.horizontalScrollBar().maximum() == 0
        assert elapsed < 5.0, elapsed
        page.project_search.setText("099")
        _settle(app, 2)
        visible = [pid for pid, choice in page._project_choices.items()
                   if choice.isVisible()]
        assert len(visible) == 1
        assert page._project_names[visible[0]] == "项目 099"
    finally:
        if page is not None:
            page.close()
            page.deleteLater()


def test_keyboard_reaches_and_toggles_controls(app, _isolated):
    data_dir = _isolated
    first = _project(data_dir, "海港来信")
    _project(data_dir, "田野笔记")
    page = _page(app, data_dir)
    try:
        page.master_switch.setFocus()
        QTest.keyClick(page.master_switch, Qt.Key.Key_Space)
        _settle(app)
        assert page.master_switch.isChecked() is True
        assert access.load_access(data_dir).enabled is True

        checkbox = page.project_checks[first]
        checkbox.setFocus()
        QTest.keyClick(checkbox, Qt.Key.Key_Space)
        _settle(app)
        assert checkbox.isChecked() is True
        assert access.load_access(data_dir).project_ids == (first,)

        page.suggestions_switch.setFocus()
        QTest.keyClick(page.suggestions_switch, Qt.Key.Key_Space)
        _settle(app)
        assert access.load_access(data_dir).allow_suggestions is True

        seen: list[QWidget] = []
        widget = page.master_switch
        for _ in range(80):
            widget.setFocus()
            _settle(app, 2)
            focused = QApplication.focusWidget()
            if focused is not None and focused not in seen:
                seen.append(focused)
            page.focusNextChild()
            _settle(app, 1)
            widget = QApplication.focusWidget() or widget
            if widget is page.master_switch and len(seen) > 1:
                break
        required = {
            page.master_switch, checkbox, page.suggestions_switch,
            page.choose_export_button, page.copy_button, page.client_selector,
        }
        focus_chain = {widget, *seen}
        assert page.copy_button in focus_chain
        assert page.master_switch in focus_chain and page.suggestions_switch in focus_chain
        assert any(isinstance(item, QAbstractButton) for item in required)
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "ru", "ar", "fr", "de"])
def test_page_text_is_not_truncated_in_every_language(app, _isolated, code):
    data_dir = _isolated
    first = _project(data_dir, "Field Notes")
    second = _project(data_dir, "Harbour Letters")
    _task_summary(data_dir, "job-0000000000000001", first)
    export_dir = data_dir.parent / "Folith Review"
    export_dir.mkdir()
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(first, second), allow_suggestions=True,
        export_dir=str(export_dir)))
    _recent(data_dir, project_id=first, rows=3)
    i18n.set_language(code)
    set_layout_direction(app, Qt.LayoutDirection.RightToLeft if code == "ar"
                         else Qt.LayoutDirection.LeftToRight)
    dialog = _dialog(app, data_dir)
    try:
        page = dialog.agent_page
        assert page.content.isVisible() is True
        dialog.resize(680, 640)
        _settle(app, 12)
        for widget in page.findChildren(QWidget):
            if not widget.isVisible():
                continue
            if isinstance(widget, ElideLabel):
                continue
            if isinstance(widget, QLabel):
                text = widget.text()
                if not text:
                    continue
                if widget.wordWrap():
                    needed = widget.heightForWidth(widget.width())
                    if needed > 0:
                        assert widget.height() + 2 >= needed, (code, text, widget.height(), needed)
                else:
                    metrics = widget.fontMetrics()
                    for line in text.splitlines() or [text]:
                        assert widget.width() + 1 >= metrics.horizontalAdvance(line), (
                            code, text, widget.width(), metrics.horizontalAdvance(line))
            elif isinstance(widget, QCheckBox):
                assert widget.width() + 1 >= widget.sizeHint().width(), (
                    code, widget.text(), widget.width(), widget.sizeHint().width())
            elif isinstance(widget, QPushButton):
                if widget.text():
                    assert widget.width() + 1 >= widget.sizeHint().width(), (
                        code, widget.text(), widget.width(), widget.sizeHint().width())
        assert page.copy_title.width() + 2 >= page.copy_row.width()
        assert page.copy_hint.width() + 2 >= page.copy_row.width()
        assert page.copy_controls.width() <= page.copy_row.width() + 2
        assert dialog.pages["agent"].horizontalScrollBar().maximum() == 0
        assert page.projects_scroll.horizontalScrollBar().maximum() == 0
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "ru", "ar", "fr", "de"])
def test_project_task_counts_use_singular_and_plural_in_every_language(
        app, _isolated, code):
    data_dir = _isolated
    one = _project(data_dir, "One task")
    many = _project(data_dir, "Many tasks")
    _task_summary(data_dir, "job-0000000000000001", one)
    for index in range(3):
        _task_summary(data_dir, f"job-000000000000000{index + 2}", many)
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(one, many)))
    expected_one = {
        "zh-CN": "1 个任务", "en": "1 task", "es": "1 tarea",
        "ru": "1 задача", "ar": "1 مهمة", "fr": "1 tâche", "de": "1 Aufgabe",
    }[code]
    expected_many = {
        "zh-CN": "3 个任务", "en": "3 tasks", "es": "3 tareas",
        "ru": "Задач: 3", "ar": "3 مهمة", "fr": "3 tâches", "de": "3 Aufgaben",
    }[code]
    i18n.set_language(code)
    page = _page(app, data_dir)
    try:
        assert page._project_choices[one].meta.text() == expected_one
        assert page._project_choices[many].meta.text() == expected_many
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "ru", "ar", "fr", "de"])
def test_recent_result_counts_carry_units_for_every_tool(app, code):
    i18n.set_language(code)
    for tool in (
            "list_projects", "list_tasks", "get_task_status", "get_segments",
            "get_findings", "lookup_terms", "search_memory", "get_style_guide",
            "export_review_copy", "submit_suggestions"):
        text = _result_text({"tool": tool, "result_code": "ok", "count": 12})
        assert "12" in text, (code, tool, text)
        unit = text.replace("12", "").strip(" :")
        assert unit and any(ch.isalpha() for ch in unit), (code, tool, text)
        assert text != "12", (code, tool, text)
    assert _result_text({"tool": "submit_suggestions", "result_code": "ok",
                         "count": 1}) != "1"
    assert _result_text({"tool": "submit_suggestions", "result_code": "ok",
                         "count": 1}) != "1 "
    if code == "en":
        assert i18n.tr_n('{v0} 条', 12, v0=12) == "12"
        assert i18n.tr_n('{v0} 条', 1, v0=1) == "1"
        assert i18n.tr_n('{v0} 条结果', 1, v0=1) == "1 result"
        assert _result_text({"tool": "list_projects", "result_code": "ok",
                             "count": 1}) == "1 project"
        assert _result_text({"tool": "get_segments", "result_code": "ok",
                             "count": 1}) == "1 segment"
        assert _result_text({"tool": "submit_suggestions", "result_code": "ok",
                             "count": 12}) == "12 results"


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "ru", "de"])
def test_recent_actions_and_names_fit_and_scroll_to_bottom(app, _isolated, code):
    data_dir = _isolated
    project_id = _project(data_dir, "Harbour Letters")
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project_id,)))
    now = "2026-12-24T10:32:00+00:00"
    for index in range(6):
        call_log.record_call(
            data_dir, tool="submit_suggestions", result_code="ok",
            count=12, project_id=project_id, client={"name": "Claude Desktop", "version": "1.0"},
            timestamp=now, extra_secrets=())
    i18n.set_language(code)
    dialog = _dialog(app, data_dir)
    try:
        dialog.resize(760, 520)
        _settle(app, 8)
        page = dialog.agent_page
        page.view_all_button.click()
        _settle(app, 8)
        action_labels = [label for label in page.recent_holder.findChildren(QLabel)
                         if label.text() == i18n.tr('提交修改建议')]
        assert action_labels
        names = page.recent_holder.findChildren(ElideLabel)
        assert {label.text() for label in names} == {"Claude Desktop", "Harbour Letters"}
        assert all(label.accessibleName() == label.fullText() for label in names)
        for label in action_labels:
            assert label.height() + 2 >= label.fontMetrics().height()
            assert label.height() <= label.fontMetrics().height() + 4, (
                label.text(), label.height(), label.fontMetrics().height())
            assert label.width() + 1 >= label.fontMetrics().horizontalAdvance(label.text())
        scroll = dialog.pages["agent"].verticalScrollBar()
        assert scroll.maximum() > 0
        scroll.setValue(scroll.maximum())
        _settle(app, 4)
        labels = [label for label in page.recent_holder.findChildren(QLabel)]
        last = labels[-1]
        viewport = dialog.pages["agent"].viewport()
        bottom = last.mapTo(viewport, last.rect().bottomLeft()).y()
        assert last.isVisible() and bottom <= viewport.height()
        assert last.visibleRegion().boundingRect() == last.rect()
        assert dialog.pages["agent"].horizontalScrollBar().maximum() == 0
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("action", ["master_off", "uncheck_project", "suggestions_off"])
def test_revoking_access_always_succeeds_even_with_invalid_export_dir(
        app, _isolated, action):
    data_dir = _isolated
    project_id = _project(data_dir, "海港来信")
    bad_export = data_dir / "inside"
    bad_export.mkdir()
    (data_dir / access.ACCESS_FILENAME).write_text(json.dumps({
        "enabled": True,
        "project_ids": [project_id],
        "allow_suggestions": True,
        "export_dir": str(bad_export),
    }), encoding="utf-8")
    page = _page(app, data_dir)
    try:
        assert access.load_access(data_dir).export_dir == str(bad_export)
        if action == "master_off":
            page.master_switch.setChecked(False)
        elif action == "uncheck_project":
            page.project_checks[project_id].setChecked(False)
        else:
            page.suggestions_switch.setChecked(False)
        _settle(app)
        saved = access.load_access(data_dir)
        assert saved.export_dir == ""
        assert page.status_label.isVisible() is True
        assert "导出文件夹已失效" in page.status_label.text()
        if action == "master_off":
            assert saved.enabled is False
            assert saved.project_ids == (project_id,)
            assert saved.allow_suggestions is True
        elif action == "uncheck_project":
            assert saved.enabled is True
            assert saved.project_ids == ()
            assert saved.allow_suggestions is True
            assert page.project_checks[project_id].isChecked() is False
        else:
            assert saved.enabled is True
            assert saved.project_ids == (project_id,)
            assert saved.allow_suggestions is False
            assert page.suggestions_switch.isChecked() is False
    finally:
        page.close()
        page.deleteLater()


def test_actively_choosing_invalid_export_dir_still_fails_with_translated_reason(
        app, _isolated):
    data_dir = _isolated
    project_id = _project(data_dir, "海港来信")
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project_id,)))
    i18n.set_language("en")
    page = _page(app, data_dir)
    try:
        bad = data_dir / "inside"
        bad.mkdir()
        assert page.set_export_dir(str(bad)) is False
        saved = access.load_access(data_dir)
        assert saved.export_dir == ""
        assert page.status_label.isVisible() is True
        message = page.status_label.text()
        assert message == i18n.tr(
            '无法保存 AI Agent 访问设置：{v0}',
            v0=i18n.tr('导出文件夹不能是 Folith 数据目录本身、不能位于数据目录内，'
                       '也不能是数据目录的上级。'))
        assert "导出文件夹" not in message
    finally:
        page.close()
        page.deleteLater()


def test_save_merges_fresh_disk_config_and_keeps_external_changes(app, _isolated):
    data_dir = _isolated
    first = _project(data_dir, "海港来信")
    second = _project(data_dir, "田野笔记")
    export_dir = data_dir.parent / "review exports"
    export_dir.mkdir()
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(first,), allow_suggestions=False, export_dir=""))
    page = _page(app, data_dir)
    try:
        # Another process/window updates the config while this page is open.
        access.save_access(data_dir, access.AccessConfig(
            enabled=True, project_ids=(first, second), allow_suggestions=True,
            export_dir=str(export_dir)))
        page.master_switch.setChecked(False)
        _settle(app)
        saved = access.load_access(data_dir)
        assert saved.enabled is False
        assert set(saved.project_ids) == {first, second}
        assert saved.allow_suggestions is True
        assert saved.export_dir == str(export_dir)

        page.refresh()
        # Re-enable, then an external change adds a suggestion setting and this
        # page toggles only one project membership.
        page.master_switch.setChecked(True)
        _settle(app)
        access.save_access(data_dir, access.AccessConfig(
            enabled=True, project_ids=(first, second), allow_suggestions=True,
            export_dir=str(export_dir)))
        page.project_checks[first].setChecked(False)
        _settle(app)
        saved = access.load_access(data_dir)
        assert saved.enabled is True
        assert saved.project_ids == (second,)
        assert saved.allow_suggestions is True
        assert saved.export_dir == str(export_dir)
    finally:
        page.close()
        page.deleteLater()


def test_recent_view_all_hides_for_four_or_fewer_and_caps_at_100(app, _isolated):
    data_dir = _isolated
    project_id = _project(data_dir, "海港来信")
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project_id,)))
    _recent(data_dir, project_id=project_id, rows=4)
    page = _page(app, data_dir)
    try:
        assert page.view_all_button.isVisible() is False
        assert page.recent_limit_label.isVisible() is False
        assert len(page.recent_holder.findChildren(QLabel)) == 4 * 5
    finally:
        page.close()
        page.deleteLater()
    log_path = data_dir / call_log.CALL_LOG_FILENAME
    with log_path.open("a", encoding="utf-8") as handle:
        for index in range(4000):
            handle.write(json.dumps({
                "schema_version": 1,
                "timestamp": "2026-12-24T10:32:00+00:00",
                "client_name": "Claude Desktop" if index % 2 else "Cursor",
                "client_version": "1.0",
                "tool": "get_segments",
                "project_id": project_id,
                "task_id": "",
                "count": 10,
                "result_code": "ok",
            }, ensure_ascii=False) + "\n")
    page = _page(app, data_dir)
    try:
        assert page.view_all_button.isVisible() is True
        assert len(page.recent_holder.findChildren(QLabel)) == 4 * 5
        page.view_all_button.click()
        _settle(app, 4)
        assert len(page._recent_rows) == 100
        assert len(page.recent_holder.findChildren(QLabel)) == 100 * 5
        assert page.recent_limit_label.isVisible() is True
        assert page.recent_limit_label.text() == i18n.tr('只显示最近 100 条')
    finally:
        page.close()
        page.deleteLater()


def test_project_search_reflows_visible_choices_without_holes(app, _isolated):
    data_dir = _isolated
    names = ["Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta"]
    pids = [_project(data_dir, name) for name in names]
    access.save_access(data_dir, access.AccessConfig(enabled=True))
    page = _page(app, data_dir)
    try:
        page.project_search.setText("a")
        _settle(app, 2)
        order = list(page._project_order)
        visible = [pid for pid in order if page._project_choices[pid].isVisible()]
        assert len(visible) >= 4
        for index, pid in enumerate(visible):
            choice = page._project_choices[pid]
            grid_index = page.projects_grid.indexOf(choice)
            assert grid_index >= 0
            row, column, _rows, _columns = page.projects_grid.getItemPosition(grid_index)
            assert (row, column) == (index // 2, index % 2), (pid, row, column, index)
        for pid in set(pids) - set(visible):
            assert page.projects_grid.indexOf(page._project_choices[pid]) == -1
        page.project_search.setText("Gamma")
        _settle(app, 2)
        visible = [pid for pid in order if page._project_choices[pid].isVisible()]
        gamma = next(pid for pid, name in zip(pids, names) if name == "Gamma")
        assert visible == [gamma]
        grid_index = page.projects_grid.indexOf(page._project_choices[gamma])
        assert page.projects_grid.getItemPosition(grid_index)[:2] == (0, 0)
        page.project_search.clear()
        _settle(app, 2)
        for index, pid in enumerate(order):
            grid_index = page.projects_grid.indexOf(page._project_choices[pid])
            assert page.projects_grid.getItemPosition(grid_index)[:2] == (
                index // 2, index % 2)
    finally:
        page.close()
        page.deleteLater()


def test_export_path_uses_available_width_and_full_tooltip(app, _isolated):
    data_dir = _isolated
    project_id = _project(data_dir, "海港来信")
    export_dir = data_dir.parent / " ".join(["very long export folder name"] * 3)
    export_dir.mkdir()
    access.save_access(data_dir, access.AccessConfig(
        enabled=True, project_ids=(project_id,), export_dir=str(export_dir)))
    i18n.set_language("ru")
    dialog = _dialog(app, data_dir)
    try:
        dialog.resize(940, 760)
        _settle(app, 8)
        page = dialog.agent_page
        assert page.export_path_label.isVisible() is True
        assert page.export_path_label.toolTip() == str(export_dir)
        assert page.export_path_label.fullText() == str(export_dir)
        assert page.export_path_label.width() >= 300
        assert page.export_path_label.width() + page.change_export_button.width() <= (
            page.export_controls.width() + 2)
        assert page.export_row.title_label.width() >= 200
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "ru", "ar", "fr", "de"])
def test_export_dir_error_reasons_are_translated(app, _isolated, code):
    data_dir = _isolated
    i18n.set_language(code)
    texts = (
        "导出文件夹路径无法解析，请重新选择。",
        "导出文件夹不能是 Folith 数据目录本身、不能位于数据目录内，"
        "也不能是数据目录的上级。",
    )
    for text in texts:
        translated = i18n.tr_dynamic(text)
        assert translated == i18n.tr(text)
        if code != "zh-CN":
            assert translated != text
            assert translated.strip()
    problem = access.export_dir_problem(data_dir, data_dir / "inside")
    assert problem == i18n.tr(texts[1])
    assert i18n.tr_dynamic(problem) == problem


def test_page_does_not_touch_other_clients_config_files(app, _isolated, tmp_path):
    data_dir = _isolated
    home = tmp_path / "home"
    home.mkdir()
    before = {str(path) for path in home.rglob("*")}
    page = _page(app, data_dir)
    try:
        page.copy_config()
        _settle(app)
    finally:
        page.close()
        page.deleteLater()
    assert {str(path) for path in home.rglob("*")} == before
    assert not (data_dir / access.ACCESS_FILENAME).exists()


def test_choose_folder_button_keeps_its_text_width(app, _isolated):
    data_dir = _isolated
    access.save_access(data_dir, access.AccessConfig(enabled=True))
    dialog = _dialog(app, data_dir)
    try:
        dialog.resize(940, 760)
        _settle(app, 8)
        button = dialog.agent_page.choose_export_button
        assert button.isVisible()
        assert button.width() <= button.sizeHint().width()
    finally:
        dialog.close()
