"""长资料超过审校上限时，目标语言和风格要求不能丢（#1062）。"""
import json
import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from folith import translation_evidence  # noqa: E402
from folith.translation_core import build_review_packet  # noqa: E402
from folith.translation_core.review_packet import _bounded  # noqa: E402

LIMIT = 12_000


def _state():
    return {"pairs": [{"source": "The bank was closed.", "target": "银行关门了。"}],
            "paras": ["The bank was closed."], "glossary": []}


def _context(sections, language="English", style="Keep the narrator plain."):
    profile = {"sections": [{"id": f"s{i}", "note": "章节说明" * 8} for i in range(sections)]}
    return {
        "adjacent_target_context": [{"segment_id": 1, "source": "a", "target": "b"}],
        "advisory_terminology_context": "bank -> 银行",
        "document_profile": profile,
        "document_synopsis": {"summary": "梗概" * 200},
        "next_source_context": ["next"],
        "previous_source_context": ["previous"],
        "previous_target_context": [],
        "section_digest": {"text": "本节摘要" * 20},
        "section_profile": {"id": "s0"},
        "style_constraints": style,
        "target_language": language,
        "review_focus": "whole_book_consistency",
    }


def _packet(context):
    return build_review_packet(_state(), context=context)


def _size(context):
    return sum(len(k) + len(json.dumps(v, ensure_ascii=False)) for k, v in context.items())


def _lengths():
    return [_size(_context(n)) for n in range(0, 700, 3)]


def test_the_sweep_covers_the_reported_range():
    sizes = _lengths()
    assert min(sizes) < 8_000 and max(sizes) > 40_000


@pytest.mark.parametrize("language", ["English", "简体中文"])
def test_required_fields_survive_every_length(language):
    for sections in range(0, 700, 3):
        source = _context(sections, language)
        context = _packet(source)["context"]
        assert context.get("target_language") == language, sections
        assert context.get("style_constraints") == source["style_constraints"], sections
        assert context["adjacent_target_context"] == source["adjacent_target_context"]
        assert context["section_digest"] == source["section_digest"]
        assert _size(context) <= LIMIT, sections


def test_packets_that_lost_nothing_are_unchanged():
    unchanged = 0
    for sections in range(0, 700, 3):
        source = _context(sections)
        before = _bounded(source, LIMIT)
        if set(before) == set(source):
            unchanged += 1
            assert json.dumps(_packet(source)["context"], ensure_ascii=False) == \
                json.dumps(before, ensure_ascii=False)
    assert unchanged > 10


def test_over_long_style_is_cut_and_recorded(caplog):
    with caplog.at_level(logging.WARNING):
        context = _packet(_context(400, style="风格" * 20_000))["context"]
    assert context["target_language"] == "English"
    assert context["style_constraints"].startswith("风格风格")
    assert _size(context) <= LIMIT and "style_constraints" in caplog.text


@pytest.mark.parametrize("language", ["English", "简体中文"])
@pytest.mark.parametrize("sections", [189, 400])
def test_review_request_is_sent_and_carries_the_requirements(language, sections):
    packet = _packet(_context(sections, language))
    requests = []

    def llm(_provider, _key, _model, system, user, **_kwargs):
        requests.append(system + user)
        return json.dumps({"findings": [], "evidence_requests": []})

    _findings, failed, trace = translation_evidence.review_translation_batch_with_evidence(
        ["The bank was closed."], ["银行关门了。"], "", "", language, "p", "k", "m",
        translation_evidence.TranslationEvidenceIndex(["The bank was closed."], [], [], {}, {}, [], []),
        call_llm=llm, segment_ids=[0], translation_core_packet=packet)
    assert not failed, trace.get("error")
    assert language in requests[0] and "Keep the narrator plain." in requests[0]
