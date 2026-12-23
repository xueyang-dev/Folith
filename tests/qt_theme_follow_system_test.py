"""外观：日间 / 夜间 / 跟随系统 任意顺序切换，窗口、对话框、调色板始终同一套主题。

真实缺陷（试用反馈）：夜间 → 跟随系统（系统浅色）后主窗口留在深色、设置窗标题栏变浅
但内容仍深，之后整个客户端变卡。根因有二：

1. 钉住夜间后 ``QStyleHints.colorScheme()`` 报的是**我们钉的** Dark，窗口把它当成
   "系统是深色"，于是在跟随系统时解析出夜间；随后撤销钉住引发的同步
   ``colorSchemeChanged`` 又嵌套重入 apply_theme，内层设好的浅色被外层覆盖。
2. 判断"要不要写 setColorScheme"用的是 ``colorScheme() != Unknown``——跟随系统时它
   永远成立，于是每次应用主题都重写一次，平台每次重发主题变更，形成回环。

offscreen 的 QStyleHints 不接平台，所以这里用一个模拟 macOS 的替身
（钉住 / 系统两个值，生效值变化时同步发信号）。真实标题栏（NSAppearance）只能手测。
"""
from __future__ import annotations

import itertools
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")
from PySide6.QtCore import QObject, QSettings, Qt, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


class FakeHints(QObject):
    """模拟 cocoa：``colorScheme()`` = 钉住的值，没钉就是系统的值。"""

    colorSchemeChanged = Signal(Qt.ColorScheme)

    def __init__(self, system: str = "light") -> None:
        super().__init__()
        self.system = system
        self.pinned = Qt.ColorScheme.Unknown
        self.set_calls = 0

    def _effective(self):
        if self.pinned != Qt.ColorScheme.Unknown:
            return self.pinned
        return Qt.ColorScheme.Dark if self.system == "dark" else Qt.ColorScheme.Light

    def colorScheme(self):  # noqa: N802
        return self._effective()

    def setColorScheme(self, scheme):  # noqa: N802
        self.set_calls += 1
        before = self._effective()
        self.pinned = scheme
        if self._effective() != before:
            self.colorSchemeChanged.emit(self._effective())

    def set_system(self, system: str) -> None:
        before = self._effective()
        self.system = system
        if self._effective() != before:
            self.colorSchemeChanged.emit(self._effective())


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def client(tmp_path_factory, qt_app):
    from PySide6.QtCore import QCoreApplication, QEvent

    mp = pytest.MonkeyPatch()
    tmp_path = tmp_path_factory.mktemp("theme-follow")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    mp.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    mp.setenv("FOLITH_DESKTOP_LOG_DIR", str(tmp_path / "logs"))
    mp.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    import core

    mp.setattr(core, "OUTPUT_DIR", data_dir, raising=False)

    from folith.desktop import paths as desktop_paths
    from folith.qt import adapter, i18n, preferences, style, window as window_module

    settings_file = str(tmp_path / "settings.ini")
    mp.setattr(preferences, "settings",
               lambda: QSettings(settings_file, QSettings.Format.IniFormat))
    i18n.set_language("zh-CN")
    hints = FakeHints("light")
    mp.setattr(style, "style_hints", lambda: hints)
    mp.setattr(style, "_PINNED_SCHEME", None)
    config = adapter.EngineConfig(
        provider="自定义中转站", model="stub-model", api_key="stub-key", base_url="",
        target_lang="简体中文", enable_review=True, enable_report=False,
        enable_understanding=False, enable_source_cleanup=False)
    window = window_module.MainWindow(config, desktop_paths.resolve_paths(), None)
    window._folith_keep_alive_fixture = True
    window.setProperty("_folith_keep_alive_fixture", True)
    window.show()
    qt_app.processEvents()
    try:
        yield {"window": window, "hints": hints, "app": qt_app, "style": style}
    finally:
        from qt_workers import drain_job_workers

        drain_job_workers(core)
        window.timer.stop()
        window._closing_accepted = True
        window.close()
        qt_app.removeEventFilter(window)
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qt_app.processEvents()
        style.set_current_theme("light")
        mp.undo()


@pytest.fixture(autouse=True)
def _reset_theme_state(client):
    """Restore the fresh-fixture appearance state between shared-window tests."""
    from folith.qt import theme as theme_module

    window = client["window"]
    hints = client["hints"]
    hints.system = "light"
    hints.pinned = Qt.ColorScheme.Unknown
    client["style"]._PINNED_SCHEME = None
    window.settings.remove(window.THEME_KEY)
    window.settings.remove(window.ACCENT_KEY)
    theme_module.set_accent("blue")
    window.apply_theme_preference()
    yield


def _choose(window, preference: str) -> str:
    """走设置窗口的真实路径：选 外观 → 偏好落盘 → 应用。"""
    window.open_settings()
    dialog = window._settings_window
    index = dialog.theme_box.findData(preference)
    assert index >= 0
    dialog.theme_box.setCurrentIndex(index)
    dialog.flush_preferences()
    return str(window.settings.value(window.THEME_KEY))


