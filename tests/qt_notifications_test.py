"""P6: notification routing, readable errors, timeout and cheap card facts."""
from __future__ import annotations

from folith.qt.selftest import open_job_and_wait

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QStatusBar

from qt_shell_previews_test import app, window  # shared isolated real-window fixture
from folith.qt import adapter, i18n, motion, views
from folith.application import read_models


def _job(core, name):
    state = core.new_job_state(name + '.txt')
    state['pairs'] = [{'source': 'Hello', 'target': '你好'}]
    state['p1_done'] = True
    state['p2_done'] = True
    core.save_job_state(name, state)
    return state


def test_task_error_is_nonmodal_persistent_and_readable(window, app, monkeypatch):
    main, core = window['window'], window['core']
    _job(core, 'one')
    open_job_and_wait(main, 'one')
    main.workbench.focus_editor()
    focus = app.focusWidget()
    monkeypatch.setattr('folith.qt.prompts.NoticeDialog.notify',
                        lambda *_a, **_k: pytest.fail('informational error became modal'))
    message = 'connection failed ' * 30
    main._failure('保存失败', message, 'Full traceback')
    app.processEvents()
    assert app.focusWidget() is focus
    # 一次操作失败只把文字标红；进度条仍表示任务本身（这个任务已经完成）。
    assert main.workbench.run_status.line.property('tone') == 'failed'
    assert main.workbench.run_status.track.tone() != 'failed'
    assert message in main.workbench.status_label.fullText()
    main.refresh_workbench()
    assert message in main.workbench.status_label.fullText()
    rows = adapter.activity_events('one')
    assert message in rows[-1]['label'] and rows[-1]['detail'] == 'Full traceback'
    assert rows[-1]['status'] == 'failed'
    main.workbench.open_activity()
    panel = main.workbench.activity_panel
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and panel.list.count() == 0:
        app.processEvents()
        time.sleep(0.005)
    assert 'Full traceback' in panel.list.item(panel.list.count() - 1).toolTip()
    assert not main.findChildren(QStatusBar)


def test_background_result_belongs_to_original_task(window, app):
    main, core = window['window'], window['core']
    for name in ('one', 'two'):
        _job(core, name)
    open_job_and_wait(main, 'two')
    previous = main.workbench.status_label.fullText()
    main._failure('保存失败', 'one failed', job_id='one')
    assert main.workbench.status_label.fullText() == previous
    assert 'one failed' in adapter.activity_events('one')[-1]['label']
    assert not adapter.activity_events('two')
    assert main.toast.isVisible()
    main._notice('已复制', task=False)
    assert main.last_notice() == '已复制'
    assert not adapter.activity_events('two')


def test_toast_timeout_hover_replacement_and_focus(window, app, monkeypatch):
    main = window['window']
    toast = main.toast
    main.home.search_edit.setFocus()
    focus = app.focusWidget()
    main._notice('first', task=False)
    main._notice('latest', task=False)
    assert toast.label.text() == 'latest' and app.focusWidget() is focus
    newest = toast.newest()
    app.sendEvent(newest, QEvent(QEvent.Type.Enter))
    assert not toast.timer.isActive()
    app.sendEvent(newest, QEvent(QEvent.Type.Leave))
    assert toast.timer.isActive() and toast.timer.interval() == 5000
    monkeypatch.setattr(newest, 'underMouse', lambda: False)
    main.home.search_edit.setFocus()
    toast._fade()
    assert toast.isHidden()
    main._notice('keyboard', task=False)
    toast.close_button.setFocus()
    QTest.keyClick(toast.close_button, Qt.Key.Key_Space)
    assert toast.isHidden()
    monkeypatch.setenv('FOLITH_REDUCE_TRANSPARENCY', '1')
    assert motion.reduced_transparency()


def test_summary_count_matches_drawer_without_loading_state_for_listing(window, monkeypatch):
    main, core = window['window'], window['core']
    state = _job(core, 'one')
    state.update(document_synopsis={'status': 'deterministic_fallback'},
                 annotations_failed_batches=1,
                 translation_failures=[{'offset': 0, 'segment_count': 1, 'reason': 'bad'}],
                 extraction_report={'warnings': ['文档画像失败（Connection error）']},
                 source_quality_gate={'flags': [{'segment_index': 0}]})
    core.save_job_state('one', state)
    open_job_and_wait(main, 'one')
    # The panel is filled in small idle steps, which may still be pending here.
    deadline = time.monotonic() + 5
    while main.workbench.followup_panel.issue_count() != 5 and time.monotonic() < deadline:
        QTest.qWait(10)
    count = main.workbench.followup_panel.issue_count()
    tone = main.workbench.followup_panel.worst_tone()
    assert count == 5 and tone == 'danger'
    monkeypatch.setattr(core, 'load_job_state', lambda *_a, **_k: pytest.fail('full state read'))
    row = adapter.list_jobs()[0]
    assert row.attention_count == count and row.attention_tone == tone
    # 任务库里这个数写在悬停提示和菜单里（封面上不再压一个角标）。
    home = main.home
    home.set_rows([row])
    assert f'{count} 项需要处理' in home._cards['one'].toolTip()
    menu = home.open_menu('one', home.mapToGlobal(home.rect().center()))
    assert any(f'（{count}）' in action.text() for action in menu.actions())
    menu.close()


