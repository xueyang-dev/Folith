"""Regression tests for batch prompt framing, alignment, expansion, and bounded recovery.

All fixtures are synthetic and compact; no model calls or copyrighted book excerpts.
"""
from __future__ import annotations

import json
import time
import pytest

import core
from folith import (
    batch_alignment,
    context,
    list_markers,
    repair,
    translation_protocol,
)
from folith.engine import glossary_checks, quality_tuning, translation_retry_helpers


# ---------------------------------------------------------------------------
# A. Prompt control-identifier separation (all paths + collision guard)
# ---------------------------------------------------------------------------

def test_prompt_item_and_grouped_batch_separate_control_tags_from_source():
    src_plain = "Duclos, D., 101"
    src_note = "1 Author, A. (1998) Study Title."
    item_plain = context.prompt_item(15, src_plain)
    item_note = context.prompt_item(0, src_note)

    assert item_plain == "【条目 16】\nDuclos, D., 101"
    assert "16. " not in item_plain
    assert item_note == "【条目 1】\n1 Author, A. (1998) Study Title."
    assert "标识勿译" not in item_note

    grouped = context._render_grouped_batch([src_plain, src_note], [1, 2])
    assert "1. Duclos" not in grouped
    assert "【条目 1】\nDuclos, D., 101" in grouped
    assert "【条目 2】\n1 Author, A. (1998) Study Title." in grouped


def test_repair_prompt_separates_control_tags_and_forbids_echoing():
    prompt = translation_retry_helpers.build_repair_user_prompt(
        ["Smith, J., 42", "3 B. Jones (1995) Title."],
        ["1. 史密斯，J.，42", "B. 琼斯（1995）《标题》。"],
        [{"segment_index": 0, "severity": "actionable", "reason": "added marker"}],
        "",
        "array",
    )
    assert "1. 原文：" not in prompt
    assert "【条目 1】\n原文：Smith, J., 42" in prompt
    assert "【条目 2】\n原文：3 B. Jones (1995) Title." in prompt
    assert "不要输出【条目 N】标签或额外序号" in prompt


def test_prompt_tag_collision_switches_to_safe_label():
    sources = ["原文提到【条目 1】的示例。", "普通句子。"]
    label = batch_alignment.choose_item_tag_label(sources)
    assert label != batch_alignment.ITEM_TAG_LABEL
    rendered = context._render_grouped_batch(sources, [1, 1])
    assert f"【{label} 1】\n原文提到【条目 1】的示例。" in rendered
    # Literal tag already present in source is NOT flagged as a leak.
    assert batch_alignment.control_tag_leaked(sources[0], "译文提到【条目 1】的示例。") is None
    # A leaked control tag that was absent from source IS flagged.
    assert batch_alignment.control_tag_leaked(sources[1], "【条目 2】\n普通句子。") == "【条目 2】"


def test_system_prompt_documents_control_tags_and_json_schema_zero_index():
    arr_sys = quality_tuning.build_translator_system("", "", "简体中文")
    assert "输入段落前的序号仅用于对齐" in arr_sys
    assert "【条目 N】" in arr_sys
    assert "原文本身的编号和数字须保留" in arr_sys
    assert "禁止合并相邻条目" in arr_sys

    schema_sys = quality_tuning.build_translator_system(
        "", "", "简体中文", response_format_mode="json_schema"
    )
    assert "index 从 0 开始递增" in schema_sys


# ---------------------------------------------------------------------------
# B. Response formats & compatibility paths
# ---------------------------------------------------------------------------

def test_array_of_objects_rejects_swapped_or_duplicate_indexes():
    swapped = json.dumps([{"index": 1, "text": "乙"}, {"index": 0, "text": "甲"}])
    with pytest.raises(translation_protocol.TranslationProtocolError) as exc:
        translation_protocol.parse_translation_response(swapped, 2)
    assert exc.value.code == "translation_indexes_not_sequential"

    dup = json.dumps([{"index": 0, "text": "甲"}, {"index": 0, "text": "乙"}])
    with pytest.raises(translation_protocol.TranslationProtocolError) as exc2:
        translation_protocol.parse_translation_response(dup, 2)
    assert exc2.value.code == "translation_indexes_not_sequential"

    ordered_zero = json.dumps([{"index": 0, "text": "甲"}, {"index": 1, "text": "乙"}])
    assert translation_protocol.parse_translation_response(ordered_zero, 2) == ["甲", "乙"]
    ordered_one = json.dumps([{"index": 1, "text": "甲"}, {"index": 2, "text": "乙"}])
    assert translation_protocol.parse_translation_response(ordered_one, 2) == ["甲", "乙"]


