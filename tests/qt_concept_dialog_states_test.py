"""#976: 译名判断 dialog states, checks, notices and keyboard access."""
from __future__ import annotations

import copy
import os
import sys
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QScrollArea, QWidget

import core
from folith.application import concept_dialog_data as data
from folith.engine import concept_workflow as workflow
from folith.entity_registry import EntityRegistry
from folith.qt import concept_dialog
from folith.qt.concept_dialog import ConceptDecisionDialog


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def _save_job(tmp_path, monkeypatch, job_id, pairs, concept, observations):
    monkeypatch.setattr(core, 'OUTPUT_DIR', tmp_path)
    monkeypatch.setenv('FOLITH_OUTPUT_DIR', str(tmp_path))
    registry = EntityRegistry()
    for index, target in observations:
        registry.observe(concept, target, segment_id=index)
    state = core.new_job_state('concept.txt')
    state.update(p1_done=True, p2_done=True, pairs=pairs,
                 paras=[pair['source'] for pair in pairs],
                 entity_registry=registry.to_list())
    core.assign_missing_segment_uids(state, job_id=job_id)
    core.save_job_state(job_id, state)
    return job_id


@pytest.fixture
def post_job(tmp_path, monkeypatch):
    pairs = [
        {'source': 'The morning post came late.', 'target': '早上邮件来得很晚。',
         'target_provenance': 'generated'},
        {'source': 'The keeper left the post early.', 'target': '守塔人离开了木桩。',
         'target_provenance': 'generated'},
        {'source': 'The keeper left the post at noon.', 'target': '守塔人中午离开了木桩。',
         'target_provenance': 'human_edit', 'human_edited': True},
        {'source': 'The keeper left the post at dusk.', 'target': '守塔人黄昏离开了木桩。',
         'target_provenance': 'generated', 'readonly': True},
        {'source': 'A post stood by the road.', 'target': '路边立着一根木桩。',
         'target_provenance': 'generated'},
        {'source': 'The morning keeper left the post.', 'target': '早上的守塔人离开了木桩。',
         'target_provenance': 'generated'},
        {'source': 'The morning post arrived.', 'target': '早上邮递到了。',
         'target_provenance': 'generated'},
        {'source': 'The keeper left the post with pride.', 'target': '守塔人自豪地离开了岗位。',
         'target_provenance': 'generated'},
        {'source': 'They tied the rope to the post.', 'target': '他们把绳子拴在木桩上。',
         'target_provenance': 'generated'},
    ]
    observations = []
    for index, pair in enumerate(pairs):
        target = pair['target']
        variant = ('邮件' if '邮件' in target else '岗位' if '岗位' in target
                   else '木桩' if '木桩' in target else '')
        if variant:
            observations.append((index, variant))
    job = _save_job(tmp_path, monkeypatch, 'post-a10', pairs, 'post', observations)
    card = workflow.view(job)['cards'][0]
    workflow.save_decision(job, card, {
        'keep_variants': True,
        'contextual_variants': [
            {'target': '邮件', 'context_cues': ['morning'],
             'sense_label': '信件', 'rationale': '送来的信', 'evidence_segments': [0]},
            {'target': '岗位', 'context_cues': ['keeper'],
             'sense_label': '职守', 'rationale': '守着的位置', 'evidence_segments': [1, 7]},
            {'target': '木桩', 'context_cues': ['rope', 'tied'],
             'sense_label': '柱子', 'rationale': '拴绳子的东西', 'evidence_segments': [8]},
        ],
        'rejected_alternatives': [{'target': '哨所', 'reason': '太像军事用语'}],
        'note': '三种意思各有线索',
    })
    return job


