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
from folith import concept_cards as cc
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
    long_name = '皇家海事与沿岸航行事务管理局港口分署联络办公室与档案处'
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
    assert rows[0].target.toPlainText() == '皇家海事与沿岸航行事务管理局港口分署联络办公室与档案处'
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



def _short_post_view():
    card = {
        'card_id': 'concept-short', 'members': ['post'], 'member_keys': ['post'],
        'options': [
            {'target': '邮件', 'count': 14, 'segment_indexes': [0, 1],
             'evidence': [{'segment_index': 0, 'source': 'The morning post came late.',
                           'target': '早上邮件来得很晚。'}]},
            {'target': '岗位', 'count': 10, 'segment_indexes': [2],
             'evidence': [{'segment_index': 2, 'source': 'The keeper left his post.',
                           'target': '守塔人离开了岗位。'}]},
        ],
        'affected_segments': [0, 1, 2],
        'decision': {
            'contextual_variants': [
                {'target': '邮件', 'context_cues': ['morning'],
                 'sense_label': '信件', 'rationale': '送来的信', 'evidence_segments': [0]},
                {'target': '岗位', 'context_cues': ['keeper'],
                 'sense_label': '职守', 'rationale': '守着的位置', 'evidence_segments': [2]},
            ],
            'rejected_alternatives': [{'target': '哨所', 'reason': '太像军事用语'}],
            'keep_variants': True, 'preferred_target': '', 'exceptions': [],
            'note': '', 'status': 'confirmed',
        },
    }
    detail = {
        'kind': 'contextual', 'contextual': True, 'unified': False,
        'examples': [
            {'segment_index': 0, 'source': 'The morning post came late.',
             'target': '早上邮件来得很晚。', 'status': 'conforms',
             'status_label': '符合', 'reason_code': '', 'variant': '邮件',
             'matched_targets': ['邮件'], 'unregistered': False, 'cues': ['morning'],
             'blocked_reason': '', 'selectable': False, 'protected': []},
        ],
        'summary': {'segment_count': 3, 'variant_count': 2,
                    'counts': {'conforms': 1, 'conflicts': 0, 'unclear': 0}},
        'analysis_examples': 2,
    }
    return {'cards': [card], 'details': [detail], 'running': False,
            'delivered': False}


def _short_split_result():
    return {
        'ok': True, 'recommendation': 'split', 'reason': '两种语境。',
        'variants': [
            {'target': '邮件', 'context_cues': ['morning'], 'sense_label': '信件',
             'rationale': '送来的信', 'evidence_segments': [0]},
            {'target': '岗位', 'context_cues': ['keeper'], 'sense_label': '职守',
             'rationale': '守着的位置', 'evidence_segments': [2]},
        ],
        'rejected_alternatives': [{'target': '哨所', 'reason': '太像军事用语'}],
        'calls': 1, 'usage': {'calls': 1, 'total_tokens': 900},
    }