def _assert_consistent(client, expected: str) -> None:
    from folith.qt import theme

    window, app, style = client["window"], client["app"], client["style"]
    app.processEvents()
    t = theme.tokens(expected)
    assert style.current_theme() == expected
    assert app.palette().window().color() == theme.qcolor(t["bg-page"])
    assert window.palette().window().color() == theme.qcolor(t["bg-page"])
    assert t["accent"] in app.styleSheet()
    dialog = getattr(window, "_settings_window", None)
    if dialog is not None:
        assert dialog.palette().window().color() == theme.qcolor(t["bg-page"])
    # 原生外观：显式选择钉住，跟随系统不钉。
    pinned = client["hints"].pinned
    if window.theme_preference == theme.FOLLOW_SYSTEM:
        assert pinned == Qt.ColorScheme.Unknown
    else:
        assert pinned == (Qt.ColorScheme.Dark if expected == "dark" else Qt.ColorScheme.Light)


@pytest.mark.parametrize("system", ["light", "dark"])
def test_day_night_follow_cycle(client, system):
    window, hints = client["window"], client["hints"]
    hints.set_system(system)
    client["app"].processEvents()
    for choice, expected in (("light", "light"), ("dark", "dark"),
                             ("system", system), ("dark", "dark"),
                             ("light", "light"), ("system", system)):
        assert _choose(window, choice) == choice
        _assert_consistent(client, expected)


@pytest.mark.parametrize("system", ["light", "dark"])
def test_every_switch_order(client, system):
    window, hints = client["window"], client["hints"]
    hints.set_system(system)
    for first, second in itertools.permutations(("system", "light", "dark"), 2):
        for choice in (first, second):
            _choose(window, choice)
            expected = system if choice == "system" else choice
            _assert_consistent(client, expected)


def test_follow_system_tracks_live_change(client):
    window, hints = client["window"], client["hints"]
    _choose(window, "dark")
    _choose(window, "system")
    _assert_consistent(client, "light")
    hints.set_system("dark")
    _assert_consistent(client, "dark")
    hints.set_system("light")
    _assert_consistent(client, "light")
    # 显式选择时系统外观变化不改界面。
    _choose(window, "dark")
    hints.set_system("dark")
    hints.set_system("light")
    _assert_consistent(client, "dark")


def test_follow_system_does_not_restyle_repeatedly(client, monkeypatch):
    """跟随系统：一次切换只重建一次样式表，稳态下重复应用不再写 setColorScheme。"""
    window, hints, style = client["window"], client["hints"], client["style"]
    builds = []
    real = style.build_qss
    monkeypatch.setattr(style, "build_qss", lambda *a, **k: builds.append(a) or real(*a, **k))
    _choose(window, "dark")
    _choose(window, "system")
    client["app"].processEvents()
    # 夜间一次、跟随系统一次；不允许嵌套重入或回环。
    assert len(builds) <= 2, len(builds)
    sets_before = hints.set_calls
    builds.clear()
    for _ in range(5):
        window.apply_theme_preference()
    client["app"].processEvents()
    assert hints.set_calls == sets_before
    assert len(builds) == 5


def _loaded_workbench(client, count=40):
    """Keep polling out of appearance acceptance: colors must change immediately."""
    import dataclasses
    import core
    from folith.qt import adapter

    window = client["window"]
    window.timer.stop()
    state = core.new_job_state("appearance.txt")
    state["paras"] = [f"Source paragraph {i}" for i in range(count)]
    state["pairs"] = [{"source": text, "target": f"Translation {i}"}
                      for i, text in enumerate(state["paras"])]
    state["pairs"][1]["target"] = ""
    state["pairs"][0]["human_edited"] = True
    state["p1_done"] = state["p2_done"] = True
    rows = adapter.segment_rows("appearance", state)
    rows[2] = dataclasses.replace(rows[2], has_draft=True, draft_text="Draft target")
    bench = window.workbench
    bench.load("appearance", window.config, state, rows, [])
    window.stack.setCurrentWidget(bench)
    client["app"].processEvents()
    return bench


def _assert_workbench_colors(bench, expected):
    from folith.qt import theme

    tokens = theme.tokens(expected)
    for row, token in ((0, "library-ink"), (1, "library-ink-3"),
                       (2, "library-ink-2"), (3, "library-ink")):
        assert bench.segment_list.model().index(row, 2).data(Qt.ItemDataRole.ForegroundRole).color() == theme.qcolor(tokens[token])
    assert bench.segment_list.model().index(0, 0).data(Qt.ItemDataRole.ForegroundRole).color() == theme.qcolor(tokens["library-ink-3"])


