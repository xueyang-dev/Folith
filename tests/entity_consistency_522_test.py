"""#522: a unify decision must close the card, keep the lock, and use live data."""
from __future__ import annotations

import pytest

import core
from folith import consistency


def _crown_state(*, extra_bare_segment=False, extra_readonly=False):
    """Crown -> 皇冠出版社, while 皇冠标识 is a valid longer compound in segment 0."""
    state = core.new_job_state("crown.docx")
    pairs = [
        {"source": "Crown and the Crown colophon are registered trademarks.",
         "target": "皇冠和皇冠标识是注册商标。"},
        {"source": "Crown published it.", "target": "皇冠出版社出版了它。"},
    ]
    if extra_bare_segment:
        pairs.append({
            "source": "Crown again.",
            "target": "皇冠再次出现。",
            "readonly": bool(extra_readonly),
        })
    state.update(
        p1_done=True, p2_done=True,
        source_lang="English", target_lang="简体中文",
        paras=[pair["source"] for pair in pairs],
        pairs=pairs,
    )
    registry = core._entity_registry.EntityRegistry()
    registry.observe("Crown", "皇冠", segment_id=0, entity_type="organization")
    registry.observe("Crown", "皇冠出版社", segment_id=1, entity_type="organization")
    registry.observe("Crown colophon", "皇冠标识", segment_id=0,
                     entity_type="named_concept")
    if extra_bare_segment:
        registry.observe("Crown", "皇冠", segment_id=2, entity_type="organization")
    state["entity_registry"] = registry.to_list()
    state["findings"] = consistency.findings(registry.records, pairs)
    return state


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    from folith.storage import job_repository as repo

    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _save(state, job_id="crown522000000001"):
    core.save_job_state(job_id, state)
    return job_id


def test_unify_closes_the_card_keeps_the_lock_and_flags_a_new_segment(outputs):
    job_id = _save(_crown_state())
    preview = core.preview_entity_repair(core.load_job_state(job_id), "Crown", "皇冠出版社")
    assert [row["index"] for row in preview] == [0]
    assert preview[0]["after"] == "皇冠出版社和皇冠标识是注册商标。"

    updated, indexes = core.apply_entity_repair(job_id, "Crown", "皇冠出版社", preview)
    assert indexes == [0]
    assert core.entity_consistency_queue(updated) == []
    assert not [finding for finding in updated["findings"]
                if finding.get("type") == "entity_conflict"
                and not finding.get("resolved")]

    registry = core._entity_registry.EntityRegistry(updated["entity_registry"])
    record = registry._find("Crown")
    assert record["status"] == "locked"
    assert record["preferred_target"] == "皇冠出版社"
    assert record["segment_exceptions"] == [
        {"segment_id": 0, "forms": ["皇冠标识"]}]

    # A bare variant in another segment is a new mismatch, not a context exception.
    updated["pairs"][1]["target"] = "皇冠又出版了它。"
    live = core.entity_consistency_queue(updated)
    assert [item["source"] for item in live] == ["Crown"]
    assert [row["index"] for row in live[0]["occurrences"]
            if "皇冠" in row["variants"]] == [1]


def test_review_queue_closes_the_entity_card_after_unify(outputs):
    from folith.qt import adapter

    job_id = _save(_crown_state())
    preview = adapter.entity_repair_preview(job_id, "Crown", "皇冠出版社")
    adapter.apply_entity_repair(job_id, "Crown", "皇冠出版社", preview)
    view = adapter.review_queue(job_id)
    assert [item for item in view["queue_items"] if item.get("entity_source")] == []
    assert view.get("entities", []) == []
    assert adapter.followup_view(job_id)["entities"] == []


def test_unreviewed_bare_segment_is_not_excused(outputs):
    state = _crown_state()
    state["pairs"].append({"source": "Crown again.", "target": "皇冠再次出现。"})
    job_id = _save(state)
    preview = core.preview_entity_repair(core.load_job_state(job_id),
                                         "Crown", "皇冠出版社")
    updated, _indexes = core.apply_entity_repair(
        job_id, "Crown", "皇冠出版社", preview)
    live = core.entity_consistency_queue(updated)
    assert [item["source"] for item in live] == ["Crown"]
    assert [row["index"] for row in live[0]["occurrences"]
            if "皇冠" in row["variants"]] == [2]
    record = core._entity_registry.EntityRegistry(
        updated["entity_registry"])._find("Crown")
    assert all(item["segment_id"] != 2 for item in record["segment_exceptions"])