def test_inactive_rows_hide_editing_controls_but_keyboard_and_hover_reveal_them(app):
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QToolButton

    dialog = ConceptDecisionDialog(_short_post_view())
    dialog.show()
    app.processEvents()
    dialog.analyze_button.setFocus()
    app.processEvents()
    app.processEvents()
    rows = dialog.split_editor.rows

    def cue_labels(row):
        return [label for label in row.cues.findChildren(QLabel)
                if label.objectName() == 'conceptCueLabel']

    def cue_removes(row):
        return [button for button in row.cues.findChildren(QToolButton)
                if button.objectName() == 'conceptCueRemove']

    for row in rows:
        assert cue_labels(row)
        assert all(label.isVisibleTo(row) for label in cue_labels(row))
        assert not row.cues.input.isVisibleTo(row)
        assert not row.cues.add_button.isVisibleTo(row)
        assert not row.remove_button.isVisibleTo(row)
        assert cue_removes(row)
        assert all(not button.isVisibleTo(row) for button in cue_removes(row))

    # Every row can be reached and edited from the keyboard (including via Tab).
    rows[0].target.setFocus()
    app.processEvents()
    visited = {0}
    for _ in range(60):
        focus = QApplication.focusWidget()
        if focus is None:
            break
        QTest.keyClick(focus, Qt.Key.Key_Tab)
        app.processEvents()
        focus = QApplication.focusWidget()
        for index, row in enumerate(rows):
            if focus is row.target:
                visited.add(index)
        if visited == set(range(len(rows))):
            break
    assert visited == set(range(len(rows)))
    for row in rows:
        row.target.setFocus()
        app.processEvents()
        assert row.property('active') == 'true'
        assert row.cues.input.isVisibleTo(row)
        assert row.cues.add_button.isVisibleTo(row)
        assert row.remove_button.isVisibleTo(row)
        assert all(button.isVisibleTo(row) for button in cue_removes(row))
    dialog.analyze_button.setFocus()
    app.processEvents()
    app.processEvents()
    assert rows[0].property('active') != 'true'
    assert not rows[0].remove_button.isVisibleTo(rows[0])

    # Hover reveals the controls on that row only.
    QApplication.sendEvent(rows[1], QEvent(QEvent.Type.Enter))
    app.processEvents()
    assert rows[1].property('active') == 'true'
    assert rows[1].cues.input.isVisibleTo(rows[1])
    assert not rows[0].cues.input.isVisibleTo(rows[0])
    QApplication.sendEvent(rows[1], QEvent(QEvent.Type.Leave))
    app.processEvents()
    app.processEvents()
    assert rows[1].property('active') != 'true'
    assert not rows[1].cues.input.isVisibleTo(rows[1])
    dialog._allow_close = True
    dialog.close()


def test_suggestion_badge_follows_target_and_editing_padding_is_even(app):
    dialog = ConceptDecisionDialog(_short_post_view())
    dialog.show()
    app.processEvents()
    dialog.apply_analysis_result(_short_split_result())
    app.processEvents()
    row = dialog.split_editor.rows[0]
    row.set_active(True)
    app.processEvents()
    assert not row.badge.isHidden()
    target = row.target
    cell = row.target_cell
    metrics = target.fontMetrics()
    text_width = metrics.horizontalAdvance(target.toPlainText())
    left = target.mapTo(cell, target.rect().topLeft()).x()
    margin = int(target.document().documentMargin())
    expected_x = left + margin + text_width + 4
    assert abs(row.badge.x() - expected_x) <= 10
    assert row.badge.x() + row.badge.width() < cell.width() - 30
    line_top = target.mapTo(cell, target.rect().topLeft()).y() + margin
    line_center = line_top + metrics.lineSpacing() / 2
    badge_center = row.badge.y() + row.badge.height() / 2
    assert abs(badge_center - line_center) <= 3.5

    margins = cell.layout().contentsMargins()
    assert margins.left() == margins.right() and margins.left() >= 6
    assert margins.top() == margins.bottom()
    for widget, parent in ((row.target, row.target_cell),
                           (row.sense, row.sense_cell),
                           (row.rationale, row.rationale_cell)):
        centre = widget.mapTo(parent, widget.rect().center()).y()
        assert abs(centre - parent.rect().center().y()) <= 2
        assert widget.document().documentMargin() >= 4
    dialog._allow_close = True
    dialog.close()


def test_rejected_alternatives_and_add_variant_share_one_wrapping_line(app):
    from folith.qt.flow_layout import FlowRow

    dialog = ConceptDecisionDialog(_short_post_view())
    dialog.show()
    app.processEvents()
    editor = dialog.split_editor
    rejected = editor.rejected
    assert isinstance(rejected.layout(), FlowRow)
    assert len(rejected.rows) == 1
    item = rejected.rows[0]
    assert item.target.font().strikeOut()
    assert item.target.text() == '哨所'
    assert item.reason.text() == '太像军事用语'
    widgets = (editor.add_button, rejected.title, item.target, item.reason,
               item.remove_button)
    centres = [widget.mapTo(editor, widget.rect().center()).y()
               for widget in widgets]
    assert max(centres) - min(centres) <= 4
    gap = (item.remove_button.mapTo(item, item.remove_button.rect().topLeft()).x()
           - item.reason.mapTo(item, item.reason.rect().topRight()).x())
    assert 0 <= gap <= 14
    rejected.add_item({'target': '码头', 'reason': '不是同一个词'})
    app.processEvents()
    assert len(rejected.rows) == 2
    assert rejected.rows[1].isVisibleTo(editor)
    dialog._allow_close = True
    dialog.close()


