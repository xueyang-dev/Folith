"""#863: book-title/core-concept locking and same-term multi-translation QA."""
from __future__ import annotations

import io
import json
import re
from pathlib import Path

import docx
import pytest

import core
from folith import assets, models, terminology
from folith.engine import glossary_ops
from folith.engine.document_export import findings_report_md
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal


@pytest.fixture
def job_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    journal.reset_dir_cache()
    terminology.reset_compiled_glossary_cache()
    terminology.reset_segment_matcher_cache()
    terminology.reset_term_pattern_cache()
    try:
        yield tmp_path
    finally:
        repo.invalidate_cache()
        journal.reset_dir_cache()
        terminology.reset_compiled_glossary_cache()
        terminology.reset_segment_matcher_cache()
        terminology.reset_term_pattern_cache()


def _make_docx_bytes(paragraphs):
    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _numbered_segments(user_prompt):
    matches = [
        (int(m.group(1)), m.group(2).strip())
        for m in re.finditer(r"^【(?:条目|待译条目|待译项|ITEM-TAG)\s*(\d+)】\n([^\n]+)", user_prompt, re.M)
    ]
    if not matches:
        matches = [
            (int(m.group(1)), m.group(2).strip())
            for m in re.finditer(r"^\s*(\d+)\.\s+(.+?)\s*$", user_prompt, re.M)
        ]
    matches.sort(key=lambda item: item[0])
    return matches


def test_book_title_and_subtitle_phrases_are_candidates_without_invented_target():
    paragraphs = [
        "The Long Now: A History of Deep Time",
        "Jane Doe",
        "The Long Now shapes the whole book.",
        "In the long now, patience changes every decision.",
        "A History of Deep Time returns in chapter four.",
    ]
    assert terminology.book_title_phrases(paragraphs) == [
        "The Long Now", "A History of Deep Time"]

    entries, warnings = terminology.extract_auto_terms_v2(
        paragraphs, "简体中文", "test", "k", "m",
        call_llm=lambda *_a, **_k: "[]")
    assert not warnings
    by_source = {entry["source"]: entry for entry in entries}
    for title in ("The Long Now", "A History of Deep Time"):
        entry = by_source[title]
        assert entry["status"] == "candidate"
        assert entry["target"] == "" and entry["preferred"] == ""
        assert "核心概念" in entry["note"] and "待核实" in entry["note"]
        assert set(entry["occurrences"])

    # A model-extracted title gets the core marker and keeps its recommended target.
    def llm(_provider, _key, _model, _system, _user, **_kwargs):
        return json.dumps(
            [{"Source": "The Long Now", "Target": "漫长的现在"}],
            ensure_ascii=False)

    entries, _ = terminology.extract_auto_terms_v2(
        paragraphs, "简体中文", "test", "k", "m", call_llm=llm)
    by_source = {entry["source"]: entry for entry in entries}
    title = by_source["The Long Now"]
    assert title["target"] == "漫长的现在"
    assert title["status"] == "candidate"
    assert "核心概念" in title["note"]


def test_sentence_first_paragraph_and_chapter_heading_are_not_book_title():
    paragraphs = [
        "This is an ordinary opening sentence for a book.",
        "THE STRIP TITLE",
        "Chapter 1: The Beginning",
    ]
    assert terminology.book_title_phrases(paragraphs) == []


