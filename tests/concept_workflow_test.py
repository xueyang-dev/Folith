"""The desktop's preview is permission for exactly the selected old edits."""
import copy

import pytest

import core
from folith import concept_cards as cc
from folith.engine import concept_workflow as workflow
from folith.entity_registry import EntityRegistry


@pytest.fixture
def concept_job(tmp_path, monkeypatch):
    monkeypatch.setattr(core, 'OUTPUT_DIR', tmp_path)
    monkeypatch.setenv('FOLITH_OUTPUT_DIR', str(tmp_path))
    monkeypatch.setattr(core, 'call_llm', lambda *a, **k: pytest.fail('No model calls'))
    registry = EntityRegistry()
    pairs = []
    for index, target in enumerate(['维奥莱特', '维奥莱特', '薇奥莱特', '维奥莱特']):
        pairs.append({'source': f'Violet spoke {index}.', 'target': f'{target}说了{index}。',
                      'target_provenance': 'generated'})
        registry.observe('Violet', target, segment_id=index)
    pairs[3].update(human_edited=True, target_provenance='human_edit')
    state = core.new_job_state('concept.txt')
    state.update(p1_done=True, p2_done=True, pairs=pairs,
                 paras=[p['source'] for p in pairs], entity_registry=registry.to_list())
    core.assign_missing_segment_uids(state, job_id='concept-ui')
    core.save_job_state('concept-ui', state)
    return 'concept-ui'


def save(job, **extra):
    card = workflow.view(job)['cards'][0]
    workflow.save_decision(job, card, {'preferred_target': '薇奥莱特', **extra})
    return workflow.view(job)['cards'][0]


def test_save_is_not_adoption_and_read_paths_are_read_only(concept_job):
    before = core.load_job_state(concept_job)
    card = save(concept_job, exceptions=[{'scope': 'segment:1', 'target': '紫罗兰'}])
    after = core.load_job_state(concept_job)
    assert after['pairs'] == before['pairs']
    assert not after.get('translation_candidates')
    assert cc.decision_for_form(after['concept_decisions'], 'Violet')['preferred_target'] == '薇奥莱特'
    snapshot = workflow.preview(concept_job, card)
    assert core.load_job_state(concept_job) == after
    assert snapshot['preview']['rows'][1]['after'] == '紫罗兰说了1。'
    assert snapshot['protected'][0]['segment_index'] == 3


def test_only_selected_adopted_with_trace_and_reopen(concept_job):
    card = save(concept_job)
    snapshot = workflow.preview(concept_job, card)
    before = core.load_job_state(concept_job)
    result = workflow.apply(concept_job, snapshot, [0])
    reopened = core.load_job_state(concept_job)
    assert result['changed'] == 1
    assert reopened['pairs'][0]['target'] == '薇奥莱特说了0。'
    for index in (1, 2, 3):
        assert reopened['pairs'][index] == before['pairs'][index]
    assert reopened['translation_candidates'][0]['origin'] == 'concept_revision'
    assert result['results'][0]['committed']
    with pytest.raises(ValueError):
        workflow.apply(concept_job, snapshot, [0])
    assert core.load_job_state(concept_job) == reopened


def test_exception_can_change_an_already_preferred_segment(concept_job):
    card = save(concept_job, exceptions=[{'scope': 'segment:2', 'target': '紫罗兰'}])
    snapshot = workflow.preview(concept_job, card)
    row = next(r for r in snapshot['preview']['rows'] if r['segment_index'] == 2)
    assert row['after'] == '紫罗兰说了2。'
    workflow.apply(concept_job, snapshot, [2])
    assert core.load_job_state(concept_job)['pairs'][2]['target'] == '紫罗兰说了2。'


@pytest.mark.parametrize('change', ['target', 'source', 'reviewed', 'protection', 'decision'])
def test_stale_preview_never_creates_candidate_or_changes_text(concept_job, change):
    card = save(concept_job)
    snapshot = workflow.preview(concept_job, card)
    state = core.load_job_state(concept_job)
    if change == 'protection':
        state['pairs'][0]['human_edited'] = True
    elif change == 'decision':
        cc.record_concept_decision(state['concept_decisions'], card=card,
                                   preferred_target='紫罗兰')
    else:
        state['pairs'][0][change] = True if change == 'reviewed' else 'changed'
    core.save_job_state(concept_job, state)
    before = core.load_job_state(concept_job)
    with pytest.raises(ValueError):
        workflow.apply(concept_job, snapshot, [0])
    assert core.load_job_state(concept_job) == before


