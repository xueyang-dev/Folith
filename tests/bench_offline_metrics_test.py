"""#466: offline Bench metrics beyond #961 -- adherence, consistency, format, cost/noise."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmark.small_sample import run as bench  # noqa: E402
from eval.metrics import external_judges  # noqa: E402

SCRIPT = ROOT / "benchmark" / "small_sample" / "run.py"


def _sample() -> dict:
    return bench.load_sample()


def _report(sample: dict | None = None) -> dict:
    return bench.build_report(sample if sample is not None else _sample())


def test_term_adherence_reports_locked_occurrences_and_failures():
    metrics = _report()["metrics"]["term_adherence"]
    assert metrics["locked_occurrences"] == 18
    assert metrics["translate_occurrences"] == 15
    assert metrics["preserve_occurrences"] == 3
    assert metrics["passed"] == 16
    assert metrics["failed"] == 2
    assert metrics["adherence_rate"] == 0.8889
    assert metrics["forbidden_violations"] == 1
    assert metrics["preserve_failures"] == 1
    by_term = {row["term"]: row for row in metrics["per_term"]}
    assert by_term["ecological restoration"]["rate"] == 0.8
    assert by_term["ecological restoration"]["forbidden_violations"] == 1
    assert by_term["monitoring plan"]["rate"] == 1.0
    assert by_term["native species"]["rate"] == 1.0
    assert by_term["Harbor Commission"]["behavior"] == "preserve"
    assert by_term["Harbor Commission"]["rate"] == 0.6667
    # Existing evaluator block stays intact and is not overwritten.
    assert _report()["metrics"]["terminology"]["locked_term_adoption_rate"] == 0.9333


def test_cross_chapter_consistency_reports_inconsistent_forms():
    consistency = _report()["metrics"]["cross_chapter_consistency"]
    assert consistency["chapters_seen"] == ["ch1", "ch2", "ch3"]
    assert consistency["multi_chapter_terms"] == 4
    assert consistency["consistent_terms"] == 2
    assert consistency["inconsistent_terms"] == 2
    assert consistency["consistency_rate"] == 0.5
    by_term = {row["term"]: row for row in consistency["per_term"]}
    assert by_term["monitoring plan"]["consistent"] is True
    assert by_term["native species"]["consistent"] is True
    assert by_term["ecological restoration"]["consistent"] is False
    assert by_term["ecological restoration"]["chapters"]["ch2"] == [
        "forbidden:生态恢复", "preferred:生态修复",
    ]
    harbor = by_term["Harbor Commission"]
    assert harbor["consistent"] is False
    assert harbor["chapters"] == {
        "ch1": ["source:Harbor Commission"],
        "ch2": ["preferred:海港委员会"],
        "ch3": ["source:Harbor Commission"],
    }

    no_chapters = copy.deepcopy(_sample())
    for segment in no_chapters["segments"]:
        segment.pop("chapter", None)
    result = _report(no_chapters)["metrics"]["cross_chapter_consistency"]
    assert result["chapters_seen"] == ["default"]
    assert result["multi_chapter_terms"] == 0
    assert result["consistency_rate"] is None


def test_format_integrity_checks_tags_placeholders_and_linebreaks():
    baseline = _report()["metrics"]["format_integrity"]
    assert baseline["checked_segments"] == 20
    assert baseline["tag_checks"] == 2
    assert baseline["tag_mismatches"] == 0
    assert baseline["placeholder_checks"] == 1
    assert baseline["placeholder_mismatches"] == 0
    assert baseline["linebreak_checks"] == 0
    assert baseline["integrity_rate"] == 1.0

    damaged = copy.deepcopy(_sample())
    damaged["segments"][0]["replay_target"] = "生态修复始于对场地的调查。"
    damaged["segments"][1]["replay_target"] = "清晰的监测计划能让团队按计划推进。"
    damaged["segments"][2]["source"] += "\nSecond line."
    damaged["segments"][3]["replay_target"] += "<i>extra</i>"
    result = _report(damaged)["metrics"]["format_integrity"]
    assert result["integrity_rate"] == 0.8
    assert result["tag_mismatches"] == 2
    assert result["placeholder_mismatches"] == 1
    assert result["linebreak_mismatches"] == 1
    assert result["violating_segments"] == 4
    by_index = {item["segment_index"]: item for item in result["violations"]}
    assert by_index[0]["missing_tags"] == ["</b>", "<b>"]
    assert by_index[1]["missing_placeholders"] == ["{team}"]
    assert by_index[2]["line_break_mismatch"] is True
    assert by_index[3]["extra_tags"] == ["</i>", "<i>"]


def test_cost_reports_zero_provider_cost_and_labelled_estimates():
    cost = _report()["metrics"]["cost"]
    assert cost["mode"] == "offline-replay"
    assert cost["provider_calls"] == 0
    assert cost["billable_calls"] == 0
    assert cost["observed_cost"] == {"amount": 0.0, "currency": None}
    assert cost["pricing_available"] is False
    assert cost["source_chars"] == 1071
    assert cost["target_chars"] == 343
    assert cost["estimated_prompt_tokens"] == 277
    assert cost["estimated_completion_tokens"] == 93
    assert cost["estimated_total_tokens"] == 370
    assert "not a bill" in cost["token_note"]


def test_repeat_report_records_elapsed_and_metric_noise_range():
    assert _report()["metrics"]["time"]["measured"] is False
    assert "noise_range" not in _report()
    ticks = iter([0.0, 0.010, 1.0, 1.025])
    report = bench.build_repeat_report(
        _sample(), runs=2, timer=lambda: next(ticks))
    time_block = report["metrics"]["time"]
    assert time_block["measured"] is True
    assert time_block["runs"] == 2
    assert time_block["warmup_runs"] == 1
    assert time_block["elapsed_ms"] == [10.0, 25.0]
    assert time_block["min_ms"] == 10.0
    assert time_block["max_ms"] == 25.0
    assert time_block["mean_ms"] == 17.5
    assert time_block["range_ms"] == 15.0
    noise = report["noise_range"]
    assert noise["runs"] == 2
    assert noise["warmup_runs"] == 1
    assert noise["elapsed_ms"] == {"min": 10.0, "max": 25.0, "range": 15.0}
    assert noise["metrics"]["term_adherence.adherence_rate"]["range"] == 0.0
    assert noise["metrics"]["cross_chapter_consistency.consistency_rate"]["range"] == 0.0
    assert noise["metrics"]["format_integrity.integrity_rate"]["range"] == 0.0
    assert noise["metrics"]["cost.billable_calls"]["range"] == 0.0
    assert noise["metrics"]["cost.source_chars"] == {
        "min": 1071.0, "max": 1071.0, "range": 0.0,
    }


def test_repeat_runs_cli_emits_noise_range_and_validates_count():
    env = {**os.environ, "PYTHONIOENCODING": "utf-8",
           "QT_QPA_PLATFORM": "offscreen", "FOLITH_SKIP_ONBOARDING": "1"}
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--repeat-runs", "2"],
        cwd=ROOT, capture_output=True, env=env, check=False)
    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    payload = json.loads(completed.stdout.decode("utf-8"))
    assert payload["noise_range"]["runs"] == 2
    assert payload["metrics"]["time"]["measured"] is True
    elapsed = payload["metrics"]["time"]["elapsed_ms"]
    assert len(elapsed) == 2 and all(value >= 0.0 for value in elapsed)
    assert payload["noise_range"]["elapsed_ms"]["range"] == pytest.approx(
        max(elapsed) - min(elapsed))
    assert payload["noise_range"]["metrics"]["terminology.locked_term_adoption_rate"] == {
        "min": 0.9333, "max": 0.9333, "range": 0.0,
    }

    bad = subprocess.run(
        [sys.executable, str(SCRIPT), "--repeat-runs", "0"],
        cwd=ROOT, capture_output=True, env=env, check=False)
    assert bad.returncode == 2
    assert bad.stdout == b""
    assert "--repeat-runs" in bad.stderr.decode("utf-8")
    assert b"Traceback" not in bad.stderr


def test_bad_chapter_metadata_is_rejected(tmp_path):
    sample = _sample()
    sample["segments"][0]["chapter"] = ""
    with pytest.raises(bench.SampleError, match="chapter"):
        bench.build_report(sample)
    path = tmp_path / "bad-chapter.json"
    path.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8",
           "QT_QPA_PLATFORM": "offscreen", "FOLITH_SKIP_ONBOARDING": "1"}
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--sample", str(path)],
        cwd=ROOT, capture_output=True, env=env, check=False)
    assert completed.returncode == 2
    assert completed.stdout == b""
    assert "chapter" in completed.stderr.decode("utf-8")


def test_external_metric_interfaces_are_documented_not_available_offline():
    interfaces = external_judges.INTERFACES
    assert set(interfaces) == {"MetricX", "CometKiwi", "cross_family_llm_judge"}
    for spec in interfaces.values():
        assert spec["model_required"] is True
        assert spec["available_offline"] is False
        assert spec["reason"]
    assert interfaces["MetricX"]["kind"] == "reference_based"
    assert interfaces["CometKiwi"]["kind"] == "reference_free_qe"
    assert interfaces["cross_family_llm_judge"]["requires_different_model_family"] is True
    assert "human_mqm_labels" in interfaces["cross_family_llm_judge"]["inputs"]


def test_cross_chapter_consistency_keeps_unknown_and_mixed_forms_distinct():
    """#466 B1: unknown translations must not collapse to one consistent form."""
    from eval.metrics import offline_bench

    glossary = [
        {"source": "Widget", "target": "小部件", "preferred": "小部件",
         "forbidden": [], "behavior": "translate", "status": "locked"},
        {"source": "Harbor Commission", "target": "海港委员会",
         "behavior": "preserve", "status": "locked"},
        {"source": "Gadget", "target": "装置", "preferred": "装置",
         "forbidden": ["器具"], "behavior": "translate", "status": "locked"},
    ]
    state = {"pairs": [
        {"source": "Widget runs well.", "target": "零件", "chapter": "ch1"},
        {"source": "Widget runs well.", "target": "设备", "chapter": "ch2"},
        {"source": "Harbor Commission met.", "target": "该委员会", "chapter": "ch1"},
        {"source": "Harbor Commission met.", "target": "这个机构", "chapter": "ch2"},
        {"source": "Gadget works.", "target": "装置和器具", "chapter": "ch1"},
        {"source": "Gadget works.", "target": "装置和器具", "chapter": "ch2"},
    ]}

    result = offline_bench.compute_cross_chapter_consistency(state, glossary)
    by_term = {row["term"]: row for row in result["per_term"]}

    widget = by_term["Widget"]
    assert widget["consistent"] is False
    assert widget["chapters"] == {
        "ch1": ["other:零件"], "ch2": ["other:设备"],
    }
    harbor = by_term["Harbor Commission"]
    assert harbor["consistent"] is False
    assert harbor["chapters"] == {
        "ch1": ["other:该委员会"], "ch2": ["other:这个机构"],
    }
    gadget = by_term["Gadget"]
    assert gadget["consistent"] is False
    mixed = gadget["chapters"]["ch1"]
    assert len(mixed) == 1 and mixed[0].startswith("mixed:")
    assert "preferred:装置" in mixed[0]
    assert "forbidden:器具" in mixed[0]
    assert gadget["chapters"]["ch2"] == mixed
    assert result["multi_chapter_terms"] == 3
    assert result["consistent_terms"] == 0
    assert result["consistency_rate"] == 0.0


