# -*- coding: utf-8 -*-
"""#1096: macOS terminal command (symlink in an injectable link directory).

Everything writes only to temporary directories; the real /usr/local/bin and
the user's shell profiles are never touched.
"""
from __future__ import annotations

import os
import plistlib
import shlex
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith.desktop import terminal_command as tc  # noqa: E402

pytestmark = pytest.mark.skipif(os.name == "nt", reason="macOS symlink behavior")


def make_app(root: Path, name: str = "Folith.app", executable: str = "Folith",
             bundle_id: str | None = "dev.folith.qt") -> Path:
    app = root / name
    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    binary = macos / executable
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    if bundle_id is not None:
        with (app / "Contents" / "Info.plist").open("wb") as handle:
            plistlib.dump({
                "CFBundleIdentifier": bundle_id,
                "CFBundleName": "Folith",
                "CFBundleExecutable": executable,
            }, handle)
    return app


@pytest.fixture()
def installed_app(tmp_path):
    home = tmp_path / "home"
    app = make_app(home / "Applications")
    link_dir = tmp_path / "bin"
    link_dir.mkdir()
    return {"home": home, "app": app, "link_dir": link_dir,
            "link": link_dir / "folith",
            "target": app / "Contents" / "MacOS" / "Folith"}


def _kw(ctx, **extra):
    values = {"link_dir": ctx["link_dir"], "app_path": ctx["app"],
              "home": ctx["home"], "platform": "darwin"}
    values.update(extra)
    return values


# ------------------------------------------------------------------ pure paths

def test_install_location_treats_applications_as_installed_and_everything_else_as_transient(tmp_path):
    home = tmp_path / "home"
    assert tc.macos_install_location_state("/Applications/Folith.app", home=home) == "applications"
    assert tc.macos_install_location_state(home / "Applications" / "Folith.app", home=home) == "applications"
    for transient in ("/Volumes/Folith/Folith.app", str(home / "Downloads" / "Folith.app"),
                      home / "Desktop" / "Folith.app", "/private/tmp/Folith.app"):
        assert tc.macos_install_location_state(transient, home=home) == "transient", transient


def test_app_bundle_detection_accepts_app_path_and_rejects_source_runs(tmp_path):
    app = make_app(tmp_path / "Applications")
    assert tc.macos_app_bundle(app_path=app) == app.resolve()
    assert tc.macos_app_bundle(executable=app / "Contents" / "MacOS" / "Folith",
                               frozen=True) == app.resolve()
    assert tc.macos_app_bundle(executable="/usr/bin/python3", frozen=False) is None
    assert tc.macos_app_bundle(executable="/usr/bin/python3", frozen=True) is None
    # Invoked through a link: resolving the link still finds the bundle.
    link = tmp_path / "bin" / "folith"
    link.parent.mkdir()
    link.symlink_to(app / "Contents" / "MacOS" / "Folith")
    assert tc.macos_app_bundle(executable=link, frozen=True) == app.resolve()


# --------------------------------------------------------------- install/remove

def test_install_status_and_remove_round_trip_only_touch_the_link(installed_app):
    ctx = installed_app
    before = tc.macos_terminal_command_status(**_kw(ctx))
    assert before["state"] == "not_installed" and before["writable"]

    result = tc.install_macos_terminal_command(**_kw(ctx))
    assert result["ok"] and result["action"] == "added" and result["verified"]
    assert ctx["link"].is_symlink()
    assert Path(os.readlink(ctx["link"])) == ctx["target"].resolve()
    assert tc.macos_terminal_command_status(**_kw(ctx))["state"] == "installed"

    again = tc.install_macos_terminal_command(**_kw(ctx))
    assert again["ok"] and again["action"] == "unchanged"

    removed = tc.uninstall_macos_terminal_command(**_kw(ctx))
    assert removed["ok"] and removed["action"] == "removed"
    assert not os.path.lexists(ctx["link"])
    assert ctx["target"].is_file(), "removing the command must never remove the app"
    assert tc.uninstall_macos_terminal_command(**_kw(ctx))["action"] == "absent"