@pytest.mark.parametrize('status,state', [('running', 'active'), ('failed', 'danger'),
                                          ('paused', 'warn'), ('completed', 'muted'),
                                          ('stalled', 'warn')])
@pytest.mark.usefixtures('app')
def test_card_status_tones_include_terminal_states(status, state):
    row = adapter.JobRow('job', 'book.txt', None, 'zh', status, '50%', status,
                         10, '', status == 'running')
    card = views._TaskCard(row)
    assert card.status.tone == state and card.status_label.token == card.status.token
    if status == 'running':
        assert card.progress._token == 'accent'
    else:
        assert card.progress is None, '进度条只在运行中显示；停下来以后靠状态文字说明'
    if status == 'stalled':
        assert '暂无运行信号' in card.toolTip()


def test_card_uses_same_retry_and_stall_clock_as_workbench(app):
    row = adapter.JobRow('job', 'book.txt', None, 'zh', '正在运行', '50%', 'running',
                         10, '', True, runtime={'operation_id': 'translation_retry'})
    assert views.library_run_view(row)[0] == 'retrying'
    row.runtime = {'last_progress_at': (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()}
    tone, line = views.library_run_view(row)
    assert tone == 'stalled' and '3 分钟' in line


@pytest.mark.parametrize("elapsed", [179.999999, 180.0, 180.000001])
def test_stall_minutes_are_stable_at_the_boundary(monkeypatch, elapsed):
    """179.999999 s is still the 3-minute stall, not a flaky 2-minute card."""
    base = 1_800_000_000.0
    stamp = datetime.fromtimestamp(base - elapsed, timezone.utc).isoformat()
    runtime = {"status": "running", "last_progress_at": stamp}
    tone, line = views.run_status_view(
        runtime, note="", running=True, completed=0, total=0, unit="", now=base)
    assert tone == "stalled"
    assert "3 分钟" in line, line

    # The card and the workbench go through the same function and clock.
    monkeypatch.setattr(views.time, "time", lambda: base)
    row = adapter.JobRow('job', 'book.txt', None, 'zh', '正在运行', '50%', 'running',
                         10, '', True, runtime=runtime)
    card_tone, card_line = views.library_run_view(row)
    assert (card_tone, card_line) == (tone, line)


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_runtime_status_and_start_button_are_translated(lang):
    """en/ar must not leak the core's Chinese runtime detail or button label."""
    import re

    i18n.set_language(lang)
    try:
        detail = "暂时没有新的运行信号，可以重试当前步骤。"
        tone, line = views.run_status_view(
            {"status": "stalled"}, note=detail, running=False,
            completed=0, total=0, unit="")
        assert tone == "stalled"
        assert not re.search(r"[\u4e00-\u9fff]", line), line
        assert "No new run signals yet" in line if lang == "en" else "إشارات تنفيذ" in line

        for started in (False, True):
            text = views.start_button_label({"p1_done": started})
            assert text and not re.search(r"[\u4e00-\u9fff]", text), text
    finally:
        i18n.set_language("zh-CN")


def test_log_write_failure_keeps_the_error_available(window, monkeypatch):
    main, core = window['window'], window['core']
    _job(core, 'one')
    open_job_and_wait(main, 'one')
    def disk_full(*_a, **_k):
        raise OSError('disk full')
    monkeypatch.setattr(adapter, 'record_notice', disk_full)
    main._failure('保存失败', 'disk full', 'Complete cause')
    assert main.toast.isVisible()
    assert main.toast._detail == 'Complete cause'
    assert 'disk full' in main.workbench.status_label.fullText()


def test_library_saved_time_includes_newer_checkpoint_without_reading_state(window, monkeypatch):
    main, core = window['window'], window['core']
    _job(core, 'one')
    from folith import checkpoint
    root = core.job_dir('one')
    checkpoint.append_event(root, {'phase': 'state_commit_done', 'batch': 0})
    newer = (root / 'state.json').stat().st_mtime + 5
    os.utime(root / checkpoint.EVENTS_FILE, (newer, newer))
    expected = core.recovery_summary('one', adapter.load_state('one'))['last_saved_at']
    monkeypatch.setattr(core, 'load_job_state', lambda *_a, **_k: pytest.fail('full state read'))
    assert adapter.list_jobs()[0].updated_at == expected


def test_task_notices_expire_back_to_the_run_status(window, app, monkeypatch):
    """回归：P6 的操作结果一直留到「运行状态变化」为止——已完成的任务永远不变，
    于是「已提交人工修改…」或一次小失败会永久占住运行状态行（并把进度条染红）。"""
    main, core = window['window'], window['core']
    _job(core, 'done-task')
    open_job_and_wait(main, 'done-task')
    bench = main.workbench
    before = bench.run_status.line.text()
    clock = [1000.0]
    monkeypatch.setattr(views.time, 'monotonic', lambda: clock[0])
    main._notice('已提交人工修改。')
    main.refresh_workbench(force=True)
    assert bench.run_status.line.text().startswith('已提交人工修改')
    clock[0] += bench.TASK_NOTICE_SECONDS[False] + 1
    main.refresh_workbench(force=True)
    assert bench.run_status.line.text() == before
    main._failure('无法记录', '磁盘只读')
    clock[0] += 5
    main.refresh_workbench(force=True)
    assert '磁盘只读' in bench.run_status.line.text(), 'errors stay a while'
    assert bench.run_status.track.tone() != 'failed'
    clock[0] += bench.TASK_NOTICE_SECONDS[True]
    main.refresh_workbench(force=True)
    assert bench.run_status.line.text() == before
    assert any('磁盘只读' in row['label'] for row in adapter.activity_events('done-task')), \
        'the full text stays in the run log'


# ---------------------------------------------------------------------------
# U-5: the toast stack must sit on the content-area bottom, not float above
# two imaginary slots, and must be centred in the content area (right of the
# sidebar), not in the whole window.
# ---------------------------------------------------------------------------
def test_toast_stack_is_bottom_anchored_and_content_centered(window):  # noqa: F811
    """U-5: a single toast sits on the content-area bottom, centred in the
    content area (right of the sidebar), not floating above two empty slots."""
    main = window['window']
    main.toast.close_all()
    main._notice('only-one-toast', task=False)
    toast = main.toast.visible()[0]
    sidebar = main.sidebar_clip
    left = sidebar.width() if sidebar.isVisibleTo(main) else 0
    content_center = left + (main.width() - left) / 2
    assert abs((toast.x() + toast.width() / 2) - content_center) <= 1
    assert abs((toast.y() + toast.height()) - (main.height() - 24)) <= 1
    # Two and three toasts must still be fully on screen and non-overlapping.
    for count in (2, 3):
        main.toast.close_all()
        for i in range(count):
            main._notice('toast-' + str(i) + 'x' * (5 - len(str(i))), task=False)
        boxes = sorted((t.y(), t.y() + t.height()) for t in main.toast.visible())
        assert len(boxes) == count
        assert all(0 <= top < bottom <= main.height() for top, bottom in boxes)
        assert all(boxes[i + 1][0] >= boxes[i][1] for i in range(count - 1))


# ---------------------------------------------------------------------------
# A-50: hiding one toast must immediately reflow the rest to the bottom.
# ---------------------------------------------------------------------------
def test_hiding_bottom_toast_reflows_the_stack(window, app):  # noqa: F811  # noqa: F811
    main = window['window']
    main.toast.close_all()
    for i in range(3):
        main._notice(f'toast-{i}', task=False)
    app.processEvents()
    assert len(main.toast.visible()) == 3
    bottom = max(main.toast.visible(), key=lambda t: t.y())
    bottom.close_button.click()
    app.processEvents()
    app.processEvents()  # singleShot reflow
    remaining = main.toast.visible()
    assert len(remaining) == 2
    lowest = max(remaining, key=lambda t: t.y())
    assert abs(lowest.y() + lowest.height() - (main.height() - 24)) <= 1


def test_terminology_undo_shortcut_never_follows_a_different_task(window, monkeypatch):  # noqa: F811
    main, core = window['window'], window['core']
    for name in ('undo-a', 'undo-b'):
        _job(core, name)
    open_job_and_wait(main, 'undo-a')
    calls = []
    monkeypatch.setattr(main, 'undo_terminology_replacement', lambda: calls.append(True))
    main._terminology_replaced('undo-a', 2)
    toast = main.toast.newest()
    assert toast.action_button.isVisible()
    open_job_and_wait(main, 'undo-b')
    assert toast.isHidden()
    main._terminology_replaced('undo-a', 3)
    assert not main.toast.newest().action_button.isVisible()
    assert not calls