def _first_line_center_in(dialog, row):
    from PySide6.QtCore import QPoint
    target = row.target
    cursor = target.textCursor()
    cursor.setPosition(0)
    rect = target.cursorRect(cursor)
    origin = target.viewport().mapTo(dialog, QPoint(0, 0))
    return origin.y() + rect.top() + rect.height() / 2.0


def _badge_center_in(dialog, row):
    point = row.badge.mapTo(dialog, row.badge.rect().center())
    return point.y()


def test_badge_aligns_with_first_target_line_in_both_states_and_does_not_jump(app):
    dialog = ConceptDecisionDialog(_short_post_view())
    dialog.show()
    app.processEvents()
    dialog.apply_analysis_result(_short_split_result())
    app.processEvents()
    app.processEvents()
    dialog.analyze_button.setFocus()
    app.processEvents()
    app.processEvents()
    rows = dialog.split_editor.rows
    for row in rows:
        assert row.property('active') != 'true'
        assert not row.badge.isHidden()
        assert abs(_badge_center_in(dialog, row)
                   - _first_line_center_in(dialog, row)) <= 2.0

    row = rows[0]
    before_line = _first_line_center_in(dialog, row)
    before_badge = _badge_center_in(dialog, row)
    before_height = row.height()
    row.set_active(True)
    app.processEvents()
    app.processEvents()
    assert abs(_badge_center_in(dialog, row)
               - _first_line_center_in(dialog, row)) <= 2.0
    assert abs(_first_line_center_in(dialog, row) - before_line) <= 1.0
    assert abs(_badge_center_in(dialog, row) - before_badge) <= 1.0
    assert row.height() == before_height
    row.set_active(False)
    app.processEvents()
    app.processEvents()
    assert abs(_badge_center_in(dialog, row)
               - _first_line_center_in(dialog, row)) <= 2.0
    assert abs(_first_line_center_in(dialog, row) - before_line) <= 1.0
    assert abs(_badge_center_in(dialog, row) - before_badge) <= 1.0
    assert row.height() == before_height
    dialog._allow_close = True
    dialog.close()


def _long_office_view():
    long_name = '海关与税务总署驻港联络办事处暨沿岸货运查验中心'
    card = {
        'card_id': 'concept-long-office', 'members': ['the Office'],
        'member_keys': ['the office'],
        'options': [
            {'target': long_name, 'count': 5, 'segment_indexes': [0],
             'evidence': [{'segment_index': 0, 'source': 'The Office sent a man.',
                           'target': f'{long_name}派了一个人。'}]},
            {'target': '办公室', 'count': 4, 'segment_indexes': [1],
             'evidence': [{'segment_index': 1, 'source': 'The Office was quiet.',
                           'target': '办公室里很安静。'}]},
        ],
        'affected_segments': [0, 1],
        'decision': {
            'contextual_variants': [
                {'target': long_name, 'context_cues': ['sent'],
                 'sense_label': '机构', 'rationale': '政府部门',
                 'evidence_segments': [0]},
                {'target': '办公室', 'context_cues': ['quiet'],
                 'sense_label': '房间', 'rationale': '', 'evidence_segments': [1]},
            ],
            'rejected_alternatives': [],
            'keep_variants': True, 'preferred_target': '', 'exceptions': [],
            'note': '', 'status': 'confirmed',
        },
    }
    detail = {
        'kind': 'contextual', 'contextual': True, 'unified': False,
        'examples': [
            {'segment_index': 0, 'source': 'The Office sent a man.',
             'target': f'{long_name}派了一个人。', 'status': 'conforms',
             'status_label': '符合', 'reason_code': '', 'variant': long_name,
             'matched_targets': [], 'unregistered': False, 'cues': ['sent'],
             'blocked_reason': '', 'selectable': False, 'protected': []},
        ],
        'summary': {'segment_count': 2, 'variant_count': 2,
                    'counts': {'conforms': 1, 'conflicts': 0, 'unclear': 0}},
        'analysis_examples': 2,
    }
    return {'cards': [card], 'details': [detail], 'running': False,
            'delivered': False}


