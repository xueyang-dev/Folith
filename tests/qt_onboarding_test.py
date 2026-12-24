"""P8：新手指南与情境提示（acceptance-feedback 第 9 条，9.4 的验收项）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton, QWidget  # noqa: E402

import core  # noqa: E402
from folith.qt import adapter, connection_status, dialogs, onboarding, preferences  # noqa: E402
from folith.qt import setup_launch  # noqa: E402


class _SyncRunner:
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


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", data)
    store = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(preferences, "settings", lambda: store)
    monkeypatch.setattr(adapter.core, "load_ocr_online_config", lambda *a, **k: {})
    return store


def test_first_run_kinds(settings):
    assert onboarding.first_run_kind(settings, has_jobs=False, configured=False,
                                     version="0.6.0") == "welcome"
    assert onboarding.first_run_kind(settings, has_jobs=True, configured=False,
                                     version="0.6.0") == "whatsnew"
    assert onboarding.first_run_kind(settings, has_jobs=False, configured=True,
                                     version="0.6.0") == "whatsnew"
    onboarding.mark_completed(settings, "0.6.0")
    assert onboarding.first_run_kind(settings, has_jobs=False, configured=False,
                                     version="0.6.0") == "", "never shown twice"


def test_offscreen_and_scripted_runs_never_pop_up(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    assert onboarding._automatic() is True


def test_a_plain_local_pytest_run_opens_no_window_and_no_first_run_page(tmp_path):
    """A developer who sets no variable must not get real windows, and a native
    run must not stop at the modal page (``task_delete_async_gui_test`` did)."""
    probe = ("import os, runpy; runpy.run_path('tests/conftest.py'); "
             "print(os.environ['QT_QPA_PLATFORM'], os.environ['FOLITH_SKIP_ONBOARDING'])")
    for given, expected in ((None, "offscreen 1"), ("cocoa", "cocoa 1")):
        env = {k: v for k, v in os.environ.items()
               if k not in ("QT_QPA_PLATFORM", "FOLITH_SKIP_ONBOARDING")}
        if given:
            env["QT_QPA_PLATFORM"] = given
        done = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip().splitlines()[-1] == expected


def test_sample_document_is_bundled_and_public_domain():
    text = onboarding.SAMPLE_PATH.read_text(encoding="utf-8")
    assert text.startswith("Pride and Prejudice")
    assert "It is a truth universally acknowledged" in text
    assert "Gutenberg" not in text and "Illustration" not in text
    assert 700 < len(text.split()) < 1000
    assert "公有领域" in onboarding.SAMPLE_CREDIT


def test_welcome_walks_four_steps_and_reuses_the_settings_controls(app, settings, monkeypatch):
    monkeypatch.setattr(adapter, "test_connection", lambda config: (True, "OK"))
    monkeypatch.setattr(adapter.EngineConfig, "save", lambda self: Path("x"))
    form = dialogs.EngineDialog(adapter.EngineConfig(target_lang="简体中文"), _SyncRunner())
    wizard = onboarding.WelcomeDialog(form)
    assert wizard.stack.count() == 4
    # 「连接模型」就是设置窗口的「模型」页本身，不是第二套表单。
    assert wizard.stack.widget(1).isAncestorOf(form.key_edit)
    assert wizard.stack.widget(2).isAncestorOf(form.target_box)
    assert wizard.stack.widget(2).isAncestorOf(form.workspace_box)
    form.workspace_box.setCurrentIndex(form.workspace_box.findData("studio"))
    assert settings.value(preferences.WORKSPACE_KEY) == "studio"
    wizard.go(1)
    assert wizard.next_button.text() == "稍后再连接", "the connection step can be skipped"
    form.provider_box.setCurrentText("自定义中转站")
    form.model_box.setCurrentText("m")
    form.key_edit.setText("k")
    form.base_edit.setText("http://127.0.0.1:9/v1")
    form.apply_connection()
    assert wizard._connected and wizard.next_button.text() == "继续"
    wizard.go(3)
    assert not wizard.next_button.isVisibleTo(wizard)
    seen = []
    wizard.sampleRequested.connect(lambda: seen.append("sample"))
    wizard.sample_choice.click()
    assert seen == ["sample"] and wizard.result() == wizard.DialogCode.Accepted


def test_the_embedded_connection_form_fills_the_page(app, settings, monkeypatch):
    """第 2 步里的连接表单由页面摆放：它不是弹窗，不该把自己挪到屏幕中央（只露出一角）。"""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QShowEvent

    from folith.qt import dialog_fit

    monkeypatch.setattr(dialog_fit, "available_area", lambda _widget: QRect(0, 0, 1800, 1100))
    form = dialogs.EngineDialog(adapter.EngineConfig(), _SyncRunner())
    wizard = onboarding.WelcomeDialog(form)
    wizard.resize(860, 600)
    wizard.show()
    try:
        wizard.go(1)
        for _ in range(6):
            app.processEvents()
        editor = form.connection_library.editor
        page = editor.parentWidget()
        placed = editor.geometry()
        # 真实窗口里换页动画会让它在排好版之后再收到一次显示事件：位置不能因此变。
        editor._fitted_once = False
        QApplication.sendEvent(editor, QShowEvent())
        assert editor.geometry() == placed
        assert page.rect().contains(editor.geometry()), (page.rect(), editor.geometry())
        assert editor.width() == page.layout().contentsRect().width()
    finally:
        wizard.close()
        form.close()


def test_skip_is_always_available(app, settings):
    form = dialogs.EngineDialog(adapter.EngineConfig(), _SyncRunner())
    wizard = onboarding.WelcomeDialog(form)
    for index in range(4):
        wizard.go(index)
        assert wizard.skip_button.isVisibleTo(wizard) or not wizard.isVisible()
        assert not wizard.skip_button.isHidden()
    wizard.skip_button.click()
    assert wizard.result() == wizard.DialogCode.Rejected


def test_coach_marks_show_once_one_at_a_time_and_can_be_turned_off(app, settings, monkeypatch):
    monkeypatch.setattr(onboarding, "_automatic", lambda: False)
    host = QWidget()
    host.resize(600, 400)
    first, second = QPushButton("a", host), QPushButton("b", host)
    host.show()
    app.processEvents()
    marks = onboarding.CoachMarks(settings, host)
    assert marks.offer("prepare", first) is True
    assert marks.showing() == "prepare"
    assert marks.offer("pdf", second) is False, "only one tip at a time"
    marks.close()
    app.processEvents()
    assert marks.offer("prepare", first) is False, "each tip appears once"
    assert marks.offer("pdf", second) is True
    marks.disable_all()
    app.processEvents()
    assert marks.offer("deliver", first) is False
    assert marks.offer("translate", None) is False
    marks.reset()
    assert marks.offer("prepare", first) is True, "「重新显示提示」 brings them back"
    marks.close()
    host.close()


def test_window_help_menu_and_onboarding_entry(app, tmp_path, monkeypatch):
    """帮助菜单里有「新手指南…」「重新显示提示」；脚本化运行下指南不弹出、但记为完成。"""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data))
    monkeypatch.setenv("FOLITH_QT_NONINTERACTIVE", "1")
    monkeypatch.setattr(core, "OUTPUT_DIR", data)
    from folith.desktop import paths as desktop_paths
    from folith.qt import window as window_module

    store_file = str(tmp_path / "w.ini")
    monkeypatch.setattr(preferences, "settings",
                        lambda: QSettings(store_file, QSettings.Format.IniFormat))
    window = window_module.MainWindow(adapter.EngineConfig(), desktop_paths.resolve_paths(), None)
    try:
        assert {"guide", "tips", "shortcuts", "github", "issue"} <= set(window.menu_actions)
        assert window.maybe_start_onboarding() == "", "never pops up in scripted runs"
        window.show_onboarding()
        assert str(window.settings.value(onboarding.COMPLETED_KEY) or "")
        imported = []
        monkeypatch.setattr(window, "import_paths", lambda paths, **kw: imported.append(paths))
        window.import_sample()
        assert imported == [[str(onboarding.SAMPLE_PATH)]]
    finally:
        window.timer.stop()
        window.close()


def test_whats_new_never_blocks_a_scripted_run_even_when_onboarding_is_not_automatic(
        app, tmp_path, monkeypatch):
    """The 500 ms onboarding timer decides at fire time. A test that turns the
    "automatic" skip off and already has a task made the old-user branch run
    ``WhatsNewDialog.exec()``, a modal loop nothing closes: ``qt_pdf_tip_test``
    hung until the CI job was cancelled whenever the timer lost the race."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data))
    monkeypatch.delenv("FOLITH_SKIP_ONBOARDING", raising=False)  # set by conftest
    monkeypatch.setenv("FOLITH_QT_NONINTERACTIVE", "1")
    monkeypatch.setattr(core, "OUTPUT_DIR", data)
    from folith.desktop import paths as desktop_paths
    from folith.qt import window as window_module

    store_file = str(tmp_path / "w.ini")
    monkeypatch.setattr(preferences, "settings",
                        lambda: QSettings(store_file, QSettings.Format.IniFormat))
    monkeypatch.setattr(onboarding, "_automatic", lambda: False)
    monkeypatch.setattr(onboarding, "first_run_kind", lambda *a, **k: "whatsnew")

    class Modal:
        def __init__(self, *a, **k):
            pass

        def exec(self):
            raise AssertionError("a scripted run opened the modal What's New dialog")

    monkeypatch.setattr(onboarding, "WhatsNewDialog", Modal)
    window = window_module.MainWindow(adapter.EngineConfig(), desktop_paths.resolve_paths(), None)
    try:
        assert window.maybe_start_onboarding() == "whatsnew"
        assert str(window.settings.value(onboarding.COMPLETED_KEY) or ""), "still recorded as seen"
    finally:
        window.timer.stop()
        window.close()


