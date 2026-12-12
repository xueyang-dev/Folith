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
        {"segment_id": 0, "variants": ["皇冠"]}]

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


def test_undecided_entities_keep_the_existing_detection_scope(outputs):
    state = _crown_state()
    # Segment 2 is not a recorded occurrence and no human decision exists yet.
    state["pairs"].append({"source": "Crown again.", "target": "皇冠再次出现。"})
    state["findings"] = []
    job_id = _save(state)
    live = core.entity_consistency_queue(core.load_job_state(job_id))
    assert [item["source"] for item in live] == ["Crown"]
    assert live[0]["segment_indexes"] == [0, 1]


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
