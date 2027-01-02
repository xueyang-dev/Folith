"""#796 E1: EPUB CSS emphasis import, whole-paragraph no-marker rule, cleanup/split/merge projection, and bilingual source emphasis."""
from __future__ import annotations

import io
import json
import zipfile
from xml.etree import ElementTree as ET

import core
from epub_export_test import synthetic_epub, translated_state
from folith import epub_emphasis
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


def _make_state(source: bytes, job_id: str, *, mode: str = "paragraph") -> tuple[dict, list[str]]:
    paras, _warnings, report = core.extract_document_paragraphs_with_report("book.epub", source)
    state = core.new_job_state("book.epub")
    state["job_id"] = job_id
    state["source_lang"] = "English"
    state["target_lang"] = "简体中文"
    state["source_paras"] = list(paras)
    units, _seg = core._apply_source_segmentation(state, list(paras), mode=mode)
    state["paras"] = list(units)
    state["extraction_report"] = report
    state["pairs"] = []
    state["glossary"] = []
    state["document_profile"] = {}
    return state, list(units)


# ---------------------------------------------------------------------------
# 1. External CSS, inline style, <cite>/<dfn>/<var>, CSS normal override & dropcap guard
# ---------------------------------------------------------------------------

def test_css_class_inline_style_and_semantic_tags_export_exact_emphasis(monkeypatch):
    css = (
        ".it { font-style: italic; }\n"
        ".bd { font-weight: 700; }\n"
        ".roman { font-style: normal; }\n"
        "p.quote-mix { font-style: italic; }\n"
        "p.dropcap::first-letter { font-weight: bold; }\n"
    )
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "stylesheet": "styles.css",
            "body": (
                "<h1>Chapter 1</h1>"
                '<p>She read <span class="it">Les Miserables</span> and '
                '<span style="font-style: oblique">Candide</span>.</p>'
                '<p>He spoke with <span class="bd">iron will</span>, '
                '<span style="font-weight: bold">clear voice</span>, '
                '<strong>firm tone</strong>, <b>steady hands</b>, '
                'citing <cite>The Republic</cite>, <dfn>logos</dfn>, and <var>alpha</var>.</p>'
                '<p class="quote-mix">Italic lead <span class="roman">upright middle</span> italic tail.</p>'
                '<p class="dropcap">Ordinary paragraph with a dropcap pseudo-element rule.</p>'
            ),
        }],
        stylesheets={"styles.css": css},
        title="CSS Emphasis Book",
    )
    state, units = _make_state(source, "job-e1-css")
    report_styles = state["extraction_report"].get("inline_styles") or {}
    # Paragraphs 1, 2, 3 carry inline emphasis; dropcap pseudo-element paragraph 4 does NOT
    assert "1" in report_styles and len(report_styles["1"]) == 2
    assert "2" in report_styles and len(report_styles["2"]) == 7
    assert "3" in report_styles and len(report_styles["3"]) == 2
    assert "4" not in report_styles

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        assert "⟦em1⟧Les Miserables⟦/em1⟧" in user_prompt
        assert "⟦em2⟧Candide⟦/em2⟧" in user_prompt
        assert "⟦strong1⟧iron will⟦/strong1⟧" in user_prompt
        assert "⟦strong2⟧clear voice⟦/strong2⟧" in user_prompt
        assert "⟦em5⟧The Republic⟦/em5⟧" in user_prompt
        assert "⟦em6⟧logos⟦/em6⟧" in user_prompt
        assert "⟦em7⟧alpha⟦/em7⟧" in user_prompt
        assert "⟦em1⟧Italic lead⟦/em1⟧ upright middle ⟦em2⟧italic tail.⟦/em2⟧" in user_prompt
        return json.dumps([
            "第一章",
            "她读了⟦em1⟧悲惨世界⟦/em1⟧和⟦em2⟧老实人⟦/em2⟧。",
            (
                "他以⟦strong1⟧钢铁意志⟦/strong1⟧、⟦strong2⟧清晰嗓音⟦/strong2⟧、"
                "⟦strong3⟧坚定语气⟦/strong3⟧和⟦b4⟧稳健双手⟦/b4⟧引用了"
                "⟦em5⟧理想国⟦/em5⟧、⟦em6⟧逻各斯⟦/em6⟧和⟦em7⟧阿尔法⟦/em7⟧。"
            ),
            "⟦em1⟧斜体开头⟦/em1⟧ 正体中间 ⟦em2⟧斜体结尾。⟦/em2⟧",
            "带首字下沉伪元素规则的普通段落。",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    out = core.translate_stage(
        state, "job-e1-css", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    epub_bytes, epub_report = build_translation_epub(out, source)
    files = _unzip(epub_bytes)
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    ET.fromstring(files["EPUB/chapter-0001.xhtml"])
    assert "<em>悲惨世界</em>" in ch_xml
    assert "<em>老实人</em>" in ch_xml
    assert "<strong>钢铁意志</strong>" in ch_xml
    assert "<strong>清晰嗓音</strong>" in ch_xml
    assert "<strong>坚定语气</strong>" in ch_xml
    assert "<b>稳健双手</b>" in ch_xml
    assert "<em>理想国</em>" in ch_xml
    assert "<em>逻各斯</em>" in ch_xml
    assert "<em>阿尔法</em>" in ch_xml
    assert "<em>斜体开头</em> 正体中间 <em>斜体结尾。</em>" in ch_xml
    assert "<strong>带首字下沉伪元素规则的普通段落。</strong>" not in ch_xml
    counts = _count_tags(files)
    assert counts == {"em": 7, "i": 0, "strong": 3, "b": 1}, (counts, epub_report)
    assert epub_report["inline_emphasis_fallback_count"] == 0


# ---------------------------------------------------------------------------
# 2. Whole-paragraph italic/bold MUST NOT inject prompt markers yet exports whole-paragraph italic
# ---------------------------------------------------------------------------

def test_whole_paragraph_italic_sends_zero_prompt_markers_and_exports_whole_italic(monkeypatch):
    css = ".epigraph { font-style: italic; }\n"
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "stylesheet": "styles.css",
            "body": (
                '<p class="epigraph">All quiet rivers run deep.</p>'
                "<p><em>Whole paragraph tag italic.</em></p>"
                '<p class="epigraph">Italic line with <strong>bold core</strong> inside.</p>'
            ),
        }],
        stylesheets={"styles.css": css},
        title="Whole Para Book",
    )
    state, _units = _make_state(source, "job-e1-whole")

    # First check batch containing ONLY pure whole-paragraph italics: zero markers & zero rule overhead
    prompt_only_whole, expected_only_whole = epub_emphasis.prepare_batch_sources(
        state, [(0, state["paras"][0]), (1, state["paras"][1])], 0
    )
    assert prompt_only_whole == [
        "All quiet rivers run deep.",
        "Whole paragraph tag italic.",
    ]
    assert all("⟦" not in text and "⟧" not in text for text in prompt_only_whole)
    assert not any(
        item.get("id") for items in expected_only_whole.values() for item in items
    )

    # Full translate_stage across all 3 paragraphs
    captured_user_prompts: list[str] = []

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        captured_user_prompts.append(user_prompt)
        # Paragraph 0 and 1 have NO markers; paragraph 2 has ONLY strong1 (not outer em!)
        assert "⟦em" not in user_prompt
        assert "All quiet rivers run deep." in user_prompt
        assert "Whole paragraph tag italic." in user_prompt
        assert "Italic line with ⟦strong1⟧bold core⟦/strong1⟧ inside." in user_prompt
        return json.dumps([
            "静水流深。",
            "整段标签斜体。",
            "包含⟦strong1⟧粗体核心⟦/strong1⟧的整段斜体。",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    out = core.translate_stage(
        state, "job-e1-whole", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    assert captured_user_prompts
    assert out["pairs"][0].get("whole_paragraph_styles") == ["em"]
    assert out["pairs"][1].get("whole_paragraph_styles") == ["em"]
    assert out["pairs"][2].get("whole_paragraph_styles") == ["em"]
    assert out["pairs"][2].get("inline_styles")

    epub_bytes, epub_report = build_translation_epub(out, source)
    files = _unzip(epub_bytes)
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    ET.fromstring(files["EPUB/chapter-0001.xhtml"])
    assert "<em>静水流深。</em>" in ch_xml
    assert "<em>整段标签斜体。</em>" in ch_xml
    assert "<em>包含<strong>粗体核心</strong>的整段斜体。</em>" in ch_xml
    assert epub_report["inline_emphasis_fallback_count"] == 0


# ---------------------------------------------------------------------------
# 3. source_cleanup multi-paragraph merge & sentence segmentation keep emphasis
# ---------------------------------------------------------------------------

def test_source_cleanup_merge_and_sentence_segmentation_preserve_emphasis():
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": (
                "<p>First half with <em>dawn light</em></p>"
                "<p>and second half with <strong>warm wind</strong>. Next sentence has <i>quiet snow</i>.</p>"
            ),
        }],
        title="Cleanup And Split",
    )
    paras, _w, report = core.extract_document_paragraphs_with_report("book.epub", source)
    assert len(paras) == 2

    # Simulate source_cleanup merging the two raw paragraphs into one cleaned paragraph,
    # then sentence-splitting that cleaned paragraph into two translation segments.
    merged_clean = f"{paras[0]} {paras[1]}"
    seg0 = "First half with dawn light and second half with warm wind."
    seg1 = "Next sentence has quiet snow."
    assert merged_clean == f"{seg0} {seg1}"

    state = {
        "source_paras": list(paras),
        "source_paragraphs": [merged_clean],
        "source_cleanup": {"output_input_indices": [[0, 1]]},
        "paras": [seg0, seg1],
        "extraction_report": report,
        "segmentation": {
            "mode": "sentence",
            "paragraph_ranges": [
                {"paragraph_index": 0, "start": 0, "end": 2, "separators": [" "]},
            ],
        },
    }
    seg_map = epub_emphasis.segment_emphasis_map(state)
    assert 0 in seg_map and 1 in seg_map
    assert [(sp["tag"], seg0[sp["start"]:sp["end"]]) for sp in seg_map[0]] == [
        ("em", "dawn light"),
        ("strong", "warm wind"),
    ]
    assert [(sp["tag"], seg1[sp["start"]:sp["end"]]) for sp in seg_map[1]] == [
        ("i", "quiet snow"),
    ]


