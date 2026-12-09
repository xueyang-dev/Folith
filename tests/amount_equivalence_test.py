"""Amount equivalence in deterministic QA (#858).

A source amount is a complete span: explicit currency + value x magnitude.
``$8 million`` and ``800 万美元`` are equivalent even though the digits and the
magnitude unit differ.  Bare numbers elsewhere in the target must not satisfy an
amount, and one target amount can only cover one source amount.
"""
import pytest

import core
from folith import finding_groups as fg


def _findings(source, target, lang="简体中文"):
    return core.check_translation_batch([source], [target], [], lang)


def _number_findings(source, target, lang="简体中文"):
    return [finding for finding in _findings(source, target, lang)
            if finding.get("kind") == "number"]


@pytest.mark.parametrize(("source", "target"), [
    ("$8 million", "800 万美元"),
    ("$6 billion", "60 亿美元"),
    ("$58 billion", "580 亿美元"),
    ("US$8 million", "800万美元"),
    ("8 million dollars", "800 万美元"),
    ("$8.5 million", "850 万美元"),
    ("€6 billion", "60 亿欧元"),
    ("$8 million", "8,000,000 美元"),
])
def test_equivalent_amounts_are_not_reported_as_missing(source, target):
    assert _number_findings(source, target) == []


@pytest.mark.parametrize(("source", "target"), [
    # Numeric value / magnitude drift.
    ("$8 million", "80 万美元"),
    ("$6 billion", "600 亿美元"),
    ("$58 billion", "5,800 万美元"),
    # Explicit currency mismatch.
    ("$8 million", "800 万欧元"),
    # Missing amount.
    ("$8 million", "项目价值不菲。"),
    # Bare numbers elsewhere in the target must not stand in for the amount.
    ("$8 million", "投资 8 个项目，预算 800 万。"),
])
def test_wrong_or_missing_amounts_still_report_the_source_amount(source, target):
    findings = _number_findings(source, target)
    assert len(findings) == 1, findings
    finding = findings[0]
    assert finding["category"] == "numeric_integrity"
    assert finding["source_span"] == source
    assert finding["detected_text"] == source
    assert finding["severity"] == "actionable"


def test_same_source_amount_twice_needs_two_target_amounts():
    source = "A costs $8 million. B costs $8 million."
    two = "A 花费 800 万美元。B 花费 800 万美元。"
    assert _number_findings(source, two) == []

    one = "A 花费 800 万美元。"
    findings = _number_findings(source, one)
    assert len(findings) == 1, findings
    assert findings[0]["source_span"] == "$8 million"
    assert findings[0]["occurrence"] == 1


def test_different_amount_spellings_still_match_one_to_one():
    source = "The fee is $8 million; another fee is 8 million dollars."
    target = "费用为 800 万美元；另一笔为 800 万美元。"
    assert _number_findings(source, target) == []


def test_dates_and_independent_numbers_keep_the_existing_rules():
    source = "On 8 March 2024, revenue was $8 million."
    assert _number_findings(source, "2024 年 3 月 8 日，收入为 800 万美元。") == []

    changed_date = _number_findings(
        source, "2024 年 3 月 9 日，收入为 800 万美元。")
    assert [finding["source_span"] for finding in changed_date] == ["8"]


def test_amount_path_does_not_rewrite_unit_detection():
    findings = _findings(
        "The site is 5 km away and cost $8 million.",
        "场地距离 5 公里，花费 800 万美元。")
    assert [finding for finding in findings
            if finding.get("kind") in {"number", "unit"}] == []


def test_amount_is_never_offered_as_a_bare_number_substitution():
    finding = _number_findings("$8 million", "80 万美元")[0]
    group = fg.group_findings([finding])[0]
    state = {"pairs": [{"source": "$8 million", "target": "80 万美元"}]}
    assert fg.build_number_fix_draft(state, group) is None