def test_coach_mark_popover_fits_wrapped_text_in_all_languages(app, settings, monkeypatch):
    from folith.qt import i18n

    monkeypatch.setattr(onboarding, "_automatic", lambda: False)
    host = QWidget()
    host.resize(700, 500)
    anchor = QPushButton("start", host)
    anchor.move(20, 20)
    host.show()
    app.processEvents()
    previous = i18n.language()
    try:
        for code, _label in i18n.available_languages():
            i18n.set_language(code)
            settings.remove(onboarding.TIPS_SEEN_KEY)
            marks = onboarding.CoachMarks(settings, host)
            assert marks.offer("prepare", anchor) is True, code
            app.processEvents()
            label = marks._tip_label
            assert label is not None, code
            assert label.height() >= label.heightForWidth(label.width()), code
            assert marks._popover.height() >= label.sizeHint().height() + 70, code
            card = marks._popover
            for widget in (card.title_label, *card.content.findChildren(QPushButton)):
                assert widget.width() >= widget.sizeHint().width(), (code, widget.text())
            marks.close()
            app.processEvents()
    finally:
        i18n.set_language(previous)
        host.close()


def test_coach_mark_closes_when_anchor_hidden_or_studio_panorama(app, settings, monkeypatch):
    from types import SimpleNamespace
    from folith.qt import window as window_module

    monkeypatch.setattr(onboarding, "_automatic", lambda: False)
    host = QWidget()
    host.resize(700, 500)
    anchor = QPushButton("start", host)
    anchor.move(20, 20)
    host.show()
    app.processEvents()
    marks = onboarding.CoachMarks(settings, host)
    assert marks.offer("prepare", anchor) is True
    assert marks.showing() == "prepare"
    anchor.hide()
    app.processEvents()
    assert marks.anchor_detached() is True
    assert marks.dismiss_if_detached() is True
    assert marks.showing() == ""
    anchor.show()
    app.processEvents()
    settings.remove(onboarding.TIPS_SEEN_KEY)
    assert marks.offer("prepare", anchor) is True
    bench = SimpleNamespace(studio=SimpleNamespace(in_panorama=lambda: True))
    stack = SimpleNamespace(currentWidget=lambda: bench)
    fake = SimpleNamespace(stack=stack, workbench=bench,
                           isVisible=lambda: True, coach_marks=lambda: marks)
    assert window_module.MainWindow._offer_tips(fake, {"status": "running"}) == ""
    assert marks.showing() == ""
    host.close()