def test_long_wrapped_target_shows_full_second_line_inactive_and_active(app):
    dialog = ConceptDecisionDialog(_long_office_view())
    dialog.resize(1080, 760)
    dialog.show()
    app.processEvents()
    app.processEvents()
    row = dialog.split_editor.rows[0]
    target = row.target
    assert target.toPlainText() == '海关与税务总署驻港联络办事处暨沿岸货运查验中心'

    def assert_complete(label):
        document = target.document()
        layout = document.firstBlock().layout()
        margin = document.documentMargin()
        assert layout.lineCount() >= 2, label
        needed = layout.boundingRect().height() + 2 * margin
        assert target.height() >= needed - 0.5, label
        last = layout.lineAt(layout.lineCount() - 1).rect()
        assert margin + last.bottom() <= target.viewport().height() + 0.5, label
        assert target.height() <= row.target_cell.height(), label

    assert_complete('inactive')
    row.target.setFocus()
    app.processEvents()
    app.processEvents()
    assert row.property('active') == 'true'
    assert_complete('active')
    dialog._allow_close = True
    dialog.close()


def _field_text_left_in(dialog, field):
    from PySide6.QtCore import QPoint
    cursor = field.textCursor()
    cursor.setPosition(0)
    rect = field.cursorRect(cursor)
    origin = field.viewport().mapTo(dialog, QPoint(0, 0))
    if field.layoutDirection() == Qt.LayoutDirection.RightToLeft:
        cursor.movePosition(cursor.MoveOperation.End)
        rect = field.cursorRect(cursor)
    return origin.x() + rect.x()


def _header_text_left_in(dialog, text):
    from PySide6.QtCore import QPoint
    header = next(label for label in dialog.findChildren(QLabel)
                  if label.objectName() == 'conceptColumnLabel'
                  and label.text() == text)
    return header.mapTo(dialog, QPoint(header.contentsRect().left(), 0)).x()


def test_arabic_target_aligns_left_with_header_while_examples_stay_rtl(app):
    dialog = ConceptDecisionDialog(_synthetic_long_rtl_view())
    dialog.resize(1080, 760)
    dialog.show()
    app.processEvents()
    app.processEvents()
    row = dialog.split_editor.rows[1]
    target = row.target
    assert target.toPlainText() == 'بريد'
    assert target.layoutDirection() == Qt.LayoutDirection.RightToLeft
    option = target.document().defaultTextOption()
    assert option.textDirection() == Qt.LayoutDirection.RightToLeft
    assert option.alignment() == Qt.AlignmentFlag.AlignLeft
    header_left = _header_text_left_in(dialog, '译名')
    assert abs(_field_text_left_in(dialog, target) - header_left) <= 2.0
    row.target.setFocus()
    app.processEvents()
    app.processEvents()
    assert abs(_field_text_left_in(dialog, target) - header_left) <= 2.0
    target_labels = [label for label in dialog.findChildren(QLabel)
                     if label.objectName() == 'conceptExampleTarget']
    arabic = [label for label in target_labels if 'بريد' in label.text()
              or 'المكتب' in label.text()]
    assert arabic
    assert all('dir="rtl"' in label.text() and 'align="right"' in label.text()
               for label in arabic)
    dialog._allow_close = True
    dialog.close()


def _unified_short_view():
    view = _short_post_view()
    card = view['cards'][0]
    card['decision'] = {
        'preferred_target': '邮件', 'keep_variants': False,
        'exceptions': [], 'note': '', 'status': 'confirmed',
    }
    detail = view['details'][0]
    detail['kind'] = 'unified'
    detail['contextual'] = False
    detail['unified'] = True
    return view


