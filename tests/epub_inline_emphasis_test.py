"""#796: EPUB preserves inline emphasis (<em>/<i>/<strong>/<b>) safely."""
from __future__ import annotations

import io
import json
import zipfile
from xml.etree import ElementTree as ET

import core
from epub_export_test import synthetic_epub, translated_state
from folith.epub import build_bilingual_epub, build_translation_epub

XHTML = "{http://www.w3.org/1999/xhtml}"


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return {name: book.read(name) for name in book.namelist()}


def _count_tags(files: dict[str, bytes]) -> dict[str, int]:
    counts = {"em": 0, "i": 0, "strong": 0, "b": 0}
    for name, raw in files.items():
        if not name.endswith(".xhtml") or name.endswith("nav.xhtml"):
            continue
        root = ET.fromstring(raw)
        for tag in counts:
            counts[tag] += sum(1 for _ in root.iter(f"{XHTML}{tag}"))
    return counts


def _all_chapter_text(files: dict[str, bytes]) -> str:
    return "".join(
        "".join(ET.fromstring(raw).itertext())
        for name, raw in sorted(files.items())
        if name.endswith(".xhtml") and not name.endswith("nav.xhtml")
    )


def test_prompt_without_emphasis_is_byte_identical():
    """Paragraphs without emphasis must produce the exact same system & user prompt."""
    from folith.engine import quality_tuning as _qt

    plain_segments = ["The sky was gray.", "He walked home alone."]
    baseline_sys = _qt.build_translator_system(
        "", "", "简体中文", source_text="\n".join(plain_segments)
    )
    captured: list[tuple[str, str]] = []

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        captured.append((sys_prompt, user_prompt))
        return json.dumps(["天空阴沉。", "他独自走回家。"], ensure_ascii=False)

    targets = core.translate_batch(
        plain_segments, [], [], "", "", "简体中文",
        "DeepSeek", "sk-test", "deepseek-chat",
        call_llm_fn=fake_llm,
    )
    assert targets == ["天空阴沉。", "他独自走回家。"]
    assert len(captured) == 1
    sys_prompt, user_prompt = captured[0]
    assert sys_prompt == baseline_sys
    assert "⟦" not in sys_prompt and "⟦" not in user_prompt
    assert "样式标记" not in sys_prompt


