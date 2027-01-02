"""Missing translations remain visible and exportable without weakening parsing."""
import pytest
from io import BytesIO

from docx import Document

import core
from folith import delivery, translation_target
from folith.translation_evidence import translation_review_readiness


def _merged_state(raw, cleaned):
    state = core.new_job_state("report.pdf")
    state.update(
        source_paras=raw, source_paragraphs=[cleaned], paras=[cleaned],
        source_cleanup={"output_input_indices": [list(range(len(raw)))]},
        segmentation={"paragraph_ranges": [{"paragraph_index": 0, "start": 0, "end": 1}]},
    )
    return state


def test_retained_directory_page_number_does_not_quarantine_title():
    for title, number in [("Conclusion: The Growth Challenge", "21"),
                          ("Middle East Airlines: Big Ambitions, Fierce Competition", "6")]:
        state = _merged_state([title, number], f"{title} {number}")
        assert core._audit_source_quality_for_state(state)["flags"] == []


def test_numeric_lineage_is_not_discarded_when_number_is_missing_or_changed():
    for cleaned in ["The chapter title", "The chapter title 2023", "The chapter title 3.2", "3"]:
        state = _merged_state(["The chapter title", "3"], cleaned)
        assert core._audit_source_quality_for_state(state)["flagged_count"] == 1
    state = _merged_state(["The chapter title", "kati", "3"], "The chapter title kati 3")
    flags = core._audit_source_quality_for_state(state)["source_lineage_flags"]
    assert any(flag["text"] == "kati" for flag in flags)


def test_rejoined_pdf_bullet_continuation_is_not_quarantined():
    for raw in [
        ["– There are very few domestic markets within the region, and whilst they",
         "are crucial for connectivity in some of the larger Middle East markets they",
         "account for just 20% of all capacity"],
        ["– The major domestic markets are in Saudi Arabia and Iran which account",
         "for 94% of all domestic seats - the Saudi Arabian domestic market is",
         "three times larger than Iran’s domestic market, despite the larger",
         "population in Iran"],
    ]:
        assert not core._audit_source_quality_for_state(
            _merged_state(raw, " ".join(raw)))["flags"]


def test_short_ocr_noise_and_unrelated_fragments_keep_lineage_flags():
    for tail in ["kati", "stud with ber", "Otte.)", "5p"]:
        raw = ["A complete introductory sentence.", tail]
        assert core._audit_source_quality_for_state(
            _merged_state(raw, " ".join(raw)))["flags"]
    raw = ["The report describes a very large regional market with", "many connecting passengers"]
    # A merge map alone cannot excuse a fragment absent from the final text.
    assert core._audit_source_quality_for_state(
        _merged_state(raw, "The report describes a very large regional market."))["flags"]


def test_lowercase_brand_year_heading_is_not_an_ocr_fragment():
    assert not core.audit_source_quality([
        "flynas 2024 Network", "flydubai 2024 network",
    ])["flags"]


def test_empty_model_target_remains_invalid_and_explicit_allow_empty_is_low_level():
    pair = {"source": "A chapter title", "target": ""}
    assert translation_target.validate_translation_target(**pair)["blocking"]
    # Delivery (#1020) blocks empty targets; only explicit low-level asset
    # builders still opt into allow_empty=True for their own report shape.
    report = translation_target.validate_translation_pairs([pair], allow_empty=True)
    assert not report["blocking"]
    assert report["issues"][0]["severity"] == "actionable"
    assert not translation_review_readiness({
        "pairs": [pair], "translation_core_review_required": True,
    })["missing_segment_ids"]
    bad = {"source": "A chapter title", "target": '["raw model response"]'}
    assert translation_target.validate_translation_pairs([bad], allow_empty=True)["blocking"]


