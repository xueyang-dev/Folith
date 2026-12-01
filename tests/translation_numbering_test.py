"""Numbers inside translated text are content, not transport markers."""
import core
from folith.translation_protocol import parse_translation_response


def test_structured_targets_keep_numbered_text_even_if_source_is_not_numbered():
    def call(*args, **kwargs):
        return '["1. First result", "2. Second result"]'

    result = core.translate_batch(["第一项", "第二项"], "", "", "", "",
                                  "English", "p", "k", "m", call_llm_fn=call)
    assert result == ["1. First result", "2. Second result"]


def test_cached_targets_keep_numbered_text():
    class Cache:
        def get(self, key):
            return ["1. First result"]

    result = core.translate_batch(["第一项"], "", "", "", "", "English",
                                  "p", "k", "m", result_cache=Cache())
    assert result == ["1. First result"]


def test_single_plain_numbered_line_is_ambiguous_and_kept():
    assert parse_translation_response("1. First result", 1) == ["1. First result"]


def test_numbered_response_sequence_still_parses_outer_numbers():
    assert parse_translation_response("1. First result\n2. Second result", 2) == [
        "First result", "Second result"]


def test_prompt_distinguishes_input_indexes_from_source_numbering():
    prompt = core._translator_system("", "", "English")
    assert "输入段落前的序号仅用于对齐" in prompt
    assert "原文本身的编号和数字须保留" in prompt


# ---- #673：正文里的方括号是内容，不是传输层 JSON -----------------------------

def test_inline_citations_and_brackets_stay_inside_a_single_segment():
    """验收用例：正文里的 ``[1]`` 与 ``["quoted"]`` 不能当成传输层 JSON。"""
    prose = 'See Smith [1] and ["quoted"] for details.'
    assert parse_translation_response(prose, 1) == [prose]
    # 结尾就是引用时同样不能被吞掉（旧实现会解码成 [1] 再报协议错误）。
    tail = "本文引用见 [1]"
    assert parse_translation_response(tail, 1) == [tail]
    # 方括号两侧都是中文正文。
    mixed = '译文如下 [1] 和 ["quoted"] 都在正文里。'
    assert parse_translation_response(mixed, 1) == [mixed]


def test_canonical_envelopes_and_lead_ins_still_parse():
    assert parse_translation_response('["甲"]', 1) == ["甲"]
    assert parse_translation_response('以下是译文：\n["甲"]', 1) == ["甲"]
    assert parse_translation_response('Here are the translations:\n["a", "b"]', 2) == [
        "a", "b"]
    # 载荷在开头时，后面的客套话仍被忽略（旧行为不变）。
    assert parse_translation_response('["a", "b"]\n\nHope this helps!', 2) == ["a", "b"]


def test_malformed_wrappers_are_still_rejected():
    import pytest

    from folith.translation_protocol import TranslationProtocolError

    with pytest.raises(TranslationProtocolError) as unterminated:
        parse_translation_response('["unterminated', 1)
    assert unterminated.value.code == "unparseable_transport_wrapper"
    with pytest.raises(TranslationProtocolError) as wrong_count:
        parse_translation_response('["A", "B"]', 1)
    assert wrong_count.value.code == "wrong_item_count"
    with pytest.raises(TranslationProtocolError) as unknown_shape:
        parse_translation_response('{"foo": "bar"}', 1)
    assert unknown_shape.value.code == "unsupported_structured_shape"
    # 括号在正文中间、但整段不是 JSON：仍然是正文，不是「未闭合包装」。
    assert parse_translation_response("He said [hello] and left.", 1) == [
        "He said [hello] and left."]


def test_lead_in_with_a_markdown_fence_still_parses():
    """CX-63 716-B1：最常见的「一句引导 + ```json」回复必须照旧解析。"""
    assert parse_translation_response('以下是译文：\n```json\n["甲"]\n``` ', 1) == ["甲"]
    assert parse_translation_response(
        'Here are the translations:\n```json\n["a", "b"]\n``` ', 2) == ["a", "b"]
    # 围栏在响应开头时本来就是既有行为，一起守住。
    assert parse_translation_response('```json\n["甲"]\n```', 1) == ["甲"]


def test_multi_segment_lead_in_keeps_trailing_chatter():
    """多段批次里「引导语 + JSON + 尾随客套话」仍是原来的容忍度。"""
    assert parse_translation_response(
        'Here are the translations:\n["a", "b"]\n\nHope this helps!', 2) == ["a", "b"]
    # 单段时同样的形状是正文里的引用，不能被吞（#673 的验收句）。
    assert parse_translation_response(
        'See Smith [1] and ["quoted"] for details.', 1
    ) == ['See Smith [1] and ["quoted"] for details.']


def test_an_empty_array_inside_prose_is_prose():
    """CX-63 观察 2：正文里的「：[]」不是空信封；整段空数组仍是计数错误。"""
    import pytest

    from folith.translation_protocol import TranslationProtocolError

    assert parse_translation_response('默认参数为：[]', 1) == ['默认参数为：[]']
    with pytest.raises(TranslationProtocolError) as wrong_count:
        parse_translation_response('[]', 1)
    assert wrong_count.value.code == "wrong_item_count"
