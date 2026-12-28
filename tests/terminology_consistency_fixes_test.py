"""Regression and negative tests for terminology matching, injection evidence,
cross-section consistency reporting, and safe consistency repair.

All text is synthetic (no copyrighted book passages) and strictly offline
(no model calls).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core
from folith import (
    consistency,
    consistency_repair,
    consistency_report,
    context,
    knowledge,
    models,
    terminology,
)
from folith.entity_registry import EntityRegistry
from folith.workspace_presentation import terminology_duplicates


def _entry(source, target, *, entry_id="", status="locked",
           behavior="translate", scope="document", forbidden=(),
           aliases=(), origin="", evidence=()):
    payload = {
        "source": source,
        "target": target,
        "preferred": target,
        "status": status,
        "behavior": behavior,
        "scope": scope,
        "forbidden": list(forbidden),
        "source_aliases": list(aliases),
    }
    if entry_id:
        payload["id"] = entry_id
    if origin:
        payload["origin"] = origin
    if evidence:
        payload["evidence"] = list(evidence)
    return models.normalize_glossary_entry(payload)


def test_distinct_similar_phrases_stay_separate():
    cs = _entry("consumer society", "消费社会", entry_id="t-cs")
    soc = _entry("society of consumers", "消费者社会", entry_id="t-soc")
    glossary = [cs, soc]

    assert terminology.term_matches("consumer society", "a consumer society")
    assert not terminology.term_matches("consumer society", "a society of consumers")
    assert terminology.term_matches("society of consumers", "the society of consumers")
    assert not terminology.term_matches("society of consumers", "a consumer society")
    # Head noun inflection works without conflating the two phrases.
    assert terminology.term_matches("society of consumers", "societies of consumers")
    assert terminology.term_matches("consumer society", "consumer societies")
    assert terminology_duplicates(glossary) == []

    # Swapped renderings flag each entry independently against its own rule.
    f_cs = terminology.check_glossary_compliance(
        "The pace of a consumer society.", "消费者社会的节奏。", glossary, segment_id=0)
    assert [f["entry_id"] for f in f_cs] == ["t-cs"]
    assert f_cs[0]["preferred_target"] == "消费社会"

    f_soc = terminology.check_glossary_compliance(
        "In the society of consumers.", "在消费社会中。", glossary, segment_id=1)
    assert [f["entry_id"] for f in f_soc] == ["t-soc"]
    assert f_soc[0]["preferred_target"] == "消费者社会"


def test_ligatures_hyphens_and_of_head_inflections_match_with_exact_spans():
    # PDF presentation-form ligatures match ASCII terms and preserve original spans.
    text_fl = "They are \ufb02awed flagposts."
    assert terminology.term_matches("flawed flagposts", text_fl)
    spans = terminology.term_spans("flawed flagposts", text_fl)
    assert spans == [(9, 24)]
    assert text_fl[spans[0][0]:spans[0][1]] == "\ufb02awed flagposts"

    text_fi = "The reclassi\ufb01cation of harbours continued."
    assert terminology.term_matches("reclassification of harbours", text_fi)
    assert terminology.term_matches(
        "reclassi\ufb01cation of harbours",
        "The reclassification of harbours continued.")

    # Multi-word space <-> hyphen equivalence covers test/testing/tested.
    variants = [
        "the means test",
        "abolish means tests",
        "road of means testing",
        "principle of means-testing",
        "a means-tested benefit",
        "a means tested programme",
        "Unicode means\u2011testing rule",
    ]
    for sentence in variants:
        assert terminology.term_matches("means test", sentence), sentence
        assert terminology.term_matches("means-testing", sentence), sentence

    # No bogus double-inflections like testeed/testeing/testinged/testinging.
    forms = terminology.morphological_source_forms("means testing")
    for bad in ("means testeed", "means testeing", "means testinged", "means testinging"):
        assert bad not in forms

    # Head noun singular/plural in "<head> of <tail>".
    assert terminology.term_matches(
        "aesthetic of consumption",
        "The aesthetics of consumption now rules.")


def test_negative_matching_guards_and_multiword_title_case():
    assert not terminology.term_matches("vocation", "An invocation of rules.")
    assert not terminology.term_matches("underclass", "Concepts of underclassness.")
    assert not terminology.term_matches("underclass", "The underclassers acted.")
    assert not terminology.term_matches("re-cover", "Patients recover quickly.")
    assert not terminology.term_matches("a-b", "alpha a b beta")
    assert terminology.morphological_source_forms("the AI") == ["the AI"]

    # Multi-word work_title rejects lowercase French/prose title words.
    assert terminology.term_matches(
        "Le Monde", "Quoted in Le Monde, 15 April.", usage="work_title")
    assert terminology.term_matches(
        "Le Monde", "Quoted in LE MONDE, 15 April.", usage="work_title")
    assert not terminology.term_matches(
        "Le Monde", "C. Author (1990) Le monde morcelé.", usage="work_title")


def test_parenthetical_gloss_after_closing_quotes_is_protected():
    registry = EntityRegistry()
    registry.observe("tidalization", "潮汐化", segment_id=0, entity_type="named_concept")
    registry.observe("tidalization", "tidalization", segment_id=1, entity_type="named_concept")
    registry.observe("La Barque au Matin", "《清晨的小船》", segment_id=2, entity_type="book")
    pairs = [
        {"source": "The rise of tidalization.", "target": "潮汐化的兴起。"},
        {"source": "A version of ‘tidalization’.",
         "target": "一种“潮汐化”（tidalization）的版本。"},
        {"source": "Described in La Barque au Matin (1976).",
         "target": "在《清晨的小船》（La Barque au Matin，1976）中有所论述。"},
    ]
    found = consistency.findings(registry.to_list(), pairs)
    assert found == []


def test_longer_source_form_protects_shorter_title_in_detection_and_repair():
    registry = EntityRegistry()
    registry.observe("Le Monde", "《世界报》", segment_id=0, entity_type="book")
    registry.observe("Le Monde", "Le Monde", segment_id=1, entity_type="book")
    registry.observe("Le Monde Diplomatique", "《世界外交报》", segment_id=2, entity_type="book")
    registry.observe("Le Monde Diplomatique", "Le Monde Diplomatique", segment_id=3, entity_type="book")
    pairs = [
        {"source": "Quoted in Le Monde, 15 April.", "target": "引自《世界报》，4月15日。"},
        {"source": "Quoted in Le Monde, 18 July.", "target": "引自 Le Monde，7月18日。"},
        {"source": "Article in Le Monde Diplomatique, June.",
         "target": "刊于《世界外交报》，6月。"},
        {"source": "Note in Le Monde Diplomatique, June.",
         "target": "，Le Monde Diplomatique，6月。"},
        {"source": "Author (1990) Le monde morcelé.",
         "target": "Author (1990) Le monde morcelé。"},
    ]
    state = {"pairs": pairs, "paras": [p["source"] for p in pairs],
             "entity_registry": registry.to_list(), "glossary": []}
    suggestions = {s["source"]: s for s in consistency_repair.suggestions(state)}

    # Le Monde must NOT rewrite segment 3 (Le Monde Diplomatique) or 4 (Le monde morcelé).
    if "Le Monde" in suggestions:
        for row in suggestions["Le Monde"]["changes"]:
            assert row["index"] not in (3, 4)
            assert "Diplomatique" not in row["after"]
            assert "morcelé" not in row["after"]
    # Le Monde Diplomatique owns segment 3 cleanly.
    assert "Le Monde Diplomatique" in suggestions
    assert [c["index"] for c in suggestions["Le Monde Diplomatique"]["changes"]] == [3]
    assert suggestions["Le Monde Diplomatique"]["changes"][0]["after"] == "，《世界外交报》，6月。"


def test_untranslated_bibliography_and_foreign_citations_route_to_manual():
    registry = EntityRegistry()
    registry.observe("England", "英格兰", segment_id=0, entity_type="place")
    registry.observe("Polity Press", "政体出版社", segment_id=1, entity_type="organization")
    registry.lock("England", "英格兰", entity_type="place")
    registry.lock("Polity Press", "政体出版社", entity_type="organization")
    pairs = [
        {"source": "In England.", "target": "在英格兰。"},
        {"source": "Cambridge: Polity Press.", "target": "剑桥：政体出版社。"},
        {"source": "3 W. Author (1925) Harbour Building in England towards the End",
         "target": "3 W. Author (1925) Harbour Building in England towards the End"},
        {"source": "As noted (C. Author (1987) Sample Book Title, Cambridge, Polity Press, p. 12).",
         "target": "正如所述（C. Author (1987) Sample Book Title, Cambridge, Polity Press, p. 12）。"},
    ]
    state = {"pairs": pairs, "paras": [p["source"] for p in pairs],
             "entity_registry": registry.to_list(), "glossary": []}
    suggestions = {s["source"]: s for s in consistency_repair.suggestions(state)}

    # No destructive partial Chinglish rewrite; routed to manual with clear reasons.
    assert suggestions["England"]["changes"] == []
    assert suggestions["England"]["manual"][0]["index"] == 2
    assert suggestions["England"]["manual"][0]["reason"] == "untranslated_segment"
    assert suggestions["Polity Press"]["changes"] == []
    assert suggestions["Polity Press"]["manual"][0]["index"] == 3
    assert suggestions["Polity Press"]["manual"][0]["reason"] == "inside_foreign_citation"


def test_unbalanced_quotes_not_preferred_and_not_nested_in_repair():
    registry = EntityRegistry()
    registry.observe("reclassi\ufb01cation of harbours", "港口的持续“再分级", segment_id=0)
    registry.observe("reclassi\ufb01cation of harbours", "港口再分级", segment_id=1)
    assert registry.records[0]["preferred_target"] == "港口再分级"

    # Even if a malformed preferred target is forced manually, repair refuses to nest quotes.
    bad_registry = EntityRegistry()
    bad_registry.observe("reclassi\ufb01cation of harbours", "港口再分级", segment_id=1)
    bad_registry.lock("reclassification of harbours", "港口的持续“再分级”",
                      entity_type="named_concept")
    pairs = [
        {"source": "In reclassi\ufb01cation of harbours.", "target": "在港口的持续“再分级”中。"},
        {"source": "Cost of ‘reclassi\ufb01cation of harbours’.",
         "target": "把“港口再分级”的成本。"},
    ]
    state = {"pairs": pairs, "paras": [p["source"] for p in pairs],
             "entity_registry": bad_registry.to_list(), "glossary": []}
    suggestions = consistency_repair.suggestions(state)
    assert len(suggestions) == 1
    assert suggestions[0]["changes"] == []
    assert suggestions[0]["manual"][0]["reason"] == "malformed_preferred_target"


def test_retrospective_suggestion_never_overwrites_human_or_locked_segments():
    pairs = [
        {"source": "The concept appeared.", "target": "这个旧译法出现了。",
         "human_edited": True, "target_provenance": "human_edit"},
        {"source": "The concept stayed.", "target": "这个旧译法留下来。",
         "human_accepted": True, "accepted_target": "这个旧译法留下来。"},
        {"source": "The concept moved.", "target": "这个旧译法移动了。",
         "readonly": True},
        {"source": "The concept returned.", "target": "这个旧译法回来了。"},
    ]
    state = {
        "pairs": pairs,
        "paras": [p["source"] for p in pairs],
        "glossary": [],
        "retrospective_suggestions": [
            {"suggestion_id": f"rs-{i}", "status": "pending",
             "segment_index": i, "entry_id": "t-c", "term": "concept",
             "preferred_target": "新译法", "observed_target": "旧译法",
             "baseline_target": pairs[i]["target"],
             "proposed_target": pairs[i]["target"].replace("旧译法", "新译法")}
            for i in range(4)
        ],
    }
    suggestions = consistency_repair.suggestions(state)
    changed_indexes = [c["index"] for s in suggestions for c in s["changes"]]
    assert changed_indexes == [3]


def test_consistency_report_includes_knowledge_conflicts_drift_kinds_and_sections():
    cs = _entry("consumer society", "消费社会", entry_id="t-cs")
    soc = _entry("society of consumers", "消费者社会", entry_id="t-soc")
    mt = _entry("means test", "家计调查", entry_id="t-mt")
    conflict_a = _entry("alpha term", "甲译", entry_id="t-a1")
    conflict_b = _entry("alpha term", "乙译", entry_id="t-a2")
    pairs = [
        {"source": "In a consumer society.", "target": "在消费者社会中。",
         "glossary_evidence": {"prompt_entry_ids": ["t-cs"], "matched_entry_ids": ["t-cs"], "checked": True}},
        {"source": "In a society of consumers.", "target": "在消费社会中。",
         "glossary_evidence": {"prompt_entry_ids": [], "matched_entry_ids": ["t-soc"], "checked": True}},
        {"source": "A means-tested benefit.", "target": "一种手段检验福利。"},
        {"source": "Ricoeur (1997) Note.", "target": "Ricoeur (1997) 注。"},
        {"source": "Index: Ricoeur, 12.", "target": "利科，12。"},
        {"source": "Body mentions Ricoeur.", "target": "正文提到里克尔。"},
    ]
    registry = EntityRegistry()
    registry.observe("Ricoeur", "里克尔", segment_id=5, entity_type="person")
    registry.observe("Ricoeur", "Ricoeur", segment_id=3, entity_type="person")
    registry.observe("Ricoeur", "利科", segment_id=4, entity_type="person")
    entity_findings = consistency.findings(registry.to_list(), pairs)
    state = {
        "pairs": pairs,
        "paras": [p["source"] for p in pairs],
        "glossary": [cs, soc, mt, conflict_a, conflict_b],
        "entity_registry": registry.to_list(),
        "document_profile": {
            "sections": [
                {"section_id": "body", "start_segment": 0, "end_segment": 2, "topic": "正文"},
                {"section_id": "notes", "start_segment": 3, "end_segment": 3, "topic": "注释"},
                {"section_id": "index", "start_segment": 4, "end_segment": 4, "topic": "索引"},
                {"section_id": "body2", "start_segment": 5, "end_segment": 5, "topic": "结语"},
            ],
        },
        "findings": [
            *entity_findings,
            # Simulated CLI serialization where `source` holds the full sentence.
            {"type": "knowledge_conflict", "category": "terminology_consistency",
             "severity": "actionable", "segment_index": 0,
             "entry_id": "t-cs", "source": pairs[0]["source"],
             "source_span": "consumer society", "target_span": "消费者社会",
             "preferred_target": "消费社会", "reason": "观察译法不一致"},
            {"type": "knowledge_conflict", "category": "terminology_consistency",
             "severity": "actionable", "segment_index": 1,
             "entry_id": "t-soc", "source": pairs[1]["source"],
             "source_span": "society of consumers", "target_span": "消费社会",
             "preferred_target": "消费者社会", "reason": "观察译法不一致"},
            {"type": "glossary_source_conflict", "category": "terminology_consistency",
             "severity": "actionable", "segment_index": 0,
             "entry_id": "t-a1", "source_span": "alpha term",
             "preferred_target": "甲译 / 乙译", "reason": "规则冲突"},
            {"type": "glossary", "category": "terminology_consistency",
             "severity": "informational", "kind": "contextual_variant_unregistered",
             "segment_index": 2, "entry_id": "t-mt",
             "source_span": "means test", "preferred_target": "家计调查",
             "reason": "语境变体提示"},
        ],
    }
    report = consistency_report.build_report(state, job_id="job-term")
    by_src = {c["source"]: c for c in report["conflicts"]}

    assert "consumer society" in by_src
    assert by_src["consumer society"]["drift_kind"] == "injected_not_followed"
    assert "society of consumers" in by_src
    assert by_src["society of consumers"]["drift_kind"] == "not_injected"
    assert by_src["alpha term"]["drift_kind"] == "rule_conflict"
    assert by_src["means test"]["drift_kind"] == "valid_variant"
    assert by_src["Ricoeur"]["cross_section"] is True
    assert set(by_src["Ricoeur"]["sections_involved"]) == {"notes", "index", "body2"}
    ricoeur_by_idx = {loc["segment_index"]: loc for loc in by_src["Ricoeur"]["locations"]}
    assert ricoeur_by_idx[4]["reason_code"] == "matches_preferred"
    assert report["summary"]["cross_section_conflicts"] >= 1


def test_knowledge_merge_respects_scope_aliases_and_preserves_entry_id():
    scoped = _entry("means test", "家计调查", entry_id="t-mt", scope="section:ch2")
    extraction = knowledge.BatchExtraction(
        valid_sources=["A means test.", "A means-tested rule."],
        valid_targets=["一次手段检验。", "一项手段检验规则。"],
        valid_segment_ids=[0, 1],
        observations=[
            {"source_expression": "means test", "observed_target": "手段检验",
             "kind": "term", "segment_id": 0},
            {"source_expression": "means-tested", "observed_target": "手段检验",
             "kind": "term", "segment_id": 1},
        ],
    )
    sections = [
        {"section_id": "ch1", "start_segment": 0, "end_segment": 0},
        {"section_id": "ch2", "start_segment": 1, "end_segment": 1},
    ]
    _cands, events, _warn = knowledge.merge_extraction(
        extraction, ["A means test.", "A means-tested rule."], [], [scoped],
        sections=sections)
    # Segment 0 is outside section:ch2 -> no target_conflict.
    conflicts = [ev for ev in events if ev["type"] == "target_conflict"]
    assert len(conflicts) == 1
    assert conflicts[0]["segment_id"] == 1
    assert conflicts[0]["entry_id"] == "t-mt"
    assert conflicts[0]["scope"] == "section:ch2"


def test_per_segment_injection_evidence_and_line_safe_glossary_clipping(
        tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    t_a = _entry("consumer society", "消费社会", entry_id="t-cs")
    t_b = _entry("aesthetic of consumption", "消费美学", entry_id="t-aoc")
    t_p = _entry("workmanship", "工匠精神", entry_id="t-wm", status="provisional")
    paras = [
        "In a consumer society, time matters.",
        "The aesthetics of consumption drive choice.",
        "29",
        "A consumer society relies on workmanship.",
    ]
    state = core.new_job_state("evidence.docx")
    state.update(paras=paras, p1_done=True)
    monkeypatch.setattr(core, "call_llm", lambda *args, **kwargs: "[]")

    def fake_translate(segments, *_args, **_kwargs):
        return [
            "在消费者社会中，时间很重要。",   # deliberately ignores t-cs
            "消费美学驱动选择。",             # follows t-aoc
            "29",                              # pure number, no terms
            "消费社会依赖工匠精神。",         # follows t-cs and t-wm
        ]

    monkeypatch.setattr(core, "translate_batch", fake_translate)
    result = core.translate_stage(
        state, "ev-job", [t_a, t_b, t_p], "DeepSeek", "k", "m", "简体中文", "",
        enable_review=False, use_tm=False, batch_size=4, max_batch_chars=5000,
        translation_concurrency=1, use_translation_cache=False,
        use_knowledge_cache=False)
    p0, p1, p2, p3 = result["pairs"]

    # Pure number segment must NOT inherit batch glossary IDs!
    assert p2["glossary_entry_ids"] == []
    assert p2["glossary_evidence"]["matched_entry_ids"] == []
    # Each segment records ONLY its own matched/injected entries.
    assert p0["glossary_entry_ids"] == ["t-cs"]
    assert p0["glossary_evidence"]["not_followed_entry_ids"] == ["t-cs"]
    assert p0["glossary_evidence"]["used_preferred_entry_ids"] == []
    assert p0["glossary_evidence"]["checked"] is True
    assert p1["glossary_entry_ids"] == ["t-aoc"]
    assert p1["glossary_evidence"]["used_preferred_entry_ids"] == ["t-aoc"]
    assert sorted(p3["glossary_entry_ids"]) == ["t-cs", "t-wm"]
    assert "t-cs" in p3["glossary_evidence"]["approved_entry_ids"]
    assert "t-wm" in p3["glossary_evidence"]["provisional_entry_ids"]

    # Line-safe clipping never cuts mid-line through a preferred target or ID.
    block = terminology.glossary_block([t_a, t_b, t_p])
    clipped = context._clip_glossary_lines(block, len(block) - 5)
    assert "（ID: t-cs）" in clipped
    assert "（ID: t-wm）" not in clipped
    assert "t-wm" not in terminology.surviving_glossary_entry_ids(clipped, [t_a, t_b, t_p])
    assert t_p["preferred"] in clipped, "只差编号放不下时译名仍要保住"
    for line in clipped.splitlines():
        if "->" in line:
            assert line.endswith(("）", t_p["preferred"]))


def test_straddling_batch_global_offset_and_section_scope():
    ch1_term = _entry("local term", "一章术语", entry_id="t-ch1", scope="section:ch1")
    seg_term = _entry("rare term", "第12段术语", entry_id="t-s12", scope="segment:12")
    profile = {
        "sections": [
            {"section_id": "ch1", "start_segment": 0, "end_segment": 10},
            {"section_id": "ch2", "start_segment": 11, "end_segment": 20},
        ],
    }
    # Batch covers global segments 10..12, straddling ch1 and ch2.
    selected, injected = terminology.select_glossary_for_segments(
        ["A local term here.", "A local term there.", "A rare term appears."],
        [ch1_term, seg_term],
        document_profile=profile, section_profile=None, segment_ids=[10, 11, 12])
    assert injected == ["t-ch1", "t-s12"]

    findings = core.check_translation_batch(
        ["A local term here.", "A local term there.", "A rare term appears."],
        ["错误译法。", "错误译法。", "错误译法。"],
        [ch1_term, seg_term], "简体中文",
        section_profile=None, document_profile=profile, segment_offset=10)
    # Segment 10 (local 0) hits ch1; segment 11 (local 1) is in ch2 (ignored); segment 12 (local 2) hits segment:12.
    assert sorted((f["segment_index"], f["entry_id"]) for f in findings if f["type"] == "glossary") == [
        (0, "t-ch1"), (2, "t-s12")]

    # detect_glossary_conflicts reports global indices when segment_offset is set.
    doc_term = _entry("core term", "核心术语", entry_id="t-core")
    conflicts = terminology.detect_glossary_conflicts(
        [{"source": "core term", "target": "核心术语"},
         {"source": "core term", "target": "其他说法"}],
        [doc_term], segment_offset=10)
    assert sorted(c["segment_id"] for c in conflicts) == [10, 11]
    assert any("段 11" in c["reason"] for c in conflicts)


def test_ing_and_ed_terms_still_match_their_base_verb():
    """以 -ing/-ed 形式收录的术语必须命中去 e 的动词原形，且不造出 teste 之类的词。"""
    for term, text in [
        ("making", "They make tools."), ("consuming", "people consume goods"),
        ("writing", "He writes daily."), ("tokenizing", "tokenized text"),
        ("used", "We use it."), ("training", "They train staff."),
    ]:
        assert terminology.term_matches(term, text) is True, (term, text)
    assert not {"teste", "testeed", "testeing"} & set(
        terminology.morphological_source_forms("testing"))
    assert terminology.term_spans("bring", "bringing it home")
