"""#474: three review queues, a default-off auto-confirm switch, manifest list."""
from __future__ import annotations

import pytest

import core
from folith import assets, review_queues


def _state() -> dict:
    state = core.new_job_state("review.docx")
    state.update(
        p1_done=True, p2_done=True, review_mode="risk_selective",
        translation_core_review_required=True,
        paras=["one", "two", "three", "four", "five"],
        pairs=[
            {"source": "one", "target": "第一"},
            {"source": "two", "target": "第二"},
            {"source": "three", "target": "第三", "human_edited": True},
            {"source": "four", "target": "第四", "from_tm": True},
            {"source": "five", "target": "第五"},
        ],
        findings=[
            {"type": "check", "severity": "blocking", "segment_index": 0,
             "reason": "占位符丢失"},
            {"type": "check", "severity": "informational", "segment_index": 2,
             "reason": "仅供参照"},
        ],
        review_evidence=[{
            "phase": "formal_review", "review_event_id": "event-474",
            "segment_ids": [1, 2, 3, 4], "decision": "pass",
        }],
    )
    return state


def test_three_queues_partition_the_reviewable_segments():
    routes = review_queues.classify(_state())
    assert routes["counts"] == {
        review_queues.MUST_REVIEW: 1,
        review_queues.SPOT_CHECK: 1,
        review_queues.LOW_RISK: 3,
        "all": 5,
    }
    assert routes["segments"]["0"]["queue"] == review_queues.MUST_REVIEW
    assert routes["segments"]["0"]["reasons"] == [
        "review_missing", "blocking_findings"]
    assert routes["segments"]["2"]["queue"] == review_queues.SPOT_CHECK
    assert routes["segments"]["2"]["reasons"] == [
        "informational_finding", "human_edited"]
    assert routes["segments"]["1"]["queue"] == review_queues.LOW_RISK
    assert routes["segments"]["3"]["queue"] == review_queues.LOW_RISK
    assert routes["segments"]["4"]["queue"] == review_queues.LOW_RISK


def test_existing_risk_signals_route_to_must_review():
    state = _state()
    state["source_quality_gate"] = {"flags": [
        {"segment_index": 1, "text": "fragment"}]}
    state["pairs"][3]["tm_context_conflict"] = True
    state["translation_failures"] = [{"offset": 4, "segment_count": 1}]
    routes = review_queues.classify(state)
    assert routes["segments"]["1"]["queue"] == review_queues.MUST_REVIEW
    assert "source_quality_flag" in routes["segments"]["1"]["reasons"]
    assert routes["segments"]["3"]["queue"] == review_queues.MUST_REVIEW
    assert "context_conflict" in routes["segments"]["3"]["reasons"]
    assert routes["segments"]["4"]["queue"] == review_queues.MUST_REVIEW
    assert "protocol_failure" in routes["segments"]["4"]["reasons"]


def test_auto_confirm_defaults_off_and_requires_bench_proof():
    assert review_queues.auto_confirm_guard({}) == {
        "requested": False, "proven": False, "enabled": False,
        "miss_rate": None, "sample_size": 0, "threshold": 0.01,
        "min_sample": 200, "reason": "bench_missing",
    }
    proven = review_queues.auto_confirm_guard({
        "review_bench": {"low_risk": {"miss_rate": 0.005, "sample_size": 500}}})
    assert proven["proven"] is True and proven["enabled"] is False
    assert proven["reason"] == "default_off"
    too_small = review_queues.auto_confirm_guard({
        "review_bench": {"low_risk": {"miss_rate": 0.0, "sample_size": 50}}})
    assert too_small["proven"] is False and too_small["reason"] == "sample_too_small"
    too_high = review_queues.auto_confirm_guard({
        "review_bench": {"low_risk": {"miss_rate": 0.05, "sample_size": 500}}})
    assert too_high["proven"] is False and too_high["reason"] == "miss_rate_too_high"