def test_decision_that_keeps_a_card_open_rebuilds_it_from_live_data(outputs):
    state = _crown_state(extra_bare_segment=True, extra_readonly=True)
    # Stale stored card shape: old preferred spelling, old count and old segments.
    state["findings"] = [{
        "type": "entity_conflict", "severity": "actionable",
        "category": "terminology_consistency", "source": "Crown",
        "reason": "旧卡", "preferred_target": "皇冠",
        "observed_targets": ["皇冠"], "occurrences": [
            {"index": 0, "source": "old", "target": "皇冠", "variants": ["皇冠"]}],
        "segment_indexes": [0], "segment_index": 0, "segment_id": 0,
    }]
    job_id = _save(state)
    preview = core.preview_entity_repair(core.load_job_state(job_id), "Crown", "皇冠出版社")
    assert [row["index"] for row in preview] == [0, 2]

    updated, indexes, skipped = core.apply_entity_repair_skipping_readonly(
        job_id, "Crown", "皇冠出版社", preview)
    assert indexes == [0] and skipped == 1
    live = core.entity_consistency_queue(updated)
    assert [item["source"] for item in live] == ["Crown"]
    assert [row["index"] for row in live[0]["occurrences"]
            if "皇冠" in row["variants"]] == [2]

    stored = next(finding for finding in updated["findings"]
                  if finding.get("type") == "entity_conflict"
                  and not finding.get("resolved"))
    assert stored["preferred_target"] == live[0]["preferred_target"] == "皇冠出版社"
    assert stored["observed_targets"] == live[0]["observed_targets"]
    assert stored["occurrences"] == live[0]["occurrences"]
    assert stored["segment_indexes"] == live[0]["segment_indexes"] == [0, 1, 2]
    assert stored["segment_index"] == 0 and stored["segment_id"] == 0


def test_undecided_entities_scan_all_source_matching_segments(outputs):
    state = _crown_state()
    # #865: segment 2 is not a recorded occurrence, but source matching and
    # variant counting cover every segment; the finding count stays one.
    state["pairs"].append({"source": "Crown again.", "target": "皇冠再次出现。"})
    state["findings"] = []
    job_id = _save(state)
    live = core.entity_consistency_queue(core.load_job_state(job_id))
    assert [item["source"] for item in live] == ["Crown"]
    assert live[0]["segment_indexes"] == [0, 1, 2]


def test_unify_option_separates_changes_from_existing_occurrences(qapp):
    from folith.qt.name_conflict import NameConflictWidget

    widget = NameConflictWidget()
    try:
        widget.set_entity({
            "source": "Crown", "preferred_target": "皇冠出版社",
            "observed_targets": ["皇冠出版社", "皇冠"],
            "occurrences": [
                {"index": 4, "variants": ["皇冠出版社", "皇冠"]},
                {"index": 14, "variants": ["皇冠出版社", "皇冠"]},
                {"index": 5107, "variants": ["皇冠出版社"]},
            ],
        })
        labels = [button.text() for button in widget.group.buttons()]
        assert any("将改 2 段" in text for text in labels)
        evidence = " ".join(
            label.text() for label in widget.findChildren(type(widget.preview_hint))
            if hasattr(label, "linkActivated"))
        assert "已出现在" in evidence
        assert "seg:4" in evidence and "seg:14" in evidence and "seg:5107" in evidence

        # The review preview is the exact count: protected compounds do not count.
        widget.set_preview(
            [{"index": 4, "source": "s", "before": "皇冠", "after": "皇冠出版社"}],
            "Crown", "皇冠出版社")
        labels = [button.text() for button in widget.group.buttons()]
        assert any("将改 1 段" in text for text in labels)
    finally:
        widget.hide()
        widget.deleteLater()


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_same_reviewed_segment_bare_variant_after_edit_is_reported(outputs):
    """The exception covers the protected compound, not a later bare 皇冠."""
    job_id = _save(_crown_state())
    preview = core.preview_entity_repair(core.load_job_state(job_id),
                                         "Crown", "皇冠出版社")
    updated, _indexes = core.apply_entity_repair(
        job_id, "Crown", "皇冠出版社", preview)
    updated["pairs"][0]["target"] = "皇冠出版社和皇冠是注册商标。"
    live = core.entity_consistency_queue(updated)
    assert [item["source"] for item in live] == ["Crown"]
    rows = [row for row in live[0]["occurrences"] if "皇冠" in row["variants"]]
    assert [row["index"] for row in rows] == [0]