@pytest.fixture
def analysis_job(tmp_path, monkeypatch):
    pairs = [
        {'source': 'Violet spoke 0.', 'target': '维奥莱特说了0。',
         'target_provenance': 'generated'},
        {'source': 'Violet spoke 1.', 'target': '维奥莱特说了1。',
         'target_provenance': 'generated'},
        {'source': 'Violet arrived 2.', 'target': '薇奥莱特到了2。',
         'target_provenance': 'generated'},
        {'source': 'Violet spoke 3.', 'target': '维奥莱特说了3。',
         'target_provenance': 'generated'},
    ]
    observations = []
    for index, pair in enumerate(pairs):
        variant = '维奥莱特' if '维奥莱特' in pair['target'] else '薇奥莱特'
        observations.append((index, variant))
    return _save_job(tmp_path, monkeypatch, 'violet-a10', pairs, 'Violet', observations)


def _analysis_split_result():
    return {
        'ok': True, 'recommendation': 'split', 'reason': '两种意思在原文里各有线索。',
        'variants': [
            {'target': '维奥莱特', 'context_cues': ['spoke'], 'sense_label': '称呼',
             'rationale': '日常说法', 'evidence_segments': [0]},
            {'target': '薇奥莱特', 'context_cues': ['arrived'], 'sense_label': '称呼',
             'rationale': '正式说法', 'evidence_segments': [2]},
        ],
        'rejected_alternatives': [],
        'calls': 1, 'usage': {'calls': 1, 'total_tokens': 1310},
    }


def _make_ready(dialog):
    rows = dialog.split_editor.rows
    rows[0].cues.set_cues(['spoke'], emit=False)
    rows[1].cues.set_cues(['arrived'], emit=False)
    dialog._editor_changed()


def test_contextual_examples_marks_selectable_and_applies_only_allowed(app, post_job):
    view = data.dialog_view(post_job)
    detail = view['details'][0]
    assert detail['kind'] == 'contextual'
    rows = {row['segment_index']: row for row in detail['examples']}
    assert rows[0]['status'] == 'conforms'
    assert rows[7]['status'] == 'conforms'
    assert rows[8]['status'] == 'conforms'
    assert rows[1]['status'] == 'conflicts'
    assert rows[1]['reason_code'] == 'other_target' and rows[1]['selectable']
    assert rows[2]['blocked_reason'] == 'human' and not rows[2]['selectable']
    assert rows[3]['blocked_reason'] == 'locked' and not rows[3]['selectable']
    assert rows[4]['status'] == 'unclear' and rows[4]['reason_code'] == 'no_cues'
    assert not rows[4]['selectable']
    assert rows[5]['status'] == 'unclear' and rows[5]['reason_code'] == 'multiple_cues'
    assert not rows[5]['selectable']
    assert rows[6]['reason_code'] == 'unregistered' and not rows[6]['selectable']
    assert detail['summary']['counts'] == {'conforms': 3, 'conflicts': 4, 'unclear': 2}

    dialog = ConceptDecisionDialog(view)
    assert dialog.split_editor.rows[0].count_label.text() == '1 段'
    assert dialog.preview.isEnabled()
    snapshot = data.preview_revision(post_job, dialog.card())
    dialog.set_preview(snapshot)
    selectable = {entry['index']: entry['checkbox'] is not None
                  for entry in dialog._all_rows}
    assert selectable[1] is True
    for index in (0, 2, 3, 4, 5, 6, 7, 8):
        assert selectable[index] is False
    assert dialog.selected() == [1]
    assert dialog.apply.isEnabled()
    before = copy.deepcopy(core.load_job_state(post_job)['pairs'])
    result = data.apply_revision(post_job, snapshot, dialog.selected())
    assert result['changed'] == 1
    reopened = core.load_job_state(post_job)['pairs']
    assert reopened[1]['target'] == '守塔人离开了岗位。'
    for index in (0, 2, 3, 4, 5, 6, 7, 8):
        assert reopened[index] == before[index]
    dialog._apply_finished(result)
    assert dialog.status.isVisibleTo(dialog)
    assert '1' in dialog.status.text()
    dialog._allow_close = True
    dialog.close()