def test_prepare_tip_closes_as_soon_as_start_applies_setup(
        app, settings, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(onboarding, "_automatic", lambda: False)
    host = QWidget()
    host.resize(600, 400)
    anchor = QPushButton("start", host)
    anchor.move(20, 20)
    host.show()
    app.processEvents()
    marks = onboarding.CoachMarks(settings, host)
    assert marks.offer("prepare", anchor) is True
    assert marks.showing() == "prepare"
    calls = []
    monkeypatch.setattr(adapter, "apply_task_setup",
                        lambda *args, **kwargs: calls.append((args, kwargs)))
    window = SimpleNamespace(config="cfg", _coach=marks)
    setup_launch.apply_setup_and_dismiss_prepare_tip(
        window, "job-1", {"target_lang": "English"})
    app.processEvents()
    assert calls == [(("cfg", "job-1", {"target_lang": "English"}), {})]
    assert marks.showing() == ""
    host.close()


def test_persist_pending_setup_dismisses_prepare_tip_only_on_success(
        app, settings, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(onboarding, "_automatic", lambda: False)
    host = QWidget()
    host.resize(600, 400)
    anchor = QPushButton("start", host)
    anchor.move(20, 20)
    host.show()
    app.processEvents()

    def fresh_marks():
        settings.remove(onboarding.TIPS_SEEN_KEY)
        marks = onboarding.CoachMarks(settings, host)
        assert marks.offer("prepare", anchor) is True
        assert marks.showing() == "prepare"
        return marks

    panel = SimpleNamespace(
        _view={"job_id": "job-1", "started": False},
        _dirty={"project"},
        payload=lambda: {"project_id": "picked"},
    )

    # A successful save closes the prepare tip.
    marks = fresh_marks()
    calls = []
    monkeypatch.setattr(adapter, "load_state", lambda _job: {"project_id": "old"})
    monkeypatch.setattr(
        adapter, "apply_task_setup",
        lambda *args, **kwargs: calls.append((args, kwargs)))
    window = SimpleNamespace(
        config="cfg", _coach=marks,
        workbench=SimpleNamespace(setup_panel=panel),
        _failure=lambda *args: None)
    assert setup_launch.persist_pending_setup(window, "job-1") is True
    assert calls and calls[0][0][2] == {"project_id": "picked"}
    assert marks.showing() == ""
    marks.close()

    # A failed save keeps the prepare tip visible.
    marks = fresh_marks()
    failures = []
    monkeypatch.setattr(adapter, "load_state", lambda _job: {"project_id": "old"})

    def fail(*args, **kwargs):
        raise adapter.AdapterError("nope")

    monkeypatch.setattr(adapter, "apply_task_setup", fail)
    window = SimpleNamespace(
        config="cfg", _coach=marks,
        workbench=SimpleNamespace(setup_panel=panel),
        _failure=lambda *args: failures.append(args))
    assert setup_launch.persist_pending_setup(window, "job-1") is False
    assert failures and marks.showing() == "prepare"
    marks.close()

    # Early returns that need no save still dismiss when the task starts.
    early_cases = (
        ({"p1_done": True}, None),
        ({}, None),
        ({}, SimpleNamespace(
            _view={"job_id": "other", "started": False},
            _dirty=set(), payload=lambda: {"project_id": "old"})),
        ({"project_id": "same"}, SimpleNamespace(
            _view={"job_id": "job-1", "started": False},
            _dirty=set(), payload=lambda: {"project_id": "same"})),
    )
    called = []

    def record_setup(*args, **kwargs):
        called.append((args, kwargs))

    for index, (state, early_panel) in enumerate(early_cases):
        marks = fresh_marks()
        monkeypatch.setattr(adapter, "load_state", lambda _job, value=state: value)
        called.clear()
        monkeypatch.setattr(adapter, "apply_task_setup", record_setup)
        window = SimpleNamespace(
            config="cfg", _coach=marks,
            workbench=SimpleNamespace(setup_panel=early_panel),
            _failure=lambda *args: None)
        assert setup_launch.persist_pending_setup(window, "job-1") is True
        assert marks.showing() == "", index
        assert called == [], index
        marks.close()
    host.close()


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "fr", "ru"])
def test_coach_mark_shows_the_whole_wrapped_tip_in_five_languages(
        app, settings, monkeypatch, code):
    from folith.qt import i18n

    monkeypatch.setattr(onboarding, "_automatic", lambda: False)
    host = QWidget()
    host.resize(700, 500)
    anchor = QPushButton("start", host)
    anchor.move(20, 20)
    host.show()
    app.processEvents()
    previous = i18n.language()
    try:
        i18n.set_language(code)
        settings.remove(onboarding.TIPS_SEEN_KEY)
        marks = onboarding.CoachMarks(settings, host)
        assert marks.offer("prepare", anchor) is True
        app.processEvents()
        label = marks._tip_label
        assert label.height() >= label.heightForWidth(label.width()), code
        assert label.height() >= label.sizeHint().height(), code
        assert marks._popover.height() >= label.height() + 70, code
        marks.close()
        app.processEvents()
    finally:
        i18n.set_language(previous)
        host.close()