def test_restore_unify_reopens_the_card_and_clears_the_exception(outputs):
    job_id = _save(_crown_state())
    preview = core.preview_entity_repair(core.load_job_state(job_id),
                                         "Crown", "皇冠出版社")
    core.apply_entity_repair(job_id, "Crown", "皇冠出版社", preview)
    restored = core.restore_translation_edit(job_id, 0)
    assert restored["pairs"][0]["target"] == "皇冠和皇冠标识是注册商标。"
    record = core._entity_registry.EntityRegistry(
        restored["entity_registry"])._find("Crown")
    assert record["segment_exceptions"] == []
    live = core.entity_consistency_queue(restored)
    assert [item["source"] for item in live] == ["Crown"]
    stored = next(finding for finding in restored["findings"]
                  if finding.get("type") == "entity_conflict")
    assert not stored.get("resolved")
    assert stored["preferred_target"] == "皇冠出版社"


def test_structure_edit_clears_positional_entity_exceptions(outputs):
    job_id = _save(_crown_state())
    preview = core.preview_entity_repair(core.load_job_state(job_id),
                                         "Crown", "皇冠出版社")
    core.apply_entity_repair(job_id, "Crown", "皇冠出版社", preview)
    changed = core.mutate_translation_segments(
        job_id, 0, "source_edit",
        source_text="Crown and the Crown colophon are registered marks.",
        actor="user")
    record = core._entity_registry.EntityRegistry(
        changed["entity_registry"])._find("Crown")
    assert record["segment_exceptions"] == []


def test_readonly_rows_are_excluded_from_the_change_count(qapp, outputs):
    from folith.qt.name_conflict import NameConflictWidget

    state = _crown_state(extra_bare_segment=True, extra_readonly=True)
    job_id = _save(state)
    loaded = core.load_job_state(job_id)
    live = core.entity_consistency_queue(loaded)
    preview = core.preview_entity_repair(loaded, "Crown", "皇冠出版社")
    assert [row["index"] for row in preview] == [0, 2]
    assert [row["readonly"] for row in preview] == [False, True]

    widget = NameConflictWidget()
    try:
        widget.set_entity(dict(live[0]))
        assert widget.select("variant", "皇冠出版社")
        widget.set_preview(preview, "Crown", "皇冠出版社")
        labels = [button.text() for button in widget.group.buttons()]
        assert any("将改 1 段" in text and "1 个锁定段" in text
                   for text in labels), labels
        selected = widget.selected_option()
        assert selected["changes"] == 1 and selected["locked"] == 1
        assert "将修改 1 段" in widget.preview_hint.text()
        assert "1 个锁定段" in widget.preview_hint.text()
        assert widget.confirm_button.isEnabled()

        # After applying the editable row, only the read-only conflict remains:
        # no actionable change is offered and confirm is disabled.
        updated, indexes, skipped = core.apply_entity_repair_skipping_readonly(
            job_id, "Crown", "皇冠出版社", preview)
        assert indexes == [0] and skipped == 1
        live = core.entity_consistency_queue(updated)
        widget.set_entity(dict(live[0]))
        assert widget.select("variant", "皇冠出版社")
        rest = core.preview_entity_repair(updated, "Crown", "皇冠出版社")
        widget.set_preview(rest, "Crown", "皇冠出版社")
        labels = [button.text() for button in widget.group.buttons()]
        assert any("将改 0 段" in text and "锁定段" in text for text in labels), labels
        selected = widget.selected_option()
        assert selected["changes"] == 0 and selected["locked"] == 1
        assert "将修改 0 段" in widget.preview_hint.text()
        assert "1 个锁定段" in widget.preview_hint.text()
        assert not widget.confirm_button.isEnabled()
    finally:
        widget.hide()
        widget.deleteLater()