def test_initial_focus_goes_to_first_target_or_analyze_not_overflow(app):
    dialog = ConceptDecisionDialog(_short_post_view())
    dialog.show()
    app.processEvents()
    app.processEvents()
    assert QApplication.focusWidget() is dialog.split_editor.rows[0].target
    assert QApplication.focusWidget() is not dialog.more_button
    dialog._allow_close = True
    dialog.close()

    unified = ConceptDecisionDialog(_unified_short_view())
    unified.show()
    app.processEvents()
    app.processEvents()
    assert QApplication.focusWidget() is unified.analyze_button
    assert QApplication.focusWidget() is not unified.more_button
    unified._allow_close = True
    unified.close()


def test_sense_and_rationale_text_align_with_headers_in_both_states(app):
    dialog = ConceptDecisionDialog(_short_post_view())
    dialog.show()
    app.processEvents()
    app.processEvents()
    headers = {
        '含义': _header_text_left_in(dialog, '含义'),
        '理由': _header_text_left_in(dialog, '理由'),
    }
    row = dialog.split_editor.rows[0]
    for label, field in (('含义', row.sense), ('理由', row.rationale)):
        left = _field_text_left_in(dialog, field)
        assert abs(left - headers[label]) <= 2.0, (label, left, headers[label])
    before = {label: _field_text_left_in(dialog, field)
              for label, field in (('含义', row.sense), ('理由', row.rationale))}
    before_height = row.height()
    row.set_active(True)
    app.processEvents()
    app.processEvents()
    assert row.height() == before_height
    for label, field in (('含义', row.sense), ('理由', row.rationale)):
        left = _field_text_left_in(dialog, field)
        assert abs(left - headers[label]) <= 2.0, (label, left, headers[label])
        assert abs(left - before[label]) <= 1.0
    row.set_active(False)
    app.processEvents()
    app.processEvents()
    for label, field in (('含义', row.sense), ('理由', row.rationale)):
        left = _field_text_left_in(dialog, field)
        assert abs(left - headers[label]) <= 2.0, (label, left, headers[label])
        assert abs(left - before[label]) <= 1.0
    dialog._allow_close = True
    dialog.close()


def _multi_card_job(tmp_path, monkeypatch):
    monkeypatch.setattr(core, 'OUTPUT_DIR', tmp_path)
    monkeypatch.setenv('FOLITH_OUTPUT_DIR', str(tmp_path))
    registry = EntityRegistry()
    pairs = [
        {'source': 'Alpha spoke.', 'target': '甲说了。', 'target_provenance': 'generated'},
        {'source': 'Alpha ran.', 'target': '乙跑了。', 'target_provenance': 'generated'},
        {'source': 'Beta spoke.', 'target': '丙说了。', 'target_provenance': 'generated'},
        {'source': 'Beta ran.', 'target': '丁跑了。', 'target_provenance': 'generated'},
    ]
    for index, (concept, target) in enumerate((
            ('Alpha', '甲'), ('Alpha', '乙'), ('Beta', '丙'), ('Beta', '丁'))):
        registry.observe(concept, target, segment_id=index)
    state = core.new_job_state('multi.txt')
    state.update(p1_done=True, p2_done=True, pairs=pairs,
                 paras=[pair['source'] for pair in pairs],
                 entity_registry=registry.to_list())
    core.assign_missing_segment_uids(state, job_id='multi-cards')
    core.save_job_state('multi-cards', state)
    return 'multi-cards'


def test_open_and_save_compute_only_one_card_detail(tmp_path, monkeypatch):
    from folith import concept_cards as cc
    from folith.application import workspace

    job = _multi_card_job(tmp_path, monkeypatch)
    original = data._card_detail
    calls = []
    builds = []
    original_build = cc.build_concept_cards

    def counting(state, card):
        calls.append(str(card.get('card_id') or ''))
        return original(state, card)

    def counting_build(*args, **kwargs):
        builds.append(1)
        return original_build(*args, **kwargs)

    monkeypatch.setattr(data, '_card_detail', counting)
    monkeypatch.setattr(cc, 'build_concept_cards', counting_build)
    view = data.dialog_view(job)
    assert len(view['cards']) >= 2
    assert len(calls) == 1
    assert len(builds) == 1
    assert sum(1 for detail in view['details'] if detail) == 1
    assert view['detail_card_id'] == view['cards'][0]['card_id']
    dialog = ConceptDecisionDialog(view)
    assert len(calls) == 1 and len(builds) == 1
    dialog._allow_close = True
    dialog.close()

    monkeypatch.setattr(
        workspace, 'save_concept_decision',
        lambda *args, **kwargs: {'cards': view['cards']})
    saved = data.save_decision(job, view['cards'][1], {})
    assert len(calls) == 2
    assert len(builds) == 1
    assert saved['detail_card_id'] == view['cards'][1]['card_id']
    assert sum(1 for detail in saved['details'] if detail) == 1
    assert calls[-1] == view['cards'][1]['card_id']
    detail = data.card_detail(job, view['cards'][1]['card_id'],
                              view['cards'][1])
    assert len(calls) == 3
    assert len(builds) == 1
    assert detail['card_id'] == view['cards'][1]['card_id']


