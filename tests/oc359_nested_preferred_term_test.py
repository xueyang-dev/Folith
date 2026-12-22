"""OC-359 / #676: nested preferred translations stay valid when sources nest."""
from __future__ import annotations

from folith import models, terminology


def _entry(source, target, **extra):
    base = {"source": source, "target": target, "preferred": target,
            "status": "locked", "behavior": "translate", "scope": "global"}
    base.update(extra)
    return models.normalize_glossary_entry(base)


def _bingley_entries():
    return [
        _entry("Bingley", "彬格莱"),
        _entry("Mr. Bingley", "彬格莱先生"),
    ]


def test_short_preferred_covered_by_nested_source_entry_is_not_reported():
    glossary = _bingley_entries()
    source = "Mr. Bingley arrived nearby."
    target = "彬格莱先生一到附近……"

    assert terminology.check_glossary_compliance(
        source, target, glossary, segment_id=0) == []
    pairs = [{"source": source, "target": target}]
    assert terminology.detect_glossary_conflicts(pairs, glossary) == []
    summary = terminology.terminology_consistency_summary(pairs, glossary)
    assert summary["inconsistent_segments"] == 0
    assert summary["inconsistent_terms"] == 0

    from folith.qt import adapter
    state = {"glossary": glossary, "pairs": pairs}
    rows = adapter.segment_terms(state, 0)
    by_source = {row["source"]: row for row in rows}
    assert by_source["Bingley"]["missing_preferred"] is False
    assert by_source["Mr. Bingley"]["missing_preferred"] is False


def test_both_nested_forms_in_one_segment_are_accepted_in_every_check():
    glossary = _bingley_entries()
    source = "Mr. Bingley met Bingley."
    target = "彬格莱先生遇见了彬格莱。"

    assert terminology.check_glossary_compliance(
        source, target, glossary, segment_id=0) == []
    pairs = [{"source": source, "target": target}]
    assert terminology.detect_glossary_conflicts(pairs, glossary) == []
    assert terminology.terminology_consistency_summary(
        pairs, glossary)["inconsistent_segments"] == 0

    from folith.qt import adapter
    rows = adapter.segment_terms({"glossary": glossary, "pairs": pairs}, 0)
    assert all(row["missing_preferred"] is False for row in rows)


def test_unrelated_longer_translation_still_reports_conflict():
    capital = _entry("capital", "资本")
    capitalist = _entry("capitalist", "资本家")
    findings = terminology.check_glossary_compliance(
        "capital and capitalist", "资本家", [capital, capitalist],
        segment_id=0)
    assert any(item["entry_id"] == capital["id"]
               and item["severity"] == "actionable" for item in findings)
    pairs = [{"source": "capital and capitalist", "target": "资本家"},
             {"source": "capital and capitalist", "target": "资本家"}]
    conflicts = terminology.detect_glossary_conflicts(
        pairs, [capital, capitalist])
    assert any(item["entry_id"] == capital["id"] for item in conflicts)
    summary = terminology.terminology_consistency_summary(
        pairs, [capital, capitalist])
    assert capital["id"] in {term["entry_id"] for term in summary["terms"]}
    from folith.qt import adapter
    rows = adapter.segment_terms(
        {"glossary": [capital, capitalist], "pairs": pairs}, 0)
    by_source = {row["source"]: row for row in rows}
    assert by_source["capital"]["missing_preferred"] is True


def test_actually_mistranslated_name_is_still_reported():
    glossary = _bingley_entries()
    findings = terminology.check_glossary_compliance(
        "Mr. Bingley arrived nearby.", "宾利先生一到附近……", glossary,
        segment_id=0)
    assert {item["entry_id"] for item in findings} == {
        entry["id"] for entry in glossary}
    assert all(item["severity"] == "actionable" for item in findings)

    pairs = [{"source": "Mr. Bingley arrived nearby.",
              "target": "宾利先生一到附近……"}]
    summary = terminology.terminology_consistency_summary(pairs, glossary)
    assert summary["inconsistent_segments"] == 1


def test_occurrence_count_uses_covered_and_standalone_preferred_forms():
    glossary = _bingley_entries()
    source = "Mr. Bingley met Bingley."
    assert terminology.check_glossary_compliance(
        source, "彬格莱先生遇见了彬格莱。", glossary, segment_id=0) == []
    findings = terminology.check_glossary_compliance(
        source, "彬格莱先生到了。", glossary, segment_id=0)
    assert any(item.get("entry_id") == glossary[0]["id"]
               and item.get("kind") == "glossary_occurrence_mismatch"
               for item in findings)