@pytest.mark.parametrize(("source", "target"), [
    ("The balance was -$6 million.", "余额为负600万美元。"),
    ("The balance was −$6 million.", "余额为−600 万美元。"),
    ("The balance was $-6 million.", "余额为-600万美元。"),
    ("The balance was US$-6 million.", "余额为负600万美元。"),
    ("The balance was -600 million USD.", "余额为负6亿美元。"),
])
def test_signed_amounts_match_when_the_sign_is_preserved(source, target):
    assert _number_findings(source, target) == []


@pytest.mark.parametrize(("source", "target", "source_span"), [
    ("The balance was -$6 million.", "余额为600万美元。", "-$6 million"),
    ("The balance was $6 million.", "余额为负600万美元。", "$6 million"),
    ("The balance was $-6 million.", "余额为600万美元。", "$-6 million"),
    ("The balance was −$6 million.", "余额为600万美元。", "−$6 million"),
])
def test_opposite_sign_reports_the_signed_source_amount(source, target, source_span):
    findings = _number_findings(source, target)
    assert len(findings) == 1, findings
    assert findings[0]["category"] == "numeric_integrity"
    assert findings[0]["source_span"] == source_span


@pytest.mark.parametrize(("source", "target"), [
    ("The Canadian office spent $6 million.", "加拿大办事处支出600万加元。"),
    ("The city invested $6 billion.", "该市投入60亿澳元。"),
    ("The city invested $6 billion.", "该市投入60亿港元。"),
    ("The city invested $6 billion.", "该市投入60亿美元。"),
    ("The city invested $6 billion.", "该市投入 CAD 60亿。"),
])
def test_bare_dollar_matches_an_explicit_dollar_family_currency(source, target):
    assert _number_findings(source, target) == []


@pytest.mark.parametrize(("source", "target", "source_span"), [
    ("The city invested $6 billion.", "该市投入60亿欧元。", "$6 billion"),
    ("The city invested US$6 billion.", "该市投入60亿加元。", "US$6 billion"),
    ("The city invested USD 6 billion.", "该市投入60亿加元。", "USD 6 billion"),
])
def test_explicit_usd_and_non_dollar_currencies_still_report(
        source, target, source_span):
    findings = _number_findings(source, target)
    assert len(findings) == 1, findings
    assert findings[0]["category"] == "numeric_integrity"
    assert findings[0]["source_span"] == source_span


def test_bare_pounds_remains_a_weight_unit_not_a_currency():
    findings = _findings("The bag weighs 5 pounds.", "包重 5 磅。")
    assert [finding for finding in findings
            if finding.get("kind") in {"number", "unit"}] == []


@pytest.mark.parametrize(("source", "target"), [
    ("The deal is worth $8m.", "这笔交易价值800万美元。"),
    ("The deal is worth $8m.", "这笔交易价值 800 万美元。"),
    ("The room is 5 m wide and costs $8m.", "房间宽5米，花费800万美元。"),
])
def test_currency_amount_magnitude_is_not_reported_as_a_unit(source, target):
    findings = _findings(source, target)
    assert [finding for finding in findings
            if finding.get("kind") in {"number", "unit"}] == []


@pytest.mark.parametrize(("source", "target", "reported"), [
    # A bare measurement is not an amount, so unit drift still reports.
    ("The cable is 5 m long.", "电缆长 6 米。", "5 m"),
    ("The cable is 5 m long.", "电缆长 5 公里。", "5 m"),
])
def test_bare_measurement_still_reports_unit_drift(source, target, reported):
    unit_findings = [finding for finding in _findings(source, target)
                     if finding.get("kind") == "unit"]
    assert [finding["source_span"] for finding in unit_findings] == [reported]


def test_bare_measurement_with_a_kept_unit_is_not_reported():
    findings = _findings("The cable is 5 m long.", "电缆长 5 米。")
    assert [finding for finding in findings
            if finding.get("kind") in {"number", "unit"}] == []
