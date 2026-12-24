"""分译条件写进提示词（#976）：单一命中说倾向，其余列全部；没有分译条件时逐字节不变。"""
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import concept_prompt, terminology  # noqa: E402

SOURCES = ["He sat on the river bank.", "The bank lent him money.", "The bank was closed."]


def _entry(source="bank", target="银行", **extra):
    return {"id": f"t-{source}", "source": source, "target": target, "preferred": target,
            "status": "locked", "behavior": "translate", "scope": "document", **extra}


def _decisions(variants=True, key="bank", **extra):
    card = {"card_id": "c1", "member_keys": [key], "preferred_target": "",
            "keep_variants": True, "exceptions": [], "note": "", "decided_at": "x", **extra}
    if variants:
        card["contextual_variants"] = [
            {"target": "河岸", "context_cues": ["river"]},
            {"target": "银行", "context_cues": ["money", "lent"]}]
    return {"cards": {"c1": card}}


def _render(glossary):
    return core.glossary_block(core.normalize_glossary(glossary))


def _batch(sources, glossary, decisions, ids=None):
    selected, injected = terminology.select_glossary_for_segments(
        sources, glossary, concept_decisions=decisions,
        segment_ids=ids or list(range(len(sources))))
    return terminology.glossary_block(selected), selected, injected


# 改动前在同样输入上的输出；没有分译条件时必须一字不差。
PLAIN_LOCKED = "【锁定术语（必须使用首选译名，不得使用禁止译名）】：\n- river -> 河（ID: t-river）"
PLAIN_KEEP = (PLAIN_LOCKED
              + "\n【人工已允许保留多种译法（按语境选择，不必强行统一）】：\n- bank（ID: t-bank）")
PLAIN_RETRANSLATE = ("【锁定术语（必须使用首选译名，不得使用禁止译名）】：\n"
                     "- bank -> 银行\n- river -> 河")


def test_without_contextual_variants_every_path_is_byte_identical():
    glossary = [_entry(), _entry("river", "河")]
    decisions = _decisions(variants=False)
    assert _batch(SOURCES, glossary, decisions)[0] == PLAIN_KEEP
    assert concept_prompt.retranslate_block(
        _render, glossary, decisions, SOURCES[0], 0) == PLAIN_RETRANSLATE
    assert concept_prompt.retranslate_block(
        _render, glossary, None, SOURCES[0], 0) == PLAIN_RETRANSLATE


def test_single_hit_states_a_preference_and_never_locks():
    block, _selected, injected = _batch(SOURCES[:2], [_entry()], _decisions())
    assert "第 1 段倾向用「河岸」" in block and "第 2 段倾向用「银行」" in block
    assert "锁定术语" not in block and "按语境选择：" not in block
    assert injected == ["t-bank"]


def test_no_hit_or_several_hits_list_every_target_with_cues():
    for source in (SOURCES[2], "The river bank lent money."):
        block = _batch([source], [_entry()], _decisions())[0]
        assert "倾向用" not in block
        assert "河岸（线索：river）" in block and "银行（线索：money、lent）" in block


def test_concept_missing_from_the_glossary_is_prompt_only():
    glossary = []
    block, selected, injected = _batch([SOURCES[0]], glossary, _decisions())
    assert "第 1 段倾向用「河岸」" in block
    assert injected == [] and glossary == []
    assert selected[0]["id"] == "concept:c1"
    assert _batch(["Nothing here."], [], _decisions())[0] == ""
    assert _batch([SOURCES[0]], [], _decisions(variants=False))[0] == ""


def test_retranslation_uses_the_same_lines():
    glossary = [_entry(), _entry("river", "河")]
    block = concept_prompt.retranslate_block(
        _render, glossary, _decisions(), SOURCES[0], 4)
    assert "第 5 段倾向用「河岸」" in block
    assert "- river -> 河" in block and "bank -> 银行" not in block


def test_over_long_conditions_are_dropped_whole_and_recorded(caplog):
    decisions = _decisions()
    decisions["cards"]["c1"]["contextual_variants"][0]["context_cues"] = ["线索" * 150]
    with caplog.at_level(logging.WARNING):
        block = _batch([SOURCES[2]], [_entry()], decisions)[0]
    assert block == "" and "c1" in caplog.text


def test_locked_terms_keep_their_room():
    glossary = [_entry()] + [_entry(f"word{i:03d}", "很长的译名" * 6) for i in range(60)]
    source = "bank " + " ".join(f"word{i:03d}" for i in range(60))
    block = _batch([source], glossary, _decisions())[0]
    assert "word059" in block and "按语境选择" not in block