def test_repeat_report_warms_up_before_timing_and_excludes_cold_import(monkeypatch):
    """#466 B2: a slow first lazy import must be warm-up, not timed noise."""
    now = {"seconds": 0.0}
    calls: list[int] = []

    def fake_timer() -> float:
        return now["seconds"]

    def fake_build_report(sample: dict) -> dict:
        calls.append(1)
        # The first build simulates lazy core/eval imports; later runs are warm.
        now["seconds"] += 0.4 if len(calls) == 1 else 0.004
        return {"metrics": {"term_adherence": {"adherence_rate": 0.5}}}

    monkeypatch.setattr(bench, "build_report", fake_build_report)
    report = bench.build_repeat_report(_sample(), runs=2, timer=fake_timer)

    assert len(calls) == 3
    assert report["metrics"]["time"]["elapsed_ms"] == [4.0, 4.0]
    assert report["metrics"]["time"]["warmup_runs"] == 1
    assert report["noise_range"]["elapsed_ms"] == {
        "min": 4.0, "max": 4.0, "range": 0.0,
    }

def test_entity_consistency_reports_preferred_adherence_and_chapters():
    report = _report(bench.load_sample(suite=bench.SUITE_ENTITY_CONSISTENCY))
    entity = report["metrics"]["entity_consistency"]
    assert entity["chapters_seen"] == ["ch1", "ch2", "ch3"]
    assert entity["entities_checked"] == 2
    assert entity["occurrences"] == 7
    assert entity["preferred_occurrences"] == 3
    assert entity["failed"] == 4
    assert entity["adherence_rate"] == 0.4286
    assert entity["conflicting_entities"] == 2
    assert entity["multi_chapter_entities"] == 2
    assert entity["consistent_entities"] == 0
    assert entity["inconsistent_entities"] == 2
    assert entity["consistency_rate"] == 0.0
    by_source = {row["source"]: row for row in entity["per_entity"]}
    assert by_source["Mara"]["rate"] == 0.5
    assert by_source["Mara"]["conflict"] is True
    assert by_source["Mara"]["chapters"] == {
        "ch1": ["variant:马拉"],
        "ch2": ["preferred:玛拉"],
        "ch3": ["variant:马拉"],
    }
    assert by_source["Crown"]["rate"] == 0.3333
    assert by_source["Crown"]["conflict"] is True
    assert by_source["Crown"]["chapters"] == {
        "ch2": ["variant:皇冠"],
        "ch3": ["preferred:皇冠出版社"],
    }

    # The original 20-segment sample has no entity registry and stays empty.
    smoke = _report()["metrics"]["entity_consistency"]
    assert smoke["entities_checked"] == 0
    assert smoke["occurrences"] == 0
    assert smoke["adherence_rate"] is None
    assert smoke["consistency_rate"] is None
    assert smoke["per_entity"] == []