# ---------------------------------------------------------------------------
# 4. Manual split_segment and merge_segments preserve inline_styles on export
# ---------------------------------------------------------------------------

def test_manual_split_and_merge_segments_preserve_inline_styles():
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": (
                "<h1>Chapter 1</h1>"
                "<p>First clause with <em>alpha</em>, and second clause with <strong>beta</strong>.</p>"
                "<p>Third clause with <i>gamma</i>.</p>"
            ),
        }],
        title="Split Merge Book",
    )
    job_id = "job-e1-split-merge"
    state, units = _make_state(source, job_id, mode="sentence")
    assert len(units) == 3
    t0 = "第一章"
    t1 = "前半句包含甲词，后半句包含乙词。"
    t2 = "第三句包含丙词。"
    state["pairs"] = [
        {"source": units[0], "target": t0, "reviewed": True},
        {
            "source": units[1],
            "target": t1,
            "reviewed": True,
            "inline_styles": [
                {"tag": "em", "start": 5, "end": 7},
                {"tag": "strong", "start": 13, "end": 15},
            ],
            "inline_styles_hash": epub_emphasis.target_text_hash(t1),
        },
        {
            "source": units[2],
            "target": t2,
            "reviewed": True,
            "inline_styles": [{"tag": "i", "start": 5, "end": 7}],
            "inline_styles_hash": epub_emphasis.target_text_hash(t2),
        },
    ]
    core.save_job_state(job_id, state)

    # Split segment 1 into two segments
    after_split = core.mutate_translation_segments(
        job_id, 1, "split",
        source_a="First clause with alpha,",
        source_b="and second clause with beta.",
        target_a="前半句包含甲词，",
        target_b="后半句包含乙词。",
    )
    assert len(after_split["pairs"]) == 4
    p_left, p_right = after_split["pairs"][1], after_split["pairs"][2]
    assert epub_emphasis.valid_pair_spans(p_left, p_left["target"]) == (
        [{"tag": "em", "start": 5, "end": 7}], None
    )
    assert epub_emphasis.valid_pair_spans(p_right, p_right["target"]) == (
        [{"tag": "strong", "start": 5, "end": 7}], None
    )

    # Now merge segment 2 (beta) and segment 3 (gamma)
    after_merge = core.mutate_translation_segments(job_id, 2, "merge")
    assert len(after_merge["pairs"]) == 3
    p_merged = after_merge["pairs"][2]
    merged_spans, fb = epub_emphasis.valid_pair_spans(p_merged, p_merged["target"])
    assert fb is None
    assert [(sp["tag"], p_merged["target"][sp["start"]:sp["end"]]) for sp in merged_spans] == [
        ("strong", "乙词"),
        ("i", "丙词"),
    ]
    # Export verifies split + merged inline emphasis survives into valid XHTML
    epub_bytes, _rep = build_translation_epub(after_merge, source)
    ch_xml = _unzip(epub_bytes)["EPUB/chapter-0001.xhtml"].decode("utf-8")
    ET.fromstring(_unzip(epub_bytes)["EPUB/chapter-0001.xhtml"])
    assert "<em>甲词</em>" in ch_xml
    assert "<strong>乙词</strong>" in ch_xml
    assert "<i>丙词</i>" in ch_xml


