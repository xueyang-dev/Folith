"""#474: three review queues, #471 risk authority, seeded spot sampling."""
from __future__ import annotations

import pytest

import core
from folith import assets, review_queues


def _state(count: int = 5, *, required: bool = True) -> dict:
    state = core.new_job_state("review.docx")
    pairs = [
        {"source": f"source-{index}", "target": f"译文-{index}"}
        for index in range(count)
    ]
    state.update(
        p1_done=True, p2_done=True, review_mode="risk_selective",
        translation_core_review_required=required,
        paras=[pair["source"] for pair in pairs], pairs=pairs,
        findings=[], review_evidence=[],
    )
    if required:
        state["review_evidence"] = [{
            "phase": "formal_review", "review_event_id": "event-474",
            "segment_ids": list(range(count)), "decision": "pass",
        }]
    return state


def _queues(state, job_id="review-474"):
    return review_queues.classify(state, job_id=job_id)


def _sources_by_queue(state, queue, job_id="review-474"):
    routes = _queues(state, job_id)
    return {state["pairs"][row["segment_index"]]["source"]
            for row in routes["segments"].values() if row["queue"] == queue}


def test_risk_authority_flags_tm_fuzzy_and_difficulty_to_must_review():
    state = _state(5)
    state["pairs"][1]["tm_match"] = "fuzzy"
    state["pairs"][2]["editorial_difficulty"] = 0.30
    state["pairs"][3]["readonly"] = True
    routes = _queues(state)
    assert routes["segments"]["1"]["queue"] == review_queues.MUST_REVIEW
    assert "tm_fuzzy" in routes["segments"]["1"]["reasons"]
    assert routes["segments"]["2"]["queue"] == review_queues.MUST_REVIEW
    assert "difficulty" in routes["segments"]["2"]["reasons"]
    assert routes["segments"]["3"]["queue"] == review_queues.MUST_REVIEW
    assert routes["segments"]["3"]["reasons"] == ["readonly"]
    assert routes["segments"]["4"]["queue"] in (
        review_queues.SPOT_CHECK, review_queues.LOW_RISK)


def test_review_coverage_facts_are_must_review():
    state = _state(3)
    state["review_evidence"] = [{
        "phase": "formal_review", "review_event_id": "event-474",
        "segment_ids": [0, 1], "decision": "pass",
    }]
    routes = _queues(state)
    assert routes["segments"]["2"]["queue"] == review_queues.MUST_REVIEW
    assert routes["segments"]["2"]["reasons"] == ["review_missing"]


@pytest.mark.parametrize("count, expected_spot", [(1, 1), (9, 1), (10, 1), (100, 10)])
def test_spot_sample_is_ten_percent_at_least_one(count, expected_spot):
    routes = _queues(_state(count))
    assert routes["counts"][review_queues.MUST_REVIEW] == 0
    assert routes["counts"][review_queues.SPOT_CHECK] == expected_spot
    assert routes["counts"][review_queues.LOW_RISK] == count - expected_spot


def test_spot_sample_includes_low_risk_when_review_is_not_required():
    routes = _queues(_state(6, required=False))
    assert routes["counts"][review_queues.SPOT_CHECK] == 1
    assert routes["counts"][review_queues.LOW_RISK] == 5
    sampled = {row["segment_index"] for row in routes["segments"].values()
               if row["queue"] == review_queues.SPOT_CHECK}
    assert len(sampled) == 1
    assert next(iter(sampled)) in range(6)
    # Low-risk rows that are not independent-review current still say why
    # they were not selected for the sample.
    unchanged = [row for row in routes["segments"].values()
                 if row["queue"] == review_queues.LOW_RISK]
    assert len(unchanged) == 5
    assert all(row["reasons"] == ["review_not_required"] for row in unchanged)


def test_spot_sample_includes_gate_skipped_low_risk_segments():
    state = _state(6)
    state["review_evidence"] = [{
        "phase": "formal_review", "review_event_id": f"skip-{index}",
        "segment_ids": [index], "decision": "skipped_low_risk",
        "completion_receipt": {"status": "skipped_low_risk"},
    } for index in range(6)]
    routes = _queues(state)
    assert routes["counts"][review_queues.SPOT_CHECK] == 1
    assert routes["counts"][review_queues.LOW_RISK] == 5
    sampled = {row["segment_index"] for row in routes["segments"].values()
               if row["queue"] == review_queues.SPOT_CHECK}
    assert len(sampled) == 1
    assert next(iter(sampled)) in range(6)


def test_spot_sample_is_reproducible_and_order_independent():
    state = _state(100)
    first = _sources_by_queue(state, review_queues.SPOT_CHECK, job_id="job-a")
    again = _sources_by_queue(state, review_queues.SPOT_CHECK, job_id="job-a")
    assert first == again

    reversed_state = _state(100)
    reversed_state["pairs"] = list(reversed(reversed_state["pairs"]))
    reversed_state["paras"] = [pair["source"] for pair in reversed_state["pairs"]]
    reversed_sources = _sources_by_queue(
        reversed_state, review_queues.SPOT_CHECK, job_id="job-a")
    assert reversed_sources == first, "reordering segments must not change the sample"

    other = _sources_by_queue(state, review_queues.SPOT_CHECK, job_id="job-b")
    assert other != first, "the job id is part of the sampling seed"