def test_analysis_suggestion_marks_reverts_and_never_writes(app, analysis_job):
    view = data.dialog_view(analysis_job)
    before = copy.deepcopy(core.load_job_state(analysis_job))
    dialog = ConceptDecisionDialog(view)
    emitted = []
    dialog.analyzeRequested.connect(emitted.append)
    assert not dialog.save.isEnabled()
    dialog.analyze_button.click()
    assert len(emitted) == 1
    assert dialog._analyzing and dialog.busy_banner.isVisibleTo(dialog)
    assert '正在看' in dialog.busy_banner.text_label.text()
    assert not dialog.analyze_button.isEnabled()
    assert dialog.split_editor.isEnabled()  # can keep filling while analyzing
    dialog.apply_analysis_result(_analysis_split_result())
    assert not dialog._analyzing and dialog._analysis_state == 'idle'
    assert not dialog.busy_banner.isVisibleTo(dialog)
    assert dialog.suggestion_banner.isVisibleTo(dialog)
    banner = dialog.suggestion_banner.text_label.text()
    assert '建议分译，还没保存。' in banner
    assert '1,310 token' in dialog.suggestion_banner.meta_label.text()
    assert all(not row.badge.isHidden() for row in dialog.split_editor.rows)
    fields = dialog.fields()
    assert [variant['target'] for variant in fields['contextual_variants']] == [
        '维奥莱特', '薇奥莱特']
    assert fields['contextual_variants'][0]['context_cues'] == ['spoke']
    assert fields['contextual_variants'][1]['sense_label'] == '称呼'
    assert dialog._dirty and dialog.save.isEnabled()
    assert core.load_job_state(analysis_job) == before

    dialog.revert_button.click()
    assert not dialog.suggestion_banner.isVisibleTo(dialog)
    assert all(row.badge.isHidden() for row in dialog.split_editor.rows)
    restored = dialog.fields()['contextual_variants']
    assert restored[0]['context_cues'] == [] and restored[0]['sense_label'] == ''
    assert not dialog._dirty and not dialog.save.isEnabled()
    assert core.load_job_state(analysis_job) == before

    unified = {'ok': True, 'recommendation': 'unify', 'reason': '同一个人。',
               'preferred_target': '薇奥莱特', 'variants': [], 'calls': 1,
               'usage': {'calls': 1, 'total_tokens': 900}}
    dialog.apply_analysis_result(unified)
    assert dialog._mode == 'unify'
    assert dialog.mode_switch.value() == 'unify'
    assert dialog.unified_editor.preferred_target() == '薇奥莱特'
    assert dialog.unified_editor.note_text() == '同一个人。'
    assert '建议统一为「薇奥莱特」，还没保存。' in (
        dialog.suggestion_banner.text_label.text())
    assert dialog.save.isEnabled()
    dialog.revert_button.click()
    assert dialog._mode == 'split' and not dialog._dirty
    dialog._allow_close = True
    dialog.close()


def test_analysis_failure_cap_retry_and_adjust_cap(app, analysis_job):
    adjusted = []
    dialog = ConceptDecisionDialog(data.dialog_view(analysis_job),
                                   on_adjust_cap=lambda: adjusted.append(True))
    emitted = []
    dialog.analyzeRequested.connect(emitted.append)
    dialog.analyze_button.click()
    dialog.apply_analysis_result({
        'ok': False, 'error': '连接超时', 'variants': [], 'calls': 1,
        'usage': {'calls': 1, 'total_tokens': 1310}})
    assert dialog.error_banner.isVisibleTo(dialog)
    text = dialog.error_banner.text_label.text()
    assert '分析没成功' in text and '连接超时' in text and '已填的内容没动。' in text
    assert '用了 1 次调用 · 1,310 token' in dialog.error_banner.meta_label.text()
    assert dialog.split_editor.rows[0].cues.cues() == []

    dialog.retry_button.click()
    assert len(emitted) == 2
    assert dialog._analyzing and not dialog.error_banner.isVisibleTo(dialog)
    dialog.apply_analysis_result({
        'ok': False, 'error': '已到本任务的用量上限，不再发新请求；调高上限后可继续。',
        'variants': [], 'calls': 0, 'usage': {'calls': 0, 'total_tokens': 0}})
    assert dialog.cap_banner.isVisibleTo(dialog)
    assert not dialog.error_banner.isVisibleTo(dialog)
    text = dialog.cap_banner.text_label.text()
    assert '这个任务的调用次数已到上限。' in text
    assert '你仍可以自己填写并保存' in text
    assert not dialog.cap_banner.meta_label.isVisible()
    dialog.adjust_button.click()
    assert adjusted == [True]
    dialog._allow_close = True
    dialog.close()