def test_numbered_fallback_preserves_continuation_lines_without_swallowing_chatter():
    raw = "1. 第一行\n第一行续文\n2. 第二行\n\nHope this helps!"
    assert translation_protocol.parse_translation_response(raw, 2) == [
        "第一行\n第一行续文",
        "第二行",
    ]


def test_legacy_json_object_and_single_segment_paths_remain_compatible():
    assert translation_protocol.parse_translation_response('{"1": "甲", "2": "乙"}', 2) == ["甲", "乙"]
    assert translation_protocol.parse_translation_response(
        json.dumps({"translations": [{"index": 0, "text": "甲"}, {"index": 1, "text": "乙"}]}), 2
    ) == ["甲", "乙"]
    assert translation_protocol.parse_translation_response("1. 标题一", 1) == ["1. 标题一"]
    assert translation_protocol.parse_translation_response("纯文本译文", 1) == ["纯文本译文"]


# ---------------------------------------------------------------------------
# C. Protect real note numbers, author initials, years, page numbers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt", [
    ("3 C. Author (1997) Anthology.", "C. Author (1997) Anthology."),
    ("4 G. Writer (1984) History of Work.", "G. Writer (1984) History of Work."),
    ("6 L. Scholar (1996) Social Study.", "L. 学者 (1996) 社会研究。"),
    ("7 X. Analyst (1997) Article, Journal, 15 April.", "X. 分析师 (1997) 文章。"),
    ("14 J.S. Mill ([1836] 1967) Collected Works.", "J.S. Mill ([1836] 1967) 全集。"),
])
def test_dropped_note_number_exposing_author_initial_is_not_flagged_as_added_marker(src, tgt):
    assert list_markers.added_markers(src, tgt, "简体中文") == []
    # The missing real note number is still caught by numeric_integrity.
    missing = glossary_checks.check_number_structure(src, tgt, "简体中文", 0)
    assert missing and missing[0]["category"] == "numeric_integrity"


def test_real_invented_markers_still_detected():
    assert list_markers.added_markers("Author, A., 101", "16. 作者，A.，101", "简体中文") == ["16."]
    assert list_markers.added_markers("Notes", "I. 注释", "简体中文") == ["I."]
    assert list_markers.added_markers("June.", "17. 6月。", "简体中文") == ["17."]


# ---------------------------------------------------------------------------
# D. Equal-length misaligned / merged / duplicated bibliography detection
# ---------------------------------------------------------------------------

def _synthetic_biblio_shift():
    sources = [
        "9 A. Alpha ([1836] 1968) Artisans and Trade.",
        "London: North Press p.78.",
        "10 See B. Beta (1985) Values and Socio-",
        "Cultural Debate.",
        "London: B.T.",
        "Gamma Books, p.30.",
        "11 C. Delta, op cit., p.408.",
        "12 D. Epsilon (1984) Ideas of Industry.",
        "London: Zeta Press, p.193.",
        "13 See Eta (1843) Collected Works, vol. 4.",
    ]
    shifted = [
        "9 A. Alpha ([1836] 1968) Artisans and Trade. 2. London: North Press p.78.",
        "10 See B. Beta (1985) Values and Socio-",
        "4. Cultural Debate. 5. London: B.T. 6. Gamma Books, p.30.",
        "11 C. Delta, 同上, p.408.",
        "12 D. Epsilon (1984) Ideas of Industry.",
        "9. London: Zeta Press, p.193.",
        "13 See Eta (1843) Collected Works, vol. 4. 11. Edinburgh: Theta, pp.40–126.",
        "14 J.S. 13. Iota ([1836] 1967) Collected Works, vol. IV. 14. London:",
        "15. Kappa & Lambda, p.321.",
        "15 M. Mu (1987) Time to Work, 1850–1880.",
    ]
    return sources, shifted