def test_keep_variants_and_invalid_selection_do_not_write_text(concept_job):
    card = save(concept_job, keep_variants=True)
    snapshot = workflow.preview(concept_job, card)
    assert snapshot['preview']['reason'] == 'keep_variants'
    before = core.load_job_state(concept_job)
    for indexes in ([], [3], [500]):
        with pytest.raises(ValueError):
            workflow.apply(concept_job, snapshot, indexes)
    assert core.load_job_state(concept_job) == before


def test_saved_decision_and_exceptions_are_used_by_live_queue(concept_job):
    card = save(concept_job, exceptions=[{'scope': 'segment:1', 'target': '维奥莱特'},
                                        {'scope': 'segment:3', 'target': '维奥莱特'}])
    snapshot = workflow.preview(concept_job, card)
    workflow.apply(concept_job, snapshot, [0])
    state = core.load_job_state(concept_job)
    assert core.entity_consistency_queue(state) == []
    # A later drift is still actionable and inherits the existing decision.
    state['pairs'][0]['target'] = '维奥莱特说了0。'
    finding = core.entity_consistency_queue(state)[0]
    assert finding['segment_indexes'] == [0]
    assert finding['inherited_preferred'] == '薇奥莱特'
    save(concept_job, keep_variants=True)
    assert core.entity_consistency_queue(core.load_job_state(concept_job)) == []


def test_failed_save_and_active_worker_leave_state_unchanged(concept_job, monkeypatch):
    card = workflow.view(concept_job)['cards'][0]
    before = core.load_job_state(concept_job)
    with pytest.raises(ValueError):
        workflow.save_decision(concept_job, card, {'preferred_target': 'x',
            'exceptions': [{'scope': 'segment:99', 'target': 'y'}]})
    monkeypatch.setattr(core, '_job_execution_alive', lambda job: True)
    with pytest.raises(ValueError):
        workflow.save_decision(concept_job, card, {'preferred_target': 'x'})
    assert core.load_job_state(concept_job) == before


def test_split_persists_and_removes_inheritance_from_other_concept(concept_job):
    state = core.load_job_state(concept_job)
    registry = EntityRegistry(state['entity_registry'])
    registry.observe('Violet’s', '薇奥莱特', segment_id=2)
    registry.merge_variants(['Violet', 'Violet’s'])
    state['entity_registry'] = registry.to_list()
    core.save_job_state(concept_job, state)
    card = save(concept_job)
    workflow.split(concept_job, card, 'Violet', 'Violet’s')
    reopened = core.load_job_state(concept_job)
    assert cc.decision_for_form(reopened['concept_decisions'], 'Violet')
    assert cc.decision_for_form(reopened['concept_decisions'], 'Violet’s') is None


def test_changed_card_rejects_outdated_decision(concept_job):
    card = copy.deepcopy(workflow.view(concept_job)['cards'][0])
    state = core.load_job_state(concept_job)
    state['pairs'][0]['target'] = '紫罗兰说了0。'
    core.save_job_state(concept_job, state)
    before = core.load_job_state(concept_job)
    with pytest.raises(ValueError):
        workflow.save_decision(concept_job, card, {'preferred_target': 'x'})
    assert core.load_job_state(concept_job) == before


# ---- contextual split decisions -------------------------------------------------

def _contextual_fields():
    return {
        "keep_variants": True,
        "contextual_variants": [
            {"target": "维奥莱特", "context_cues": ["spoke"],
             "sense_label": "称呼", "rationale": "日常",
             "evidence_segments": [0]},
            {"target": "薇奥莱特", "context_cues": ["formal"],
             "sense_label": "称呼", "rationale": "正式",
             "evidence_segments": [2]},
        ],
        "note": "按语境分译",
    }


def _invalid_contextual_cases():
    good = _contextual_fields()["contextual_variants"]
    return [
        [good[0]],
        [good[0], dict(good[1], target="维奥莱特")],
        [dict(good[0], context_cues=[]), good[1]],
        [dict(good[0], context_cues=["Violet"]), good[1]],
        [dict(good[0], context_cues=["same"]),
         dict(good[1], context_cues=["same"])],
        [dict(good[0], evidence_segments=[99]), good[1]],
    ]


