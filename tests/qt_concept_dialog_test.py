"""Real Qt selection and the window → engine → reopen workflow."""
import copy
import os
import sys
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest
from PySide6.QtWidgets import QApplication, QDialog

from folith.application import concept_dialog_data as data
from folith.engine import concept_workflow as engine
from folith.qt.concept_dialog import ConceptDecisionDialog
from concept_workflow_test import concept_job, save  # noqa: F401


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_preview_selection_dirty_fields_and_protection(app, concept_job):  # noqa: F811
    card = save(concept_job)
    dialog = ConceptDecisionDialog(data.dialog_view(concept_job))
    snapshot = engine.preview(concept_job, card)
    dialog.set_preview(snapshot)
    assert dialog.selected() == [0, 1]
    assert [entry['checkbox'] is not None for entry in dialog._all_rows] == [
        True, True, False, False]
    for entry in dialog._all_rows:
        if entry['checkbox'] is not None:
            entry['checkbox'].setChecked(False)
    assert not dialog.apply.isEnabled()
    dialog._all_rows[0]['checkbox'].setChecked(True)
    calls = []
    dialog.applyRequested.connect(
        lambda preview, selected: calls.append((preview, selected)))
    dialog.apply.click()
    assert calls and calls[0][1] == [0]
    dialog._back_to_main()
    dialog.unified_editor._pick_option('维奥莱特')
    assert dialog._dirty and dialog._snapshot is None
    assert not dialog.preview.isEnabled() and not dialog.apply.isEnabled()
    dialog._allow_close = True
    dialog.close()


def test_busy_dialog_rejects_close_and_apply(app, concept_job):  # noqa: F811
    card = save(concept_job)
    dialog = ConceptDecisionDialog(data.dialog_view(concept_job))
    dialog.set_preview(engine.preview(concept_job, card))
    dialog.set_busy(True)
    dialog.reject()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert not dialog.apply.isEnabled()
    dialog.set_busy(False)
    dialog._allow_close = True
    dialog.close()


from qt_window_migration_test import client, qt_app, _open, _pump  # noqa: E402,F401


def test_review_button_drives_save_preview_select_apply_and_reopen(client, monkeypatch):
    from folith.entity_registry import EntityRegistry
    from folith.qt import concept_dialog

    core = client['core']
    job = 'wmconcept0000001'
    registry = EntityRegistry()
    pairs = []
    for index, target in enumerate(['维奥莱特', '维奥莱特', '薇奥莱特', '维奥莱特']):
        registry.observe('Violet', target, segment_id=index)
        pairs.append({'source': f'Violet spoke {index}.', 'target': f'{target}说了{index}。',
                      'target_provenance': 'generated'})
    pairs[3]['human_edited'] = True
    state = core.new_job_state('concept.txt')
    state.update(p1_done=True, p2_done=True, pairs=pairs,
                 paras=[p['source'] for p in pairs], entity_registry=registry.to_list())
    core.assign_missing_segment_uids(state, job_id=job)
    core.save_job_state(job, state)
    before = copy.deepcopy(core.load_job_state(job)['pairs'])
    window = _open(client, job)
    done = []

    def drive(dialog):
        dialog.show()
        dialog.mode_switch.set_value('unify')
        dialog._mode_changed('unify')
        dialog.unified_editor._pick_option('薇奥莱特')
        assert dialog._dirty and dialog.save.isEnabled()
        dialog.save.click()
        assert _pump(client['app'], 15, lambda: not dialog._busy)
        assert dialog.card()['decision']['preferred_target'] == '薇奥莱特'
        assert core.load_job_state(job)['pairs'] == before
        dialog.preview.click()
        assert _pump(client['app'], 15, lambda: bool(dialog._snapshot))
        by_index = {entry['index']: entry for entry in dialog._all_rows}
        assert by_index[1]['checkbox'] is not None
        by_index[1]['checkbox'].setChecked(False)
        assert dialog.selected() == [0]
        dialog.apply.click()
        assert _pump(client['app'], 15,
                     lambda: not dialog._busy
                     and dialog.stack.currentWidget() is dialog.main_page)
        assert '1' in dialog.status.text()
        reopened = core.load_job_state(job)
        assert reopened['pairs'][0]['target'] == '薇奥莱特说了0。'
        for index in (1, 2, 3):
            assert reopened['pairs'][index] == before[index]
        assert reopened['concept_decisions']['cards']
        assert not dialog.apply.isEnabled()
        done.append(True)
        dialog._allow_close = True
        dialog.hide()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(concept_dialog.ConceptDecisionDialog, 'exec', drive)
    window.workbench.review_panel.concept_action.trigger()
    assert _pump(client['app'], 25, lambda: bool(done))