def test_existing_foreign_file_is_never_overwritten_or_removed(installed_app):
    ctx = installed_app
    ctx["link"].write_text("#!/bin/sh\necho other tool\n", encoding="utf-8")
    original = ctx["link"].read_text(encoding="utf-8")
    status = tc.macos_terminal_command_status(**_kw(ctx))
    assert status["state"] == "conflict" and status["conflict"]
    result = tc.install_macos_terminal_command(**_kw(ctx))
    assert not result["ok"] and result["action"] == "conflict"
    removed = tc.uninstall_macos_terminal_command(**_kw(ctx))
    assert not removed["ok"] and removed["action"] == "conflict"
    assert ctx["link"].read_text(encoding="utf-8") == original


def test_existing_foreign_symlink_is_never_overwritten_or_removed(tmp_path, installed_app):
    ctx = installed_app
    other = tmp_path / "other-tool"
    other.write_text("other", encoding="utf-8")
    ctx["link"].symlink_to(other)
    result = tc.install_macos_terminal_command(**_kw(ctx))
    assert not result["ok"] and result["action"] == "conflict"
    removed = tc.uninstall_macos_terminal_command(**_kw(ctx))
    assert not removed["ok"] and removed["action"] == "conflict"
    assert ctx["link"].is_symlink() and Path(os.readlink(ctx["link"])) == other
    assert other.exists()


def test_owned_link_to_an_older_folith_app_is_updated_to_this_app(tmp_path, installed_app):
    ctx = installed_app
    old_app = make_app(tmp_path / "old")
    old_target = old_app / "Contents" / "MacOS" / "Folith"
    ctx["link"].symlink_to(old_target)
    status = tc.macos_terminal_command_status(**_kw(ctx))
    assert status["state"] == "installed" and not status["points_to_current_app"]

    result = tc.install_macos_terminal_command(**_kw(ctx))
    assert result["ok"] and result["action"] == "updated"
    assert result["replaced_target"] == str(old_target)
    assert Path(os.readlink(ctx["link"])) == ctx["target"].resolve()
    assert tc.macos_terminal_command_status(**_kw(ctx))["points_to_current_app"]


def test_dangling_link_that_points_to_folith_is_removed(tmp_path, installed_app):
    ctx = installed_app
    missing = tmp_path / "gone" / "Folith.app" / "Contents" / "MacOS" / "Folith"
    ctx["link"].symlink_to(missing)
    status = tc.macos_terminal_command_status(**_kw(ctx))
    assert status["is_folith_link"]
    removed = tc.uninstall_macos_terminal_command(**_kw(ctx))
    assert removed["ok"] and removed["action"] == "removed"
    assert not os.path.lexists(ctx["link"])


def test_symlink_to_folithx_app_with_other_bundle_id_is_conflict_and_untouched(
        tmp_path, installed_app):
    ctx = installed_app
    other = make_app(tmp_path / "other", name="FolithX.app",
                     bundle_id="com.example.folithx")
    other_target = other / "Contents" / "MacOS" / "Folith"
    ctx["link"].symlink_to(other_target)
    status = tc.macos_terminal_command_status(**_kw(ctx))
    assert status["state"] == "conflict" and status["conflict"]
    assert status["reason"] == "exists_not_folith"
    assert not status["is_folith_link"]
    result = tc.install_macos_terminal_command(**_kw(ctx))
    assert not result["ok"] and result["action"] == "conflict"
    assert result["reason"] == "exists_not_folith"
    removed = tc.uninstall_macos_terminal_command(**_kw(ctx))
    assert not removed["ok"] and removed["action"] == "conflict"
    assert removed["reason"] == "not_folith_link"
    assert ctx["link"].is_symlink()
    assert Path(os.readlink(ctx["link"])) == other_target.resolve()
    assert other_target.is_file()


def test_matching_name_without_matching_bundle_id_is_never_ours(tmp_path, installed_app):
    ctx = installed_app
    other = make_app(tmp_path / "other", name="Folith.app",
                     bundle_id="com.example.impostor")
    other_target = other / "Contents" / "MacOS" / "Folith"
    ctx["link"].symlink_to(other_target)
    status = tc.macos_terminal_command_status(**_kw(ctx))
    assert status["state"] == "conflict" and status["reason"] == "exists_not_folith"
    assert not tc.install_macos_terminal_command(**_kw(ctx))["ok"]
    assert not tc.uninstall_macos_terminal_command(**_kw(ctx))["ok"]
    assert Path(os.readlink(ctx["link"])) == other_target.resolve()

    missing_plist = make_app(tmp_path / "other2", name="Folith.app",
                             bundle_id=None)
    missing_target = missing_plist / "Contents" / "MacOS" / "Folith"
    ctx["link"].unlink()
    ctx["link"].symlink_to(missing_target)
    status = tc.macos_terminal_command_status(**_kw(ctx))
    assert status["state"] == "conflict" and status["reason"] == "exists_not_folith"