def test_duplicate_cues_running_and_delivered_notices(app, analysis_job):
    dialog = ConceptDecisionDialog(data.dialog_view(analysis_job))
    rows = dialog.split_editor.rows
    rows[0].cues.set_cues(['spoke'], emit=False)
    rows[1].cues.set_cues(['spoke'], emit=False)
    dialog._editor_changed()
    assert dialog.validation_banner.isVisibleTo(dialog)
    text = dialog.validation_banner.text_label.text()
    assert '线索重复' in text and '「spoke」' in text
    assert '「维奥莱特」' in text and '「薇奥莱特」' in text
    assert not dialog.save.isEnabled()
    rows[1].cues.set_cues(['arrived'], emit=False)
    dialog._editor_changed()
    assert not dialog.validation_banner.isVisibleTo(dialog)
    assert dialog.save.isEnabled()
    dialog._allow_close = True
    dialog.close()

    view = data.dialog_view(analysis_job)
    view['running'] = True
    running_dialog = ConceptDecisionDialog(view)
    assert running_dialog.running_banner.isVisibleTo(running_dialog)
    assert '任务正在翻译' in running_dialog.running_banner.text_label.text()
    assert '翻译进行时不能保存' in running_dialog.running_banner.text_label.text()
    _make_ready(running_dialog)
    assert not running_dialog.save.isEnabled()
    running_dialog.save_failed('任务仍在执行，请等待后台处理结束')
    assert running_dialog._running
    assert '任务仍在执行' in running_dialog.status.text()
    running_dialog._allow_close = True
    running_dialog.close()

    view = data.dialog_view(analysis_job)
    view['delivered'] = True
    delivered_dialog = ConceptDecisionDialog(view)
    assert delivered_dialog.delivered_banner.isVisibleTo(delivered_dialog)
    assert '已经交付过' in delivered_dialog.delivered_banner.text_label.text()
    assert '保存后，这本书要重新生成交付文件。' in (
        delivered_dialog.delivered_banner.text_label.text())
    _make_ready(delivered_dialog)
    assert delivered_dialog.save.isEnabled()
    delivered_dialog._allow_close = True
    delivered_dialog.close()