# ---- 首次引导的缩放回归（100% / 125% / 150% × 七种语言） --------------------
_SCALE_PROBE = r"""
import json, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
tmp = Path(tempfile.mkdtemp(prefix="onboarding-scale-"))
data = tmp / "data"
data.mkdir()
os.environ["FOLITH_OUTPUT_DIR"] = str(data)
os.environ["FOLITH_DESKTOP_DATA_DIR"] = str(data)
os.environ["FOLITH_DESKTOP_LOG_DIR"] = str(tmp / "logs")
os.environ["FOLITH_QT_SETTINGS_DIR"] = str(tmp / "settings")
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication
app = QApplication([])
import core
core.OUTPUT_DIR = data
from folith.qt import adapter, dialog_fit, i18n, onboarding, style
from folith.qt.dialogs import EngineDialog
from folith.qt.layout_direction import set_layout_direction
style.apply_theme(app, "light")
plain = style.font_for
def wide(*args, **kwargs):
    font = QFont(plain(*args, **kwargs))
    font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 130)
    return font
# 130% 字距只为在 macOS/Windows 上模拟更宽的字体；Linux 字体本来就宽，
# 再加宽等于加宽两次（801 高度受屏幕限制，补高也救不回来）。
if not sys.platform.startswith("linux"):
    style.font_for = wide
app.setFont(style.font_for("light"))
style.apply_theme(app, "light")
height = int(sys.argv[3])
dialog_fit.available_area = lambda _widget: QRect(0, 0, 1800, height)
class Runner:
    def submit(self, *args, **kwargs):
        return None
rows = []
for code in ("zh-CN", "en", "es", "ru", "ar", "fr", "de"):
    i18n.set_language(code)
    set_layout_direction(app, Qt.LayoutDirection.RightToLeft if code == "ar"
                         else Qt.LayoutDirection.LeftToRight)
    form = EngineDialog(adapter.EngineConfig(target_lang="English"), Runner())
    wizard = onboarding.WelcomeDialog(form)
    wizard.show()
    for _ in range(15):
        app.processEvents()
    first = wizard.width()
    wizard.go(1)
    for _ in range(15):
        app.processEvents()
    scroll = form.connection_library.editor_scroll
    rows.append({
        "language": code,
        "width": wizard.width(),
        "first_width": first,
        "min_width": wizard.minimumSizeHint().width(),
        "scroll_max": scroll.verticalScrollBar().maximum(),
    })
    wizard.close()
    form.close()
    form.deleteLater()
    for _ in range(3):
        app.processEvents()
print("ONBOARDING_SCALE_RESULT:" + json.dumps(rows, ensure_ascii=False))
"""