def test_dangling_link_outside_exact_legacy_folith_path_is_conflict(tmp_path, installed_app):
    ctx = installed_app
    for missing in (
            tmp_path / "gone" / "FolithX.app" / "Contents" / "MacOS" / "Folith",
            tmp_path / "gone" / "Folith.app" / "Contents" / "MacOS" / "FolithX",
            tmp_path / "gone" / "Folith.app" / "Contents" / "Other" / "Folith"):
        if os.path.lexists(ctx["link"]):
            ctx["link"].unlink()
        ctx["link"].symlink_to(missing)
        status = tc.macos_terminal_command_status(**_kw(ctx))
        assert status["state"] == "conflict" and status["reason"] == "exists_not_folith", missing
        assert tc.uninstall_macos_terminal_command(**_kw(ctx))["action"] == "conflict"
        assert ctx["link"].is_symlink(), missing


def test_missing_link_directory_is_created_inside_the_injected_link_dir(installed_app, tmp_path):
    ctx = installed_app
    nested = tmp_path / "usr" / "local" / "bin"
    result = tc.install_macos_terminal_command(**_kw(ctx, link_dir=nested))
    assert result["ok"] and result["action"] == "added"
    assert (nested / "folith").is_symlink()
    assert tc.uninstall_macos_terminal_command(**_kw(ctx, link_dir=nested))["action"] == "removed"


# ---------------------------------------------------------- permissions / no sudo

def test_not_writable_directory_shows_a_manual_command_and_never_writes(installed_app, monkeypatch):
    ctx = installed_app
    app = make_app(ctx["home"] / "Applications", name="Folith 中文.app")
    ctx = dict(ctx, app=app, target=app / "Contents" / "MacOS" / "Folith")
    monkeypatch.setattr(tc, "_directory_writable", lambda _path: False)

    status = tc.macos_terminal_command_status(**_kw(ctx))
    assert status["state"] == "not_installed" and not status["writable"]
    assert status["manual_install_command"].startswith("sudo ln -sfn ")

    def _must_not_write(*_args, **_kwargs):
        raise AssertionError("a non-writable directory must not be written")

    monkeypatch.setattr(tc.os, "symlink", _must_not_write)
    result = tc.install_macos_terminal_command(**_kw(ctx))
    assert not result["ok"] and result["action"] == "permission_required"
    command = result["manual_command"]
    assert "sudo ln -sfn" in command
    assert shlex.quote(str(ctx["target"])) in command
    assert shlex.quote(str(ctx["link"])) in command
    assert not os.path.lexists(ctx["link"])


def test_uninstall_without_write_permission_keeps_the_link_and_shows_command(installed_app, monkeypatch):
    ctx = installed_app
    assert tc.install_macos_terminal_command(**_kw(ctx))["ok"]
    before = Path(os.readlink(ctx["link"]))
    monkeypatch.setattr(tc, "_directory_writable", lambda _path: False)
    result = tc.uninstall_macos_terminal_command(**_kw(ctx))
    assert not result["ok"] and result["action"] == "permission_required"
    assert "sudo rm " in result["manual_command"]
    assert ctx["link"].is_symlink() and Path(os.readlink(ctx["link"])) == before


def test_transient_app_prompts_for_applications_and_refuses_to_install(tmp_path):
    home = tmp_path / "home"
    app = make_app(tmp_path / "Downloads")
    link_dir = tmp_path / "bin"
    link_dir.mkdir()
    ctx = {"home": home, "app": app, "link_dir": link_dir, "link": link_dir / "folith"}
    status = tc.macos_terminal_command_status(**_kw(ctx))
    assert status["state"] == "move_to_applications"
    result = tc.install_macos_terminal_command(**_kw(ctx))
    assert not result["ok"] and result["action"] == "move_to_applications"
    assert not os.path.lexists(ctx["link"])