def _three_card_view():
    base = _short_post_view()
    cards = []
    details = []
    for index in range(3):
        card = copy.deepcopy(base['cards'][0])
        card['card_id'] = f'concept-multi-{index}'
        detail = copy.deepcopy(base['details'][0])
        detail['card_id'] = card['card_id']
        cards.append(card)
        details.append(detail)
    return {
        'cards': cards,
        'details': [details[0], None, None],
        'detail_card_id': cards[0]['card_id'],
        'running': False, 'delivered': False,
    }, details


def test_flipping_cards_loads_detail_in_background_caches_and_drops_late(app):
    view, details = _three_card_view()
    dialog = ConceptDecisionDialog(view)
    requests = []
    dialog.detailRequested.connect(
        lambda card_id, token: requests.append((card_id, token)))
    dialog.show()
    app.processEvents()
    app.processEvents()
    assert dialog._card_id() == 'concept-multi-0'
    assert dialog.detail()['card_id'] == 'concept-multi-0'
    assert requests == []

    def loading_labels():
        return [label for label in dialog.findChildren(QLabel)
                if label.objectName() == 'conceptLoadingHint'
                and label.isVisibleTo(dialog)]

    dialog.next_button.click()
    app.processEvents()
    app.processEvents()
    assert dialog._card_id() == 'concept-multi-1'
    assert not dialog._busy
    assert len(requests) == 1 and requests[-1][0] == 'concept-multi-1'
    assert not dialog.detail()
    assert loading_labels() and loading_labels()[0].text() == '正在读取…'

    # Move on before card 1's detail arrives; its late result must be dropped.
    dialog.next_button.click()
    app.processEvents()
    app.processEvents()
    assert dialog._card_id() == 'concept-multi-2'
    assert len(requests) == 2 and requests[-1][0] == 'concept-multi-2'
    first_id, first_token = requests[0]
    dialog.receive_card_detail(copy.deepcopy(details[1]), first_id, first_token)
    app.processEvents()
    assert dialog._card_id() == 'concept-multi-2'
    assert not dialog.detail()
    assert loading_labels()
    second_id, second_token = requests[1]
    dialog.receive_card_detail(copy.deepcopy(details[2]), second_id, second_token + 99)
    assert not dialog.detail()
    dialog.receive_card_detail(copy.deepcopy(details[2]), second_id, second_token)
    app.processEvents()
    assert dialog.detail()['card_id'] == 'concept-multi-2'
    assert not loading_labels()

    # Going back fetches the dropped card again, then cached cards reuse data.
    dialog.prev_button.click()
    app.processEvents()
    app.processEvents()
    assert len(requests) == 3 and requests[-1][0] == 'concept-multi-1'
    third_id, third_token = requests[-1]
    dialog.receive_card_detail(copy.deepcopy(details[1]), third_id, third_token)
    app.processEvents()
    assert dialog.detail()['card_id'] == 'concept-multi-1'
    dialog.prev_button.click()
    app.processEvents()
    app.processEvents()
    assert len(requests) == 3
    assert dialog.detail()['card_id'] == 'concept-multi-0'
    dialog.next_button.click()
    app.processEvents()
    app.processEvents()
    assert len(requests) == 3
    assert dialog.detail()['card_id'] == 'concept-multi-1'
    dialog._allow_close = True
    dialog.close()


