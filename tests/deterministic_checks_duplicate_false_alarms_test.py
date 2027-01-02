"""Table-driven regressions for duplicate/expansion false alarms on terse sources.

All fixtures are synthetic; no real book text is used.
"""
from __future__ import annotations

import pytest

from folith import batch_alignment


# (name, sources, targets, target_lang, expected_ok, expected_indexes)
DUPLICATE_CASES = [
    # True positives kept: duplicated long targets for clearly different sources.
    ("en_long_duplicate", [
        "First distinct argument discusses monetary policy and central banks.",
        "Second completely unrelated paragraph examines medieval architecture.",
    ], [
        "委员会详细讨论了货币政策以及中央银行的作用。",
        "委员会详细讨论了货币政策以及中央银行的作用。",
    ], "简体中文", False, [0, 1]),
    ("ru_long_duplicate", [
        "Первый абзац подробно обсуждает денежную политику и центральные банки.",
        "Второй абзац подробно рассматривает средневековую архитектуру и мосты.",
    ], [
        "第一项截然不同的论点讨论货币政策以及中央银行的角色。",
        "第一项截然不同的论点讨论货币政策以及中央银行的角色。",
    ], "简体中文", False, [0, 1]),
    ("classical_long_duplicate", [
        "學而時習之不亦說乎有朋自遠方來不亦樂乎",
        "人不知而不慍不亦君子乎為人謀而不忠乎",
    ], [
        "学习并且按时温习，不也是一件很快乐的事情吗？",
        "学习并且按时温习，不也是一件很快乐的事情吗？",
    ], "简体中文", False, [0, 1]),
    ("zh_en_long_duplicate", [
        "第一项截然不同的论点讨论货币政策以及中央银行的角色与作用。",
        "第二项完全无关的段落考察中世纪欧洲的建筑风格与城市空间。",
    ], [
        "The first argument discusses monetary policy and central banks.",
        "The first argument discusses monetary policy and central banks.",
    ], "English", False, [0, 1]),

    # False positives removed: terse sources may legitimately share a rendering.
    ("en_terse_duplicate", [
        "Very well.",
        "All right.",
    ], [
        "好的，我先生，我明白了，就按照您说的去办吧。",
        "好的，我先生，我明白了，就按照您说的去办吧。",
    ], "简体中文", True, []),
    ("ru_terse_duplicate", [
        "Хорошо.",
        "Ладно.",
    ], [
        "好的，我先生，我明白了，就按照您说的去办吧。",
        "好的，我先生，我明白了，就按照您说的去办吧。",
    ], "简体中文", True, []),
    ("classical_terse_duplicate", [
        "學而習之",
        "溫故知新",
    ], [
        "学习并且按时温习，不断实践，才能真正掌握所学的知识。",
        "学习并且按时温习，不断实践，才能真正掌握所学的知识。",
    ], "简体中文", True, []),
    ("zh_en_terse_duplicate", [
        "不可能。",
        "办不到。",
    ], [
        "That is absolutely impossible for us to do right now.",
        "That is absolutely impossible for us to do right now.",
    ], "English", True, []),

    # False positives removed: nearly identical unspaced sources are related.
    ("classical_near_identical_sources", [
        "夫子曰學而時習之不亦說乎",
        "孔子曰學而時習之不亦說乎",
    ], [
        "孔子说：“学习了知识并且按时温习，不也是一件很快乐的事情吗？”",
        "孔子说：“学习了知识并且按时温习，不也是一件很快乐的事情吗？”",
    ], "简体中文", True, []),
    ("zh_en_near_identical_sources", [
        "第一项论点讨论货币政策以及中央银行的作用与角色。",
        "第一项论点讨论货币政策以及中央银行的作用和角色。",
    ], [
        "The first argument discusses monetary policy and the role of central banks.",
        "The first argument discusses monetary policy and the role of central banks.",
    ], "English", True, []),
]