def test_book_title_core_concept_auto_freezes_even_with_title_brackets(job_env):
    paras = [
        "The Long Now",
        "The Long Now shapes the whole argument.",
        "In the long now, patience changes every decision.",
        "Every chapter returns to the Long Now.",
    ]
    state = core.new_job_state("long-now.docx")
    state["paras"] = paras
    state["auto_term_entries"] = [
        models.normalize_glossary_entry({
            "source": "The Long Now", "target": "《漫长的现在》",
            "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
    ]
    working = glossary_ops.prepare_working_glossary(
        "long-now-job", state, [], strict_terminology_governance=False)
    entry = next(item for item in working if item["source"] == "The Long Now")
    assert entry["status"] == "locked"
    assert entry["origin"] == "auto_frozen"
    assert state["glossary_frozen"]["frozen_by"] == "auto"

    # Case/article variants are matched for this own-book concept even when the
    # translation itself is a bracketed work title.
    assert terminology.entry_source_hit(entry, "In the long now we wait.")
    compliance = terminology.check_glossary_compliance(
        "In the long now we wait.", "我们等待《漫长的现在》。", [entry], segment_id=0)
    assert not compliance
    missing = terminology.check_glossary_compliance(
        "In the long now we wait.", "我们等待遥远的此刻。", [entry], segment_id=1)
    assert any(item["severity"] == "actionable" for item in missing)

    # Explicit user confirmation still works in strict governance mode.
    strict_state = core.new_job_state("strict-long-now.docx")
    strict_state["paras"] = paras
    strict_state["auto_term_entries"] = [dict(state["auto_term_entries"][0])]
    strict_working = glossary_ops.prepare_working_glossary(
        "strict-long-now-job", strict_state, [],
        strict_terminology_governance=True)
    assert strict_working[0]["status"] == "candidate"
    assert strict_state.get("glossary_frozen") is None


def test_variant_injection_reaches_every_batch_and_qa_reports_one_change(job_env):
    glossary = models.normalize_glossary([{
        "source": "The Long Now", "target": "漫长的现在", "preferred": "漫长的现在",
        "status": "locked", "behavior": "translate", "scope": "document",
        "note": "核心概念（书名/副标题）：请确认译名后锁定",
    }])
    batch_sources = [
        ["The Long Now shapes the argument."],
        ["In the long now, patience matters."],
        ["Several Long Nows appear in the record."],
        ["Long Now echoes in the final chapter."],
    ]
    for sources in batch_sources:
        selected, injected = terminology.select_glossary_for_segments(sources, glossary)
        assert [entry["id"] for entry in selected] == [glossary[0]["id"]]
        assert injected == [glossary[0]["id"]]
        block = terminology.glossary_block(selected)
        assert "漫长的现在" in block and "锁定术语" in block

    pairs = [
        {"source": "The Long Now shapes the argument.", "target": "漫长的现在塑造论点。"},
        {"source": "In the long now, patience matters.", "target": "在长远当下里，耐心很重要。"},
        {"source": "Several Long Nows appear in the record.", "target": "记录中出现了几个漫长的现在。"},
    ]
    conflicts = terminology.detect_glossary_conflicts(pairs, glossary)
    changed = [item for item in conflicts if item["segment_id"] == 1]
    assert changed and changed[0]["severity"] == "actionable"
    assert changed[0]["summary"].startswith("术语「The Long Now」")
    # Same segment via compliance is also actionable (other translation, not source leak).
    compliance = terminology.check_glossary_compliance(
        pairs[1]["source"], pairs[1]["target"], glossary, segment_id=1)
    assert any(item["severity"] == "actionable" for item in compliance)

    summary = terminology.terminology_consistency_summary(pairs, glossary)
    assert summary["inconsistent_segments"] == 1
    assert summary["inconsistent_terms"] == 1
    assert summary["terms"][0]["segments"] == [1]


def test_provisional_core_concept_is_checked_when_injected_but_not_adopted():
    glossary = models.normalize_glossary([{
        "source": "The Long Now", "target": "漫长的现在", "preferred": "漫长的现在",
        "status": "provisional", "behavior": "translate", "scope": "document",
        "note": "核心概念（书名/副标题）：请确认译名后锁定",
    }])
    pairs = [
        {"source": "The Long Now matters.", "target": "长远当下很重要。"},
    ]
    findings = terminology.detect_glossary_conflicts(pairs, glossary)
    assert findings and findings[0]["severity"] == "actionable"
    assert findings[0]["segment_id"] == 0
    summary = terminology.terminology_consistency_summary(pairs, glossary)
    assert summary["inconsistent_segments"] == 1


def test_revalidation_persists_multi_translation_finding_and_summaries_count_it(
        tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job = "issue863-summary"
    entries = models.normalize_glossary([{
        "source": "The Long Now", "target": "漫长的现在", "preferred": "漫长的现在",
        "status": "locked", "behavior": "translate", "scope": "document",
        "note": "核心概念（书名/副标题）：请确认译名后锁定",
    }])
    state = core.new_job_state("book.docx")
    state.update(
        p2_done=True, glossary=entries,
        paras=["The Long Now matters.", "In the long now we wait."],
        pairs=[
            {"source": "The Long Now matters.", "target": "漫长的现在很重要。"},
            {"source": "In the long now we wait.", "target": "在长远当下里我们等待。"},
        ],
    )
    core.save_job_state(job, state)
    core.revalidate_terminology_conflicts(job)
    state = core.load_job_state(job)
    conflicts = [
        item for item in state["findings"]
        if isinstance(item, dict) and item.get("conflict")
        and item.get("entry_id") == entries[0]["id"]
    ]
    assert conflicts
    assert any(item.get("segment_index") == 1 for item in conflicts)

    report = findings_report_md(state)
    assert "术语译法不一致：1 段（1 个术语）" in report
    manifest = assets.build_delivery_manifest(state, job, target_lang="简体中文")
    assert manifest["terminology_consistency"] == {
        "inconsistent_segments": 1, "inconsistent_terms": 1}
    assert assets.validate_manifest(manifest, state) == []


def test_synthetic_long_pipeline_three_batches_uses_locked_title_term(
        job_env, monkeypatch):
    title = "The Long Now"
    paras = [title] + [
        f"Passage {index}: {title if index % 2 else 'the long now'} shapes the argument."
        for index in range(9)
    ]
    paras[4] = "Passage 3: WRONG The Long Now shapes the argument."
    docx_bytes = _make_docx_bytes(paras)
    translation_prompts = []

    def fake_llm(provider, api_key, model, system_prompt, user_prompt, temperature=0.1):
        if "术语编辑" in system_prompt:
            return json.dumps(
                [{"Source": title, "Target": "漫长的现在"}], ensure_ascii=False)
        if "翻译审校专家" in system_prompt or "独立审校" in system_prompt:
            return "[]"
        if "文档画像" in system_prompt:
            return json.dumps(
                {"domain": "思想", "genre": "非虚构", "confidence": 0.9},
                ensure_ascii=False)
        if "专业翻译人员" in system_prompt:
            if "问题清单" not in user_prompt:
                translation_prompts.append(user_prompt)
            output = []
            for _idx, text in _numbered_segments(user_prompt):
                number = re.search(r"Passage (\d+)", text)
                prefix = f"段落{number.group(1)}：" if number else ""
                if "WRONG" in text:
                    output.append(prefix + "在长远当下里，论证被塑造。")
                else:
                    output.append(prefix + "漫长的现在塑造了整个论证。")
            return json.dumps(output, ensure_ascii=False)
        return "[]"

    monkeypatch.setattr(core, "call_llm", fake_llm)
    job_id = "issue863-three-batches"
    state = core.run_job_pipeline(
        job_id, "long-now.docx", docx_bytes,
        provider="DeepSeek", api_key="k", model="deepseek-chat",
        target_lang="简体中文", auto_term=True, enable_report=False,
        translation_theory="", enable_review=False, enable_understanding=False,
        enable_annotate=False, use_tm=False, strict_terminology_governance=False,
        knowledge_feedback=False, batch_size=4,
    )
    assert state["p2_done"] is True
    assert len(translation_prompts) >= 3, "synthetic document must span ≥3 batches"
    for prompt in translation_prompts:
        assert "漫长的现在" in prompt, "locked title term must be injected per batch"
        assert "锁定术语" in prompt

    frozen = state.get("glossary_frozen")
    assert frozen and frozen["frozen_by"] == "auto"
    title_entry = next(e for e in frozen["entries"] if e["source"] == title)
    assert title_entry["status"] == "locked"
    assert title_entry["preferred"] == "漫长的现在"

    # Nine good segments use the locked translation; the deliberate change is actionable.
    wrong_index = next(i for i, p in enumerate(state["pairs"]) if "WRONG" in p["source"])
    wrong = [
        item for item in state["findings"]
        if isinstance(item, dict) and item.get("segment_index") == wrong_index
        and item.get("category") == "terminology_consistency"
        and item.get("severity") == "actionable"
    ]
    assert wrong, state["findings"]
    assert any("多种译法" in str(item.get("summary")) or
               "首选译名" in str(item.get("summary")) for item in wrong)
    summary = terminology.terminology_consistency_summary(
        state["pairs"], state["glossary"])
    assert summary["inconsistent_segments"] == 1