def test_entity_consistency_keeps_unknown_and_mixed_forms_as_failures():
    from eval.metrics import offline_bench

    registry = [{
        "id": "entity-widget",
        "source_form": "Widget",
        "preferred_target": "小部件",
        "entity_type": "named_object",
        "behavior": "translate",
        "status": "locked",
        "provenance": "human_locked",
        "observations": [
            {"target": "零件", "segment_id": 0,
             "provenance": "generated_observation"},
            {"target": "设备", "segment_id": 1,
             "provenance": "generated_observation"},
        ],
    }]
    state = {"pairs": [
        {"source": "Widget runs well.", "target": "零件", "chapter": "ch1"},
        {"source": "Widget runs well.", "target": "设备", "chapter": "ch2"},
        {"source": "Widget runs well.", "target": "小部件和零件",
         "chapter": "ch3"},
        {"source": "Widget runs well.", "target": "神秘装置", "chapter": "ch4"},
    ]}
    result = offline_bench.compute_entity_consistency(state, registry)
    row = result["per_entity"][0]
    assert result["occurrences"] == 4
    assert result["preferred_occurrences"] == 0
    assert result["failed"] == 4
    assert result["adherence_rate"] == 0.0
    assert row["consistent"] is False
    assert row["chapters"]["ch1"] == ["variant:零件"]
    assert row["chapters"]["ch2"] == ["variant:设备"]
    mixed = row["chapters"]["ch3"]
    assert len(mixed) == 1 and mixed[0].startswith("mixed:")
    assert "preferred:小部件" in mixed[0] and "variant:零件" in mixed[0]
    assert row["chapters"]["ch4"] == ["other:神秘装置"]