def test_switch_setter_refuses_to_enable_without_bench(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    from folith.storage import job_repository as repo

    repo.invalidate_cache()
    job_id = "reviewqueues474001"
    core.save_job_state(job_id, _state())
    with pytest.raises(ValueError, match="Bench"):
        review_queues.set_enabled(job_id, True)
    assert core.load_job_state(job_id).get("auto_confirm_low_risk") is not True

    state = core.load_job_state(job_id)
    state["review_bench"] = {"low_risk": {"miss_rate": 0.004, "sample_size": 400}}
    core.save_job_state(job_id, state)
    assert review_queues.set_enabled(job_id, True)["enabled"] is True
    saved = core.load_job_state(job_id)
    assert saved["auto_confirm_low_risk"] is True
    routes = review_queues.summary(saved)
    assert routes["auto_confirm"]["enabled"] is True
    assert [row["segment_index"] for row in routes["auto_confirmed_segments"]] == [1, 3, 4]


def test_manifest_lists_auto_confirmed_segments_separately(tmp_path, monkeypatch):
    state = _state()
    state["auto_confirm_low_risk"] = True
    state["review_bench"] = {"low_risk": {"miss_rate": 0.004, "sample_size": 400}}
    manifest = assets.build_delivery_manifest(state, "review474000000001")
    assert manifest["review_queues"] == {
        review_queues.MUST_REVIEW: 1,
        review_queues.SPOT_CHECK: 1,
        review_queues.LOW_RISK: 3,
        "all": 5,
    }
    assert manifest["low_risk_auto_confirm"]["enabled"] is True
    assert [row["segment_index"] for row in manifest["auto_confirmed_segments"]] == [1, 3, 4]
    assert [row["segment_id"] for row in manifest["auto_confirmed_segments"]] == [
        "seg-review474000000001-0001", "seg-review474000000001-0003",
        "seg-review474000000001-0004"]
    assert manifest["auto_confirmed_segments"][0]["reasons"] == ["review_current"]


def test_workbench_items_carry_the_queue_and_default_switch_is_disabled(
        qapp, tmp_path, monkeypatch):
    from folith.qt import adapter
    from folith.qt.review_panel import ReviewPanel

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    from folith.storage import job_repository as repo

    repo.invalidate_cache()
    job_id = "reviewqueues474002"
    core.save_job_state(job_id, _state())
    view = adapter.review_queue(job_id)
    assert view["review_queues"]["counts"] == {
        review_queues.MUST_REVIEW: 1,
        review_queues.SPOT_CHECK: 1,
        review_queues.LOW_RISK: 3,
        "all": 5,
    }
    by_id = {item["id"]: item for item in view["queue_items"]}
    assert by_id["missing:segment:0"]["review_queue"] == review_queues.MUST_REVIEW
    finding_queues = {item["review_queue"] for item in view["queue_items"]
                      if item["id"].startswith("finding:")}
    assert finding_queues == {review_queues.MUST_REVIEW, review_queues.SPOT_CHECK}

    panel = ReviewPanel()
    try:
        panel.apply({**view, "entities": []})
        assert panel.auto_confirm_toggle.isChecked() is False
        assert panel.auto_confirm_toggle.isEnabled() is False
        assert panel.queue_filter.button(review_queues.MUST_REVIEW) is not None
        assert "必审" in panel.queue_filter.button(
            review_queues.MUST_REVIEW).text()
    finally:
        panel.deleteLater()
        qapp.processEvents()


def test_auto_confirm_switch_only_enabled_with_bench_proof(qapp):
    from folith.qt.review_panel import ReviewPanel

    view = {
        "queue_items": [], "handled_items": [], "filter_counts": {},
        "readiness": {"label": "待审校", "detail": ""},
        "review_queues": {
            "counts": {"all": 0},
            "auto_confirm": {"enabled": False, "proven": True, "reason": "default_off"},
            "auto_confirmed_segments": [],
        },
    }
    panel = ReviewPanel()
    try:
        seen = []
        panel.autoConfirmToggled.connect(seen.append)
        panel.apply(view)
        assert panel.auto_confirm_toggle.isEnabled() is True
        assert panel.auto_confirm_toggle.isChecked() is False
        panel.auto_confirm_toggle.setChecked(True)
        assert seen == [True]
    finally:
        panel.deleteLater()
        qapp.processEvents()


def test_queue_filter_shows_only_the_selected_team(qapp):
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
        "review_queues": {"counts": {
            "all": 2, review_queues.MUST_REVIEW: 1,
            review_queues.SPOT_CHECK: 0, review_queues.LOW_RISK: 1}},
    }
    panel = ReviewPanel()
    try:
        panel.apply(view)
        panel._expanded = {key: True for key in ("must", "suggested", "reference", "auto")}
        panel.queue_filter.button(review_queues.LOW_RISK).click()
        assert [item["id"] for item in panel._visible] == ["low"]
        panel.queue_filter.button(review_queues.MUST_REVIEW).click()
        assert [item["id"] for item in panel._visible] == ["must"]
    finally:
        panel.deleteLater()
        qapp.processEvents()


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])