def test_export_error_reports_completeness_blocker_instead_of_empty_target_notice(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    source = "This paragraph describes the transmission of a manuscript across several provinces. " * 5
    state = core.new_job_state("report.txt")
    state.update(p1_done=True, p2_done=True, target_lang="简体中文",
                 paras=[source, "A title"],
                 pairs=[{"source": source, "target": "短译"},
                        {"source": "A title", "target": ""}])
    core.save_job_state("blocked-export", state)
    with pytest.raises(RuntimeError) as caught:
        core.build_delivery_assets("blocked-export")
    assert "译文疑似遗漏或被截断" in str(caught.value)
    assert "该段尚无译文" not in str(caught.value)
    persisted = core.load_job_state("blocked-export")
    assert persisted["pairs"] == state["pairs"]
    assert persisted["delivery_validation"]["blocking"]


def test_complete_credit_with_shared_surname_initials_can_be_exported(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    source = ("Alice M. and Robert J. Smith Collection of English and American "
              "Literature, The Metropolitan Public Library.")
    target = "爱丽丝·M·与罗伯特·J·史密斯英美文学收藏馆，大都会公共图书馆。"
    assert len(target) < len(source) * .35
    assert core._count_sentences(source) == 1
    state = core.new_job_state("credits.txt")
    state.update(p1_done=True, p2_done=True, report_enabled=False,
                 paras=[source], pairs=[{"source": source, "target": target}],
                 delivery_config=core.normalize_delivery_config({"deliver_plain_docx": True}))
    core.save_job_state("credit", state)
    bundle = core.build_delivery_assets("credit")
    text = "\n".join(p.text for p in Document(BytesIO(bundle["translation.docx"])).paragraphs)
    assert target in text
    assert core.load_job_state("credit")["pairs"] == state["pairs"]


def test_name_initials_do_not_exempt_real_truncation_or_lettered_sentences():
    source = ("Alice M. and Robert J. Smith Collection of English and American Literature. "
              "The collection contains several hundred manuscripts and their complete history. "
              "The library preserves every document and makes the catalogue available to readers.")
    assert core._count_sentences(source) == 3
    assert core.is_incomplete_translation(source, "史密斯文学收藏馆。")
    assert core._count_sentences("We selected Plan A. We tested it. They accepted the result.") == 3


@pytest.mark.parametrize(("source", "target"), [
    (
        "In 1992 the L.A. fires spread north from South Central, but from where our family "
        "lived on the west side we could neither see smoke in the distance nor hear the hum "
        "of the police helicopters above the city.",
        "1992年洛杉矶的火势从中南区向北蔓延，我们住在西区，既看不到远处的烟，也听不见警用直升机的轰鸣。",
    ),
    (
        "During the afternoon a passenger was questioned at an airport serving Washington, "
        "D.C., for several hours even though she had shown the staff all the documents they "
        "had requested when she arrived.",
        "下午，一名旅客在华盛顿特区的一座机场被询问了几个小时，尽管她抵达时就已出示了工作人员要求的所有证件。",
    ),
])
def test_inline_initialism_does_not_block_qa_or_reopened_task(tmp_path, monkeypatch, source, target):
    from folith.qt import adapter

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    assert 0.15 < len(target) / len(source) < 0.35
    assert core._count_sentences(source) == 1
    assert not any(finding["category"] == "completeness" for finding in
                   core.check_translation_batch([source], [target], [], "简体中文"))

    # The pipeline could save this deterministic check without a delivery gate marker.
    stale = {
        "segment_index": 0, "segment_id": 0, "type": "check", "severity": "blocking",
        "category": "completeness", "detector": "Deterministic QA",
        "summary": "译文疑似遗漏或被截断",
        "reason": f"疑似漏译/截断：原文 {len(source)} 字符/3 句，译文仅 {len(target)} 字符/1 句",
    }
    pair = {"source": source, "target": target}
    state = core.new_job_state("abbreviations.txt")
    state.update(p1_done=True, p2_done=True, target_lang="简体中文",
                 paras=[source], pairs=[pair], findings=[stale])
    core.save_job_state("initialism", state)

    preview = adapter.delivery_preview("initialism")
    reopened = core.load_job_state("initialism")
    assert not preview["validation"]["blocking"]
    assert not delivery.unresolved_blocking(reopened)
    assert reopened["findings"][0]["resolution"]["action"] == "target_rechecked"
    assert reopened["pairs"] == [pair]


def test_initialism_at_sentence_end_preserves_real_truncation():
    source = ("They moved to Washington, D.C. The new lease cost more. "
              "Their youngest child enrolled at a different school.")
    target = "他们搬到了华盛顿特区。"
    assert len(source) < 120  # The blocker must come from the sentence heuristic.
    assert core._count_sentences(source) == 3
    assert core.is_incomplete_translation(source, target)


@pytest.mark.parametrize("hyphen", ["-", "\u2010", "\u2011"])
def test_hyphenated_initialism_stays_inside_the_sentence(hyphen):
    # A compound joins the initialism's final dot to a word: it is not a boundary.
    assert core._count_sentences(
        f"The L.A.{hyphen}based and D.C.{hyphen}area offices closed after the storm.") == 1
    # The explicit abbreviation strategy is unchanged.
    assert core._count_sentences(f"The U.S.{hyphen}based firm grew.") == 1

    source = (f"The L.A.{hyphen}based gallery closed. "
              f"A D.C.{hyphen}area school also closed.")
    target = "洛杉矶的画廊和特区的一所学校都关门了。"
    assert core._count_sentences(source) == 2
    assert not core.is_incomplete_translation(source, target)
    # A real sentence boundary after the compound is still detected.
    assert core._count_sentences(
        f"The L.A.{hyphen}based gallery closed. Next sentence.") == 2


def test_existing_missing_source_gate_rows_are_blocking_until_translated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("report.pdf")
    state.update(
        p1_done=True, p2_done=True, report_enabled=False,
        paras=["kati", "A real sentence."],
        pairs=[{"source": "kati", "target": "", "target_provenance": "source_review_required"},
               {"source": "A real sentence.", "target": "一句完整的话。"}],
        findings=[{"type": "source_quality_gate", "category": "source_quality",
                   "segment_index": 0, "severity": "blocking", "reason": "原文待核对"},
                  {"type": "delivery_invariant", "invariant_code": "empty_target",
                   "segment_index": 0, "severity": "blocking", "reason": "正文段落译文不能为空"}],
        delivery_config=core.normalize_delivery_config({"deliver_plain_docx": True,
                                                        "deliver_bilingual_docx": True,
                                                        "deliver_jsonl": True}),
    )
    core.save_job_state("missing", state)
    report = core.validate_delivery_translation_state(state)
    assert report["blocking"]
    assert any(issue.get("code") == "empty_target"
               and issue.get("severity") == "blocking"
               for issue in report["issues"])
    assert report["source_quality_findings"][0]["severity"] == "blocking"
    assert delivery.unresolved_blocking(state)
    # #1229: the working draft is built with the source text marked; the formal
    # delivery below still refuses.
    text = "\n".join(p.text for p in Document(BytesIO(
        core.build_delivery_assets("missing", state)["translation.docx"])).paragraphs)
    assert "【未译】kati" in text
    approved, ok, errors = core.approve_delivery("missing")
    assert not ok and errors
    assert not approved.get("latest_delivery_snapshot_version")