# ---------------------------------------------------------------------------
# 5. Bilingual EPUB preserves emphasis on source side too
# ---------------------------------------------------------------------------

def test_bilingual_epub_renders_source_side_emphasis():
    css = ".it { font-style: italic; }\n"
    source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "stylesheet": "styles.css",
            "body": (
                '<h1>Chapter with <span class="it">Subtitle</span></h1>'
                '<p>Source line with <span class="it">italic phrase</span> and <strong>bold word</strong>.</p>'
            ),
        }],
        stylesheets={"styles.css": css},
        title="Bilingual Source Emphasis",
    )
    state = translated_state("book.epub", source)
    state["pairs"][0]["target"] = "带副标题的章节"
    state["pairs"][0]["inline_styles"] = [{"tag": "em", "start": 1, "end": 4}]
    state["pairs"][0]["inline_styles_hash"] = epub_emphasis.target_text_hash("带副标题的章节")
    tgt1 = "包含斜体短语和粗体词的译文。"
    state["pairs"][1]["target"] = tgt1
    state["pairs"][1]["inline_styles"] = [
        {"tag": "em", "start": 2, "end": 6},
        {"tag": "strong", "start": 7, "end": 10},
    ]
    state["pairs"][1]["inline_styles_hash"] = epub_emphasis.target_text_hash(tgt1)

    bi_bytes, _rep = build_bilingual_epub(state, source)
    files = _unzip(bi_bytes)
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    ET.fromstring(files["EPUB/chapter-0001.xhtml"])
    # Source side keeps emphasis on both heading-source and body bilingual-source
    assert "<em>Subtitle</em>" in ch_xml
    assert "<em>italic phrase</em>" in ch_xml
    assert "<strong>bold word</strong>" in ch_xml
    # Target side keeps emphasis too
    assert "<em>斜体短语</em>" in ch_xml
    assert "<strong>粗体词</strong>" in ch_xml