def test_legacy_bare_exception_is_dropped_or_upgraded_from_the_current_target(outputs):
    """R6-4 old tasks stored bare variants; they must not suppress a new bare form."""
    from folith import entity_exceptions

    # No longer known form in the target: drop the stale exception, reopen.
    state = _crown_state()
    record = next(item for item in state["entity_registry"]
                  if item["source_form"] == "Crown")
    record["status"] = "locked"
    record["preferred_target"] = "皇冠出版社"
    record["segment_exceptions"] = [{"segment_id": 0, "variants": ["皇冠"]}]
    state["pairs"][0]["target"] = "皇冠出版社和皇冠是注册商标。"
    state["findings"] = []
    job_id = _save(state)
    live = core.entity_consistency_queue(core.load_job_state(job_id))
    assert [item["source"] for item in live] == ["Crown"]
    assert [row["index"] for row in live[0]["occurrences"]
            if "皇冠" in row["variants"]] == [0]
    stored = core.load_job_state(job_id)
    rec = next(item for item in stored["entity_registry"]
               if item["source_form"] == "Crown")
    assert entity_exceptions.normalize(rec["segment_exceptions"]) == []


def test_legacy_variant_upgrades_when_target_proves_the_long_form(outputs):
    from folith import entity_exceptions

    state = _crown_state()
    record = next(item for item in state["entity_registry"]
                  if item["source_form"] == "Crown")
    record["status"] = "locked"
    record["preferred_target"] = "皇冠出版社"
    record["segment_exceptions"] = [{"segment_id": 0, "variants": ["皇冠"]}]
    state["pairs"][0]["target"] = "皇冠出版社和皇冠标识是注册商标。"
    state["findings"] = []
    job_id = _save(state)
    assert core.entity_consistency_queue(core.load_job_state(job_id)) == []
    rec = next(item for item in core.load_job_state(job_id)["entity_registry"]
               if item["source_form"] == "Crown")
    # Effective read-time upgrade protects the longer forms without rewriting
    # the persisted legacy record; the bare form is still outside both spans.
    upgraded = entity_exceptions.exception_index(
        rec, pairs=core.load_job_state(job_id)["pairs"],
        known_forms=["皇冠出版社", "皇冠", "皇冠标识"])
    assert upgraded[0] == {"皇冠出版社", "皇冠标识"}

    # A later bare occurrence is outside both protected spans and reopens.
    state = core.load_job_state(job_id)
    state["pairs"][0]["target"] = "皇冠出版社、皇冠标识和皇冠是注册商标。"
    live = core.entity_consistency_queue(state)
    assert [row["index"] for row in live[0]["occurrences"]
            if "皇冠" in row["variants"]] == [0]


def test_clear_segments_keeps_unrequested_legacy_rows(outputs):
    from folith import entity_exceptions

    state = _crown_state()
    record = next(item for item in state["entity_registry"]
                  if item["source_form"] == "Crown")
    record["segment_exceptions"] = [
        {"segment_id": 0, "forms": ["皇冠标识"]},
        {"segment_id": 1, "variants": ["皇冠"]},
    ]
    assert entity_exceptions.clear_segments(state, {0}) is True
    assert record["segment_exceptions"] == [
        {"segment_id": 1, "forms": ["皇冠"], "legacy": True}]