def test_source_run_and_non_macos_do_not_install(installed_app):
    ctx = installed_app
    status = tc.macos_terminal_command_status(
        link_dir=ctx["link_dir"], home=ctx["home"], platform="darwin",
        app_path=None, executable="/usr/bin/python3", frozen=False)
    assert status["state"] == "unavailable" and status["reason"] == "not_app_bundle"
    result = tc.install_macos_terminal_command(
        link_dir=ctx["link_dir"], home=ctx["home"], platform="darwin",
        app_path=None, executable="/usr/bin/python3", frozen=False)
    assert not result["ok"] and result["action"] == "unavailable"
    other_platform = tc.macos_terminal_command_status(**_kw(ctx, platform="win32"))
    assert other_platform["state"] == "unavailable" and not other_platform["supported"]
    assert not os.path.lexists(ctx["link"])


def test_install_and_remove_leave_shell_profiles_and_neighbours_untouched(installed_app):
    ctx = installed_app
    profiles = {
        ctx["home"] / ".zshrc": "export PATH=/usr/local/bin:$PATH\n",
        ctx["home"] / ".bash_profile": "export LANG=en_US.UTF-8\n",
    }
    for path, text in profiles.items():
        path.write_text(text, encoding="utf-8")
    neighbour = ctx["link_dir"] / "other-tool"
    neighbour.write_text("keep me", encoding="utf-8")
    assert tc.install_macos_terminal_command(**_kw(ctx))["ok"]
    assert tc.uninstall_macos_terminal_command(**_kw(ctx))["ok"]
    for path, text in profiles.items():
        assert path.read_text(encoding="utf-8") == text
    assert neighbour.read_text(encoding="utf-8") == "keep me"


# ------------------------------------------------------------------ settings UI

@pytest.fixture()
def qt_app(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(out))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(out))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "qt-settings"))
    from folith.qt import i18n, style

    i18n.set_language("zh-CN")
    instance = QApplication.instance() or QApplication([])
    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance
    i18n.set_language("zh-CN")


def _panel(ctx, **extra):
    from folith.qt.terminal_command_page import TerminalCommandPanel

    return TerminalCommandPanel(link_dir=ctx["link_dir"], app_path=ctx["app"],
                                home=ctx["home"], platform="darwin", **extra)


def test_settings_panel_buttons_install_and_remove(qt_app, installed_app):
    panel = _panel(installed_app)
    try:
        assert panel.install_button.text() == "安装终端命令"
        assert panel.remove_button.text() == "移除"
        assert panel.install_button.isEnabled() and not panel.remove_button.isEnabled()
        assert "尚未安装" in panel.status_label.text()

        panel.install_button.click()
        qt_app.processEvents()
        assert installed_app["link"].is_symlink()
        assert "已安装终端命令" in panel.status_label.text()
        assert not panel.install_button.isEnabled() and panel.remove_button.isEnabled()

        panel.remove_button.click()
        qt_app.processEvents()
        assert not os.path.lexists(installed_app["link"])
        assert "已移除终端命令" in panel.status_label.text()
        assert panel.install_button.isEnabled() and not panel.remove_button.isEnabled()
    finally:
        panel.close()


def test_settings_panel_shows_conflict_without_overwriting(qt_app, installed_app):
    installed_app["link"].write_text("foreign", encoding="utf-8")
    panel = _panel(installed_app)
    try:
        assert "没有覆盖" in panel.status_label.text()
        assert panel.install_button.isEnabled() and not panel.remove_button.isEnabled()
        panel.install_button.click()
        qt_app.processEvents()
        assert "没有覆盖" in panel.status_label.text()
        assert installed_app["link"].read_text(encoding="utf-8") == "foreign"
    finally:
        panel.close()


def test_settings_panel_prompts_drag_to_applications_for_transient_app(qt_app, tmp_path):
    home = tmp_path / "home"
    app = make_app(tmp_path / "Downloads")
    link_dir = tmp_path / "bin"
    link_dir.mkdir()
    ctx = {"home": home, "app": app, "link_dir": link_dir, "link": link_dir / "folith"}
    panel = _panel(ctx)
    try:
        text = panel.status_label.text()
        assert "临时位置" in text and "应用程序" in text
        assert not panel.install_button.isEnabled()
        assert not panel.remove_button.isEnabled()
    finally:
        panel.close()


def test_settings_panel_shows_copyable_command_when_not_writable(qt_app, installed_app, monkeypatch):
    from PySide6.QtWidgets import QApplication

    monkeypatch.setattr(tc, "_directory_writable", lambda _path: False)
    panel = _panel(installed_app)
    try:
        assert panel.command_row.isVisibleTo(panel)
        command = panel.manual_command.text()
        assert command.startswith("sudo ln -sfn ")
        assert installed_app["link"] not in list(installed_app["link_dir"].iterdir())
        QApplication.clipboard().setText("")
        panel.copy_button.click()
        qt_app.processEvents()
        assert QApplication.clipboard().text() == command
    finally:
        panel.close()


