"""分译条件写进提示词（#976）：单一命中说倾向，其余列全部；没有分译条件时逐字节不变。"""
import json
import logging
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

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
    assert "原文含「river」的段落倾向用「河岸」" in block
    assert "原文含「money、lent」的段落倾向用「银行」" in block or \
        "原文含「lent、money」的段落倾向用「银行」" in block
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
    assert "原文含「river」的段落倾向用「河岸」" in block
    assert injected == [] and glossary == []
    assert selected[0]["id"] == "concept:c1"
    assert _batch(["Nothing here."], [], _decisions())[0] == ""
    assert _batch([SOURCES[0]], [], _decisions(variants=False))[0] == ""


def test_retranslation_uses_the_same_lines():
    glossary = [_entry(), _entry("river", "河")]
    block = concept_prompt.retranslate_block(
        _render, glossary, _decisions(), SOURCES[0], 4)
    assert "原文含「river」的段落倾向用「河岸」" in block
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


def _requests(sources, decisions, **kwargs):
    """经真实的组包和发送函数，拿到模型实际收到的整段用户请求。"""
    sent = []

    def llm(provider, api_key, model, system_prompt, user_prompt, *args, **kw):
        sent.append(user_prompt)
        return json.dumps(["译"] * len(sources), ensure_ascii=False)

    block = _batch(sources, [_entry()], decisions, **kwargs)[0]
    packet = core._context.compile_context_packet(
        document_profile={}, document_synopsis={}, section_digest={},
        glossary_text=block, previous_source=[], previous_target=[],
        next_source=[], current_batch=list(sources), style_rules="")
    if len(sources) > 1:
        packet["current_paragraphs"] = [index // 2 for index in range(len(sources))]
    core.translate_batch(sources, [], [], block, "", "简体中文", "p", "k", "m",
                         context_packet=packet, call_llm_fn=llm)
    return sent[0]


@pytest.mark.parametrize("sources, ids", [
    (SOURCES, [0, 1, 2]),           # 首批、分组显示
    (SOURCES, [40, 41, 42]),        # 第二批起点不为 0
    (SOURCES[1:2], [41]),           # 拆批重试
    (SOURCES[:1], [40]),            # 单段
])
def test_the_request_points_at_lines_by_their_own_words(sources, ids):
    prompt = _requests(sources, _decisions(), ids=ids)
    assert not re.search(r"第 [\d、]+ 段倾向", prompt)
    body = prompt.split("待翻译", 1)[1]
    lines = [text for text in body.splitlines() if re.match(r"\d+\. ", text)]
    rules = re.findall(r"原文含「([^」]+)」的段落倾向用「([^」]+)」", prompt)
    assert rules
    for cues, _target in rules:
        for cue in cues.split("、"):
            assert any(cue in text and "bank" in text for text in lines), (cue, lines)


LONG = "The bank " + "of the old river kept every ledger of the town " * 4


@pytest.mark.parametrize("sources, ids, excepted", [
    (SOURCES, [0, 1, 2], 1),        # 首批
    (SOURCES, [40, 41, 42], 41),    # 第二批起点不为 0
    (SOURCES[1:2], [41], 41),       # 拆批重试
    (["Intro.", LONG], [7, 8], 8),  # 长段只引开头
])
def test_concept_exceptions_name_the_line_by_its_own_words(sources, ids, excepted):
    decisions = _decisions(variants=False, keep_variants=False, exceptions=[
        {"scope": f"segment:{excepted}", "target": "堤岸", "note": ""}])
    prompt = _requests(sources, decisions, ids=ids)
    rule = next(text for text in prompt.splitlines() if "bank -> 堤岸" in text)
    assert not re.search(r"第 \d+ 段|segment:", rule)
    quoted = re.search(r"原文(?:为|开头为)「(.+?)」", rule).group(1)
    lines = [re.sub(r"^\d+\. ", "", text)
             for text in prompt.split("待翻译", 1)[1].splitlines()
             if re.match(r"\d+\. ", text)]
    assert [text for text in lines if text.startswith(quoted)] == [sources[ids.index(excepted)].strip()]
