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
NARROW_PROSE = (
    "The committee met on Tuesday,\n"
    "and reviewed the proposal,\n"
    "which had been drafted by a small team.\n"
    "They approved it."
)
PUNCTUATED_POEM = (
    "Roses are red.\n"
    "Violets are blue.\n"
    "Sugar is sweet.\n"
    "And so are you."
)
LONG_LINE_POEM = (
    "Roses are red and the evening light falls across the quiet garden.\n"
    "Violets are blue.\n"
    "Sugar is sweet."
)
INDENTED_POEM = "    Roses are red\n    Violets are blue"
SHORT_COMPLETE_PROSE = (
    "The cat sat on the mat.\n"
    "The dog ran in the yard.\n"
    "The bird flew away."
)
MID_LENGTH_PERIOD_POEM = (
    "Roses are red and the garden is quiet.\n"
    "Violets are blue in the evening light.\n"
    "Sugar is sweet when the morning is bright."
)
TWO_LINE_COUPLET = "Roses are red.\nViolets are blue."
MIXED_LONG_SHORT = (
    "A line that is very long and contains many words in it.\n"
    "Short line.\n"
    "Another short line.\n"
    "A second very long line with many more words in it."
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


def test_multi_stanza_translation_docx_keeps_each_stanza():
    from docx import Document

    data = translations_to_word([
        {"source": STANZA, "target": TARGET_STANZA},
        {"source": CLOSING, "target": TARGET_CLOSING},
    ], "简体中文").read()
    document = Document(io.BytesIO(data))
    texts = [paragraph.text for paragraph in document.paragraphs]
    assert TARGET_STANZA in texts
    assert TARGET_CLOSING in texts
    assert texts.index(TARGET_STANZA) < texts.index(TARGET_CLOSING)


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


def test_narrow_wrapped_prose_is_not_mistaken_for_a_poem():
    segments, meta = segmentation.segment_paragraphs([NARROW_PROSE], mode="sentence")
    assert len(segments) > 1, "a short-line prose column must still be sentence-split"
    assert all("\n" not in segment for segment in segments)
    assert segmentation.source_line_text(NARROW_PROSE) == NARROW_PROSE.replace("\n", " ")
    assert segmentation.target_line_text(NARROW_PROSE, "甲\n乙") == "甲 乙"
    assert meta["output_segment_count"] == len(segments)


def test_three_full_width_sentences_on_three_lines_stay_prose():
    # The engine-host fixtures save one complete sentence per source line; they
    # are prose and must keep producing three segments (never one poem block).
    text = (
        "Alpha source sentence for the engine host.\n"
        "Bravo source sentence for the engine host.\n"
        "Charlie source sentence for the engine host."
    )
    segments, _meta = segmentation.segment_paragraphs([text], mode="sentence")
    assert segments == text.split("\n")
    assert all("\n" not in segment for segment in segments)
    explicit, _meta = segmentation.segment_paragraphs([text], mode="lines")
    assert explicit == [text]


def test_period_poem_auto_is_prose_but_explicit_lines_keeps_it():
    # The conservative auto heuristic does not turn every-sentence lines into
    # hard-broken verse; the explicit TXT option does (R5-6 ruling).
    auto, _meta = segmentation.segment_paragraphs([PUNCTUATED_POEM], mode="sentence")
    assert len(auto) == 4
    assert all("\n" not in segment for segment in auto)
    explicit, _meta = segmentation.segment_paragraphs([PUNCTUATED_POEM], mode="lines")
    assert explicit == [PUNCTUATED_POEM]
    assert explicit[0].count("\n") == 3


def test_long_line_poem_auto_is_prose_but_explicit_lines_keeps_it():
    auto, _meta = segmentation.segment_paragraphs([LONG_LINE_POEM], mode="sentence")
    assert len(auto) == 3
    assert all("\n" not in segment for segment in auto)
    explicit, _meta = segmentation.segment_paragraphs([LONG_LINE_POEM], mode="lines")
    assert explicit == [LONG_LINE_POEM]
    assert explicit[0].count("\n") == 2


def test_short_complete_sentence_prose_stays_prose_or_uses_explicit_lines():
    auto, _meta = segmentation.segment_paragraphs([SHORT_COMPLETE_PROSE], mode="sentence")
    assert auto == SHORT_COMPLETE_PROSE.split("\n")
    assert all("\n" not in segment for segment in auto)
    explicit, _meta = segmentation.segment_paragraphs([SHORT_COMPLETE_PROSE], mode="lines")
    assert explicit == [SHORT_COMPLETE_PROSE]


def test_mid_length_period_poem_auto_is_prose_but_explicit_lines_keeps_it():
    auto, _meta = segmentation.segment_paragraphs([MID_LENGTH_PERIOD_POEM], mode="sentence")
    assert len(auto) == 3
    assert all("\n" not in segment for segment in auto)
    explicit, _meta = segmentation.segment_paragraphs([MID_LENGTH_PERIOD_POEM], mode="lines")
    assert explicit == [MID_LENGTH_PERIOD_POEM]


def test_two_line_couplet_and_mixed_length_need_explicit_lines():
    for text in (TWO_LINE_COUPLET, MIXED_LONG_SHORT):
        auto, _meta = segmentation.segment_paragraphs([text], mode="sentence")
        assert all("\n" not in segment for segment in auto)
        explicit, _meta = segmentation.segment_paragraphs([text], mode="lines")
        assert explicit == [text]


def test_poem_indentation_is_preserved():
    assert segmentation.structured_line_text(INDENTED_POEM) == INDENTED_POEM
    segments, _meta = segmentation.segment_paragraphs([INDENTED_POEM], mode="sentence")
    assert segments == [INDENTED_POEM]
    assert segments[0].startswith("    Roses")


def test_crlf_is_normalised_and_target_edge_blank_lines_are_dropped():
    assert segmentation.structured_line_text("Roses are red\r\nViolets are blue") == (
        "Roses are red\nViolets are blue")
    assert segmentation.target_line_text(
        "Roses are red\nViolets are blue", "甲\n乙\r\n\n") == "甲\n乙"


REVIEW_TARGET = "玫瑰红得像燃烧的火焰。\n紫罗兰蓝得像深夜的天空。\n糖儿甜得像蜂蜜一样。\n你也是这样的美好。"


def test_reviewer_suggestion_keeps_poem_line_breaks(tmp_path, monkeypatch):
    old_output = core.OUTPUT_DIR
    old_call = core.call_llm
    core.OUTPUT_DIR = tmp_path
    prompts = []
    review_calls = []

    def fake_llm(_provider, _api_key, _model, system_prompt, user_prompt, **_kwargs):
        if "独立的翻译审校专家" in (system_prompt or ""):
            prompts.append(("review", user_prompt))
            review_calls.append(user_prompt)
            if len(review_calls) > 1:
                return json.dumps({"findings": [], "evidence_requests": []},
                                  ensure_ascii=False)
            return json.dumps({"findings": [{
                "segment_id": 0,
                "category": "format_integrity",
                "severity": "actionable",
                "summary": "诗行被合并",
                "explanation": "译文缺少换行",
                "recommendation": "保留诗行",
                "source_span": None,
                "target_span": None,
                "confidence": 0.9,
                "detector": "test",
                "suggested_target": REVIEW_TARGET,
            }], "evidence_requests": []}, ensure_ascii=False)
        if "知识抽取" in (system_prompt or ""):
            return "[]"
        prompts.append(("translate", user_prompt))
        return json.dumps(["初译。"], ensure_ascii=False)

    core.call_llm = fake_llm
    try:
        state = core.new_job_state("poem-review.txt")
        state.update({
            "paras": [PUNCTUATED_POEM],
            "segmentation": {"mode": "lines", "locked": True},
            "target_lang": "简体中文",
            "review_mode": "always",
            "p1_done": True,
            "p2_done": False,
        })
        result = core.translate_stage(
            state, "txt-poem-review-876", [], "DeepSeek", "k", "m", "简体中文", "",
            enable_review=True, use_tm=False, batch_size=10)
    finally:
        core.OUTPUT_DIR = old_output
        core.call_llm = old_call
        core.reset_tm_dir_cache()

    assert any(kind == "review" for kind, _ in prompts), prompts
    assert len(review_calls) >= 2, "the suggestion must be re-reviewed before adoption"
    assert result["pairs"][0]["target"] == REVIEW_TARGET


def test_tm_hit_normalises_poem_line_breaks(tmp_path, monkeypatch):
    old_output = core.OUTPUT_DIR
    old_call = core.call_llm
    core.OUTPUT_DIR = tmp_path

    def fake_llm(_provider, _api_key, _model, system_prompt, _user_prompt, **_kwargs):
        if "知识抽取" in (system_prompt or ""):
            return "[]"
        return json.dumps(["不应调用模型"] * 10, ensure_ascii=False)

    core.call_llm = fake_llm
    try:
        state = core.new_job_state("poem-tm.txt")
        state.update({
            "paras": [PUNCTUATED_POEM],
            "segmentation": {"mode": "lines", "locked": True},
            "target_lang": "简体中文",
            "p1_done": True,
            "p2_done": False,
            "project_id": "poem-tm-876",
        })
        tm = {}
        core.tm_put(tm, PUNCTUATED_POEM.replace("\n", " "),
                    "甲\r\n乙\r\n丙\r\n丁", "简体中文")
        # `translate_stage` reconciles TM from reviewed pairs; inject the
        # seeded memory directly so the lookup path under test is exercised.
        monkeypatch.setattr(core, "load_tm", lambda _project=None: dict(tm))
        monkeypatch.setattr(core, "save_tm", lambda *_a, **_k: None)
        result = core.translate_stage(
            state, "txt-poem-tm-876", [], "DeepSeek", "k", "m", "简体中文", "",
            enable_review=False, use_tm=True, batch_size=10)
    finally:
        core.OUTPUT_DIR = old_output
        core.call_llm = old_call
        core.reset_tm_dir_cache()

    pair = result["pairs"][0]
    assert pair["from_tm"] is True
    assert pair["target"] == "甲\n乙\n丙\n丁"


def test_deterministic_repair_candidate_keeps_poem_line_breaks(tmp_path, monkeypatch):
    old_output = core.OUTPUT_DIR
    old_call = core.call_llm
    old_check = core.check_translation_batch
    old_repair = core.repair_batch
    core.OUTPUT_DIR = tmp_path

    def fake_llm(_provider, _api_key, _model, system_prompt, _user_prompt, **_kwargs):
        if "知识抽取" in (system_prompt or ""):
            return "[]"
        return json.dumps(["初译。"], ensure_ascii=False)

    checks = []

    def fake_check(sources, targets, *_args, **_kwargs):
        checks.append(list(targets))
        if len(checks) == 1:
            return [{
                "segment_index": 0,
                "severity": "actionable",
                "category": "format_integrity",
                "summary": "诗行被合并",
                "explanation": "译文缺少换行",
                "recommendation": "保留诗行",
                "source_span": None,
                "target_span": None,
            }]
        return []

    core.call_llm = fake_llm
    core.check_translation_batch = fake_check
    core.repair_batch = lambda *_args, **_kwargs: [REVIEW_TARGET]
    try:
        state = core.new_job_state("poem-repair.txt")
        state.update({
            "paras": [PUNCTUATED_POEM],
            "segmentation": {"mode": "lines", "locked": True},
            "target_lang": "简体中文",
            "p1_done": True,
            "p2_done": False,
        })
        result = core.translate_stage(
            state, "txt-poem-repair-876", [], "DeepSeek", "k", "m", "简体中文", "",
            enable_review=False, use_tm=False, batch_size=10)
    finally:
        core.OUTPUT_DIR = old_output
        core.call_llm = old_call
        core.check_translation_batch = old_check
        core.repair_batch = old_repair
        core.reset_tm_dir_cache()

    assert len(checks) >= 2, "the repair candidate must be rechecked"
    assert result["pairs"][0]["target"] == REVIEW_TARGET


SINGLE_LINE_TARGET = "玫瑰红 紫罗兰蓝 糖儿甜 你也是。"


def _tm_poem_pair(tmp_path, monkeypatch, *, seed_source, seed_target,
                  previous=None, next_=None, paras=None, poem_index=0,
                  model_reply="不应调用模型"):
    old_output = core.OUTPUT_DIR
    old_call = core.call_llm
    core.OUTPUT_DIR = tmp_path

    def fake_llm(_provider, _api_key, _model, system_prompt, _user_prompt, **_kwargs):
        if "知识抽取" in (system_prompt or ""):
            return "[]"
        return json.dumps([model_reply], ensure_ascii=False)

    core.call_llm = fake_llm
    tm = {}
    core.tm_put(tm, seed_source, seed_target, "简体中文",
                **core.tm_context_fields(previous, next_))
    old_load, old_save = core.load_tm, core.save_tm
    core.load_tm = lambda _project=None: dict(tm)
    core.save_tm = lambda *_args, **_kwargs: None
    try:
        state = core.new_job_state("poem-tm-single.txt")
        state.update({
            "paras": list(paras or [PUNCTUATED_POEM]),
            "segmentation": {"mode": "lines", "locked": True},
            "target_lang": "简体中文",
            "p1_done": True, "p2_done": False,
            "project_id": "poem-tm-single-876",
        })
        result = core.translate_stage(
            state, "txt-poem-tm-single-876", [], "DeepSeek", "k", "m",
            "简体中文", "", enable_review=False, use_tm=True, batch_size=10)
        return result["pairs"][poem_index]
    finally:
        core.OUTPUT_DIR = old_output
        core.call_llm = old_call
        core.load_tm = old_load
        core.save_tm = old_save
        core.reset_tm_dir_cache()


def _assert_line_break_review(pair, *, target=SINGLE_LINE_TARGET):
    assert pair["target"] == target
    assert pair["reviewed"] is False
    assert pair["review_status"] == "review_required"
    assert pair["line_break_review_required"] is True
    assert pair["review_reason"] == "换行结构与原文不一致"
    assert "\n" not in pair["target"], "must not invent a line-break redistribution"


def test_tm_exact_single_line_poem_is_review_required(tmp_path, monkeypatch):
    pair = _tm_poem_pair(
        tmp_path, monkeypatch,
        seed_source=PUNCTUATED_POEM.replace("\n", " "),
        seed_target=SINGLE_LINE_TARGET)
    _assert_line_break_review(pair)
    assert pair.get("from_tm") is True


def test_tm_normalized_single_line_poem_is_review_required(tmp_path, monkeypatch):
    pair = _tm_poem_pair(
        tmp_path, monkeypatch,
        seed_source=PUNCTUATED_POEM.replace("\n", "  "),
        seed_target=SINGLE_LINE_TARGET)
    _assert_line_break_review(pair)
    assert pair.get("tm_match") in {"exact", "normalized"}


def test_tm_context_conflict_single_line_poem_is_review_required(tmp_path, monkeypatch):
    rewritten = "按当前语境改写后的单行译文。"
    pair = _tm_poem_pair(
        tmp_path, monkeypatch,
        seed_source=PUNCTUATED_POEM.replace("\n", " "),
        seed_target=SINGLE_LINE_TARGET,
        previous="Seed previous paragraph.", next_="Seed next paragraph.",
        paras=["Before poem.", PUNCTUATED_POEM, "After poem."], poem_index=1,
        model_reply=rewritten)
    _assert_line_break_review(pair, target=rewritten)
    assert pair.get("tm_context_conflict") is True


def test_tm_multi_line_poem_target_keeps_lines_and_stays_approved(tmp_path, monkeypatch):
    pair = _tm_poem_pair(
        tmp_path, monkeypatch,
        seed_source=PUNCTUATED_POEM.replace("\n", " "),
        seed_target="甲\n乙\n丙\n丁")
    assert pair["target"] == "甲\n乙\n丙\n丁"
    assert pair.get("from_tm") is True
    assert pair.get("review_status") == "tm_approved"
    assert pair.get("line_break_review_required") is not True


def test_reviewer_single_line_suggestion_is_review_required(tmp_path, monkeypatch):
    old_output = core.OUTPUT_DIR
    old_call = core.call_llm
    core.OUTPUT_DIR = tmp_path
    review_calls = []

    def fake_llm(_provider, _api_key, _model, system_prompt, _user_prompt, **_kwargs):
        if "独立的翻译审校专家" in (system_prompt or ""):
            review_calls.append(system_prompt)
            if len(review_calls) > 1:
                return json.dumps({"findings": [], "evidence_requests": []},
                                  ensure_ascii=False)
            return json.dumps({"findings": [{
                "segment_id": 0,
                "category": "format_integrity",
                "severity": "actionable",
                "summary": "诗行被合并",
                "explanation": "译文缺少换行",
                "recommendation": "保留诗行",
                "source_span": None,
                "target_span": None,
                "confidence": 0.9,
                "detector": "test",
                "suggested_target": SINGLE_LINE_TARGET,
            }], "evidence_requests": []}, ensure_ascii=False)
        if "知识抽取" in (system_prompt or ""):
            return "[]"
        return json.dumps(["初译。"], ensure_ascii=False)

    core.call_llm = fake_llm
    try:
        state = core.new_job_state("poem-review-single.txt")
        state.update({
            "paras": [PUNCTUATED_POEM],
            "segmentation": {"mode": "lines", "locked": True},
            "target_lang": "简体中文",
            "review_mode": "always",
            "p1_done": True, "p2_done": False,
        })
        result = core.translate_stage(
            state, "txt-poem-review-single-876", [], "DeepSeek", "k", "m",
            "简体中文", "", enable_review=True, use_tm=False, batch_size=10)
    finally:
        core.OUTPUT_DIR = old_output
        core.call_llm = old_call
        core.reset_tm_dir_cache()

    pair = result["pairs"][0]
    assert review_calls, "the review path must have run"
    assert "\n" not in pair["target"], "a single-line suggestion must not be reflowed"
    assert pair["reviewed"] is False
    assert pair["review_status"] == "review_required"
    assert pair["review_reason"] == "换行结构与原文不一致"
    assert pair["line_break_review_required"] is True


def test_deterministic_repair_single_line_is_review_required(tmp_path, monkeypatch):
    old_output = core.OUTPUT_DIR
    old_call = core.call_llm
    old_check = core.check_translation_batch
    old_repair = core.repair_batch
    core.OUTPUT_DIR = tmp_path
    checks = []

    def fake_llm(_provider, _api_key, _model, system_prompt, _user_prompt, **_kwargs):
        if "知识抽取" in (system_prompt or ""):
            return "[]"
        return json.dumps(["初译。"], ensure_ascii=False)

    def fake_check(sources, targets, *_args, **_kwargs):
        checks.append(list(targets))
        if len(checks) == 1:
            return [{
                "segment_index": 0,
                "severity": "actionable",
                "category": "format_integrity",
                "summary": "诗行被合并",
                "explanation": "译文缺少换行",
                "recommendation": "保留诗行",
                "source_span": None,
                "target_span": None,
            }]
        return []

    core.call_llm = fake_llm
    core.check_translation_batch = fake_check
    core.repair_batch = lambda *_args, **_kwargs: [SINGLE_LINE_TARGET]
    try:
        state = core.new_job_state("poem-repair-single.txt")
        state.update({
            "paras": [PUNCTUATED_POEM],
            "segmentation": {"mode": "lines", "locked": True},
            "target_lang": "简体中文",
            "p1_done": True, "p2_done": False,
        })
        result = core.translate_stage(
            state, "txt-poem-repair-single-876", [], "DeepSeek", "k", "m",
            "简体中文", "", enable_review=False, use_tm=False, batch_size=10)
    finally:
        core.OUTPUT_DIR = old_output
        core.call_llm = old_call
        core.check_translation_batch = old_check
        core.repair_batch = old_repair
        core.reset_tm_dir_cache()

    pair = result["pairs"][0]
    assert len(checks) >= 2
    assert pair["target"] == SINGLE_LINE_TARGET
    assert pair["reviewed"] is False
    assert pair["review_status"] == "review_required"
    assert pair["line_break_review_required"] is True


def test_explicit_lines_mode_keeps_period_poem_through_translation(tmp_path, monkeypatch):
    old_output = core.OUTPUT_DIR
    old_call = core.call_llm
    core.OUTPUT_DIR = tmp_path
    prompts = []
    target = "玫瑰红。\n紫罗兰蓝。\n糖儿甜。\n你也是。"

    def fake_llm(_provider, _api_key, _model, system_prompt, user_prompt, **_kwargs):
        if "翻译流知识抽取器" in (system_prompt or ""):
            return "[]"
        prompts.append(user_prompt)
        return json.dumps([target], ensure_ascii=False)

    core.call_llm = fake_llm
    try:
        state = core.new_job_state("poem-lines-mode.txt")
        state.update({
            "paras": [PUNCTUATED_POEM],
            "segmentation": {"mode": "lines", "locked": True},
            "target_lang": "简体中文",
            "p1_done": True, "p2_done": False,
        })
        result = core.translate_stage(
            state, "txt-poem-lines-mode-876", [], "DeepSeek", "k", "m",
            "简体中文", "", enable_review=False, use_tm=False, batch_size=10)
    finally:
        core.OUTPUT_DIR = old_output
        core.call_llm = old_call
        core.reset_tm_dir_cache()

    pair = result["pairs"][0]
    assert prompts and PUNCTUATED_POEM in prompts[0]
    assert pair["source"] == PUNCTUATED_POEM
    assert pair["target"] == target
    assert pair.get("line_break_review_required") is not True
