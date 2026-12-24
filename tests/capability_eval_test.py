"""#975 E1: offline tests for the capability rubric eval contract and scorers."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.capability import (  # noqa: E402
    CAPABILITIES, CAPABILITY_KEYS, DEFAULT_JUDGE_SPECS,
    FAILURE_ATTRIBUTIONS, FAILURE_ATTRIBUTION_KEYS,
    JudgeConfigurationError, build_judge_prompt, load_hypotheses, load_items,
    score_assertion, score_deterministic, score_item, score_items,
    score_rubric, validate_capability_item,
    validate_judge_response, validate_judge_specs,
)
from eval.capability import run as capability_run  # noqa: E402

FIXTURES = ROOT / "eval" / "capability" / "fixtures"


def _criterion(cid="c1", description="Meets the rubric requirement.", **extra):
    return {"criterion_id": cid, "description": description, **extra}


def _item(*, deterministic=None, rubric=None, **extra):
    base = {
        "schema_version": "capability-eval-v1",
        "id": "t-1",
        "capability": "contextual_sense",
        "source": "The regime of visibility shapes what a community can sense.",
        "deterministic": deterministic or [{
            "id": "d1", "type": "term_set",
            "terms": [{"name": "visibility", "allowed": ["可见性", "可视性"],
                       "forbidden": ["政权"]}],
        }],
        "rubric": rubric or [_criterion()],
    }
    base.update(extra)
    return base


def _judge_response(target="候选译文", *, verdict="pass", cid="c1", **extra):
    row = {
        "verdict": verdict,
        "criteria": [{
            "criterion_id": cid, "verdict": verdict, "quote": target,
            "quote_source": "target", "reason": "checked against rubric",
        }],
    }
    row.update(extra)
    return row


# ---------------------------------------------------------------------------
# contract / fixture
# ---------------------------------------------------------------------------

def test_contract_has_seven_capabilities_and_four_attributions():
    assert len(CAPABILITIES) == 7
    assert len(CAPABILITY_KEYS) == 7 and len(set(CAPABILITY_KEYS)) == 7
    assert len(FAILURE_ATTRIBUTIONS) == 4
    assert len(FAILURE_ATTRIBUTION_KEYS) == 4
    assert "语境分译" in dict(CAPABILITIES).values()
    assert "需译后回查" in dict(FAILURE_ATTRIBUTIONS).values()
    schema = json.loads(
        (ROOT / "eval" / "capability" / "schema.json").read_text(encoding="utf-8"))
    assert set(schema["properties"]["capability"]["enum"]) == set(CAPABILITY_KEYS)
    assert set(schema["properties"]["failure_attribution"]["enum"]) == set(
        FAILURE_ATTRIBUTION_KEYS)


def test_synthetic_fixture_loads_and_covers_all_slices_and_attributions():
    items = load_items(FIXTURES / "synthetic_items.jsonl")
    hypotheses = load_hypotheses(FIXTURES / "synthetic_hypotheses.jsonl")
    assert len(items) == 8 and len(hypotheses) == 8
    assert {item["capability"] for item in items} == set(CAPABILITY_KEYS)
    assert {item["failure_attribution"] for item in items} == set(
        FAILURE_ATTRIBUTION_KEYS)
    assert all(item["id"] in hypotheses for item in items)
    assert {item["id"] for item in items} >= {
        "syn-context-01", "syn-term-01", "syn-syntax-01", "syn-contrast-01",
        "syn-imagery-01", "syn-intertext-01", "syn-modality-01",
    }


@pytest.mark.parametrize("overrides,needle", [
    ({"capability": "unknown"}, "unknown capability"),
    ({"failure_attribution": "other"}, "failure_attribution"),
    ({"deterministic": []}, "deterministic"),
    ({"rubric": []}, "rubric"),
    ({"deterministic": [{"type": "regex", "pattern": "x"}]}, "unknown assertion"),
])
def test_contract_rejects_invalid_items(overrides, needle):
    item = _item()
    item.update(overrides)
    with pytest.raises(ValueError, match=needle):
        validate_capability_item(item)


def test_loader_rejects_duplicate_ids_and_accepts_json_object(tmp_path):
    item = _item()
    with pytest.raises(ValueError, match="duplicate item id"):
        from eval.capability.contract import validate_items
        validate_items([item, dict(item)])
    path = tmp_path / "items.json"
    path.write_text(json.dumps({"items": [item]}, ensure_ascii=False), encoding="utf-8")
    assert load_items(path)[0]["id"] == "t-1"


# ---------------------------------------------------------------------------
# deterministic assertions: right/wrong/multiple valid renderings
# ---------------------------------------------------------------------------

def test_term_set_accepts_alternatives_and_rejects_forbidden_or_missing():
    assertion = {
        "id": "terms", "type": "term_set",
        "terms": [{"name": "visibility", "allowed": ["可见性", "可视性"],
                   "forbidden": ["政权"]}],
    }
    assert score_assertion(assertion, "可见性的机制很重要。")["passed"] is True
    assert score_assertion(assertion, "可视性的机制很重要。")["passed"] is True
    assert score_assertion(assertion, "政权塑造了感知。")["passed"] is False
    assert score_assertion(assertion, "某种机制塑造了感知。")["passed"] is False


def test_determiner_check_preserves_hedging_and_rejects_stronger_claim():
    assertion = {
        "id": "hedge", "type": "determiner", "allowed": ["可能", "或许"],
        "forbidden": ["必然", "肯定"],
    }
    assert score_assertion(assertion, "数据可能说明风险。")["passed"] is True
    assert score_assertion(assertion, "数据或许说明风险。")["passed"] is True
    assert score_assertion(assertion, "数据必然说明风险。")["passed"] is False
    assert score_assertion(assertion, "数据说明风险。")["passed"] is False


def test_quotes_check_allows_multiple_styles_and_requires_real_quoted_content():
    assertion = {
        "id": "quotes", "type": "quotes",
        "allowed_pairs": [["“", "”"], ["「", "」"]],
        "forbidden_pairs": [['"', '"']],
        "required_quoted": [{"allowed_contents": ["potential", "潜能"]}],
    }
    assert score_assertion(assertion, "概念的“potential”不是本质。")["passed"] is True
    assert score_assertion(assertion, "概念的「潜能」不是本质。")["passed"] is True
    # ASCII double quotes are a forbidden quote style.
    assert score_assertion(assertion, '概念的"potential"不是本质。')["passed"] is False
    # Quoted term missing even though unquoted content exists.
    assert score_assertion(assertion, "概念的潜在可能性不是本质。")["passed"] is False


def test_entity_check_accepts_alias_and_rejects_wrong_entity():
    assertion = {
        "id": "ent", "type": "entity", "allowed": ["尼采", "Nietzsche"],
        "forbidden": ["作者"],
    }
    assert score_assertion(assertion, "尼采写道。")["passed"] is True
    assert score_assertion(assertion, "Nietzsche wrote it.")["passed"] is True
    assert score_assertion(assertion, "作者写道。")["passed"] is False
    assert score_assertion(assertion, "某人写道。")["passed"] is False


def test_combined_deterministic_requires_every_assertion():
    item = _item(deterministic=[
        {"id": "e", "type": "entity", "allowed": ["尼采"], "forbidden": ["作者"]},
        {"id": "q", "type": "quotes", "allowed_pairs": [["“", "”"]],
         "forbidden_pairs": [['"', '"']],
         "required_quoted": [{"allowed_contents": ["potential"]}]},
        {"id": "d", "type": "determiner", "allowed": ["可能"],
         "forbidden": ["必然"]},
        {"id": "t", "type": "term_set", "terms": [
            {"allowed": ["可见性"], "forbidden": ["政权"]}]},
    ])
    good = "尼采说“potential”的可见性可能被低估。"
    bad = '尼采说"potential"的可见性必然被低估。'
    assert score_deterministic(item, good)["passed"] is True
    result = score_deterministic(item, bad)
    assert result["passed"] is False
    assert "d" in result["failed_assertion_ids"]
    assert "q" in result["failed_assertion_ids"]


def test_multiple_equivalent_translations_both_pass_deterministic_and_rubric():
    item = _item(
        id="multi",
        deterministic=[{
            "type": "term_set",
            "terms": [{"allowed": ["观看方式", "看待方式"],
                       "forbidden": ["政体", "政权"]}],
        }],
    )
    valid_a = "这里的“regime”是一种观看方式。"
    valid_b = "此处“regime”指一种看待方式。"
    assert score_deterministic(item, valid_a)["passed"] is True
    assert score_deterministic(item, valid_b)["passed"] is True

    def transport(spec, _system, user):
        payload = json.loads(user)
        return _judge_response(payload["hypothesis"], verdict="pass")

    first = score_item(item, valid_a, transport=transport)
    second = score_item(item, valid_b, transport=transport)
    assert first["passed"] is True and second["passed"] is True


def test_empty_hypothesis_fails_deterministic_assertions():
    item = _item()
    result = score_deterministic(item, "")
    assert result["passed"] is False
    assert result["failed_assertion_ids"] == ["d1"]


# ---------------------------------------------------------------------------
# judge configuration, blind prompt, citations, failures
# ---------------------------------------------------------------------------

def test_judge_specs_require_two_distinct_vendors():
    specs = validate_judge_specs(DEFAULT_JUDGE_SPECS)
    assert len(specs) == 2
    assert specs[0]["vendor"] != specs[1]["vendor"]
    duplicate = [DEFAULT_JUDGE_SPECS[0], dict(DEFAULT_JUDGE_SPECS[1], vendor="DeepSeek")]
    with pytest.raises(JudgeConfigurationError, match="different vendors"):
        validate_judge_specs(duplicate)
    with pytest.raises(JudgeConfigurationError, match="exactly two"):
        validate_judge_specs(DEFAULT_JUDGE_SPECS[:1])


def test_judge_prompt_is_blind_to_group_and_contains_rubric_and_candidate():
    item = _item(group="GROUP-SECRET-ALPHA", id="t-blind")
    system, user = build_judge_prompt(item, "候选译文")
    assert "GROUP-SECRET-ALPHA" not in system + user
    assert "t-blind" not in system + user
    payload = json.loads(user)
    assert payload["source"] == item["source"]
    assert payload["hypothesis"] == "候选译文"
    assert payload["rubric"][0]["criterion_id"] == "c1"
    assert "citation" in system.lower() or "quote" in system.lower()


def test_valid_two_judge_responses_pass_with_exact_citations():
    item = _item(rubric=[_criterion()])
    seen_vendors = []

    def transport(spec, _system, user):
        payload = json.loads(user)
        seen_vendors.append(spec["vendor"])
        quote = payload["hypothesis"] if spec["vendor"] == DEFAULT_JUDGE_SPECS[0]["vendor"] else payload["source"]
        side = "target" if spec["vendor"] == DEFAULT_JUDGE_SPECS[0]["vendor"] else "source"
        return {
            "verdict": "pass",
            "criteria": [{
                "criterion_id": "c1", "verdict": "pass",
                "quote": quote, "quote_source": side, "reason": "supported",
            }],
        }

    result = score_rubric(item, "合规的候选译文", transport=transport)
    assert result["passed"] is True and result["status"] == "pass"
    assert result["agreement"] is True
    assert sorted(seen_vendors) == sorted(
        spec["vendor"] for spec in DEFAULT_JUDGE_SPECS)
    assert all(judge["status"] == "pass" for judge in result["judges"])


def test_fabricated_citation_or_missing_criteria_is_judge_failure():
    item = _item()
    fabricated = {
        "verdict": "pass",
        "criteria": [{
            "criterion_id": "c1", "verdict": "pass",
            "quote": "这句话不在译文或原文里", "quote_source": "target",
            "reason": "invented",
        }],
    }
    parsed, errors = validate_judge_response(fabricated, item, "候选译文")
    assert parsed is None
    assert any("citation_not_found" in error for error in errors)

    def transport(_spec, _system, _user):
        return fabricated

    result = score_rubric(item, "候选译文", transport=transport)
    assert result["passed"] is False and result["status"] == "judge_failed"
    assert result["judge_errors"]
    assert all(judge["status"] == "error" for judge in result["judges"])


@pytest.mark.parametrize("raw", [
    "not json at all",
    {"verdict": "maybe", "criteria": []},
    {"verdict": "pass", "criteria": [
        {"criterion_id": "c1", "verdict": "pass",
         "quote": "合规", "quote_source": "target"}]},
    {"verdict": "pass", "criteria": [
        {"criterion_id": "other", "verdict": "pass",
         "quote": "合规", "quote_source": "target", "reason": "x"}]},
])
def test_malformed_judge_responses_are_errors_not_passes(raw):
    item = _item()
    parsed, errors = validate_judge_response(raw, item, "合规")
    assert parsed is None and errors
    result = score_rubric(item, "合规", transport=lambda *_args: raw)
    assert result["passed"] is False and result["status"] == "judge_failed"


def test_judge_exception_and_missing_transport_are_recorded_as_failures():
    item = _item()

    def boom(_spec, _system, _user):
        raise TimeoutError("judge timed out")

    failed = score_rubric(item, "合规", transport=boom)
    assert failed["passed"] is False and failed["status"] == "judge_failed"
    assert any("TimeoutError" in error for error in failed["judge_errors"])
    missing = score_rubric(item, "合规", transport=None)
    assert missing["passed"] is False and missing["status"] == "judge_failed"
    assert all("judge_transport_unavailable" in judge["errors"]
               for judge in missing["judges"])


def test_judge_disagreement_is_not_a_pass_and_failure_attribution_is_kept():
    item = _item(rubric=[_criterion(failure_attribution="needs_context_decision")])

    def transport(spec, _system, user):
        payload = json.loads(user)
        if spec["vendor"] == DEFAULT_JUDGE_SPECS[0]["vendor"]:
            return _judge_response(payload["hypothesis"], verdict="pass")
        return {
            "verdict": "fail",
            "failure_attribution": "needs_context_decision",
            "criteria": [{
                "criterion_id": "c1", "verdict": "fail",
                "quote": payload["hypothesis"], "quote_source": "target",
                "reason": "sense is wrong",
                "failure_attribution": "needs_context_decision",
            }],
        }

    result = score_item(item, "合规的译文", transport=transport)
    assert result["passed"] is False
    assert result["status"] == "fail"
    assert result["rubric"]["status"] == "disagreement"
    assert result["failure_attribution"] == "needs_context_decision"


def test_score_item_without_judges_is_explicitly_deterministic_only():
    item = _item()
    result = score_item(item, "可见性的机制")
    assert result["passed"] is True
    assert result["status"] == "deterministic_only_pass"
    assert result["rubric"]["ran"] is False
    assert result["rubric"]["status"] == "not_run"
    failed = score_item(item, "政权的机制")
    assert failed["passed"] is False
    assert failed["failure_attribution"] == "needs_deep_semantic_review"


def test_score_items_summary_and_replay_cli(tmp_path):
    items = load_items(FIXTURES / "synthetic_items.jsonl")
    hypotheses = load_hypotheses(FIXTURES / "synthetic_hypotheses.jsonl")
    scored = score_items(items, hypotheses)
    assert scored["summary"]["total"] == 8
    assert scored["summary"]["pass_rate"] == 0.0
    assert scored["summary"]["deterministic_only"]["total"] == 8
    assert scored["summary"]["deterministic_only"]["passed"] == 8
    assert scored["summary"]["deterministic_only"]["pass_rate"] == 1.0
    assert scored["summary"]["two_judge"]["total"] == 0
    assert set(scored["summary"]["capabilities"]) == set(CAPABILITY_KEYS)
    assert set(scored["summary"]["failure_attributions"]) == set(
        FAILURE_ATTRIBUTION_KEYS)
    assert all(row["passed"] for row in scored["results"])

    output = tmp_path / "scored.json"
    rc = capability_run.main([
        "score", "--items", str(FIXTURES / "synthetic_items.jsonl"),
        "--hypotheses", str(FIXTURES / "synthetic_hypotheses.jsonl"),
        "--judge-responses", str(FIXTURES / "synthetic_judge_responses.json"),
        "--output", str(output),
    ])
    assert rc == 0
    replay = json.loads(output.read_text(encoding="utf-8"))
    assert replay["summary"]["passed"] == 8
    assert replay["summary"]["pass_rate"] == 1.0
    assert replay["summary"]["two_judge"]["total"] == 8
    assert all(row["status"] == "pass" for row in replay["results"])

    bad_hypotheses = dict(hypotheses)
    bad_hypotheses["syn-context-01"] = {"hypothesis": "这里的政权是一种观看方式。"}
    bad = score_items(items, bad_hypotheses)
    failed = next(row for row in bad["results"]
                  if row["item_id"] == "syn-context-01")
    assert failed["passed"] is False
    assert failed["failure_attribution"] == "needs_context_decision"
    assert bad["summary"]["deterministic_only"]["failed"] == 1
    assert bad["summary"]["deterministic_only"]["pass_rate"] == 0.875
    assert bad["summary"]["failure_attributions"]["needs_context_decision"] == 1

    rc_validate = capability_run.main([
        "validate", "--items", str(FIXTURES / "synthetic_items.jsonl")])
    assert rc_validate == 0


# ---------------------------------------------------------------------------
# #975 rework: judge consistency, repeated runs, exclusions, term matching,
# separated pass-rate buckets
# ---------------------------------------------------------------------------

def test_judge_overall_pass_with_failed_required_criterion_is_judge_failure():
    item = _item(rubric=[_criterion(required=True)])
    contradictory = {
        "verdict": "pass",
        "criteria": [{
            "criterion_id": "c1", "verdict": "fail", "quote": "候选译文",
            "quote_source": "target", "reason": "required criterion failed",
        }],
    }
    parsed, errors = validate_judge_response(contradictory, item, "候选译文")
    assert parsed is None
    assert any("contradict" in error or "mismatch" in error for error in errors)

    def transport(_spec, _system, _user):
        return contradictory

    result = score_rubric(item, "候选译文", transport=transport)
    assert result["passed"] is False
    assert result["status"] == "judge_failed"
    assert all(judge["status"] == "error" for judge in result["judges"])
    combined = score_item(item, "候选译文", transport=transport)
    assert combined["passed"] is False
    assert combined["status"] == "judge_failed"


def test_judge_overall_fail_with_all_criteria_passing_is_judge_failure():
    item = _item(rubric=[_criterion(required=True)])
    contradictory = {
        "verdict": "fail",
        "criteria": [{
            "criterion_id": "c1", "verdict": "pass", "quote": "候选译文",
            "quote_source": "target", "reason": "all criteria pass",
        }],
    }
    parsed, errors = validate_judge_response(contradictory, item, "候选译文")
    assert parsed is None
    assert any("contradict" in error or "mismatch" in error for error in errors)


def test_load_hypotheses_keeps_all_runs_and_reports_per_item_consistency(tmp_path):
    item = _item(id="runs-1")
    path = tmp_path / "runs.jsonl"
    rows = [
        {"item_id": "runs-1", "run_index": 0, "hypothesis": "可见性的机制。"},
        {"item_id": "runs-1", "run_index": 1, "hypothesis": "可见性的作用。"},
        {"item_id": "runs-1", "run_index": 2, "hypothesis": "某种机制。"},
    ]
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
                    encoding="utf-8")
    loaded = load_hypotheses(path)
    scored = score_items([item], loaded)
    assert len(scored["results"]) == 3
    assert sorted(row["run_index"] for row in scored["results"]) == [0, 1, 2]
    entry = scored["summary"]["item_consistency"]["runs-1"]
    assert entry["run_count"] == 3
    assert entry["passed_runs"] == 2
    assert entry["failed_runs"] == 1
    assert entry["consistent"] is False
    assert "runs-1" in scored["summary"]["inconsistent_items"]


def test_load_hypotheses_rejects_duplicate_item_run_index(tmp_path):
    path = tmp_path / "duplicate-runs.jsonl"
    rows = [
        {"item_id": "runs-1", "run_index": 1, "hypothesis": "第一遍。"},
        {"item_id": "runs-1", "run_index": 1, "hypothesis": "重复同一次。"},
    ]
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
                    encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_hypotheses(path)


def test_missing_translation_and_judge_failure_are_not_in_pass_rate_or_attribution():
    good = _item(id="good", failure_attribution="needs_context_decision")
    missing = _item(id="missing", failure_attribution="needs_deep_semantic_review")
    judge_fail = _item(id="judgefail", failure_attribution="needs_context_decision")
    hypotheses = {
        "good": {"hypothesis": "可见性的机制。"},
        "judgefail": {"hypothesis": "judge-boom"},
    }

    def transport(_spec, _system, user):
        payload = json.loads(user)
        if payload["hypothesis"] == "judge-boom":
            raise TimeoutError("judge down")
        return _judge_response(payload["hypothesis"], verdict="pass")

    scored = score_items([good, missing, judge_fail], hypotheses,
                         transport=transport)
    by_id = {row["item_id"]: row for row in scored["results"]}
    assert by_id["missing"]["status"] == "missing_translation"
    assert by_id["missing"]["passed"] is False
    assert by_id["missing"]["failure_attribution"] == ""
    assert by_id["judgefail"]["status"] == "judge_failed"
    assert by_id["judgefail"]["failure_attribution"] == ""
    summary = scored["summary"]
    assert summary["total"] == 3
    assert summary["missing_translations"] == 1
    assert summary["judge_failures"] == 1
    assert summary["pass_rate"] == 1.0
    assert summary["failure_attributions"]["needs_context_decision"] == 0
    assert summary["failure_attributions"]["needs_deep_semantic_review"] == 0


def test_forbidden_term_inside_allowed_longer_term_is_not_a_hit():
    assertion = {
        "id": "overlap", "type": "term_set",
        "terms": [{"name": "agent", "allowed": ["人工智能体"],
                   "forbidden": ["智能体"]}],
    }
    allowed_only = score_assertion(assertion, "这里是人工智能体。")
    assert allowed_only["passed"] is True
    standalone = score_assertion(assertion, "人工智能体不是智能体。")
    assert standalone["passed"] is False


def test_latin_terms_match_at_word_boundaries_while_cjk_stays_substring():
    latin_allowed = {
        "id": "latin-allowed", "type": "entity",
        "name": "Ann", "allowed": ["Ann"],
    }
    assert score_assertion(latin_allowed, "Ann reported the annual results.")[
        "passed"] is True
    assert score_assertion(latin_allowed, "annual report")["passed"] is False
    assert score_assertion(latin_allowed, "Joann wrote.")["passed"] is False
    assert score_assertion(latin_allowed, "Ann写道。")["passed"] is True

    latin_forbidden = {
        "id": "latin-forbidden", "type": "term_set",
        "terms": [{"name": "Ann", "allowed": ["Bob"],
                   "forbidden": ["Ann"], "required": False}],
    }
    assert score_assertion(latin_forbidden, "annual report")["passed"] is True
    assert score_assertion(latin_forbidden, "Ann wrote.")["passed"] is False

    cjk = {
        "id": "cjk", "type": "term_set",
        "terms": [{"name": "人工智能", "allowed": ["人工智能"]}],
    }
    assert score_assertion(cjk, "人工智能体")["passed"] is True


def test_summary_separates_deterministic_only_and_two_judge_pass_rates():
    from eval.capability.scorer import summarize_results
    item = _item()
    det_pass = score_item(item, "可见性的机制。")
    det_pass2 = score_item(item, "可见性的机制。")
    assert det_pass["status"] == "deterministic_only_pass"

    def fail_transport(_spec, _system, user):
        payload = json.loads(user)
        return {
            "verdict": "fail",
            "failure_attribution": "needs_context_decision",
            "criteria": [{
                "criterion_id": "c1", "verdict": "fail",
                "quote": payload["hypothesis"], "quote_source": "target",
                "reason": "rubric failed",
                "failure_attribution": "needs_context_decision",
            }],
        }

    judged_fail = score_item(item, "可见性的机制。", transport=fail_transport)
    summary = summarize_results([det_pass, det_pass2, judged_fail])
    assert summary["total"] == 3
    assert summary["two_judge"]["total"] == 1
    assert summary["two_judge"]["passed"] == 0
    assert summary["two_judge"]["pass_rate"] == 0.0
    assert summary["deterministic_only"]["total"] == 2
    assert summary["deterministic_only"]["passed"] == 2
    assert summary["deterministic_only"]["pass_rate"] == 1.0
    assert summary["pass_rate"] == 0.0


def test_cli_scores_three_runs_for_same_item_and_reports_consistency(tmp_path):
    items = load_items(FIXTURES / "synthetic_items.jsonl")
    item = next(row for row in items if row["id"] == "syn-context-01")
    items_path = tmp_path / "items.jsonl"
    items_path.write_text(json.dumps(item, ensure_ascii=False) + "\n",
                          encoding="utf-8")
    hypothesis = "这里的“regime”指一种观看方式，而非政府。"
    hyps_path = tmp_path / "hypotheses.jsonl"
    hyps_path.write_text("\n".join(json.dumps({
        "item_id": "syn-context-01", "run_index": index,
        "hypothesis": hypothesis,
    }, ensure_ascii=False) for index in (1, 2, 3)) + "\n", encoding="utf-8")
    all_responses = json.loads(
        (FIXTURES / "synthetic_judge_responses.json").read_text(encoding="utf-8"))
    responses_path = tmp_path / "responses.json"
    responses_path.write_text(json.dumps(
        {"syn-context-01": all_responses["syn-context-01"]}, ensure_ascii=False),
        encoding="utf-8")
    output = tmp_path / "scored.json"
    rc = capability_run.main([
        "score", "--items", str(items_path),
        "--hypotheses", str(hyps_path),
        "--judge-responses", str(responses_path),
        "--output", str(output),
    ])
    assert rc == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert [row["run_index"] for row in payload["results"]] == [1, 2, 3]
    assert payload["summary"]["total"] == 3
    assert payload["summary"]["two_judge"]["total"] == 3
    assert payload["summary"]["passed"] == 3
    entry = payload["summary"]["item_consistency"]["syn-context-01"]
    assert entry["run_count"] == 3
    assert entry["consistent"] is True
    assert entry["complete"] is True
    assert payload["summary"]["inconsistent_items"] == []