def test_unsaved_close_prompts_save_discard_and_cancel(app, analysis_job, monkeypatch):
    dialog = ConceptDecisionDialog(data.dialog_view(analysis_job))
    dialog.show()
    saved = []
    dialog.saveRequested.connect(lambda card, fields: saved.append(fields))
    _make_ready(dialog)
    assert dialog._dirty
    monkeypatch.setattr(concept_dialog._UnsavedDialog, 'ask',
                        staticmethod(lambda parent=None: 'cancel'))
    dialog.reject()
    assert dialog.isVisible() and not dialog._allow_close
    dialog.close()
    assert dialog.isVisible() and not dialog._allow_close
    monkeypatch.setattr(concept_dialog._UnsavedDialog, 'ask',
                        staticmethod(lambda parent=None: 'save'))
    dialog.reject()
    assert not dialog._allow_close and len(saved) == 1
    assert saved[0]['contextual_variants'][0]['context_cues'] == ['spoke']
    dialog._save_finished(data.dialog_view(analysis_job))
    assert dialog._allow_close and not dialog.isVisible()
    assert not dialog._dirty

    via_x = ConceptDecisionDialog(data.dialog_view(analysis_job))
    via_x.show()
    _make_ready(via_x)
    via_x.close()
    assert via_x.isVisible() and not via_x._allow_close
    via_x._save_finished(data.dialog_view(analysis_job))
    assert via_x._allow_close and not via_x.isVisible()

    other = ConceptDecisionDialog(data.dialog_view(analysis_job))
    other.show()
    _make_ready(other)
    monkeypatch.setattr(concept_dialog._UnsavedDialog, 'ask',
                        staticmethod(lambda parent=None: 'discard'))
    other.reject()
    assert not other.isVisible()

    clean = ConceptDecisionDialog(data.dialog_view(analysis_job))
    clean.show()
    monkeypatch.setattr(concept_dialog._UnsavedDialog, 'ask',
                        staticmethod(lambda parent=None: (_ for _ in ()).throw(
                            AssertionError('clean close must not ask'))))
    clean.reject()
    assert not clean.isVisible()


def _synthetic_long_rtl_view():
    long_name = '皇家海事与沿岸航行事务管理局港口分署'
    card = {
        'card_id': 'c-long', 'members': ['the Office'], 'member_keys': ['the office'],
        'options': [
            {'target': long_name, 'count': 9, 'segment_indexes': [0],
             'evidence': [{'segment_index': 0, 'source': 'The Office sent a letter.',
                           'target': f'{long_name}发出了一封信。'}]},
            {'target': 'بريد', 'count': 4, 'segment_indexes': [1],
             'evidence': [{'segment_index': 1, 'source': 'The Office posted it.',
                           'target': 'أرسل المكتب بريدًا.'}]},
        ],
        'affected_segments': [0, 1],
        'decision': {
            'contextual_variants': [
                {'target': long_name, 'context_cues': ['letter'],
                 'sense_label': '机构', 'rationale': '很长的理由说明', 'evidence_segments': [0]},
                {'target': 'بريد', 'context_cues': ['posted'],
                 'sense_label': '信件', 'rationale': '', 'evidence_segments': [1]},
            ],
            'keep_variants': True, 'preferred_target': '', 'exceptions': [],
            'note': '', 'status': 'confirmed',
        },
    }
    detail = {
        'kind': 'contextual', 'contextual': True, 'unified': False,
        'examples': [
            {'segment_index': 0, 'source': 'The Office sent a letter.',
             'target': f'{long_name}发出了一封信。', 'status': 'conforms',
             'status_label': '符合', 'reason_code': '', 'variant': long_name,
             'matched_targets': [], 'unregistered': False, 'cues': ['letter'],
             'blocked_reason': '', 'selectable': False, 'protected': []},
            {'segment_index': 1, 'source': 'The Office posted it.',
             'target': 'أرسل المكتب بريدًا.', 'status': 'conforms',
             'status_label': '符合', 'reason_code': '', 'variant': 'بريد',
             'matched_targets': [], 'unregistered': False, 'cues': ['posted'],
             'blocked_reason': '', 'selectable': False, 'protected': []},
        ],
        'summary': {'segment_count': 2, 'variant_count': 2,
                    'counts': {'conforms': 2, 'conflicts': 0, 'unclear': 0}},
        'analysis_examples': 2,
    }
    return {'cards': [card], 'details': [detail], 'running': False,
            'delivered': False}