def test_equal_length_shifted_bibliography_array_is_rejected_with_sources():
    sources, shifted = _synthetic_biblio_shift()
    payload = json.dumps(shifted, ensure_ascii=False)
    # Without sources, legacy pure-transport parser keeps backward compatibility.
    assert len(translation_protocol.parse_translation_response(payload, len(sources))) == len(sources)
    # With sources, equal-length shifted/merged payload is rejected.
    with pytest.raises(translation_protocol.TranslationProtocolError) as exc:
        translation_protocol.parse_translation_response(
            payload, len(sources), sources=sources, target_lang="简体中文"
        )
    assert exc.value.code == "batch_misalignment"
    assert not exc.value.localized
    assert set(range(8)).issubset(set(exc.value.affected_indexes))

    # check_translation_batch also blocks it if encountered post-hoc.
    findings = core.check_translation_batch(sources, shifted, [], "简体中文")
    blocking = [f for f in findings if f.get("kind") == "batch_misalignment" and f["severity"] == "blocking"]
    assert blocking


def test_duplicate_targets_for_distinct_sources_are_detected():
    sources = [
        "First distinct argument discusses monetary policy and central banks.",
        "Second completely unrelated paragraph examines medieval architecture.",
    ]
    dup_targets = [
        "第一项截然不同的论点讨论货币政策以及中央银行的角色。",
        "第一项截然不同的论点讨论货币政策以及中央银行的角色。",
    ]
    report = batch_alignment.detect_batch_alignment_issues(sources, dup_targets, target_lang="简体中文")
    assert not report["ok"]
    assert report["error_code"] == "batch_misalignment"
    assert report["affected_indexes"] == [0, 1]


def test_prompt_ordinal_echo_batch_is_detected():
    sources = ["Alpha, A., 10", "Beta, B., 20", "58–9, 71", "Gamma, C., 30"]
    echoed = ["1. 阿尔法，A.，10", "2. 贝塔，B.，20", "58–9, 71", "4. 伽马，C.，30"]
    report = batch_alignment.detect_batch_alignment_issues(sources, echoed, target_lang="简体中文")
    assert not report["ok"]
    assert report["error_code"] == "prompt_ordinal_echo"
    assert report["affected_indexes"] == [0, 1, 3]
    assert report["localized"] is True


# ---------------------------------------------------------------------------
# E. Structured-list batching (bibliographies, indexes, notes)
# ---------------------------------------------------------------------------

def test_structured_batch_splitter_caps_index_and_keeps_split_notes_together():
    index_items = [f"Entry{i}, A., {10 + i}–{12 + i}" for i in range(20)]
    split = batch_alignment.split_structured_group_batches([index_items])
    assert all(len(b) <= batch_alignment.STRUCTURED_BATCH_MAX_ITEMS for b in split)
    assert [x for b in split for x in b] == index_items

    notes = [
        "1 A. Alpha (1980) First Book.",
        "London: Press One, p.12.",
        "2 B. Beta (1981) Second Book.",
        "Oxford: Press Two, p.22.",
        "3 C. Gamma (1982) Third Book.",
        "Cambridge: Press Three, p.33.",
        "4 D. Delta (1983) Fourth Book.",
        "Edinburgh: Press Four, p.44.",
        "5 E. Epsilon (1984) Fifth Book.",
        "New York: Press Five, p.55.",
        "6 F. Zeta (1985) Sixth Book.",
        "Boston: Press Six, p.66.",
    ]
    note_batches = batch_alignment.split_structured_group_batches([notes])
    assert len(note_batches) >= 2
    # Continuation line must stay with its owning note entry.
    for batch in note_batches:
        assert not batch[0].startswith(("London:", "Oxford:", "Cambridge:", "Edinburgh:", "New York:", "Boston:"))