def _arabic_row_view():
    card = {
        'card_id': 'concept-rtl-height', 'members': ['post'],
        'member_keys': ['post'],
        'options': [
            {'target': 'بريد', 'count': 14, 'segment_indexes': [0],
             'evidence': [{'segment_index': 0, 'source': 'The morning post came.',
                           'target': 'وصل البريد صباحًا.'}]},
            {'target': 'منصب', 'count': 10, 'segment_indexes': [1],
             'evidence': [{'segment_index': 1, 'source': 'The keeper left his post.',
                           'target': 'ترك الحارس منصبه.'}]},
        ],
        'affected_segments': [0, 1],
        'decision': {
            'contextual_variants': [
                {'target': 'بريد', 'context_cues': ['morning', 'letters'],
                 'sense_label': '信件', 'rationale': '', 'evidence_segments': [0]},
                {'target': 'منصب', 'context_cues': ['keeper'],
                 'sense_label': '职守', 'rationale': '', 'evidence_segments': [1]},
            ],
            'rejected_alternatives': [], 'keep_variants': True,
            'preferred_target': '', 'exceptions': [], 'note': '',
            'status': 'confirmed',
        },
    }
    detail = {
        'card_id': card['card_id'],
        'kind': 'contextual', 'contextual': True, 'unified': False,
        'examples': [
            {'segment_index': 0, 'source': 'The morning post came.',
             'target': 'وصل البريد صباحًا.', 'status': 'conforms',
             'status_label': '符合', 'reason_code': '', 'variant': 'بريد',
             'matched_targets': ['بريد'], 'unregistered': False,
             'cues': ['morning'], 'blocked_reason': '', 'selectable': False,
             'protected': []},
        ],
        'summary': {'segment_count': 2, 'variant_count': 2,
                    'counts': {'conforms': 1, 'conflicts': 0, 'unclear': 0}},
        'analysis_examples': 2,
    }
    return {'cards': [card], 'details': [detail],
            'detail_card_id': card['card_id'], 'running': False,
            'delivered': False}


def test_rtl_row_height_returns_to_content_height_after_editing(app):
    dialog = ConceptDecisionDialog(_arabic_row_view())
    dialog.resize(1080, 760)
    dialog.show()
    app.processEvents()
    app.processEvents()
    dialog.analyze_button.setFocus()
    app.processEvents()
    app.processEvents()
    rows = dialog.split_editor.rows
    baseline = rows[0].height()
    assert baseline == rows[1].height()
    assert baseline == max(rows[0].minimumHeight(), rows[0].sizeHint().height())

    rows[0].target.setFocus()
    app.processEvents()
    app.processEvents()
    assert rows[0].property('active') == 'true'
    assert rows[0].height() >= baseline
    dialog.analyze_button.setFocus()
    app.processEvents()
    app.processEvents()
    assert rows[0].property('active') != 'true'
    assert rows[0].height() == baseline
    assert rows[0].height() == rows[1].height()
    dialog._allow_close = True
    dialog.close()


def test_analysis_focus_lands_on_first_target_or_returns_to_analyze(app, analysis_job):
    dialog = ConceptDecisionDialog(data.dialog_view(analysis_job))
    dialog.show()
    app.processEvents()
    app.processEvents()
    dialog.analyze_button.setFocus()
    app.processEvents()
    dialog.analyze_button.click()
    app.processEvents()
    assert dialog._analyzing
    assert not dialog.analyze_button.isEnabled()
    assert QApplication.focusWidget() is not dialog.more_button
    dialog.apply_analysis_result(_analysis_split_result())
    app.processEvents()
    assert QApplication.focusWidget() is dialog.split_editor.rows[0].target
    dialog._allow_close = True
    dialog.close()

    failed = ConceptDecisionDialog(data.dialog_view(analysis_job))
    failed.show()
    app.processEvents()
    app.processEvents()
    failed.analyze_button.setFocus()
    app.processEvents()
    failed.analyze_button.click()
    app.processEvents()
    failed.apply_analysis_result({
        'ok': False, 'error': '连接超时', 'variants': [], 'calls': 1,
        'usage': {'calls': 1, 'total_tokens': 1310}})
    app.processEvents()
    assert QApplication.focusWidget() is failed.analyze_button
    assert QApplication.focusWidget() is not failed.more_button
    failed._allow_close = True
    failed.close()