def test_keyboard_accessibility_and_long_rtl_layout(app):
    dialog = ConceptDecisionDialog(_synthetic_long_rtl_view())
    dialog.resize(900, 700)
    dialog.show()
    app.processEvents()
    for button in (dialog.prev_button, dialog.next_button,
                   dialog.more_button, dialog.close_button):
        assert button.accessibleName().strip()
    for button in (dialog.prev_button, dialog.next_button, dialog.more_button,
                   dialog.close_button, dialog.save, dialog.preview,
                   dialog.analyze_button):
        assert button.focusPolicy() != Qt.FocusPolicy.NoFocus
    for button in (dialog.save, dialog.preview, dialog.analyze_button):
        assert button.text().strip() or button.accessibleName().strip()
    rows = dialog.split_editor.rows
    assert rows[0].target.toPlainText() == '皇家海事与沿岸航行事务管理局港口分署'
    assert rows[0].target.height() > 32
    assert rows[1].target.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert rows[0].remove_button.accessibleName()
    cue_remove = rows[0].cues.findChildren(type(rows[0].remove_button))
    assert cue_remove and all(bool(button.accessibleName()) for button in cue_remove)
    target_labels = [label for label in dialog.findChildren(QLabel)
                     if label.objectName() == 'conceptExampleTarget']
    assert target_labels
    assert any('dir="rtl"' in label.text() for label in target_labels)
    for scroll in dialog.findChildren(QScrollArea):
        assert scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        if scroll.isVisible():
            assert scroll.horizontalScrollBar().maximum() == 0
    assert dialog.exception_action.text() == '添加段落例外'
    assert dialog.split_action.text() == '拆为不同概念'
    assert dialog.refresh_action.text() == '刷新'
    assert dialog.more_button.menu() is not None
    cue_input = rows[0].cues.input
    QTest.keyClicks(cue_input, 'stamp')
    QTest.keyClick(cue_input, Qt.Key.Key_Return)
    assert 'stamp' in rows[0].cues.cues()
    unify_button = dialog.mode_switch.button('unify')
    unify_button.setFocus()
    QTest.keyClick(unify_button, Qt.Key.Key_Space)
    assert dialog._mode == 'unify'
    dialog._allow_close = True
    dialog.close()


def test_late_results_are_dropped_after_card_or_task_switch(app, analysis_job, monkeypatch):
    view = data.dialog_view(analysis_job)
    dialog = ConceptDecisionDialog(view)
    dialog.apply_analysis_result(_analysis_split_result(), card_id='another-card')
    assert dialog._suggestion is None and dialog.fields()['contextual_variants'][0][
        'context_cues'] == []
    dialog._allow_close = True
    dialog.close()

    class _Runner:
        def __init__(self):
            self.calls = []

        def submit(self, fn, *args, on_done=None, on_error=None, **kwargs):
            self.calls.append((on_done, on_error))

    class FakeWindow(QWidget):
        def __init__(self, job_id):
            super().__init__()
            self._current_job_id = job_id
            self.config = None
            self.runner = _Runner()
            self.refreshed = 0

        def refresh_workbench(self, force=False):
            self.refreshed += 1

        def _confirm(self, *args, **kwargs):
            return True

    from folith.qt import adapter
    window = FakeWindow('job-a')
    window._run_with_busy = lambda label, msg, fn, *args, on_done=None, for_job=None, **kw: on_done(fn(*args))
    monkeypatch.setattr(adapter, 'concept_workflow_view', lambda job_id: view)
    seen = {}
    monkeypatch.setattr(concept_dialog.ConceptDecisionDialog, 'deleteLater',
                        lambda self: None)

    def fake_exec(self):
        seen['dialog'] = self
        self.analyzeRequested.emit(self.card())
        return 0

    monkeypatch.setattr(concept_dialog.ConceptDecisionDialog, 'exec', fake_exec)
    concept_dialog.open_concept_workflow(window)
    dialog = seen['dialog']
    assert len(window.runner.calls) == 1
    on_done, on_error = window.runner.calls[0]
    window._current_job_id = 'job-b'
    on_done(_analysis_split_result())
    assert dialog._suggestion is None
    assert dialog.split_editor.rows[0].cues.cues() == []
    on_error('late failure', '')
    assert dialog._analysis_state == 'idle'
    dialog._allow_close = True
    dialog.close()

    created = []
    late_window = FakeWindow('job-c')
    stored = {}
    late_window._run_with_busy = lambda label, msg, fn, *args, on_done=None, for_job=None, **kw: stored.setdefault('done', on_done)
    monkeypatch.setattr(concept_dialog, 'ConceptDecisionDialog',
                        lambda *args, **kwargs: created.append(True))
    concept_dialog.open_concept_workflow(late_window)
    late_window._current_job_id = 'job-d'
    stored['done'](view)
    assert created == []