@pytest.mark.parametrize("variants", _invalid_contextual_cases())
def test_save_decision_rejects_invalid_contextual_variants(
        concept_job, variants):
    card = workflow.view(concept_job)["cards"][0]
    before = core.load_job_state(concept_job)
    with pytest.raises(ValueError):
        workflow.save_decision(concept_job, card, {
            "keep_variants": True, "contextual_variants": variants})
    assert core.load_job_state(concept_job) == before


def test_save_decision_persists_valid_contextual_variants(concept_job):
    card = workflow.view(concept_job)["cards"][0]
    fields = _contextual_fields()
    workflow.save_decision(concept_job, card, fields)
    state = core.load_job_state(concept_job)
    hit = cc.decision_for_form(state["concept_decisions"], "Violet")
    assert hit["keep_variants"] is True
    assert hit["preferred_target"] == ""
    assert hit["contextual_variants"] == fields["contextual_variants"]
    assert state["pairs"][0]["target"] == "维奥莱特说了0。"


def _proper_name_section(state, source="Violet spoke 0."):
    from folith import context
    from folith.entity_registry import EntityRegistry
    registry = EntityRegistry(state["entity_registry"])
    hints = registry.hints_for([source])
    packet = context.compile_context_packet(
        {}, {}, {}, "", [], [], [], [source], entity_hints=hints)
    rendered = context.render_context_packet(packet)
    marker = "【专名/实体连续性提示（仅作建议；人工实体选择优先）】"
    return rendered.split(marker, 1)[1].split("【", 1)[0]


def test_switch_to_contextual_split_unlocks_entity_and_prompt(concept_job):
    from folith.entity_registry import EntityRegistry
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, {"preferred_target": "薇奥莱特"})
    locked = core.load_job_state(concept_job)
    record = EntityRegistry(locked["entity_registry"])._find("Violet")
    assert record["status"] == "locked"
    assert record["preferred_target"] == "薇奥莱特"

    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, _contextual_fields())
    state = core.load_job_state(concept_job)
    hit = cc.decision_for_form(state["concept_decisions"], "Violet")
    assert hit["keep_variants"] is True
    assert len(hit["contextual_variants"]) == 2
    record = EntityRegistry(state["entity_registry"])._find("Violet")
    assert record["status"] != "locked"
    section = _proper_name_section(state)
    assert "薇奥莱特" not in section


def test_switch_to_plain_keep_variants_also_unlocks_entity(concept_job):
    from folith.entity_registry import EntityRegistry
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, {"preferred_target": "薇奥莱特"})
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, {"keep_variants": True})
    state = core.load_job_state(concept_job)
    record = EntityRegistry(state["entity_registry"])._find("Violet")
    assert record["status"] != "locked"
    assert "薇奥莱特" not in _proper_name_section(state)


def test_contextual_split_invalidates_final_delivery(concept_job):
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, {"preferred_target": "薇奥莱特"})
    state = core.load_job_state(concept_job)
    state.update(delivery_status="final", stage="FINAL",
                 delivery_approved_by_human=True, delivery_approval={"ok": True})
    core.save_job_state(concept_job, state)
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, _contextual_fields())
    reopened = core.load_job_state(concept_job)
    assert reopened["delivery_status"] == "draft"
    assert reopened["delivery_approved_by_human"] is False
    assert reopened["delivery_approval"] is None
    assert reopened["stage"] != "FINAL"
    hit = cc.decision_for_form(reopened["concept_decisions"], "Violet")
    assert len(hit["contextual_variants"]) == 2


def test_switch_to_split_refuses_when_entity_has_newer_manual_lock(concept_job):
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, {"preferred_target": "薇奥莱特"})
    state = core.load_job_state(concept_job)
    registry = EntityRegistry(state["entity_registry"])
    registry.lock("Violet", "紫罗兰", note="用户手动锁定")
    state["entity_registry"] = registry.to_list()
    core.save_job_state(concept_job, state)
    before = core.load_job_state(concept_job)
    card = workflow.view(concept_job)["cards"][0]
    with pytest.raises(ValueError, match="锁定"):
        workflow.save_decision(concept_job, card, _contextual_fields())
    assert core.load_job_state(concept_job) == before
    record = EntityRegistry(core.load_job_state(concept_job)["entity_registry"])._find("Violet")
    assert record["status"] == "locked"
    assert record["preferred_target"] == "紫罗兰"


