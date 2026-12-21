"""OC-278 / #676: concept-card exceptions & CJK compound boundary matching.

Covers:
- CJK terms no longer match as raw substrings inside compounds (模型 vs 大模型);
- same-segment occurrence-count alignment in glossary compliance;
- concept-card segment/section exceptions and keep_variants reach prompt and QA.
"""
from __future__ import annotations

from folith import concept_cards as cc
from folith import models, terminology


def _entry(source="model", target="模型", **extra):
    base = {"source": source, "target": target, "preferred": target,
            "status": "locked", "behavior": "translate", "scope": "global"}
    base.update(extra)
    return models.normalize_glossary_entry(base)


# ---------------- CJK compound boundaries ----------------

def test_cjk_compound_boundary_avoids_false_substring_matches():
    assert terminology.term_matches("模型", "大模型") is False
    assert terminology.term_matches("模型", "语言模型") is False
    assert terminology.term_matches("模型", "大语言模型") is False
    assert terminology.term_matches("模型", "这个模型很好") is True
    assert terminology.term_matches("模型", "模型。") is True
    assert terminology.term_matches("目的论", "翻译目的论是核心") is False
    assert terminology.term_matches("目的论", "这个目的论是核心") is True

    # English word-boundary behavior is unchanged.
    assert terminology.term_matches("AI", "The AI model works.") is True
    assert terminology.term_matches("AI", "MAIN mountain") is False

    compiled = terminology.compiled_glossary([_entry(target="模型")])
    assert compiled.matches("模型", "大模型") is False
    assert compiled.matches("模型", "这个模型很好") is True
    assert terminology.term_spans("模型", "大模型") == []
    assert terminology.term_spans("模型", "这个模型") == [(2, 4)]


def test_cjk_segment_selection_ignores_substring_inside_compound():
    entry = _entry(source="模型", target="model")
    selected, ids = terminology.select_glossary_for_segments(
        ["这是大模型，不是小模型。"], [entry])
    assert selected == [] and ids == []
    selected, ids = terminology.select_glossary_for_segments(
        ["这个模型很好。"], [entry])
    assert [e["id"] for e in selected] == [entry["id"]]


def test_compliance_occurrence_count_alignment_for_cjk():
    entry = _entry(source="model", target="模型")
    partial = terminology.check_glossary_compliance(
        "The model and the model are here.",
        "这个模型在这里。", [entry], segment_id=0)
    assert any(item.get("kind") == "glossary_occurrence_mismatch"
               for item in partial), partial
    aligned = terminology.check_glossary_compliance(
        "The model and the model are here.",
        "这个模型和那个模型都在这里。", [entry], segment_id=0)
    assert not [item for item in aligned
                if item.get("kind") == "glossary_occurrence_mismatch"]


def test_compliance_does_not_accept_compound_as_preferred_translation():
    entry = _entry(source="model", target="模型")
    findings = terminology.check_glossary_compliance(
        "A model appears.", "大模型出现了。", [entry], segment_id=0)
    assert any(item.get("severity") == "actionable" for item in findings), findings
    # Source CJK term inside a compound is not a source hit either.
    cjk_entry = _entry(source="模型", target="model")
    assert terminology.check_glossary_compliance(
        "大模型出现了。", "A large model appears.", [cjk_entry], segment_id=0) == []


def test_preserve_occurrence_count_alignment():
    entry = _entry(source="RT-52", target="RT-52", behavior="preserve")
    findings = terminology.check_glossary_compliance(
        "RT-52 and RT-52.", "RT-52 在这里。", [entry], segment_id=0)
    assert findings and findings[0]["entry_id"] == entry["id"]


# ---------------- concept-card decisions ----------------

def test_segment_exception_injected_into_prompt_and_honored_by_qa():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["model"], preferred_target="模型",
        exceptions=[{"scope": "segment:1", "target": "范式", "note": "数学语境"}])
    glossary = [_entry(source="model", target="模型")]

    selected, _ids = terminology.select_glossary_for_segments(
        ["the model", "the model again"], glossary,
        segment_ids=[0, 1], concept_decisions=state)
    assert len(selected) == 1
    assert selected[0]["preferred"] == "模型"
    assert selected[0]["concept_exceptions"] == [{
        "segment_id": 1, "scope": "segment:1", "target": "范式",
        "note": "数学语境"}]
    block = terminology.glossary_block(selected)
    assert "model -> 模型" in block
    assert "范式" in block and "segment:1" in block

    # Segment 1 must use its exception, not the document preferred.
    assert terminology.check_glossary_compliance(
        "the model", "范式", glossary, segment_id=1,
        concept_decisions=state) == []
    missing_exception = terminology.check_glossary_compliance(
        "the model", "模型", glossary, segment_id=1,
        concept_decisions=state)
    assert missing_exception and missing_exception[0]["preferred_target"] == "范式"
    # Segment 0 still uses the document preferred.
    assert terminology.check_glossary_compliance(
        "the model", "模型", glossary, segment_id=0,
        concept_decisions=state) == []