def test_flipping_cards_does_not_rebuild_cards(app, tmp_path, monkeypatch):
    from folith import concept_cards as cc

    job = _multi_card_job(tmp_path, monkeypatch)
    builds = []
    original_build = cc.build_concept_cards

    def counting_build(*args, **kwargs):
        builds.append(1)
        return original_build(*args, **kwargs)

    monkeypatch.setattr(cc, 'build_concept_cards', counting_build)
    view = data.dialog_view(job)
    assert len(view['cards']) >= 2
    assert len(builds) == 1
    dialog = ConceptDecisionDialog(view)
    requests = []

    def handler(card_id, token):
        requests.append(card_id)
        card = dialog._card_for_id(card_id)
        detail = data.card_detail(job, card_id, card)
        dialog.receive_card_detail(detail, card_id, token)

    dialog.detailRequested.connect(handler)
    dialog.show()
    app.processEvents()
    app.processEvents()
    next_card = view['cards'][1]['card_id']
    first_card = view['cards'][0]['card_id']
    for _ in range(4):
        dialog.next_button.click()
        app.processEvents()
        app.processEvents()
        assert dialog.detail().get('card_id') == next_card
        dialog.prev_button.click()
        app.processEvents()
        app.processEvents()
        assert dialog.detail().get('card_id') == first_card
    assert len(builds) == 1
    assert requests == [next_card]
    dialog._allow_close = True
    dialog.close()


def test_detail_rejects_changed_card_or_task_and_asks_to_reopen(app, tmp_path, monkeypatch):
    job = _multi_card_job(tmp_path, monkeypatch)
    view = data.dialog_view(job)
    card = copy.deepcopy(view['cards'][1])
    dialog = ConceptDecisionDialog(view)
    dialog.show()
    app.processEvents()
    app.processEvents()

    def failing_handler(card_id, token):
        try:
            detail = data.card_detail(
                job, card_id, dialog._card_for_id(card_id))
        except ValueError as exc:
            dialog.receive_card_detail(
                {'card_id': card_id, 'error': str(exc)}, card_id, token)
        else:
            dialog.receive_card_detail(detail, card_id, token)

    dialog.detailRequested.connect(failing_handler)
    core.mutate_job_state(job, lambda state: cc.record_concept_decision(
        state.setdefault('concept_decisions', {}), card=copy.deepcopy(card),
        preferred_target='丙'))
    dialog.next_button.click()
    app.processEvents()
    app.processEvents()
    assert dialog._card_id() == card['card_id']
    assert not dialog.detail()
    assert '重新打开' in dialog.status.text()
    errors = [label for label in dialog.findChildren(QLabel)
              if label.objectName() == 'conceptLoadingHint'
              and label.isVisibleTo(dialog)]
    assert errors and '重新打开' in errors[0].text()
    with pytest.raises(ValueError, match='重新打开'):
        data.card_detail(job, card['card_id'], card)
    fresh = data.dialog_view(job)
    stale_card = copy.deepcopy(fresh['cards'][1])
    stale_card['decision'] = {
        'preferred_target': '丙', 'keep_variants': False,
        'exceptions': [], 'note': '', 'status': 'confirmed',
    }
    with pytest.raises(ValueError, match='重新打开'):
        data.card_detail(job, stale_card['card_id'], stale_card)
    detail = data.card_detail(job, fresh['cards'][1]['card_id'],
                              fresh['cards'][1])
    assert detail['card_id'] == fresh['cards'][1]['card_id']
    dialog._allow_close = True
    dialog.close()


def test_detail_still_loads_after_an_unrelated_save(tmp_path, monkeypatch):
    """Analysis usage records and a running translation also save the task."""
    job = _multi_card_job(tmp_path, monkeypatch)
    view = data.dialog_view(job)
    card = view['cards'][1]

    def translate(state):
        state['pairs'][2]['target'] = '丙又说了。'

    core.mutate_job_state(job, translate)
    detail = data.card_detail(job, card['card_id'], card)
    assert '丙又说了。' in [row['target'] for row in detail['examples']]