def test_unlock_removes_only_the_unified_decisions_observation(concept_job):
    state = core.load_job_state(concept_job)
    registry = EntityRegistry(state["entity_registry"])
    registry.lock("Violet", "紫罗兰", note="用户先前手动锁定")
    state["entity_registry"] = registry.to_list()
    core.save_job_state(concept_job, state)

    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, {"preferred_target": "薇奥莱特"})
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, _contextual_fields())

    state = core.load_job_state(concept_job)
    record = EntityRegistry(state["entity_registry"])._find("Violet")
    locked_targets = [item.get("target") for item in record["observations"]
                      if item.get("provenance") == "human_locked"]
    assert locked_targets == ["紫罗兰"]
    assert record["preferred_target"] == "紫罗兰"
    assert record["status"] == "locked"


def test_unlock_without_other_observations_keeps_record_and_alias_after_reload(
        concept_job):
    state = core.load_job_state(concept_job)
    for record in state["entity_registry"]:
        if record.get("source_form") == "Violet":
            record["aliases"] = ["Violets", "维奥莱特", "薇奥莱特"]
            record["observations"] = []
            record["preferred_target"] = ""
            record["observed_target"] = ""
            record["provenance"] = "generated_observation"
            record["status"] = "observed"
    core.save_job_state(concept_job, state)
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, {"preferred_target": "薇奥莱特"})
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, {"keep_variants": True})
    reloaded = core.load_job_state(concept_job)
    record = next((row for row in reloaded["entity_registry"]
                   if row.get("source_form") == "Violet"), None)
    assert record is not None
    assert "Violets" in record["aliases"]
    assert record["preferred_target"] == ""
    assert record["status"] != "locked"


def test_save_decision_rejects_variant_count_after_normalization(concept_job):
    card = workflow.view(concept_job)["cards"][0]
    fields = _contextual_fields()
    fields["contextual_variants"] = [*fields["contextual_variants"], {
        "target": "  ", "context_cues": ["spoke"], "evidence_segments": [0]}]
    before = core.load_job_state(concept_job)
    with pytest.raises(ValueError, match="条数|数量|无效"):
        workflow.save_decision(concept_job, card, fields)
    assert core.load_job_state(concept_job) == before


def test_unlock_recognizes_legacy_concept_lock_without_source_fields(concept_job):
    state = core.load_job_state(concept_job)
    for record in state["entity_registry"]:
        if record.get("source_form") == "Violet":
            record["preferred_target"] = "薇奥莱特"
            record["observed_target"] = "薇奥莱特"
            record["status"] = "locked"
            record["provenance"] = "human_locked"
            record["notes"] = "concept decision: 旧任务"
            record["observations"].append({
                "target": "薇奥莱特", "segment_id": None,
                "provenance": "human_locked"})
    state["concept_decisions"] = {
        "version": 1, "disabled": False, "manual_splits": [], "log": [],
        "cards": {cc.card_id(["violet"]): {
            "member_keys": ["violet"], "preferred_target": "薇奥莱特",
            "keep_variants": False, "exceptions": [],
            "decided_at": "2026-12-22T18:00:00+00:00", "note": "旧任务"}},
    }
    core.save_job_state(concept_job, state)
    card = workflow.view(concept_job)["cards"][0]
    workflow.save_decision(concept_job, card, _contextual_fields())
    state = core.load_job_state(concept_job)
    record = EntityRegistry(state["entity_registry"])._find("Violet")
    assert record["status"] == "reviewed"
    assert record["preferred_target"] != "薇奥莱特"


def _violet_record(job_id):
    return EntityRegistry(
        core.load_job_state(job_id)["entity_registry"])._find("Violet")


def _decide(job_id, **fields):
    workflow.save_decision(job_id, workflow.view(job_id)["cards"][0], fields)


