"""#475: offline HIR/miss-rate measurement and routing threshold calibration."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

import core
from eval.metrics import review_routing as routing
from folith import review_queues

ROOT = Path(__file__).resolve().parents[1]
COMMITTED_JSON = (ROOT / "docs" / "evidence"
                  / "review-routing-calibration-fixture-v1.json")
EVIDENCE_DIR = ROOT / "eval" / "review_evidence"
HASHED_FIXTURES = {
    "samples.jsonl": "dataset_sha256",
    "annotations.json": "annotation_sha256",
}


def _queue_state(count: int = 2) -> dict:
    state = core.new_job_state("routing-475.docx")
    pairs = [
        {"source": f"source-{index}", "target": f"译文-{index}"}
        for index in range(count)
    ]
    state.update(
        p1_done=True, p2_done=True, review_mode="risk_selective",
        translation_core_review_required=True,
        paras=[pair["source"] for pair in pairs], pairs=pairs,
        findings=[], review_evidence=[{
            "phase": "formal_review", "review_event_id": "event-475",
            "segment_ids": list(range(count)), "decision": "pass",
        }],
    )
    return state


def test_review_queue_threshold_and_spot_rate_are_configurable_without_changing_defaults():
    state = _queue_state(2)
    state["pairs"][0]["tm_match"] = "fuzzy"
    state["pairs"][0]["tm_score"] = 0.72

    default = review_queues.classify(state, job_id="routing-475")
    assert default["segments"]["0"]["queue"] == review_queues.MUST_REVIEW
    assert "tm_fuzzy" in default["segments"]["0"]["reasons"]
    assert default["spot_rate"] == review_queues.SPOT_SAMPLE_RATE

    above = review_queues.classify(
        state, job_id="routing-475", threshold=0.30, spot_rate=1.0)
    assert above["segments"]["0"]["queue"] == review_queues.SPOT_CHECK
    assert above["segments"]["1"]["queue"] == review_queues.SPOT_CHECK
    assert above["spot_rate"] == 1.0

    no_spot = review_queues.classify(
        state, job_id="routing-475", threshold=0.30, spot_rate=0.0)
    assert no_spot["segments"]["0"]["queue"] == review_queues.LOW_RISK
    assert no_spot["counts"][review_queues.SPOT_CHECK] == 0


def test_routing_measurement_reports_real_fixture_numbers_and_does_not_claim_acceptance():
    report = routing.build_report()
    assert report["kind"] == routing.KIND
    assert report["fixture"]["samples"] == 18
    assert report["fixture"]["serious_errors"] == 12
    assert report["fixture"]["clean_controls"] == 6
    assert report["fixture"]["fixture_only"] is True
    assert report["fixture"]["mqm_major_or_worse_labels"] is False

    always = report["arms"]["always"]
    assert always["counts"] == {
        review_queues.MUST_REVIEW: 12,
        review_queues.SPOT_CHECK: 1,
        review_queues.LOW_RISK: 5,
        "all": 18,
    }
    assert always["serious_total"] == 12
    assert always["serious_missed"] == 0
    assert always["zero_serious_misses"] is True
    assert always["human_review_segments"] == 13
    assert always["human_review_rate"] == 0.7222
    assert always["human_reviews_per_1000_segments"] == 722.2222

    selective = report["arms"]["risk_selective"]
    assert selective["counts"] == {
        review_queues.MUST_REVIEW: 9,
        review_queues.SPOT_CHECK: 1,
        review_queues.LOW_RISK: 8,
        "all": 18,
    }
    assert selective["serious_missed"] == 3
    assert selective["serious_miss_rate"] == 0.25
    assert selective["missed_by_category"] == {"mistranslation": 1, "omission": 2}
    assert selective["human_review_segments"] == 10
    assert selective["human_review_rate"] == 0.5556
    assert selective["human_reviews_per_1000_segments"] == 555.5556
    assert selective["clean_segments_human_reviewed"] == 1

    assert report["acceptance"]["acceptance_claimed"] is False
    assert report["acceptance"]["zero_misses_of_mqm_major_or_worse"]["status"] == \
        "not_measurable"
    assert report["acceptance"]["same_miss_rate_hir_reduction_vs_0_8_x"]["status"] == \
        "not_measurable"
    assert report["acceptance"]["gaps"]

    always_cal = report["calibration"]["always"]
    selective_cal = report["calibration"]["risk_selective"]
    assert len(always_cal["grid"]) == 30
    assert len(selective_cal["grid"]) == 30
    assert always_cal["best_zero_miss"]["threshold"] == 0.32
    assert always_cal["best_zero_miss"]["spot_rate"] == 0.10
    assert always_cal["best_zero_miss"]["serious_missed"] == 0
    assert always_cal["best_zero_miss"]["human_review_segments"] == 13
    assert selective_cal["zero_miss_configs"] == 0
    assert selective_cal["best_zero_miss"] is None
    current_row = next(row for row in selective_cal["grid"]
                       if row["threshold"] == 0.25 and row["spot_rate"] == 0.10)
    assert current_row["counts"] == selective["counts"]
    assert current_row["serious_missed"] == selective["serious_missed"]
    assert current_row["human_review_segments"] == \
        selective["human_review_segments"]
    # Raising the threshold above the reviewer-finding weight loses 3 serious
    # errors even after full review; the fixture sweep records it rather than
    # recommending a lower HIR by hiding errors.
    high = next(row for row in always_cal["grid"]
                if row["threshold"] == 0.33 and row["spot_rate"] == 0.10)
    assert high["serious_missed"] == 3
    assert high["human_review_segments"] == 10

    markdown = routing.render_markdown(report)
    assert "Fixture-only measurement" in markdown
    assert "not_measurable" in markdown
    assert "13/18" in markdown and "10/18" in markdown
    assert "0.7222" in markdown and "0.5556" in markdown


def test_measurement_is_deterministic_and_matches_committed_fixture_report():
    first = routing.build_report()
    second = routing.build_report()
    assert first == second
    assert json.loads(
        json.dumps(first, ensure_ascii=False, sort_keys=True)) == first
    assert COMMITTED_JSON.is_file()
    committed = json.loads(COMMITTED_JSON.read_text(encoding="utf-8"))
    assert committed == first


def _git_attr(attr: str, paths: list[str]) -> dict[str, str]:
    try:
        result = subprocess.run(
            ["git", "-C", str(ROOT), "check-attr", attr, "--", *paths],
            capture_output=True, text=True, check=False)
    except OSError:
        return {}
    if result.returncode != 0:
        return {}
    values: dict[str, str] = {}
    for line in result.stdout.splitlines():
        path, separator, value = line.rpartition(f": {attr}: ")
        if separator:
            values[path] = value
    return values


def test_review_evidence_fixtures_are_pinned_to_lf_checkout():
    paths = [f"eval/review_evidence/{name}" for name in HASHED_FIXTURES]
    values = _git_attr("eol", paths)
    if not values:
        pytest.skip("读不到 git 属性（不在 git 检出中）")
    assert all(values.get(path) == "lf" for path in paths), values


def test_review_evidence_hashes_match_lf_normalized_windows_checkout():
    committed = json.loads(
        COMMITTED_JSON.read_text(encoding="utf-8"))["fixture"]
    for name, key in HASHED_FIXTURES.items():
        raw = (EVIDENCE_DIR / name).read_bytes()
        assert b"\r\n" not in raw, f"{name} 入库内容应为 LF"
        # Windows 默认 core.autocrlf 会把 LF 检出成 CRLF，哈希就变了；
        # .gitattributes 的 eol=lf 让检出保持 LF，这里模拟该归一化结果。
        windows_checkout = raw.replace(b"\n", b"\r\n")
        assert hashlib.sha256(windows_checkout).hexdigest() != committed[key]
        normalized = windows_checkout.replace(b"\r\n", b"\n")
        assert hashlib.sha256(normalized).hexdigest() == committed[key]