def test_legacy_exception_is_cleared_and_card_reopens_on_restore(outputs):
    state = _crown_state()
    record = next(item for item in state["entity_registry"]
                  if item["source_form"] == "Crown")
    record["status"] = "locked"
    record["preferred_target"] = "皇冠出版社"
    record["segment_exceptions"] = [{"segment_id": 0, "variants": ["皇冠"]}]
    state["pairs"][0]["target"] = "皇冠出版社和皇冠是注册商标。"
    state["pairs"][0]["human_edited"] = True
    state["pairs"][0]["_translation_edit_restore"] = {
        "target": "皇冠出版社和皇冠是注册商标。"}
    state["findings"] = [{
        "type": "entity_conflict", "severity": "actionable",
        "category": "terminology_consistency", "source": "Crown",
        "reason": "old resolved card", "preferred_target": "皇冠",
        "observed_targets": ["皇冠"], "occurrences": [],
        "segment_indexes": [], "segment_index": 0, "segment_id": 0,
        "resolved": True,
    }]
    job_id = _save(state)
    restored = core.restore_translation_edit(job_id, 0)
    rec = next(item for item in restored["entity_registry"]
               if item["source_form"] == "Crown")
    assert rec["segment_exceptions"] == []
    live = core.entity_consistency_queue(restored)
    assert [item["source"] for item in live] == ["Crown"]
    stored = next(finding for finding in restored["findings"]
                  if finding.get("type") == "entity_conflict")
    assert not stored.get("resolved")


def test_edit_hook_refreshes_even_without_a_stored_exception(outputs):
    from folith.engine import segments as segment_engine

    state = _crown_state()
    record = next(item for item in state["entity_registry"]
                  if item["source_form"] == "Crown")
    record["status"] = "locked"
    record["preferred_target"] = "皇冠出版社"
    state["pairs"][0]["target"] = "皇冠出版社和皇冠是注册商标。"
    state["findings"] = [{
        "type": "entity_conflict", "severity": "actionable",
        "category": "terminology_consistency", "source": "Crown",
        "reason": "old resolved card", "preferred_target": "皇冠",
        "observed_targets": ["皇冠"], "occurrences": [],
        "segment_indexes": [], "segment_index": 0, "segment_id": 0,
        "resolved": True,
    }]
    segment_engine._clear_entity_exceptions_after_edit(state, {0}, "user")
    stored = next(finding for finding in state["findings"]
                  if finding.get("type") == "entity_conflict")
    assert not stored.get("resolved")


def test_r6_6_bare_forms_do_not_suppress_a_new_bare_variant(outputs):
    state = _crown_state()
    record = next(item for item in state["entity_registry"]
                  if item["source_form"] == "Crown")
    record["status"] = "locked"
    record["preferred_target"] = "皇冠出版社"
    # R6-6 saved the old bare variant as unmarked forms.
    record["segment_exceptions"] = [{"segment_id": 0, "forms": ["皇冠"]}]
    state["pairs"][0]["target"] = "皇冠出版社和皇冠是注册商标。"
    state["findings"] = []
    job_id = _save(state)
    live = core.entity_consistency_queue(core.load_job_state(job_id))
    assert [item["source"] for item in live] == ["Crown"]
    assert [row["index"] for row in live[0]["occurrences"]
            if "皇冠" in row["variants"]] == [0]


def test_r6_6_long_forms_are_still_trusted(outputs):
    state = _crown_state()
    record = next(item for item in state["entity_registry"]
                  if item["source_form"] == "Crown")
    record["status"] = "locked"
    record["preferred_target"] = "皇冠出版社"
    record["segment_exceptions"] = [{"segment_id": 0, "forms": ["皇冠标识"]}]
    state["pairs"][0]["target"] = "皇冠出版社和皇冠标识是注册商标。"
    state["findings"] = []
    job_id = _save(state)
    assert core.entity_consistency_queue(core.load_job_state(job_id)) == []


def test_glossary_only_long_form_upgrades_legacy_bare_variant(outputs):
    state = _crown_state()
    record = next(item for item in state["entity_registry"]
                  if item["source_form"] == "Crown")
    record["status"] = "locked"
    record["preferred_target"] = "皇冠出版社"
    record["segment_exceptions"] = [{"segment_id": 0, "variants": ["皇冠"]}]
    state["pairs"][0]["target"] = "皇冠出版社和皇冠标识是注册商标。"
    state["glossary"] = [{
        "source": "Crown colophon", "target": "皇冠标识",
        "preferred": "皇冠标识", "status": "locked",
        "behavior": "translate",
    }]
    state["findings"] = []
    job_id = _save(state)
    assert core.entity_consistency_queue(core.load_job_state(job_id)) == []