def test_split_save_from_dialog_and_switch_to_unified(app, analysis_job):
    dialog = ConceptDecisionDialog(data.dialog_view(analysis_job))
    _make_ready(dialog)
    pairs_before = copy.deepcopy(core.load_job_state(analysis_job)['pairs'])
    saved = data.save_decision(analysis_job, dialog.card(), dialog.fields())
    assert saved['details'][0]['kind'] == 'contextual'
    decision = core.load_job_state(analysis_job)['concept_decisions']['cards']
    entry = next(iter(decision.values()))
    assert [item['target'] for item in entry['contextual_variants']] == [
        '维奥莱特', '薇奥莱特']
    assert core.load_job_state(analysis_job)['pairs'] == pairs_before
    dialog.set_view(saved)
    assert dialog.preview.isEnabled() and not dialog._dirty
    dialog.mode_switch.set_value('unify')
    dialog._mode_changed('unify')
    dialog.unified_editor._pick_option('薇奥莱特')
    dialog._editor_changed()
    saved2 = data.save_decision(analysis_job, dialog.card(), dialog.fields())
    assert saved2['details'][0]['kind'] == 'unified'
    entry2 = next(iter(core.load_job_state(analysis_job)['concept_decisions'][
        'cards'].values()))
    assert entry2['preferred_target'] == '薇奥莱特'
    assert not entry2.get('contextual_variants')
    assert core.load_job_state(analysis_job)['pairs'] == pairs_before
    dialog.set_view(saved2)
    assert dialog.unified_editor.note.isEnabled()
    dialog._allow_close = True
    dialog.close()

def test_exception_and_split_menu_actions(app, analysis_job, monkeypatch):
    view = data.dialog_view(analysis_job)
    dialog = ConceptDecisionDialog(view)
    monkeypatch.setattr(concept_dialog._ExceptionsDialog, 'exec',
                        lambda self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(concept_dialog._ExceptionsDialog, 'exceptions',
                        lambda self: [{'scope': 'segment:0', 'target': '紫罗兰',
                                       'note': ''}])
    dialog.exception_action.trigger()
    assert dialog._dirty
    assert dialog.fields()['exceptions'] == [
        {'scope': 'segment:0', 'target': '紫罗兰', 'note': ''}]
    dialog._allow_close = True
    dialog.close()

    two = copy.deepcopy(view)
    two['cards'][0]['members'] = ['Violet', 'Violet’s']
    two['cards'][0]['affected_segments'] = [0, 1]
    split_dialog = ConceptDecisionDialog(two)
    assert split_dialog.split_action.isEnabled()
    monkeypatch.setattr(concept_dialog._SplitDialog, 'exec',
                        lambda self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(concept_dialog._SplitDialog, 'forms',
                        lambda self: ('Violet', 'Violet’s'))
    emitted = []
    split_dialog.splitRequested.connect(
        lambda card, a, b: emitted.append((card.get('card_id'), a, b)))
    split_dialog.split_action.trigger()
    assert emitted and emitted[0][0] == split_dialog.card().get('card_id')
    assert emitted[0][1:] == ('Violet', 'Violet’s')
    split_dialog._allow_close = True
    split_dialog.close()