def test_inline_emphasis_em_i_strong_b_roundtrip_via_translate_stage(monkeypatch):
    """End-to-end: import EPUB -> translate_stage -> rebuild EPUB preserves all 4 tags."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<h1>Chapter 1</h1>"
            "<p>She thought <em>this cannot be real</em> and read <i>Les Miserables</i>.</p>"
            "<p>He spoke with <strong>clear resolve</strong> and <b>firm tone</b>.</p>"
            "<p>Plain paragraph with no styling at all.</p>"
        )},
    ], title="Emphasis Novel")
    paras, _warnings, report = core.extract_document_paragraphs_with_report("book.epub", source)
    assert report.get("inline_styles"), report
    # Source paragraphs stay clean plain text (no markup pollution)
    assert all("<em>" not in p and "⟦" not in p for p in paras)

    captured_prompts: list[tuple[str, str]] = []

    def fake_translate_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        captured_prompts.append((sys_prompt, user_prompt))
        # Verify markers arrived for emphasized segments
        assert "⟦em1⟧this cannot be real⟦/em1⟧" in user_prompt
        assert "⟦i2⟧Les Miserables⟦/i2⟧" in user_prompt
        assert "⟦strong1⟧clear resolve⟦/strong1⟧" in user_prompt
        assert "⟦b2⟧firm tone⟦/b2⟧" in user_prompt
        return json.dumps([
            "第一章",
            "她想，⟦em1⟧这不可能是真的⟦/em1⟧，然后读起了⟦i2⟧悲惨世界⟦/i2⟧。",
            "他带着⟦strong1⟧坚定的决心⟦/strong1⟧和⟦b2⟧沉稳的语气⟦/b2⟧说道。",
            "完全没有强调格式的普通段落。",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_translate_llm)
    state = {
        "job_id": "job-emphasis-e2e",
        "filename": "book.epub",
        "source_lang": "English",
        "target_lang": "简体中文",
        "source_paras": list(paras),
        "source_paragraphs": list(paras),
        "paras": list(paras),
        "extraction_report": report,
        "segmentation": {"mode": "paragraph", "paragraph_ranges": [
            {"paragraph_index": idx, "start": idx, "end": idx + 1, "separators": []}
            for idx in range(len(paras))
        ]},
        "pairs": [],
        "glossary": [],
        "document_profile": {},
    }
    out_state = core.translate_stage(
        state,
        "job-emphasis-e2e",
        [],
        "DeepSeek",
        "sk-test",
        "deepseek-chat",
        "简体中文",
        "",
        enable_review=False,
        use_tm=False,
        use_translation_cache=False,
        knowledge_feedback=False,
    )
    # Persisted pair targets are pure plain text with ZERO residual markers
    for pair in out_state["pairs"]:
        assert "⟦" not in pair["target"] and "⟧" not in pair["target"], pair
        assert "⟦" not in pair["source"] and "⟧" not in pair["source"], pair
    assert out_state["pairs"][1]["target"] == "她想，这不可能是真的，然后读起了悲惨世界。"
    assert out_state["pairs"][2]["target"] == "他带着坚定的决心和沉稳的语气说道。"

    epub_bytes, epub_report = build_translation_epub(out_state, source)
    files = _unzip(epub_bytes)
    counts = _count_tags(files)
    assert counts == {"em": 1, "i": 1, "strong": 1, "b": 1}, (counts, epub_report)
    assert epub_report["inline_emphasis_source_count"] == 4
    assert epub_report["inline_emphasis_preserved_count"] == 4
    assert epub_report["inline_emphasis_fallback_count"] == 0
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "<em>这不可能是真的</em>" in ch_xml
    assert "<i>悲惨世界</i>" in ch_xml
    assert "<strong>坚定的决心</strong>" in ch_xml
    assert "<b>沉稳的语气</b>" in ch_xml
    assert "⟦" not in ch_xml and "⟧" not in ch_xml

    # Bilingual EPUB preserves emphasis on target too
    bi_bytes, bi_report = build_bilingual_epub(out_state, source)
    bi_counts = _count_tags(_unzip(bi_bytes))
    assert bi_counts["em"] >= 1 and bi_counts["strong"] >= 1
    assert bi_report["inline_emphasis_preserved_count"] == 4


def test_malformed_or_missing_model_markers_fall_back_without_losing_text(monkeypatch):
    """Model dropping or mangling markers never drops prose and never leaves residual markers."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<h1>Chapter 1</h1>"
            "<p>She whispered <em>never again</em> softly.</p>"
            "<p>He shouted <strong>stop now</strong> loudly.</p>"
            "<p>They saw <em>bright</em> and <b>dark</b> clouds.</p>"
            "<p>She read <i>important words</i> carefully.</p>"
            "<p>He repeated <em><strong>very carefully</strong></em> twice.</p>"
        )},
    ], title="Fallback Novel")
    paras, _warnings, report = core.extract_document_paragraphs_with_report("book.epub", source)

    def broken_marker_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        return json.dumps([
            "第一章",
            "她轻声低语再也不会了。",  # dropped marker completely
            "他大喊⟦strong1⟧立刻停下。",  # unclosed marker
            "他们看见⟦em1⟧明亮⟦b2⟧和⟦/em1⟧昏暗⟦/b2⟧的云。",  # interleaved/crossed nesting
            "她仔细读着⟦i99⟧重要的话⟦/i99⟧。",  # unknown marker id
            "他把⟦em1⟧⟦strong2⟧非常仔细地⟦/strong2⟧⟦/em1⟧重复了两遍。",  # valid nested emphasis
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", broken_marker_llm)
    state = {
        "job_id": "job-emphasis-fallback",
        "filename": "book.epub",
        "source_lang": "English",
        "target_lang": "简体中文",
        "source_paras": list(paras),
        "source_paragraphs": list(paras),
        "paras": list(paras),
        "extraction_report": report,
        "segmentation": {"mode": "paragraph", "paragraph_ranges": [
            {"paragraph_index": idx, "start": idx, "end": idx + 1, "separators": []}
            for idx in range(len(paras))
        ]},
        "pairs": [],
        "glossary": [],
        "document_profile": {},
    }
    out_state = core.translate_stage(
        state,
        "job-emphasis-fallback",
        [],
        "DeepSeek",
        "sk-test",
        "deepseek-chat",
        "简体中文",
        "",
        enable_review=False,
        use_tm=False,
        batch_size=10,
        use_translation_cache=False,
        knowledge_feedback=False,
    )
    expected_plain = [
        "第一章",
        "她轻声低语再也不会了。",
        "他大喊立刻停下。",
        "他们看见明亮和昏暗的云。",
        "她仔细读着重要的话。",
        "他把非常仔细地重复了两遍。",
    ]
    assert [p["target"] for p in out_state["pairs"]] == expected_plain

    epub_bytes, epub_report = build_translation_epub(out_state, source)
    files = _unzip(epub_bytes)
    text = _all_chapter_text(files)
    for line in expected_plain:
        assert line in text
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "⟦" not in ch_xml and "⟧" not in ch_xml
    assert "<em><strong>非常仔细地</strong></em>" in ch_xml
    assert _count_tags(files) == {"em": 1, "i": 0, "strong": 1, "b": 0}
    assert epub_report["inline_emphasis_source_count"] == 7
    assert epub_report["inline_emphasis_preserved_count"] == 2
    assert epub_report["inline_emphasis_fallback_count"] == 4
    assert len(epub_report["inline_emphasis_fallbacks"]) == 4
    assert any("强调" in w or "斜体" in w for w in epub_report["warnings"])


def test_manual_edit_invalidates_stale_spans_and_whole_paragraph_legacy_fallback():
    """Manual edits invalidate stale spans safely; whole-paragraph emphasis works on legacy state."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<h1>Chapter 1</h1>"
            "<p><em>Whole paragraph inner monologue.</em></p>"
            "<p>He saw <strong>one bright star</strong> tonight.</p>"
        )},
    ], title="Edit And Legacy")
    # 1) Legacy state without any inline_styles fields: whole-paragraph <em> still preserved
    legacy = translated_state("book.epub", source)
    legacy["pairs"][1]["target"] = "整段心理独白。"
    legacy["pairs"][2]["target"] = "他今晚看见一颗明亮的星。"
    data, report = build_translation_epub(legacy, source)
    files = _unzip(data)
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "<em>整段心理独白。</em>" in ch_xml
    assert report["inline_emphasis_preserved_count"] == 1
    assert report["inline_emphasis_fallback_count"] == 1

    # 2) Valid inline_styles followed by a manual edit to target -> safely falls back
    from folith.epub_emphasis import target_text_hash
    edited = translated_state("book.epub", source)
    edited["pairs"][2]["target"] = "他今晚看见一颗明亮的星。"
    edited["pairs"][2]["inline_styles"] = [{"tag": "strong", "start": 5, "end": 10}]
    edited["pairs"][2]["inline_styles_hash"] = target_text_hash("旧译文内容不同")
    data2, report2 = build_translation_epub(edited, source)
    ch_xml2 = _unzip(data2)["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "<strong>" not in ch_xml2
    assert "他今晚看见一颗明亮的星。" in ch_xml2
    assert report2["inline_emphasis_fallback_count"] >= 1


def test_inline_emphasis_coexists_with_footnote_links():
    """A paragraph with both <em> and a footnote reference renders valid XHTML for both."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<h1>Chapter 1</h1>"
            '<p>He called it <em>the great silence</em>.<a id="r1" href="#fn1" epub:type="noteref"><sup>1</sup></a></p>'
            '<aside id="fn1" epub:type="footnote"><p>See appendix. <a href="#r1">↩</a></p></aside>'
        )},
    ], title="Emphasis Plus Footnote")
    from folith.epub_emphasis import target_text_hash
    state = translated_state("book.epub", source)
    tgt = "他称之为大寂静。1"
    state["pairs"][1]["target"] = tgt
    state["pairs"][1]["inline_styles"] = [{"tag": "em", "start": 4, "end": 7}]
    state["pairs"][1]["inline_styles_hash"] = target_text_hash(tgt)
    state["pairs"][2]["target"] = "见附录。↩"

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    # Valid XML parsed without error
    ET.fromstring(files["EPUB/chapter-0001.xhtml"])
    assert "<em>大寂静</em>" in ch_xml
    assert 'epub:type="noteref"' in ch_xml
    assert 'epub:type="backlink"' in ch_xml
    assert report["inline_emphasis_preserved_count"] == 1
    assert report["footnote_ref_count"] == 1
    assert report["footnote_backlink_count"] == 1