def test_registered_compound_also_observed_as_short_name_survives_unify(outputs):
    """#612: one noisy observation must not transfer ownership of the compound."""
    from folith import consistency_repair
    from folith.qt.batch_unify_dialog import _compute_segment_counts

    state = _crown_state()
    state["pairs"].extend([
        {"source": "Crown colophon", "target": "皇冠标识上写着出版年份。"},
        {"source": "Crown published it, and Crown signed.",
         "target": "皇冠出版社出版，皇冠签字。"},
    ])
    state["paras"] = [pair["source"] for pair in state["pairs"]]
    registry = core._entity_registry.EntityRegistry(state["entity_registry"])
    registry.observe("Crown", "皇冠标识", segment_id=2, entity_type="organization")
    registry.lock("Crown", "皇冠出版社", entity_type="organization")
    state["entity_registry"] = registry.to_list()
    job_id = _save(state)
    state = core.load_job_state(job_id)
    preview = core.preview_entity_repair(state, "Crown", "皇冠出版社")
    assert [(row["index"], row["after"]) for row in preview] == [
        (0, "皇冠出版社和皇冠标识是注册商标。"),
        (3, "皇冠出版社出版，皇冠出版社签字。"),
    ]
    card = next(c for c in core.entity_consistency_queue(state) if c["source"] == "Crown")
    assert "皇冠标识" not in card["observed_targets"]
    assert _compute_segment_counts([card], state) == {"Crown": 2}
    suggestions = {s["source"]: s for s in consistency_repair.suggestions(state)}
    assert [(row["index"], row["after"]) for row in suggestions["Crown"]["changes"]] == [
        (row["index"], row["after"]) for row in preview]
    updated, indexes = core.apply_entity_repair(job_id, "Crown", "皇冠出版社", preview)
    assert indexes == [0, 3]
    assert updated["pairs"][2]["target"] == "皇冠标识上写着出版年份。"
    assert not core.entity_consistency_queue(updated)


def test_unrelated_long_form_does_not_hide_a_real_mismatch():
    state = _crown_state()
    state["pairs"] = [{"source": "Crown published it.", "target": "皇冠社出版了它。"}]
    registry = core._entity_registry.EntityRegistry(state["entity_registry"])
    registry.observe("Crown", "皇冠社", segment_id=0, entity_type="organization")
    registry.lock("Crown", "皇冠出版社", entity_type="organization")
    state["entity_registry"] = registry.to_list()
    assert core.entity_consistency_queue(state)
    preview = core.preview_entity_repair(state, "Crown", "皇冠出版社")
    assert preview[0]["after"] == "皇冠出版社出版了它。"


@pytest.mark.parametrize("scope,expected", [
    ("global", []), ("segment:0", []), ("segment:1", [0]),
    ("section:intro", []), ("section:later", [0]),
])
def test_glossary_compound_cannot_claim_short_name_outside_scope(scope, expected):
    state = _crown_state()
    state["pairs"] = [{"source": "Crown colophon", "target": "皇冠标识。"}]
    state["paras"] = ["Crown colophon"]
    state["document_profile"] = {"sections": [
        {"section_id": "intro", "start_segment": 0, "end_segment": 0}]}
    registry = core._entity_registry.EntityRegistry()
    registry.observe("Crown", "皇冠标识", segment_id=0, entity_type="organization")
    registry.lock("Crown", "皇冠出版社", entity_type="organization")
    state["entity_registry"] = registry.to_list()
    state["glossary"] = [{"source": "Crown colophon", "target": "皇冠标识",
                          "scope": scope, "status": "locked"}]
    queue = core.entity_consistency_queue(state)
    report = core.validate_delivery_translation_state(state)
    assert report["entity_findings"] == queue
    assert [i for card in queue for i in card["segment_indexes"]] == expected
    preview = core.preview_entity_repair(state, "Crown", "皇冠出版社")
    assert [row["index"] for row in preview] == expected