@pytest.mark.parametrize("system", ["light", "dark"])
def test_settings_recolor_loaded_rows_before_polling_without_touching_edits(client, system):
    from PySide6.QtGui import QTextCursor
    from folith.qt import theme

    _choose(client["window"], "light")
    bench = _loaded_workbench(client)
    client["hints"].set_system(system)
    bench.select_segment(30)
    client["app"].processEvents()
    edit = bench.target_edit
    edit.moveCursor(QTextCursor.MoveOperation.End)
    edit.insertPlainText(" unsaved")
    cursor = edit.textCursor()
    cursor.setPosition(1)
    cursor.setPosition(4, QTextCursor.MoveMode.KeepAnchor)
    edit.setTextCursor(cursor)
    table = bench.segment_list
    assert table.verticalScrollBar().value() > 0
    before = (edit.toPlainText(), cursor.position(), cursor.anchor(),
              edit.document().isUndoAvailable(), bench._dirty, bench._loaded_uid,
              table.currentIndex().row(), table.verticalScrollBar().value(),
              table.horizontalScrollBar().value())
    dialog = client["window"]._settings_window
    for _ in range(2):
        for mode, accent in itertools.product(("dark", "light", "system"),
                                               ("blue", "green", "slate")):
            dialog.theme_box.setCurrentIndex(dialog.theme_box.findData(mode))
            dialog.accent_box.setCurrentIndex(dialog.accent_box.findData(accent))
            dialog.flush_preferences()
            # No event-loop pump, background poll or task reload may repair this.
            expected = system if mode == "system" else mode
            _assert_workbench_colors(bench, expected)
            cursor = edit.textCursor()
            assert (edit.toPlainText(), cursor.position(), cursor.anchor(),
                    edit.document().isUndoAvailable(), bench._dirty, bench._loaded_uid,
                    table.currentIndex().row(), table.verticalScrollBar().value(),
                    table.horizontalScrollBar().value()) == before
    assert theme.accent() == "slate"
    edit.undo()
    assert edit.toPlainText() == "Translation 30"


def test_follow_system_recolors_loaded_rows_on_live_scheme_change(client):
    bench = _loaded_workbench(client)
    _choose(client["window"], "system")
    for expected in ("dark", "light", "dark"):
        client["hints"].set_system(expected)
        _assert_workbench_colors(bench, expected)


def test_large_workbench_recolors_model_roles_on_demand(client):
    from folith.qt import theme

    _choose(client["window"], "light")
    bench = _loaded_workbench(client, count=360)
    _choose(client["window"], "dark")
    _assert_workbench_colors(bench, "dark")
    assert bench.segment_list.model().index(359, 2).data(Qt.ItemDataRole.ForegroundRole).color() == theme.qcolor(
        theme.tokens("dark")["library-ink"])


@pytest.mark.parametrize("enabled", [False, True], ids=["privacy-off", "privacy-on"])
def test_sidebar_rows_follow_every_theme_switch(client, enabled):
    """浅 ↔ 深来回切换，侧栏画出来的样子和「用这个主题直接启动」逐像素一致。

    真实缺陷：``apply_theme`` 最后才改当前主题名，而 ``setStyleSheet`` 期间控件已经
    收到 StyleChange 并按旧名字取了色——切到夜间后隐私模式那一处仍是白底。
    侧栏换过一版：整行的隐私开关变成了底部的盾牌和开启后的徽标，所以改为比整个侧栏。
    """
    from PySide6.QtGui import QImage
    from folith.qt import theme
    from folith.qt.library_sidebar import LibrarySidebar

    window, app = client["window"], client["app"]
    sidebar = window.home.sidebar

    def show_privacy(target):  # 只改界面状态，不落盘
        target.privacy_control.set_enabled(enabled)
        target.privacy_badge.setVisible(enabled)

    show_privacy(sidebar)
    try:
        for expected in ("dark", "light", "dark", "light"):
            window.settings.setValue(window.THEME_KEY, expected)
            assert window.apply_theme_preference() == expected
            app.processEvents()

            fresh = LibrarySidebar()
            fresh.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            fresh._column.setContentsMargins(sidebar._column.contentsMargins())
            fresh.engine.show_state(sidebar.engine.label.text(), sidebar.engine.dot.property("state"))
            show_privacy(fresh)
            fresh.resize(sidebar.size())
            fresh.show()
            app.processEvents()
            painted, wanted = (view.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
                               for view in (sidebar, fresh))
            different = [(x, y) for y in range(painted.height()) for x in range(painted.width())
                         if painted.pixel(x, y) != wanted.pixel(x, y)]
            assert not different, (expected, len(different), min(different), max(different))
            assert sidebar.privacy_badge.styleSheet() == fresh.privacy_badge.styleSheet()
            assert (sidebar.privacy_badge.text_label.styleSheet()
                    == fresh.privacy_badge.text_label.styleSheet())
            fresh.close()
            fresh.deleteLater()

            # 两边一起错也要能发现：底色和选中行直接对 token。
            tokens = theme.tokens(expected)
            ratio = painted.devicePixelRatio()
            row = sidebar.tasks_button.geometry()
            for x, y, token in ((2, row.center().y(), "bg-shell"),
                                (row.center().x(), row.top() + 4, "accent-fill")):
                assert (painted.pixelColor(int(x * ratio), int(y * ratio)).name()
                        == theme.qcolor(tokens[token]).name())
    finally:
        sidebar.privacy_control.set_enabled(False)
        sidebar.privacy_badge.setVisible(False)