def _emphasis_state_for_epub(source: bytes, job_id: str) -> tuple[dict, list[str]]:
    paras, _w, report = core.extract_document_paragraphs_with_report("book.epub", source)
    state = {
        "job_id": job_id,
        "filename": "book.epub",
        "source_lang": "English",
        "target_lang": "简体中文",
        "source_paras": list(paras),
        "source_paragraphs": list(paras),
        "paras": list(paras),
        "extraction_report": report,
        "segmentation": {"mode": "paragraph", "paragraph_ranges": [
            {"paragraph_index": idx, "start": idx, "end": idx + 1, "separators": []}
            for idx in range(len(paras))
        ]},
        "pairs": [],
        "glossary": [],
        "document_profile": {},
    }
    return state, paras


def test_plain_sibling_segment_cleans_leaked_batch_markers_while_keeping_literal_brackets(monkeypatch):
    """Returned AG-8: plain segment in an emphasized batch strips leaked ⟦/em1⟧, keeps literal ⟦⟧."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<p>She saw <em>alpha</em> first.</p>"
            "<p>Plain beta line.</p>"
            "<p>Literal ⟦keep⟧ bracket text.</p>"
        )},
    ], title="Leaked Marker")
    state, _paras = _emphasis_state_for_epub(source, "job-ag8-leak")

    def leaky_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        return json.dumps([
            "她先看见了⟦em1⟧甲⟦/em1⟧。",
            "乙⟦/em1⟧",
            "字面⟦keep⟧括号文本。",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", leaky_llm)
    out = core.translate_stage(
        state, "job-ag8-leak", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    assert out["pairs"][0]["target"] == "她先看见了甲。"
    assert out["pairs"][1]["target"] == "乙"
    assert out["pairs"][2]["target"] == "字面⟦keep⟧括号文本。"


def test_one_by_one_fallback_cleans_markers_from_subsequent_context(monkeypatch):
    """Returned AG-8: 1-by-1 fallback must not leak marked source or unstripped target into next context."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<p>She saw <em>alpha</em> first.</p>"
            "<p>Then beta followed.</p>"
        )},
    ], title="Fallback Context")
    state, _paras = _emphasis_state_for_epub(source, "job-ag8-fallback-ctx")
    calls: list[str] = []

    def fallback_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        calls.append(user_prompt)
        if len(calls) <= 3:
            # Force batch-level protocol failure across all 3 attempts to trigger 1-by-1 fallback
            return "not-json"
        if "alpha" in user_prompt and "beta" not in user_prompt.split("待翻译段落")[-1]:
            return json.dumps(["她先看见了⟦em1⟧甲⟦/em1⟧。"], ensure_ascii=False)
        # On segment 2, neither previous_source nor previous_target context may carry ⟦em1⟧
        prefix = user_prompt.split("待翻译段落")[0]
        assert "⟦em1⟧" not in prefix and "⟦/em1⟧" not in prefix, prefix
        return json.dumps(["随后乙⟦/em1⟧跟了上来。"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fallback_llm)
    out = core.translate_stage(
        state, "job-ag8-fallback-ctx", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    assert out["pairs"][0]["target"] == "她先看见了甲。"
    assert out["pairs"][1]["target"] == "随后乙跟了上来。"
    assert all("⟦" not in p["target"] and "⟧" not in p["target"] for p in out["pairs"])


def test_empty_segment_retry_cleans_leaked_markers(monkeypatch):
    """Returned AG-8: empty-segment retry strips leaked markers on plain and emphasized segments."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<p>She saw <em>alpha</em> first.</p>"
            "<p>Plain beta line.</p>"
        )},
    ], title="Retry Clean")
    state, _paras = _emphasis_state_for_epub(source, "job-ag8-retry")
    step = [0]

    def retry_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        step[0] += 1
        if step[0] == 1:
            return json.dumps(["她先看见了⟦em1⟧甲⟦/em1⟧。", ""], ensure_ascii=False)
        return json.dumps(["补译乙⟦/em1⟧"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", retry_llm)
    out = core.translate_stage(
        state, "job-ag8-retry", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    assert out["pairs"][0]["target"] == "她先看见了甲。"
    assert out["pairs"][1]["target"] == "补译乙"


def test_review_rewrite_leaves_no_residual_markers(monkeypatch):
    """Returned AG-8: review rewrite suggestions strip leaked markers and never corrupt export."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<p>She saw <em>alpha</em> first.</p>"
            "<p>Plain beta line.</p>"
        )},
    ], title="Review Rewrite")
    state, _paras = _emphasis_state_for_epub(source, "job-ag8-review")

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        if "专业翻译人员" not in sys_prompt:
            return json.dumps([
                {
                    "segment_index": 2,
                    "severity": "actionable",
                    "reason": "措辞优化",
                    "suggested_target": "复审改写⟦em1⟧乙⟦/em1⟧。",
                }
            ], ensure_ascii=False)
        return json.dumps([
            "她先看见了⟦em1⟧甲⟦/em1⟧。",
            "普通乙行。",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    out = core.translate_stage(
        state, "job-ag8-review", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=True, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    for pair in out["pairs"]:
        assert "⟦" not in pair["target"] and "⟧" not in pair["target"], pair
    for finding in out.get("findings") or []:
        suggested = str(finding.get("suggested_target") or "")
        assert "⟦" not in suggested and "⟧" not in suggested, finding
    epub_bytes, _rep = build_translation_epub(out, source)
    ch_xml = _unzip(epub_bytes)["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "⟦" not in ch_xml and "⟧" not in ch_xml

