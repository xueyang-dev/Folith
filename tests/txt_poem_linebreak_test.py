"""#876: TXT poem line breaks must survive segmentation, translation and DOCX.

The fixture is a two-stanza poem (three short lines, a blank line, one closing
line).  A manually wrapped prose paragraph is the control: its line breaks are
layout, not structure, and must keep the existing reflow behaviour.
"""
from __future__ import annotations

import io
import json

import core
from folith import segmentation, text_import
from folith.engine.document_export import pairs_to_word, translations_to_word

POEM = (
    "Roses are red\n"
    "Violets are blue\n"
    "Sugar is sweet\n"
    "\n"
    "And so are you.\n"
)
STANZA = "Roses are red\nViolets are blue\nSugar is sweet"
CLOSING = "And so are you."
TARGET_STANZA = "玫瑰红\n紫罗兰蓝\n糖儿甜"
TARGET_CLOSING = "你也是。"
PROSE = (
    "This is an ordinary prose paragraph that the author manually wrapped\n"
    "in a narrow editor even though it is one continuous piece of text and\n"
    "it should keep reflowing instead of gaining hard line breaks."
)


def _poem_paragraphs():
    paragraphs, _unsupported, _facts = text_import.extract_text_source(
        "poem.txt", POEM.encode("utf-8"))
    return paragraphs


def _run_translation(tmp_path, monkeypatch):
    old_output = core.OUTPUT_DIR
    old_call = core.call_llm
    core.OUTPUT_DIR = tmp_path
    prompts = []

    def fake_llm(_provider, _api_key, _model, system_prompt, user_prompt, **_kwargs):
        if "翻译流知识抽取器" in (system_prompt or ""):
            return "[]"
        prompts.append(user_prompt)
        return json.dumps([TARGET_STANZA, TARGET_CLOSING], ensure_ascii=False)

    core.call_llm = fake_llm
    try:
        paragraphs = _poem_paragraphs()
        segments, _meta = segmentation.segment_paragraphs(
            paragraphs, mode="sentence")
        state = core.new_job_state("poem.txt")
        state.update({
            "paras": segments,
            "source_paragraphs": paragraphs,
            "target_lang": "简体中文",
            "p1_done": True,
            "p2_done": False,
        })
        result = core.translate_stage(
            state, "txt-poem-876", [], "DeepSeek", "k", "m", "简体中文", "",
            enable_review=False, use_tm=False, batch_size=10)
    finally:
        core.OUTPUT_DIR = old_output
        core.call_llm = old_call
        core.reset_tm_dir_cache()
    return result, prompts


def test_txt_import_keeps_stanza_line_breaks():
    paragraphs = _poem_paragraphs()
    assert paragraphs == [STANZA, CLOSING]


def test_segmentation_keeps_poem_line_structure():
    segments, _meta = segmentation.segment_paragraphs(
        _poem_paragraphs(), mode="sentence")
    assert segments == [STANZA, CLOSING]
    assert "\n" not in segments[1]


def test_wrapped_prose_still_reflows_as_before():
    segments, _meta = segmentation.segment_paragraphs([PROSE], mode="sentence")
    assert segments, "the prose paragraph must still produce a segment"
    assert all("\n" not in segment for segment in segments), (
        "manual prose wraps are layout, not hard poem lines")
    assert " ".join(segments) == PROSE.replace("\n", " ")
    assert segmentation.source_line_text(PROSE) == PROSE.replace("\n", " ")
    assert segmentation.target_line_text(PROSE, "甲\n乙") == "甲 乙"


def test_translation_prompt_and_pairs_keep_poem_lines(tmp_path, monkeypatch):
    result, prompts = _run_translation(tmp_path, monkeypatch)
    assert prompts, "the translation provider must be called"
    assert STANZA in prompts[0], "the model must see the actual line breaks"
    pairs = result.get("pairs") or []
    assert [pair["source"] for pair in pairs] == [STANZA, CLOSING]
    assert [pair["target"] for pair in pairs] == [TARGET_STANZA, TARGET_CLOSING]


def test_pure_translation_docx_keeps_poem_lines():
    from docx import Document

    data = translations_to_word(
        [{"source": STANZA, "target": TARGET_STANZA}], "简体中文").read()
    document = Document(io.BytesIO(data))
    assert any(paragraph.text == TARGET_STANZA for paragraph in document.paragraphs)


def test_bilingual_docx_keeps_poem_lines():
    from docx import Document

    data = pairs_to_word(
        [{"source": STANZA, "target": TARGET_STANZA}],
        source_lang="English", target_lang="简体中文").read()
    document = Document(io.BytesIO(data))
    row = document.tables[0].rows[1]
    assert [cell.text for cell in row.cells] == [STANZA, TARGET_STANZA]


def test_retranslation_candidate_keeps_poem_lines(monkeypatch):
    from folith import delivery

    monkeypatch.setattr(
        core, "translate_batch",
        lambda *_args, **_kwargs: [TARGET_STANZA])
    result = delivery._generate_candidate_text(
        {"source": STANZA, "context_prev": [], "context_next": [],
         "source_links": None},
        "DeepSeek", "k", "m", "简体中文", "", "", [], None)
    assert result["candidate_target"] == TARGET_STANZA