def test_split_does_not_revive_an_abandoned_unified_target(concept_job):
    _decide(concept_job, preferred_target="薇奥莱特")
    _decide(concept_job, preferred_target="维奥莱特")
    _decide(concept_job, keep_variants=True)

    record = _violet_record(concept_job)
    assert record["status"] != "locked"
    assert not record.get("lock_source")
    assert not str(record.get("notes") or "").startswith("concept decision:")
    assert not [item for item in record["observations"]
                if item["provenance"] == "human_locked"]


def test_split_keeps_the_manual_lock_of_the_same_target(concept_job):
    state = core.load_job_state(concept_job)
    registry = EntityRegistry(state["entity_registry"])
    registry.lock("Violet", "薇奥莱特", note="manual")
    state["entity_registry"] = registry.to_list()
    core.save_job_state(concept_job, state)
    _decide(concept_job, preferred_target="薇奥莱特")
    _decide(concept_job, keep_variants=True)

    record = _violet_record(concept_job)
    kept = [item for item in record["observations"]
            if item["provenance"] == "human_locked"]
    assert record["status"] == "locked" and record["lock_source"] == "manual"
    assert [item.get("source") for item in kept] != ["concept_decision"]
    assert kept and all(item.get("source") != "concept_decision" for item in kept)


def test_legacy_double_unify_downgrades_earlier_sourceless_lock_to_reviewed(
        concept_job):
    state = core.load_job_state(concept_job)
    for record in state["entity_registry"]:
        if record.get("source_form") == "Violet":
            record["preferred_target"] = "维奥莱特"
            record["observed_target"] = "维奥莱特"
            record["status"] = "locked"
            record["provenance"] = "human_locked"
            record["notes"] = "concept decision:"
            record.pop("lock_source", None)
            record["observations"].extend([
                {"target": "薇奥莱特", "segment_id": None,
                 "provenance": "human_locked"},
                {"target": "维奥莱特", "segment_id": None,
                 "provenance": "human_locked"},
            ])
    state["concept_decisions"] = {
        "version": 1, "disabled": False, "manual_splits": [], "log": [],
        "cards": {cc.card_id(["violet"]): {
            "member_keys": ["violet"], "preferred_target": "维奥莱特",
            "keep_variants": False, "exceptions": [],
            "decided_at": "2026-12-22T18:00:00+00:00", "note": ""}},
    }
    core.save_job_state(concept_job, state)

    _decide(concept_job, **_contextual_fields())

    record = _violet_record(concept_job)
    assert record["status"] == "reviewed"
    assert not record.get("lock_source")
    assert not [item for item in record["observations"]
                if item.get("provenance") == "human_locked"]
    assert any(item.get("target") == "薇奥莱特"
               and item.get("provenance") == "reviewed"
               for item in record["observations"])


def test_legacy_unlock_keeps_explicit_manual_source_and_refuses_non_concept_note(
        concept_job):
    state = core.load_job_state(concept_job)
    for record in state["entity_registry"]:
        if record.get("source_form") == "Violet":
            record["preferred_target"] = "维奥莱特"
            record["observed_target"] = "维奥莱特"
            record["status"] = "locked"
            record["provenance"] = "human_locked"
            record["notes"] = "manual lock"
            record.pop("lock_source", None)
            record["observations"].append({
                "target": "维奥莱特", "segment_id": None,
                "provenance": "human_locked"})
    state["concept_decisions"] = {
        "version": 1, "disabled": False, "manual_splits": [], "log": [],
        "cards": {cc.card_id(["violet"]): {
            "member_keys": ["violet"], "preferred_target": "维奥莱特",
            "keep_variants": False, "exceptions": [],
            "decided_at": "2026-12-22T18:00:00+00:00", "note": ""}},
    }
    core.save_job_state(concept_job, state)
    with pytest.raises(ValueError, match="另有锁定译名"):
        _decide(concept_job, **_contextual_fields())

    # Legacy concept record that also carries an explicit manual-source lock keeps it.
    state = core.load_job_state(concept_job)
    for record in state["entity_registry"]:
        if record.get("source_form") == "Violet":
            record["notes"] = "concept decision:"
            record["observations"].append({
                "target": "紫罗兰", "segment_id": None,
                "provenance": "human_locked", "source": "manual"})
    core.save_job_state(concept_job, state)
    _decide(concept_job, **_contextual_fields())
    record = _violet_record(concept_job)
    assert record["status"] == "locked"
    assert record["lock_source"] == "manual"
    assert record["preferred_target"] == "紫罗兰"