def test_resumed_paragraph_plan_keeps_existing_boundaries(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    seen_sizes = []

    def llm(_p, _k, _m, system, user, **_kw):
        if "独立的翻译审校专家" in system or "翻译流知识抽取器" in system:
            return json.dumps({"findings": [], "evidence_requests": []}) if "审校" in system else "[]"
        import re
        if "问题清单" in user:
            items = re.findall(r"(?m)^【条目 \d+】\n原文：([^\n]*)", user)
            return json.dumps([f"条目译文 {s}" for s in items], ensure_ascii=False)
        items = re.findall(r"(?m)^【条目 \d+】\n([^\n]*)", user)
        seen_sizes.append(len(items))
        return json.dumps([f"条目译文 {s}" for s in items], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", llm)
    index_items = [f"Term{i}, A., {10 + i}" for i in range(12)]
    state = core.new_job_state("index.docx")
    state["paras"] = index_items
    state["pipeline_config"] = {"batch_strategy": "paragraph"}
    state["pairs"] = []
    # New task enables structured_list_cap (12 index items -> 8 + 4).
    new_result = core.translate_stage(
        state, "new-idx", [], "DeepSeek", "k", "m", "简体中文", "",
        enable_review=False, use_tm=False, use_translation_cache=False,
    )
    assert new_result["batch_plan"]["structured_list_cap"] is True
    assert seen_sizes == [8, 4]

    # Resumed legacy paragraph plan without structured_list_cap keeps its 1-batch boundary.
    seen_sizes.clear()
    legacy_state = core.new_job_state("index-legacy.docx")
    legacy_state["paras"] = index_items
    legacy_state["pipeline_config"] = {"batch_strategy": "paragraph"}
    legacy_state["batch_plan"] = {"strategy": "paragraph", "batch_size": 20, "max_batch_chars": 2000}
    legacy_state["pairs"] = [{"source": index_items[0], "target": "已译条目", "from_tm": False}]
    legacy_res = core.translate_stage(
        legacy_state, "legacy-idx", [], "DeepSeek", "k", "m", "简体中文", "",
        enable_review=False, use_tm=False, use_translation_cache=False,
    )
    assert legacy_res["batch_plan"]["structured_list_cap"] is False
    assert seen_sizes == [12]


# ---------------------------------------------------------------------------
# F. Pure-digit and ultra-short abnormal expansion
# ---------------------------------------------------------------------------

def test_pure_number_expansion_rejected_in_parser_and_checker_and_repairable():
    hallucination = "潮汐表与港口长期而稳定的排班彼此对应：船只离开码头就意味着停航，而停航意味着没有货物。"
    with pytest.raises(translation_protocol.TranslationProtocolError) as exc:
        translation_protocol.parse_translation_response(
            json.dumps([hallucination], ensure_ascii=False), 1,
            sources=["119"], target_lang="简体中文",
        )
    assert exc.value.code == "abnormal_expansion"

    findings = core.check_translation_batch(["119"], [hallucination], [], "简体中文")
    assert any(f.get("kind") == "abnormal_expansion" and f["severity"] == "blocking" for f in findings)

    # Repairing an expanded English hallucination back to "119" is not blocked by content_loss.
    assert repair.adoptable_repaired(
        "119", "119 The work ethic chimed in with discrimination across society.",
        "119", "简体中文", glossary_checks.is_incomplete_translation,
    ) is True

    # Ultra-short non-numeric source expanded to unrelated prose is also blocked.
    short_exp = batch_alignment.is_abnormal_expansion(
        "June.",
        "这是一个完全无关的长篇论述句子，包含关于经济制度、历史变迁与社会结构的大量虚构内容。",
        "简体中文",
    )
    assert short_exp is not None and short_exp["kind"] == "short_fragment_expanded"


def test_pure_integer_segments_passthrough_and_normalize_eastern_digits(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    called_items = []

    def llm(_p, _k, _m, system, user, **_kw):
        if "翻译流知识抽取器" in system:
            return "[]"
        import re
        if "问题清单" in user:
            items = re.findall(r"(?m)^【条目 \d+】\n原文：([^\n]*)", user)
            return json.dumps([f"译文：{s}" for s in items], ensure_ascii=False)
        items = re.findall(r"(?m)^【条目 \d+】\n([^\n]*)", user)
        called_items.extend(items)
        return json.dumps([f"译文：{s}" for s in items], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", llm)
    state = core.new_job_state("pages.docx")
    state["paras"] = ["Opening paragraph.", "119", "١٢٠", "Closing paragraph."]
    result = core.translate_stage(
        state, "pages-pass", [], "DeepSeek", "k", "m", "简体中文", "",
        enable_review=False, use_tm=False, use_translation_cache=False,
    )
    assert called_items == ["Opening paragraph.", "Closing paragraph."]
    assert [p["target"] for p in result["pairs"]][1:3] == ["119", "120"]


# ---------------------------------------------------------------------------
# G & H. Bounded scoped recovery, cache hygiene, and retry feedback
# ---------------------------------------------------------------------------

def test_localized_ordinal_echo_retries_only_affected_items_and_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    requests = []

    def llm(_p, _k, _m, system, user, **_kw):
        if "翻译流知识抽取器" in system:
            return "[]"
        import re
        if "问题清单" in user:
            items = re.findall(r"(?m)^【条目 \d+】\n原文：([^\n]*)", user)
            return json.dumps([f"洁净：{s}" for s in items], ensure_ascii=False)
        items = re.findall(r"(?m)^【条目 \d+】\n([^\n]*)", user)
        requests.append(items)
        if len(items) == 4:
            # First two attempts echo prompt ordinals on indices 1 and 3 only.
            return json.dumps([
                "阿尔法，10",
                "2. 贝塔，20",
                "伽马，30",
                "4. 德尔塔，40",
            ], ensure_ascii=False)
        # Single-item recovery returns clean targets without prefixes.
        return json.dumps([f"洁净：{items[0]}"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", llm)
    state = core.new_job_state("scoped.docx")
    state["paras"] = ["Alpha, 10", "Beta, 20", "Gamma, 30", "Delta, 40"]
    result = core.translate_stage(
        state, "scoped-echo", [], "DeepSeek", "k", "m", "简体中文", "",
        enable_review=False, use_tm=False, use_translation_cache=False, batch_size=4,
    )
    # 2 batch attempts (fail fast, not 3) + 2 single-item recoveries (indices 1 and 3 only).
    assert [len(r) for r in requests] == [4, 4, 1, 1]
    assert requests[2] == ["Beta, 20"]
    assert requests[3] == ["Delta, 40"]
    assert [p["target"] for p in result["pairs"]] == [
        "阿尔法，10", "洁净：Beta, 20", "伽马，30", "洁净：Delta, 40",
    ]
    fail = result["translation_failures"][0]
    assert fail["error_code"] == "prompt_ordinal_echo"
    assert fail["recovery_mode"] == "scoped_single_retry"
    assert fail["affected_indexes"] == [1, 3]
    assert fail["recovered"] is True


def test_misaligned_cache_entry_is_rejected_and_never_stored():
    class MemoryCache:
        def __init__(self, initial=None):
            self.data = dict(initial or {})
            self.puts = []

        def get(self, key):
            return self.data.get("seed") if "seed" in self.data else self.data.get(key)

        def put(self, key, value):
            self.puts.append(value)
            self.data[key] = value

    sources, shifted = _synthetic_biblio_shift()
    poisoned = MemoryCache({"seed": shifted})
    calls = [0]

    clean = [
        "9 A. Alpha ([1836] 1968) 工匠与贸易。",
        "伦敦：北出版社，第78页。",
        "10 参见 B. Beta (1985) 价值观与社会—",
        "文化争论。",
        "伦敦：B.T.",
        "伽马图书，第30页。",
        "11 C. Delta，同上，第408页。",
        "12 D. Epsilon (1984) 工业理念。",
        "伦敦：泽塔出版社，第193页。",
        "13 参见 Eta (1843) 《全集》第4卷。",
    ]

    def llm(*_args, **_kwargs):
        calls[0] += 1
        return json.dumps(clean, ensure_ascii=False)

    out = core.translate_batch(
        sources, [], [], "", "", "简体中文", "p", "k", "m",
        call_llm_fn=llm, result_cache=poisoned, enforce_alignment=True,
    )
    assert calls[0] == 1
    assert out == clean
    assert poisoned.puts == [out]


def test_retry_prompt_gives_sanitized_feedback_without_echoing_raw_output():
    err = translation_protocol.TranslationProtocolError(
        "batch_misalignment", 4, excerpt="SECRET_RAW_CONTENT"
    )
    prompt = translation_retry_helpers.retry_user_prompt("BASE", err, 4)
    assert "batch_misalignment" in prompt
    assert "不要合并相邻条目" in prompt
    assert "SECRET_RAW_CONTENT" not in prompt


# ---------------------------------------------------------------------------
# Negative tests: legitimate numbering, normal bibliographies, non-English
# ---------------------------------------------------------------------------

def test_negative_legitimate_numbering_and_normal_bibliographies():
    sources = [
        "1. Smith, J. (2018) First Study. London: Alpha, pp.12–15.",
        "2. Jones, M. (2020) Second Study. Oxford: Beta, p.44.",
        "(3) Brown, K. (2021) Third Study. Cambridge: Gamma, p.88.",
    ]
    targets = [
        "1. 史密斯（2018）《第一项研究》。伦敦：Alpha，第12–15页。",
        "2. 琼斯（2020）《第二项研究》。牛津：Beta，第44页。",
        "（3）布朗（2021）《第三项研究》。剑桥：Gamma，第88页。",
    ]
    report = batch_alignment.detect_batch_alignment_issues(sources, targets, target_lang="简体中文")
    assert report["ok"] is True
    findings = core.check_translation_batch(sources, targets, [], "简体中文")
    bad = [
        f for f in findings
        if f.get("category") in {"translation_alignment", "format_integrity", "numeric_integrity"}
    ]
    assert not bad, bad


def test_negative_mid_sentence_split_year_reorder_and_short_labels():
    split_src = ["In 1995 the committee finally voted", "to adopt the new policy."]
    split_tgt = ["委员会最终投票决定", "在1995年采纳这一新政策。"]
    assert batch_alignment.detect_batch_alignment_issues(split_src, split_tgt, target_lang="简体中文")["ok"]

    for src, tgt, lang in [
        ("119", "第119页", "简体中文"),
        ("119", "Page 119", "English"),
        ("58–9, 71", "58–9, 71", "简体中文"),
        ("١١٩", "119", "简体中文"),
        ("١١٩", "١١٩", "العربية"),
        ("WHO", "世界卫生组织（World Health Organization）", "简体中文"),
        ("1. Er ging 2020 nach Berlin.", "1. He went to Berlin in 2020.", "English"),
        ("2. Sie blieb 2021 in Wien.", "2. She stayed in Vienna in 2021.", "English"),
        ("1. 彼は2020年に東京へ行った。", "1. 2020年他去了东京。", "简体中文"),
        ("1. 그는 2022년에 서울을 방문했다.", "1. Он посетил Сеул в 2022 году.", "Русский"),
        ("1999", "1999年", "日本語"),
        ("2024", "2024", "Français"),
    ]:
        rep = batch_alignment.detect_batch_alignment_issues([src], [tgt], target_lang=lang)
        assert rep["ok"], (src, tgt, lang, rep)


@pytest.mark.parametrize("owner, donor", [
    # The same value at another scale: 1.2 million is 120万, not segment 1's 120.
    (("The seam formed 120 million years ago.", "这条矿脉形成于1.2亿年前。"),
     ("They bought 1.2 million acres.", "他们买下了120万英亩土地。")),
    (("The seam formed 12 million years ago.", "这条矿脉形成于1200万年前。"),
     ("They bought 120,000 acres.", "他们买下了12万英亩土地。")),
    # The words belong to the segment's own web address.
    (("Bright lantern harbour festival", "明灯港口节"),
     ("See https://example.org/bright-lantern-harbour-festival-2031",
      "见 https://example.org/bright-lantern-harbour-festival-2031")),
])
def test_anchor_explained_by_own_source_is_not_a_shift(owner, donor):
    filler = ("The road was quiet.", "路上很安静。")
    rows = [owner, filler, filler, donor]
    report = batch_alignment.detect_batch_alignment_issues(
        [src for src, _ in rows], [tgt for _, tgt in rows], target_lang="简体中文")
    assert report["findings"] == []


def test_single_shared_number_only_counts_within_batch_reach():
    def findings(gap):
        sources = ["He owned 731 sheep.", *(["The road was quiet."] * gap),
                   "The bell rang at dawn."]
        targets = ["他有不少羊。", *(["路上很安静。"] * gap), "731头羊归他所有。"]
        return batch_alignment.detect_batch_alignment_issues(
            sources, targets, target_lang="简体中文")["findings"]

    reach = batch_alignment.MAX_SINGLE_NUMBER_DISTANCE
    assert {f["segment_index"] for f in findings(reach - 1)} == {0, reach}
    assert findings(reach) == []


def test_cross_segment_check_stays_fast_on_a_whole_book():
    count = 10_000
    sources = [f"Sentence number {i} for benchmark." for i in range(count)]
    targets = [f"这是第 {i} 句的译文。" for i in range(count)]
    targets[500], targets[900] = targets[900], targets[500]
    started = time.perf_counter()
    report = batch_alignment.detect_batch_alignment_issues(
        sources, targets, target_lang="简体中文")
    # Comparing every pair took minutes; an indexed lookup takes well under a second.
    assert time.perf_counter() - started < 15
    assert {500, 900} <= set(report["affected_indexes"])
    assert report["error_code"] == "batch_misalignment"