def test_low_risk_auto_confirm_is_gone():
    assert not hasattr(review_queues, "auto_confirm_guard")
    assert not hasattr(review_queues, "set_enabled")
    state = _state(2)
    manifest = assets.build_delivery_manifest(state, "review474000000001")
    assert "low_risk_auto_confirm" not in manifest
    assert "auto_confirmed_segments" not in manifest
    assert manifest["review_queues"]["all"] == 2


def test_manifest_uses_the_same_seeded_queue_counts():
    state = _state(10)
    manifest = assets.build_delivery_manifest(state, "review474000000001")
    routes = review_queues.classify(state, job_id="review474000000001")
    assert manifest["review_queues"] == routes["counts"]


def test_workbench_items_carry_the_queue_and_switch_is_not_present(
        qapp, tmp_path, monkeypatch):
    from folith.qt import adapter
    from folith.qt.review_panel import ReviewPanel

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    from folith.storage import job_repository as repo

    repo.invalidate_cache()
    job_id = "reviewqueues474002"
    core.save_job_state(job_id, _state(5))
    view = adapter.review_queue(job_id)
    assert view["review_queues"]["counts"]["all"] == 5
    assert view["review_queues"]["rule_version"] == review_queues.RULE_VERSION
    assert all(item.get("review_queue") for item in view["queue_items"])

    panel = ReviewPanel()
    try:
        panel.apply({**view, "entities": []})
        assert not hasattr(panel, "auto_confirm_toggle")
        assert "必审" in panel.risk_filter.actions[review_queues.MUST_REVIEW].text()
    finally:
        panel.deleteLater()
        qapp.processEvents()


def test_queue_filter_shortcuts_and_accessible_names(qapp):
    from folith.qt import platform_ui
    from folith.qt.review_panel import ReviewPanel

    items = [
        {"id": "must", "kind": "finding", "list_group": "must",
         "segment_index": 0, "review_queue": review_queues.MUST_REVIEW},
        {"id": "low", "kind": "finding", "list_group": "suggested",
         "segment_index": 1, "review_queue": review_queues.LOW_RISK},
    ]
    view = {
        "queue_items": items, "handled_items": [], "filter_counts": {},
        "readiness": {"label": "待审校", "detail": ""},
        "review_queues": {"counts": {"all": 2, review_queues.MUST_REVIEW: 1,
                                     review_queues.SPOT_CHECK: 0,
                                     review_queues.LOW_RISK: 1}},
    }
    panel = ReviewPanel()
    try:
        panel.apply(view)
        risk = panel.risk_filter
        assert "审校队列筛选" in risk.button.accessibleName()
        assert "全部风险" in risk.button.accessibleName(), "读得出现在是哪一档"
        must_action = risk.actions[review_queues.MUST_REVIEW]
        assert must_action.text() == \
            f"必审 1\t{platform_ui.shortcut_text('review_queue_must')}"
        assert risk.shortcuts[review_queues.MUST_REVIEW].key().toString() \
            == platform_ui.shortcut("review_queue_must").toString()

        # 打开着的那一组里没有这一档：跟着去有的那一组，不留一张空清单。
        risk.shortcuts[review_queues.LOW_RISK].activated.emit()
        assert [item["id"] for item in panel._visible] == ["low"]
        assert panel.nav["suggested"].isChecked()
        assert risk.button.text() == "低风险"
        risk.shortcuts[review_queues.MUST_REVIEW].activated.emit()
        assert [item["id"] for item in panel._visible] == ["must"]
        assert must_action.isChecked()
    finally:
        panel.deleteLater()
        qapp.processEvents()


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("action,expected", [
    ("review_queue_all", "all"),
    ("review_queue_must", review_queues.MUST_REVIEW),
    ("review_queue_spot", review_queues.SPOT_CHECK),
    ("review_queue_low", review_queues.LOW_RISK),
])
def test_queue_shortcuts_respond_to_real_key_presses(qapp, action, expected):
    from PySide6.QtTest import QTest
    from folith.qt import platform_ui
    from folith.qt.review_panel import ReviewPanel

    view = {
        "queue_items": [{"id": "must", "kind": "finding", "list_group": "must",
                         "segment_index": 0,
                         "review_queue": review_queues.MUST_REVIEW}],
        "handled_items": [], "filter_counts": {},
        "readiness": {"label": "待审校", "detail": ""},
        "review_queues": {"counts": {"all": 1, review_queues.MUST_REVIEW: 1,
                                     review_queues.SPOT_CHECK: 0,
                                     review_queues.LOW_RISK: 0}},
    }
    panel = ReviewPanel()
    panel.apply(view)
    panel.show()
    panel.activateWindow()
    panel.setFocus()
    qapp.processEvents()
    try:
        start = review_queues.LOW_RISK if expected == "all" else "all"
        panel.risk_filter.choose(start)
        combo = platform_ui.shortcut(action)[0]
        QTest.keyClick(panel, combo.key(), combo.keyboardModifiers())
        qapp.processEvents()
        assert panel.risk_filter.value() == expected
    finally:
        panel.close()
        panel.deleteLater()
        qapp.processEvents()