def _run_scale_probe(tmp_path, monkeypatch, scale: float, area_height: int):
    env = dict(os.environ)
    env.update({
        "QT_QPA_PLATFORM": "offscreen",
        "FOLITH_SKIP_ONBOARDING": "1",
        "FOLITH_QT_NONINTERACTIVE": "1",
        "CI": "1",
        "QT_SCALE_FACTOR": str(scale),
    })
    env.pop("FOLITH_UI_LANGUAGE", None)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir(exist_ok=True)
    completed = subprocess.run(
        [sys.executable, "-c", _SCALE_PROBE, str(ROOT), str(scale), str(area_height)],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8",
        timeout=120, check=False)
    assert completed.returncode == 0, completed.stderr
    lines = [line for line in completed.stdout.splitlines()
             if line.startswith("ONBOARDING_SCALE_RESULT:")]
    assert lines, (completed.stdout[-1000:], completed.stderr[-1000:])
    return json.loads(lines[-1].split(":", 1)[1])


@pytest.mark.parametrize("scale", (1.0, 1.25, 1.5))
def test_welcome_fits_its_design_width_at_every_scale_and_language(
        tmp_path, monkeypatch, scale):
    # A 2560×1440 work area at each scale leaves enough height for the full
    # connect step; only the design width (860) and card wrapping are checked.
    rows = _run_scale_probe(
        tmp_path, monkeypatch, scale, int(1440 / scale) - 63)
    assert len(rows) == 7
    for row in rows:
        assert row["first_width"] <= 860, (scale, row)
        assert row["width"] <= 860, (scale, row)
        assert row["min_width"] <= 860, (scale, row)
        assert row["scroll_max"] == 0, (scale, row)