def test_settings_panel_offers_install_command_for_not_writable_older_folith_link(
        qt_app, tmp_path, installed_app, monkeypatch):
    ctx = installed_app
    old_app = make_app(tmp_path / "old")
    old_target = old_app / "Contents" / "MacOS" / "Folith"
    ctx["link"].symlink_to(old_target)
    monkeypatch.setattr(tc, "_directory_writable", lambda _path: False)
    panel = _panel(ctx)
    try:
        assert "另一份 Folith 应用" in panel.status_label.text()
        assert panel.command_row.isVisibleTo(panel)
        command = panel.manual_command.text()
        assert command.startswith("sudo ln -sfn ")
        assert shlex.quote(str(ctx["target"])) in command
        assert shlex.quote(str(ctx["link"])) in command
        assert "sudo rm" not in command
        result = panel.install()
        assert result["action"] == "permission_required"
        assert panel.manual_command.text().startswith("sudo ln -sfn ")
        assert Path(os.readlink(ctx["link"])) == old_target
    finally:
        panel.close()


def test_cli_panel_is_independent_of_mcp_access(qt_app, monkeypatch):
    from folith.qt import adapter, dialogs, i18n, platform_ui

    monkeypatch.setattr(platform_ui, "is_macos", lambda: True)

    class _Runner:
        busy = False

        def submit(self, fn, *args, on_done=None, on_error=None, label="", **kwargs):
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                if on_error:
                    on_error(str(exc), "")
                return None
            if on_done:
                on_done(result)
            return None

    dialog = dialogs.EngineDialog(adapter.EngineConfig(target_lang="简体中文"), _Runner())
    try:
        dialog.show_page("agent")
        assert dialog.windowTitle() == i18n.tr("CLI与MCP")
        page = dialog.agent_page
        panel = page.terminal_command_panel
        assert page.isAncestorOf(panel)
        page.set_privacy_mode(True)
        assert not page.master_switch.isEnabled()
        assert panel.isEnabled() and panel.isVisibleTo(page)
    finally:
        dialog.close()


def test_terminal_command_strings_exist_in_every_locale():
    import json

    locales = ROOT / "folith" / "resources" / "locales"
    keys = ("安装终端命令", "移除", "终端命令", "复制命令")
    for code in ("zh-CN", "en", "es", "ru", "ar", "fr", "de"):
        data = json.loads((locales / f"qt-{code}.json").read_text(encoding="utf-8"))
        for key in keys:
            assert key in data, (code, key)
            if code != "zh-CN":
                assert data[key] != key, (code, key)


# ---------------------------------------------------------- mistyped commands

def test_mistyped_command_reports_usage_and_exits_2_without_opening_desktop(capsys, monkeypatch):
    from folith.cli import is_cli_invocation
    from folith.qt import app as qt_app

    assert is_cli_invocation(["languages"])
    opened = []
    monkeypatch.setattr(qt_app, "_main", lambda *args, **kwargs: opened.append(args) or 0)
    assert qt_app.main(["languages"]) == 2
    captured = capsys.readouterr()
    assert not opened
    assert "usage: folith" in captured.err
    assert "languages" in captured.err


def test_desktop_launch_system_args_and_document_opening_are_preserved(monkeypatch, tmp_path):
    from folith.qt import app as qt_app

    desktop = []
    cli = []
    monkeypatch.setattr(qt_app, "_main", lambda argv=None: desktop.append(argv) or 0)
    monkeypatch.setattr("folith.cli.main",
                        lambda argv=None: cli.append(list(argv or [])) or 0)
    book = tmp_path / "书.epub"
    book.write_bytes(b"x")
    qt_app.main([])
    qt_app.main(["-psn_0_12345"])
    qt_app.main([str(book)])
    qt_app.main(["书.epub"])
    assert desktop == [[], ["-psn_0_12345"], [str(book)], ["书.epub"]]
    assert cli == []
    parsed = qt_app._parser().parse_args(qt_app._desktop_argv(["-psn_0_12345", str(book)]))
    assert parsed.files == [str(book)]