@pytest.mark.skipif(__import__("sys").platform != "darwin", reason="macOS keycap labels")
def test_macos_queue_keycaps_use_command_and_shift_symbols():
    from folith.qt import platform_ui

    for action, _label in platform_ui.REVIEW_QUEUE_ACTIONS:
        text = platform_ui.shortcut_text(action)
        assert "⌘" in text and "⇧" in text, (action, text)
        assert text.endswith(tuple("0123")), (action, text)


def test_source_quality_flag_segment_is_must_review_and_all_is_complete():
    state = _state(3)
    state["source_quality_gate"] = {
        "flags": [{"segment_index": 1, "text": "fragment"}]}
    routes = _queues(state)
    assert routes["segments"]["1"]["queue"] == review_queues.MUST_REVIEW
    assert routes["segments"]["1"]["reasons"] == ["source_quality_flag"]
    assert routes["counts"]["all"] == len(state["pairs"]) == 3
    assert routes["counts"]["all"] == sum(
        routes["counts"][queue] for queue in review_queues.QUEUE_ORDER)
    assert set(routes["segments"]) == {"0", "1", "2"}


def _excluded_middle_state():
    state = _state(3, required=False)
    state["pairs"][1]["target"] = ""
    state["pairs"][1]["excluded"] = True
    state["pairs"][1]["segment_id"] = 42
    return state


@pytest.mark.parametrize("location", [
    {"segment_id": 42},
    {"affected_segment_ids": [1]},
])
def test_segment_id_and_affected_index_findings_keep_the_excluded_segment(location):
    state = _excluded_middle_state()
    state["findings"] = [{
        "severity": "blocking", "type": "check",
        "category": "semantic_accuracy", "status": "open",
        "summary": "problem", **location,
    }]
    routes = _queues(state)
    assert "1" in routes["segments"], routes["counts"]
    assert routes["segments"]["1"]["queue"] == review_queues.MUST_REVIEW
    assert routes["counts"]["all"] == len(state["pairs"]) == 3
    assert routes["counts"]["all"] == sum(
        routes["counts"][queue] for queue in review_queues.QUEUE_ORDER)


def test_affected_index_legacy_form_still_keeps_the_segment():
    state = _state(3, required=False)
    state["pairs"][1]["target"] = ""
    state["findings"] = [{
        "affected_segment_ids": [1], "severity": "blocking",
        "type": "check", "status": "open", "summary": "problem",
    }]
    routes = _queues(state)
    assert "1" in routes["segments"]
    assert routes["segments"]["1"]["queue"] == review_queues.MUST_REVIEW
    assert routes["counts"]["all"] == 3


def test_resolved_finding_does_not_resurrect_an_excluded_segment():
    state = _excluded_middle_state()
    state["findings"] = [{
        "segment_id": 42, "severity": "blocking", "type": "check",
        "status": "resolved", "resolved": True, "summary": "closed",
    }]
    routes = _queues(state)
    assert "1" not in routes["segments"], routes["counts"]
    assert routes["counts"]["all"] == 2
    assert routes["counts"]["all"] == sum(
        routes["counts"][queue] for queue in review_queues.QUEUE_ORDER)


def test_segment_id_only_legacy_default_matches_pair_index():
    state = _state(3, required=False)
    state["pairs"][1]["target"] = ""
    state["findings"] = [{
        "segment_id": 1, "severity": "blocking", "type": "check",
        "status": "open", "summary": "problem",
    }]
    routes = _queues(state)
    assert "1" in routes["segments"]
    assert routes["segments"]["1"]["queue"] == review_queues.MUST_REVIEW
    assert routes["counts"]["all"] == 3


def test_affected_index_is_not_remapped_by_a_colliding_segment_id():
    """#924 treats affected_segment_ids as index keys; ids 1/11/12 must not move it."""
    state = _state(3, required=False)
    state["pairs"][0]["segment_id"] = 1
    state["pairs"][1]["segment_id"] = 11
    state["pairs"][2]["segment_id"] = 12
    state["findings"] = [{
        "affected_segment_ids": [1], "severity": "blocking",
        "type": "check", "status": "open", "summary": "problem",
    }]
    routes = _queues(state)
    assert routes["segments"]["1"]["queue"] == review_queues.MUST_REVIEW
    assert routes["segments"]["0"]["queue"] != review_queues.MUST_REVIEW
    assert routes["counts"]["all"] == 3
    assert routes["counts"]["all"] == sum(
        routes["counts"][queue] for queue in review_queues.QUEUE_ORDER)