def test_connect_step_needs_no_scroll_at_125_percent_laptop_work_area(
        tmp_path, monkeypatch):
    # 1080p at 125% gives a 1536×864 logical screen; after Windows taskbar and
    # title-bar/frame budgets the usable work area is about 801 px tall. The
    # full connect step must fit without an extra scrollbar at this size.
    rows = _run_scale_probe(tmp_path, monkeypatch, 1.25, 801)
    assert len(rows) == 7
    for row in rows:
        assert row["width"] == 860, row
        assert row["scroll_max"] == 0, row


def test_connect_step_grows_when_the_height_estimate_falls_short(
        app, settings, monkeypatch):
    """Wrapped text can end up taller than estimated (seen with Linux fonts)."""
    from PySide6.QtCore import QRect

    from folith.qt import dialog_fit, onboarding

    monkeypatch.setattr(dialog_fit, "available_area",
                        lambda _widget: QRect(0, 0, 1800, 1400))
    estimate = onboarding.WelcomeDialog._connect_shortfall
    monkeypatch.setattr(onboarding.WelcomeDialog, "_connect_shortfall",
                        lambda self: max(0, estimate(self) - 40))
    form = dialogs.EngineDialog(adapter.EngineConfig(), _SyncRunner())
    wizard = onboarding.WelcomeDialog(form)
    wizard.show()
    wizard.go(1)
    for _ in range(20):
        app.processEvents()
    try:
        assert form.connection_library.editor_scroll.verticalScrollBar().maximum() == 0
    finally:
        wizard.close()