# ---------------------------------------------------------------------------
# 6. Plain EPUB & legacy state.json load-then-save byte-for-byte identity
# ---------------------------------------------------------------------------

def test_plain_epub_unchanged_and_legacy_state_json_roundtrip_byte_identical():
    plain_source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": "<h1>Plain Chapter</h1><p>Just plain prose with no emphasis.</p>",
        }],
        title="Plain Book",
    )
    paras, _w, report = core.extract_document_paragraphs_with_report("plain.epub", plain_source)
    assert "inline_styles" not in report
    state = translated_state("plain.epub", plain_source)
    epub_bytes, epub_report = build_translation_epub(state, plain_source)
    assert _count_tags(_unzip(epub_bytes)) == {"em": 0, "i": 0, "strong": 0, "b": 0}
    assert epub_report["inline_emphasis_source_count"] == 0

    # Legacy state.json on disk (without any E1 emphasis keys): load then save must be byte-for-byte identical
    # (aside from the monotonic snapshot_revision counter incremented by save_job_state).
    job_id = "job-legacy-byte-identical"
    legacy_payload = core.new_job_state("legacy.epub")
    legacy_payload.update({
        "job_id": job_id,
        "source_lang": "English",
        "target_lang": "简体中文",
        "source_paras": ["Chapter 1", "A legacy paragraph."],
        "source_paragraphs": ["Chapter 1", "A legacy paragraph."],
        "paras": ["Chapter 1", "A legacy paragraph."],
        "pairs": [
            {"source": "Chapter 1", "target": "第一章"},
            {"source": "A legacy paragraph.", "target": "一个旧段落。"},
        ],
        "extraction_report": {"chapters": 1},
    })
    core.save_job_state(job_id, legacy_payload)
    # Normalize once to simulate a real on-disk legacy state.json written by an earlier version
    seeded = core.load_job_state(job_id)
    core.save_job_state(job_id, seeded)
    state_path = core.job_state_path(job_id)
    original_bytes = state_path.read_bytes()

    loaded = core.load_job_state(job_id)
    assert "inline_styles" not in (loaded.get("extraction_report") or {})
    assert all("whole_paragraph_styles" not in p for p in loaded["pairs"])
    # Exact serialized payload after load is byte-for-byte identical to disk
    assert json.dumps(loaded, ensure_ascii=False, separators=(",", ":")).encode("utf-8") == original_bytes
    core.save_job_state(job_id, loaded)
    saved_bytes = state_path.read_bytes()
    assert saved_bytes.replace(b'"snapshot_revision":3', b'"snapshot_revision":2') == original_bytes