def test_section_exception_injected_and_honored():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["model"], preferred_target="模型",
        exceptions=[{"scope": "section:s2", "target": "范式"}])
    profile = {"sections": [
        {"section_id": "s1", "start_segment": 0, "end_segment": 1},
        {"section_id": "s2", "start_segment": 2, "end_segment": 3},
    ]}
    glossary = [_entry(source="model", target="模型")]
    selected, _ = terminology.select_glossary_for_segments(
        ["the model"], glossary, document_profile=profile,
        segment_ids=[2], concept_decisions=state)
    assert selected[0]["concept_exceptions"][0]["target"] == "范式"
    block = terminology.glossary_block(selected)
    assert "范式" in block
    assert terminology.check_glossary_compliance(
        "the model", "范式", glossary, segment_id=2,
        section_profile={"section_id": "s2"}, concept_decisions=state) == []
    # decision_for_form supports both scopes when both are supplied.
    hit = cc.decision_for_form(state, "model", segment_id=0, section_id="s2")
    assert hit["preferred_target"] == "范式" and hit["exception"] is True


def test_keep_variants_not_reported_and_prompt_allows_variants():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["model"], keep_variants=True,
        note="文字游戏，各译法符合语境")
    glossary = [_entry(source="model", target="模型")]
    selected, _ = terminology.select_glossary_for_segments(
        ["the model"], glossary, segment_ids=[0], concept_decisions=state)
    assert selected[0].get("concept_keep_variants") is True
    block = terminology.glossary_block(selected)
    assert "文字游戏，各译法符合语境" in block
    assert "必须使用首选译名" not in block

    assert terminology.check_glossary_compliance(
        "the model", "范式", glossary, segment_id=0,
        concept_decisions=state) == []
    pairs = [
        {"source": "the model", "target": "模型"},
        {"source": "the model", "target": "范式"},
    ]
    assert terminology.detect_glossary_conflicts(
        pairs, glossary, concept_decisions=state) == []
    assert terminology.terminology_consistency_summary(
        pairs, glossary, concept_decisions=state)["inconsistent_segments"] == 0


def test_check_translation_batch_and_conflict_summary_use_concept_decisions():
    import core

    state = {}
    cc.record_concept_decision(
        state, member_keys=["model"], preferred_target="模型",
        exceptions=[{"scope": "segment:1", "target": "范式"}])
    glossary = [_entry(source="model", target="模型")]
    findings = core.check_translation_batch(
        ["the model", "the model"], ["模型", "范式"], glossary, "简体中文",
        concept_decisions=state)
    glossary_findings = [item for item in findings
                         if item.get("category") == "terminology_consistency"]
    assert glossary_findings == []
    conflicts = terminology.detect_glossary_conflicts(
        [{"source": "the model", "target": "模型"},
         {"source": "the model", "target": "范式"}],
        glossary, concept_decisions=state)
    assert conflicts == []
    summary = terminology.terminology_consistency_summary(
        [{"source": "the model", "target": "模型"},
         {"source": "the model", "target": "范式"}],
        glossary, concept_decisions=state)
    assert summary["inconsistent_segments"] == 0


def test_translate_stage_prompt_includes_concept_exception(tmp_path, monkeypatch):
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("concept-prompt.docx")
    state.update(paras=["the model", "the model again"], p1_done=True,
                 use_tm=False)
    decisions = {}
    cc.record_concept_decision(
        decisions, member_keys=["model"], preferred_target="模型",
        exceptions=[{"scope": "segment:1", "target": "范式"}])
    state["concept_decisions"] = decisions
    glossary = [_entry(source="model", target="模型")]
    captured = []

    def translate(segments, ctx_prev, ctx_next, glossary_text, *args, **kwargs):
        captured.append((list(segments), glossary_text))
        return ["模型" if "again" not in s else "范式" for s in segments]

    monkeypatch.setattr(core, "translate_batch", translate)
    core.translate_stage(
        state, "oc278-prompt", glossary, "DeepSeek", "k", "m", "简体中文", "",
        enable_review=False, use_tm=False, batch_size=10, max_batch_chars=10000,
        translation_concurrency=1, use_translation_cache=False,
        use_knowledge_cache=False)
    assert captured
    prompt_glossary = captured[0][1]
    assert "model -> 模型" in prompt_glossary
    assert "范式" in prompt_glossary and "segment:1" in prompt_glossary