@pytest.mark.parametrize(
    "name,sources,targets,target_lang,expected_ok,expected_indexes",
    DUPLICATE_CASES,
    ids=[case[0] for case in DUPLICATE_CASES],
)
def test_duplicate_target_detection_keeps_real_duplicates_and_drops_terse_alarms(
    name, sources, targets, target_lang, expected_ok, expected_indexes,
):
    report = batch_alignment.detect_batch_alignment_issues(
        sources, targets, target_lang=target_lang)
    assert report["ok"] is expected_ok, (name, report)
    if not expected_ok:
        assert report["error_code"] == "batch_misalignment"
        assert expected_indexes == [i for i in expected_indexes
                                    if i in report["affected_indexes"]]
        assert set(expected_indexes) <= set(report["affected_indexes"])


SHIFT_CASES = [
    ("en_shifted_numbers", [
        "The northern route has 12 stations and opens in spring.",
        "The southern route has 31 stations and opens in autumn.",
    ], [
        "The southern route has 31 stations and opens in autumn.",
        "The northern route has 12 stations and opens in spring.",
    ], "English"),
    ("zh_shifted_numbers", [
        "第一章共有12节，讲述北方边境的历史。",
        "第二章共有31节，讲述南方港口的变迁。",
    ], [
        "Chapter two has 31 sections and tells the southern port story.",
        "Chapter one has 12 sections and tells the northern border story.",
    ], "English"),
]


@pytest.mark.parametrize(
    "name,sources,targets,target_lang", SHIFT_CASES,
    ids=[case[0] for case in SHIFT_CASES],
)
def test_shifted_segments_are_still_reported(name, sources, targets, target_lang):
    report = batch_alignment.detect_batch_alignment_issues(
        sources, targets, target_lang=target_lang)
    assert report["ok"] is False, name
    assert report["error_code"] == "batch_misalignment"
    assert {0, 1} <= set(report["affected_indexes"])


EXPANSION_CASES = [
    ("numeric_hallucination", "119",
     "潮汐表与港口长期而稳定的排班彼此对应：船只离开码头就意味着停航，而停航意味着没有货物。",
     True),
    ("terse_latin_hallucination", "June.",
     "这是一个完全无关的长篇论述句子，包含关于经济制度、历史变迁与社会结构的大量虚构内容。",
     True),
    ("extreme_cjk_hallucination", "學而習之",
     "这一句话被扩写成极长且包含大量无关细节的论述，反复描述许多并未出现的人物、地点、事件、年代与因果推断，"
     "还加入了原文完全没有的对话、场景、心理活动和总结性评论，最后又重复了前面的全部内容。",
     True),
    ("classical_expansion_is_normal", "學而時習之",
     "学习了知识之后，要按时去复习和实践，这样才能真正掌握所学的道理。",
     False),
    ("classical_longer_clause_expansion_is_normal", "三人行必有我師焉",
     "几个人一起走路的时候，其中必定有人可以做我的老师，我要虚心向他学习。",
     False),
    ("zh_en_idiom_expansion_is_normal", "塞翁失馬",
     "A loss may turn out to be a gain, and a blessing in disguise may follow misfortune.",
     False),
]


@pytest.mark.parametrize(
    "name,source,target,expected_flag", EXPANSION_CASES,
    ids=[case[0] for case in EXPANSION_CASES],
)
def test_abnormal_expansion_is_script_aware(name, source, target, expected_flag):
    result = batch_alignment.is_abnormal_expansion(source, target, "简体中文")
    assert (result is not None) is expected_flag, (name, result)


def test_duplicate_check_stays_fast_on_twenty_five_hundred_segments():
    import time
    count = 2500
    sources = [f"Segment number {i} discusses a distinct topic in reasonable detail."
               for i in range(count)]
    targets = [f"第 {i} 段讨论了一个不同的主题，内容相当详细。" for i in range(count)]
    started = time.perf_counter()
    report = batch_alignment.detect_batch_alignment_issues(
        sources, targets, target_lang="简体中文")
    elapsed = time.perf_counter() - started
    assert report["ok"] is True
    assert elapsed < 2.0, f"2,500 segments took {elapsed:.3f}s"
