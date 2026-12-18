"""#795 Slice 1 · 长文档全局画像自适应分层采样、章节骨架抽取与覆盖率兜底测试。"""
from __future__ import annotations

import json
from typing import List, Tuple

import core
from folith import document_profile, models, style_profile, terminology


def _build_long_novel_2407() -> Tuple[List[str], List[int]]:
    """构造模拟 #795 的 2407 段、46 章合成英文长篇小说。

    结构：
    - 0..41：42 段 front matter（版权、献词、前言说明，无虚假章节标题）；
    - 42..2406：46 章分布至末段 2406（前 19 章每章 52 段，后 27 章每章 51 段，
      总计 42 + 19*52 + 27*51 = 2407 段）；
    - 中后段引入新地名/人物与设定词：
      - 第 20-30 章（段 1030 起）：``the Strip`` 与人物 Mara；
      - 第 31-40 章（段 1591 起）：``Undershaft`` 与人物 Kestrel；
      - 第 41-46 章（段 2101 起）：``bad patch`` 与尾声收束。
    """
    paragraphs: List[str] = [
        "THE END OF EVERYTHING — SYNTHETIC EDITION" if i == 0 else (
            "Copyright © 2026 Synthetic Press. All rights reserved. ISBN 978-0-000000-00-0."
            if i == 1
            else f"Front matter note {i}: editorial publication details and archival catalog text "
                 f"prepared before the opening narrative begins."
        )
        for i in range(42)
    ]
    # 第 0 段改回普通出版说明行，避免被全大写标题规则算作第 47 章。
    paragraphs[0] = "Synthetic archival title page for The End of Everything."

    chapter_starts: List[int] = []
    chapter_titles = [
        "Tidelines", "Salt Marsh", "Harbor Bell", "Cold Crossing",
        "Glass Pier", "Low Water", "Driftwood", "Lantern Ward",
        "Outer Dyke", "Grey Causeway", "Silt Gate", "East Slipway",
        "Fog Signal", "Broken Lock", "Windward Row", "Quay Seven",
        "North Mooring", "Storm Drain", "Dry Dock", "Across the Strip",
        "South Checkpoints", "Ash Arcade", "Rusted Viaduct", "Copper Yards",
        "Night Freight", "Signal Tower", "Strip Watch", "Hollow Market",
        "Cinder Steps", "West Overpass", "Descent to Undershaft", "Deep Gallery",
        "Iron Sump", "Undershaft Vault", "Valve Corridor", "Sublevel Four",
        "Echo Shaft", "Brine Conduit", "Old Turbine", "Undershaft Exit",
        "Edge of the Bad Patch", "Shifting Ground", "Black Heath",
        "Last Marker", "Clearing Sky", "Far Shore",
    ]
    assert len(chapter_titles) == 46

    for ch_idx, title in enumerate(chapter_titles, start=1):
        chapter_len = 52 if ch_idx <= 19 else 51
        start_seg = len(paragraphs)
        chapter_starts.append(start_seg)
        if ch_idx == 1:
            paragraphs.append("Tidelines ——")
        else:
            paragraphs.append(f"Chapter {ch_idx}: {title}")

        for offset in range(1, chapter_len):
            seg_no = start_seg + offset
            if 20 <= ch_idx <= 30:
                motif = (
                    "Mara crossed the Strip before dawn, watching patrol lamps "
                    "sweep the flooded roadway."
                )
            elif 31 <= ch_idx <= 40:
                motif = (
                    "Kestrel guided the survey crew deeper into Undershaft, where "
                    "the rusted pumps still hummed behind the bulkhead."
                )
            elif ch_idx >= 41:
                motif = (
                    "Beyond the outer beacon lay a bad patch of fractured shale "
                    "that swallowed every cart wheel at dusk."
                )
            else:
                motif = (
                    "Along the coastal estuary, fishermen mended their nets while "
                    "the morning tide retreated past the stone seawall."
                )
            paragraphs.append(
                f"Segment {seg_no} (Chapter {ch_idx}): {motif} "
                f"Quiet footsteps echoed across the damp timber quay as the storm gathered."
            )

    assert len(paragraphs) == 2407
    assert len(chapter_starts) == 46
    return paragraphs, chapter_starts


def test_long_novel_distributed_sample_expands_windows_aligns_chapters_and_caps_budget():
    paragraphs, chapter_starts = _build_long_novel_2407()
    heading_set = set(chapter_starts)

    windows = document_profile.distributed_sample(paragraphs)
    assert len(windows) == 8, f"长文档默认应扩展为 8 窗，实得 {len(windows)}"
    assert windows[0]["start_segment"] == 0, "首窗必须从第 0 段开始"
    assert windows[-1]["end_segment"] == 2406, "尾窗必须覆盖至末段 2406"
    assert windows[-1]["start_segment"] < windows[-1]["end_segment"], (
        "尾窗必须守住 #672 不变量，从书末往前收满预算而非只取 1 段"
    )

    for idx in range(len(windows) - 1):
        assert windows[idx]["end_segment"] < windows[idx + 1]["start_segment"], (
            f"窗口 {idx} 与 {idx + 1} 存在重叠或乱序：{windows[idx]} vs {windows[idx + 1]}"
        )

    # 非首/非末窗应在 ±30 段内吸附到附近章节标题
    snapped_middle = [w["start_segment"] for w in windows[1:-1]]
    assert all(seg in heading_set for seg in snapped_middle), (
        f"中段窗口应吸附到章节起点：{snapped_middle}"
    )

    # 覆盖中后段出现的新人物/地名与设定词
    late_text = "\n".join(w["text"] for w in windows if w["start_segment"] >= 1000)
    assert "the Strip" in late_text
    assert "Undershaft" in late_text
    assert "bad patch" in late_text

    # 总采样字符受有界上限约束，不撑爆 prompt
    total_chars = sum(len(w["text"]) for w in windows)
    assert total_chars <= document_profile.LONG_DOC_MAX_TOTAL_CHARS, (
        f"总采样字符 {total_chars} 超出预算上限 {document_profile.LONG_DOC_MAX_TOTAL_CHARS}"
    )
    assert total_chars >= 8000, f"8 窗总样本过短：{total_chars}"

    # 确定性：重复调用结果完全一致
    assert document_profile.distributed_sample(paragraphs) == windows


def test_adaptive_window_tiers_by_document_length():
    def _plain_book(count: int) -> List[str]:
        return [
            f"Paragraph {i}: ordinary narrative prose describing daily coastal life "
            f"without explicit chapter markers for tier verification."
            for i in range(count)
        ]

    for count, expected_windows in ((120, 3), (121, 5), (400, 5), (401, 6), (1000, 6), (1001, 8)):
        paras = _plain_book(count)
        wins = document_profile.distributed_sample(paras)
        assert len(wins) == expected_windows, (count, len(wins))
        assert wins[0]["start_segment"] == 0
        assert wins[-1]["end_segment"] == count - 1
        for i in range(len(wins) - 1):
            assert wins[i]["end_segment"] < wins[i + 1]["start_segment"]
        if count > document_profile.LONG_DOC_MIN_PARAS:
            assert sum(len(w["text"]) for w in wins) <= document_profile.LONG_DOC_MAX_TOTAL_CHARS


def test_extract_chapter_outline_multilingual_epub_and_false_positive_guard():
    paragraphs = [
        "Part I",
        "PART ONE",
        "Chapter 1: Dawn Over the Estuary",
        "CHAPTER TWELVE",
        "Prologue",
        "Epilogue: Ten Years Later",
        "第一章 潮汐线",
        "第二部 归途",
        "第3节 实地观测",
        "序章",
        "尾声",
        "# Markdown Top Heading",
        "## Chapter 4: Methods",
        "Tidelines ——",
        "—— Undershaft ——",
        "THE STRIP",
        "XII",
        "1. Arrival at the Pier",
        # 以下均为普通正文/对话/元数据，不得误判为章节标题
        "Chapter 1 was the most exhausting section the narrator ever wrote.",
        "Part of the road collapsed after the autumn storm.",
        "Prologue to a disaster, she muttered under her breath.",
        '"Wait—"',
        "Wait—",
        "Notes. What a mess!",
        '"Chapter 1," she whispered from the doorway.',
        "He ran toward the pier, shouting—",
        "第一章讲述了主角在海边度过的童年时光。",
        "1. First, make sure all bolts are fastened tightly before testing.",
        "Copyright © 2026 Example Press. All rights reserved.",
        "ISBN 978-0-123456-78-9",
        "ALL RIGHTS RESERVED",
        "STOP!",
        "OK",
        "——",
        "***",
        "Ordinary narrative prose that continues the conversation across the room.",
    ]

    outline = document_profile.extract_chapter_outline(paragraphs)
    detected_segments = [item["segment"] for item in outline]
    assert detected_segments == list(range(18)), outline
    for item in outline:
        assert set(item.keys()) == {"segment", "title"}
        assert item["title"] == paragraphs[item["segment"]].strip()


def test_extract_chapter_outline_full_novel_and_max_entries_downsampling():
    paragraphs, chapter_starts = _build_long_novel_2407()

    outline = document_profile.extract_chapter_outline(paragraphs)
    assert len(outline) == 46
    assert [item["segment"] for item in outline] == chapter_starts
    assert outline[0] == {"segment": 42, "title": "Tidelines ——"}
    assert outline[-1] == {"segment": chapter_starts[-1], "title": "Chapter 46: Far Shore"}

    # max_entries 确定性降采样：保留首、均匀跨度、尾
    capped = document_profile.extract_chapter_outline(paragraphs, max_entries=12)
    assert len(capped) == 12
    assert capped[0] == outline[0]
    assert capped[-1] == outline[-1]
    assert [x["segment"] for x in capped] == sorted(x["segment"] for x in capped)
    assert document_profile.extract_chapter_outline(paragraphs, max_entries=12) == capped

    # 超过默认 max_entries=60 时稳定降采样至 60 条
    many_chapters: List[str] = []
    for idx in range(1, 101):
        many_chapters.append(f"Chapter {idx}: Episode {idx}")
        many_chapters.append(f"Narrative body text for chapter {idx} continues here.")
    downsampled = document_profile.extract_chapter_outline(many_chapters)
    assert len(downsampled) == 60
    assert downsampled[0]["title"] == "Chapter 1: Episode 1"
    assert downsampled[-1]["title"] == "Chapter 100: Episode 100"


def test_profile_document_injects_overview_and_recovers_truncated_795_sections():
    paragraphs, chapter_starts = _build_long_novel_2407()
    captured = {}

    def stub_llm(_provider, _key, _model, system_prompt, user_prompt, **_kwargs):
        captured["system"] = system_prompt
        captured["user"] = user_prompt
        # 复现 #795 故障：模型只返回开篇 0-42、43-44、45-52 三段 sections
        return json.dumps({
            "domain": "文学",
            "subdomain": "科幻小说",
            "genre": "长篇小说",
            "audience": "普通读者",
            "register": "文学性书面语",
            "style_constraints": "保持克制而冷峻的叙事节奏",
            "confidence": 0.88,
            "sections": [
                {
                    "section_id": "sec-front",
                    "start_segment": 0,
                    "end_segment": 42,
                    "topic": "Front Matter",
                    "domain": "文学",
                    "style": "说明",
                },
                {
                    "section_id": "sec-opening-a",
                    "start_segment": 43,
                    "end_segment": 44,
                    "topic": "Opening Beat",
                    "domain": "文学",
                    "style": "文学性书面语",
                },
                {
                    "section_id": "sec-opening-b",
                    "start_segment": 45,
                    "end_segment": 52,
                    "topic": "Tidelines Opening",
                    "domain": "文学",
                    "style": "文学性书面语",
                },
            ],
        })

    profile, warnings = document_profile.profile_document(
        paragraphs, "test", "k", "test-model", target_lang="简体中文", call_llm=stub_llm
    )
    assert profile is not None
    assert profile["domain"] == "文学"

    # 1. 验证 prompt 顶部注入了全书段数与章节骨架，且 system prompt 要求覆盖至末段 N-1
    assert "【全书结构概览：共 2407 段（0..2406）】" in captured["user"]
    assert "段 42：Tidelines ——" in captured["user"]
    assert f"段 {chapter_starts[-1]}：Chapter 46: Far Shore" in captured["user"]
    assert "N-1" in captured["system"]
    assert "不得只输出开篇几段" in captured["system"]

    # 2. 验证模型有效前段被保留，剩余 [53, 2406] 被连续、无重叠、合法补齐
    sections = profile["sections"]
    assert len(sections) > 3
    assert [(s["start_segment"], s["end_segment"]) for s in sections[:3]] == [
        (0, 42),
        (43, 44),
        (45, 52),
    ]
    assert sections[3]["start_segment"] == 53
    assert sections[-1]["end_segment"] == 2406

    for idx in range(len(sections) - 1):
        assert sections[idx]["end_segment"] < sections[idx + 1]["start_segment"], (
            f"section 区间重叠：{sections[idx]} vs {sections[idx + 1]}"
        )
    # 兜底区间自身必须首尾相连无缺口
    fallback_sections = sections[3:]
    assert fallback_sections
    for idx, sec in enumerate(fallback_sections):
        assert sec["inferred_from"] == "deterministic_outline"
        assert sec["id"] and sec["section_id"] == sec["id"]
        assert sec["label"] and sec["topic"] == sec["label"]
        assert sec["start_segment"] <= sec["end_segment"]
        if idx > 0:
            assert sec["start_segment"] == fallback_sections[idx - 1]["end_segment"] + 1

    # 3. 兜底后的画像仍通过既有模型校验，且输出清晰告警（非失败告警）
    assert models.validate_document_profile(profile) == []
    assert any("结构兜底" in w and "53-2406" in w for w in warnings), warnings
    assert not any("失败" in w for w in warnings), warnings

    # 4. 后续 _batch_section_profile(profile, 1800, 4) 必须命中有效 section
    hit = core._batch_section_profile(profile, 1800, 4)
    assert hit is not None
    assert hit["start_segment"] <= 1800 and 1803 <= hit["end_segment"]
    assert hit["inferred_from"] == "deterministic_outline"
    assert "Chapter 35" in hit["label"]


def test_ensure_full_document_sections_uniform_fallback_and_noop_cases():
    # 无章节标题的长文档：模型未给有效分节时按均匀区块补齐
    plain_long = [
        f"Paragraph {i}: continuous essay text without chapter headings."
        for i in range(600)
    ]
    empty_sec_profile = models.normalize_document_profile({
        "domain": "历史学",
        "genre": "专著",
        "register": "正式书面语",
        "confidence": 0.85,
        "sections": [],
    })
    filled, warnings = document_profile.ensure_full_document_sections(
        empty_sec_profile, plain_long
    )
    assert warnings and any("均匀分区" in w and "0-599" in w for w in warnings)
    assert filled["sections"][0]["start_segment"] == 0
    assert filled["sections"][-1]["end_segment"] == 599
    for idx in range(len(filled["sections"]) - 1):
        assert filled["sections"][idx]["end_segment"] + 1 == filled["sections"][idx + 1]["start_segment"]
    assert all(sec["inferred_from"] == "deterministic_outline" for sec in filled["sections"])
    assert core._batch_section_profile(filled, 420, 4) is not None

    # 模型本来就覆盖到全书末尾附近：不画蛇添足，保持原样
    covered_profile = models.normalize_document_profile({
        "domain": "历史学",
        "confidence": 0.9,
        "sections": [
            {"section_id": "part-1", "start_segment": 0, "end_segment": 299, "topic": "上篇", "domain": "历史学"},
            {"section_id": "part-2", "start_segment": 300, "end_segment": 585, "topic": "下篇", "domain": "历史学"},
        ],
    })
    kept, kept_warnings = document_profile.ensure_full_document_sections(
        covered_profile, plain_long
    )
    assert kept_warnings == []
    assert kept["sections"] == covered_profile["sections"]

    # 短文档（< 100 段）：不触发覆盖兜底
    short_paras = [f"Short paragraph {i}." for i in range(60)]
    short_profile = models.normalize_document_profile({
        "domain": "文学",
        "confidence": 0.9,
        "sections": [
            {"section_id": "s1", "start_segment": 0, "end_segment": 10, "topic": "开篇", "domain": "文学"},
        ],
    })
    short_out, short_warnings = document_profile.ensure_full_document_sections(
        short_profile, short_paras
    )
    assert short_warnings == []
    assert short_out["sections"] == short_profile["sections"]


def test_ensure_full_document_sections_fills_hollow_middle_gap_when_head_and_tail_exist():
    """模型仅返回首尾两段（0..52、2390..2406）且中间 97% 篇幅全空时，仍须触发兜底补齐。"""
    paragraphs, _ = _build_long_novel_2407()
    hollow_profile = models.normalize_document_profile({
        "domain": "文学",
        "subdomain": "科幻小说",
        "genre": "长篇小说",
        "register": "文学性书面语",
        "confidence": 0.9,
        "sections": [
            {
                "section_id": "head-only",
                "start_segment": 0,
                "end_segment": 52,
                "topic": "Opening & Tidelines",
                "domain": "文学",
                "style": "文学性书面语",
            },
            {
                "section_id": "tail-only",
                "start_segment": 2390,
                "end_segment": 2406,
                "topic": "Ending",
                "domain": "文学",
                "style": "文学性书面语",
            },
        ],
    })

    updated, warnings = document_profile.ensure_full_document_sections(
        hollow_profile, paragraphs
    )
    assert warnings and any("结构兜底" in w and "53-2389" in w for w in warnings), warnings
    assert not any("失败" in w for w in warnings), warnings

    sections = updated["sections"]
    assert sections[0]["section_id"] == "head-only"
    assert (sections[0]["start_segment"], sections[0]["end_segment"]) == (0, 52)
    assert sections[-1]["section_id"] == "tail-only"
    assert (sections[-1]["start_segment"], sections[-1]["end_segment"]) == (2390, 2406)

    # 全书 0..2406 连续、严格不重叠、按起点单调递增
    for idx in range(len(sections) - 1):
        assert sections[idx]["end_segment"] < sections[idx + 1]["start_segment"], (
            f"section 区间重叠：{sections[idx]} vs {sections[idx + 1]}"
        )
        assert sections[idx]["end_segment"] + 1 == sections[idx + 1]["start_segment"], (
            f"section 存在缺口：{sections[idx]} vs {sections[idx + 1]}"
        )

    middle_fallback = sections[1:-1]
    assert middle_fallback
    assert middle_fallback[0]["start_segment"] == 53
    assert middle_fallback[-1]["end_segment"] == 2389
    assert all(sec["inferred_from"] == "deterministic_outline" for sec in middle_fallback)

    # 中部段落 1200..1203 必须命中有效 section，且校验 0 错误
    hit = core._batch_section_profile(updated, 1200, 4)
    assert hit is not None
    assert hit["start_segment"] <= 1200 and 1203 <= hit["end_segment"]
    assert hit["inferred_from"] == "deterministic_outline"
    assert models.validate_document_profile(updated) == []

    # 额外防护：若模型已有区间彼此重叠（如 0..40 与 20..52），补齐后仍严格无重叠
    overlapping_profile = models.normalize_document_profile({
        "domain": "文学",
        "confidence": 0.85,
        "sections": [
            {"section_id": "ov-1", "start_segment": 0, "end_segment": 40, "topic": "A", "domain": "文学"},
            {"section_id": "ov-2", "start_segment": 20, "end_segment": 52, "topic": "B", "domain": "文学"},
            {"section_id": "ov-tail", "start_segment": 2390, "end_segment": 2406, "topic": "C", "domain": "文学"},
        ],
    })
    resolved_ov, ov_warnings = document_profile.ensure_full_document_sections(
        overlapping_profile, paragraphs
    )
    assert ov_warnings
    ov_sections = resolved_ov["sections"]
    assert ov_sections[0]["start_segment"] == 0 and ov_sections[-1]["end_segment"] == 2406
    for idx in range(len(ov_sections) - 1):
        assert ov_sections[idx]["end_segment"] < ov_sections[idx + 1]["start_segment"]
    assert models.validate_document_profile(resolved_ov) == []


def test_short_doc_and_explicit_n_windows_keep_legacy_behavior():
    # 短文档（< 100 段）默认采样保持历史 3 窗 × 2500 字行为
    short_paras = [f"Segment {i}: " + "alpha " * 30 for i in range(80)]
    default_short = document_profile.distributed_sample(short_paras)
    explicit_short = document_profile.distributed_sample(
        short_paras,
        n_windows=document_profile.DEFAULT_WINDOWS,
        chars_per_window=document_profile.DEFAULT_CHARS_PER_WINDOW,
    )
    assert len(default_short) == 3
    assert default_short == explicit_short

    # 长文档显式传入 n_windows=3 时严格尊重调用方入参，不扩展窗口也不吸附章节
    long_paras, _ = _build_long_novel_2407()
    explicit_three = document_profile.distributed_sample(long_paras, n_windows=3)
    assert len(explicit_three) == 3
    assert explicit_three[0]["start_segment"] == 0
    assert explicit_three[1]["start_segment"] == round(1 * 2406 / 2)
    assert explicit_three[2]["end_segment"] == 2406

    # 短文档且无章节标题时，profile_document 不注入结构概览且不触发兜底告警
    seen_prompts = []

    def short_llm(_p, _k, _m, _sys, user, **_kw):
        seen_prompts.append(user)
        return json.dumps({
            "domain": "散文",
            "genre": "随笔",
            "confidence": 0.9,
            "sections": [],
        })

    prof, warns = document_profile.profile_document(
        short_paras, "test", "k", "m", call_llm=short_llm
    )
    assert prof is not None and prof["sections"] == []
    assert warns == []
    assert "【全书结构概览" not in seen_prompts[0]


def test_extract_auto_terms_v2_and_quick_profile_cover_mid_and_late_segments():
    paragraphs, _ = _build_long_novel_2407()
    seen_term_prompt = {}

    def term_llm(_provider, _key, _model, _sys, user_prompt, **_kwargs):
        seen_term_prompt["user"] = user_prompt
        # 仅当样本确实包含中后段词条时才抽取出来，验证全书覆盖真实惠及术语抽取
        candidates = []
        for src, tgt in (
            ("the Strip", "狭长地带"),
            ("Undershaft", "下井区"),
            ("bad patch", "险段"),
        ):
            if src in user_prompt:
                candidates.append({"Source": src, "Target": tgt, "domain": "文学"})
        return json.dumps(candidates, ensure_ascii=False)

    entries, warnings = terminology.extract_auto_terms_v2(
        paragraphs, "简体中文", "test", "k", "m", call_llm=term_llm
    )
    assert not warnings
    assert "【样本 8，" in seen_term_prompt["user"]
    by_source = {entry["source"]: entry for entry in entries}
    assert set(by_source.keys()) == {"the Strip", "Undershaft", "bad patch"}
    assert all(min(entry["occurrences"]) >= 1000 for entry in by_source.values())

    # quick_profile 同样自动复用 upgraded distributed_sample
    seen_style_prompt = {}

    def style_llm(_provider, _key, _model, _sys, user_prompt, **_kwargs):
        seen_style_prompt["user"] = user_prompt
        return json.dumps({
            "document_profile": {"domain": "文学", "genre": "小说", "confidence": 0.9, "sections": []},
            "source_language": "英语",
            "style_recommendation": {
                "recommended_style": "literary",
                "confidence": 0.9,
                "reasons": ["长篇叙事小说"],
            },
        }, ensure_ascii=False)

    _doc, rec, style_warnings = style_profile.quick_profile(
        paragraphs, "test", "k", "m", call_llm=style_llm
    )
    assert not style_warnings
    assert rec["recommended_style"] == "literary"
    assert "【样本 8，" in seen_style_prompt["user"]
    assert "Undershaft" in seen_style_prompt["user"]


# ---------------------------------------------------------------------------
# #795 Slice 2: aggregate section_digests entities/terms + full-text proper
# noun scan into whole-book candidates (no invented targets).
# ---------------------------------------------------------------------------

def test_document_term_candidates_cover_late_entities_and_scan_proper_nouns():
    paragraphs, _ = _build_long_novel_2407()
    digests = [
        {"unit_id": "u0", "status": "model",
         "key_entities": ["the Strip", "Undershaft"],
         "key_terms": ["bad patch"]},
        {"unit_id": "u1", "status": "model",
         "key_entities": ["the Strip", "Undershaft"],
         "key_terms": ["bad patch"]},
        {"unit_id": "u2", "status": "model",
         "key_entities": ["the Strip", "Undershaft"],
         "key_terms": ["bad patch"]},
        {"unit_id": "u3", "status": "model",
         "key_entities": ["the Strip", "Undershaft"],
         "key_terms": ["bad patch"]},
        # Under the support threshold (<4): must not be promoted.
        {"unit_id": "u4", "status": "model",
         "key_entities": ["Tidelines"], "key_terms": []},
    ]

    candidates = terminology.build_document_term_candidates(paragraphs, digests)
    by_source = {item["source"]: item for item in candidates}
    assert {"the Strip", "Undershaft", "bad patch"} <= set(by_source)
    assert "Tidelines" not in by_source
    # Late entities really point at the late segments, not only the opening.
    assert min(by_source["the Strip"]["occurrences"]) >= 1000
    assert min(by_source["Undershaft"]["occurrences"]) >= 1500
    assert min(by_source["bad patch"]["occurrences"]) >= 2000
    assert by_source["the Strip"]["digest_support"] == 4
    assert "proper_noun_scan" in by_source["the Strip"]["origins"]
    # Full-text proper-noun scan finds repeated names not present in digests.
    assert "Mara" in by_source and "Kestrel" in by_source
    assert "proper_noun_scan" in by_source["Mara"]["origins"]
    # Sorted by occurrence count, bounded to the top 30 for review.
    assert len(candidates) <= terminology.DOCUMENT_CANDIDATE_LIMIT == 30
    keys = [(-len(item["occurrences"]), -item["digest_support"],
             item["source"].casefold(), item["source"]) for item in candidates]
    assert keys == sorted(keys)


def test_document_term_candidates_merge_full_name_and_cap_top_30():
    paragraphs = [
        "Mara Kestrel met Kestrel near Undershaft.",
        "At dawn Kestrel left Undershaft with Mara Kestrel.",
        "Kestrel returned to Undershaft; Mara Kestrel waited.",
        "Chapter One was quiet. Then the rain came.",
        "Chapter Two was quiet. Then the rain came.",
    ]
    digests = [
        {"unit_id": f"u{i}", "status": "model",
         "key_entities": ["Mara Kestrel", "Undershaft"], "key_terms": []}
        for i in range(4)
    ]
    candidates = terminology.build_document_term_candidates(paragraphs, digests)
    by_source = {item["source"]: item for item in candidates}
    assert "Mara Kestrel" in by_source
    assert "Kestrel" in by_source["Mara Kestrel"]["source_aliases"]
    assert "Kestrel" not in by_source, "full name and surname must be one record"
    assert "Undershaft" in by_source
    assert "Chapter" not in by_source and "Then" not in by_source

    names = [f"Name{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(35)]
    many_paras = [", ".join(names) + "." for _ in range(4)]
    many_digests = [
        {"unit_id": f"u{i}", "status": "model",
         "key_entities": names, "key_terms": []}
        for i in range(4)
    ]
    capped = terminology.build_document_term_candidates(many_paras, many_digests)
    assert len(capped) == terminology.DOCUMENT_CANDIDATE_LIMIT == 30
    assert [len(item["occurrences"]) for item in capped] == sorted(
        (len(item["occurrences"]) for item in capped), reverse=True)


def test_extract_auto_terms_v2_merges_candidates_without_inventing_targets():
    paragraphs = [
        "Tidelines at dawn.",
        "Mara Kestrel crossed the Strip before dawn.",
        "At noon Mara Kestrel met Kestrel near Undershaft.",
        "Mara Kestrel returned to the Strip at dusk.",
        "Undershaft swallowed the bad patch.",
    ]
    digests = [
        {"unit_id": f"u{i}", "status": "model",
         "key_entities": ["Mara Kestrel", "the Strip", "Undershaft"],
         "key_terms": ["bad patch"]}
        for i in range(4)
    ]

    def llm(_provider, _key, _model, _system, _user, **_kwargs):
        return json.dumps([
            {"Source": "Tidelines", "Target": "潮线"},
            # Human/locked term must win over a conflicting model candidate.
            {"Source": "Undershaft", "Target": "错误译名"},
        ], ensure_ascii=False)

    entries, warnings = terminology.extract_auto_terms_v2(
        paragraphs, "简体中文", "test", "k", "m",
        section_digests=digests,
        reserved_sources=["Undershaft"],
        call_llm=llm,
    )
    assert warnings == []
    by_source = {entry["source"]: entry for entry in entries}
    assert by_source["Tidelines"]["target"] == "潮线"
    assert "Undershaft" not in by_source, "human/locked sources must win"
    for source in ("Mara Kestrel", "the Strip", "bad patch"):
        entry = by_source[source]
        assert entry["target"] == ""
        assert entry["preferred"] == ""
        assert entry["status"] == "candidate"
        assert "待核实" in entry["note"]
        assert entry["evidence"][0]["evidence_type"] == "model_knowledge"
        assert entry["evidence"][0]["url"] == ""
        assert len(entry["evidence"][0]["note"]) > 0
    assert "Kestrel" in by_source["Mara Kestrel"]["source_aliases"]
    assert by_source["Mara Kestrel"]["occurrences"] == [1, 2, 3]

    # Fallback digests alone must not manufacture deterministic candidates.
    fallback_digests = [{"unit_id": "u0", "status": "deterministic_fallback",
                         "key_entities": [], "key_terms": []}]
    entries_empty, _ = terminology.extract_auto_terms_v2(
        paragraphs, "简体中文", "test", "k", "m",
        section_digests=fallback_digests,
        call_llm=lambda *_a, **_k: "[]",
    )
    assert entries_empty == []


def test_pipeline_merges_whole_book_candidates_and_terms_xlsx(tmp_path, monkeypatch):
    import io
    import sys

    from docx import Document
    from openpyxl import load_workbook

    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    from offline_provider import OfflineProvider

    class _DigestProvider(OfflineProvider):
        def _profile(self):
            self.calls["profile"] += 1
            return json.dumps({
                "domain": "文学", "genre": "小说", "confidence": 0.9,
                "sections": [
                    {"section_id": "s1", "start_segment": 0, "end_segment": 0,
                     "topic": "Tidelines", "domain": "文学"},
                    {"section_id": "s2", "start_segment": 1, "end_segment": 1,
                     "topic": "Strip", "domain": "文学"},
                    {"section_id": "s3", "start_segment": 2, "end_segment": 2,
                     "topic": "Undershaft", "domain": "文学"},
                    {"section_id": "s4", "start_segment": 3, "end_segment": 3,
                     "topic": "Bad Patch", "domain": "文学"},
                ],
            }, ensure_ascii=False)

        def _digest(self, user_prompt):
            self.calls["digest"] += 1
            return json.dumps({
                "summary": "章节摘要",
                "key_entities": ["Mara Kestrel", "Undershaft"],
                "key_terms": ["bad patch", "the Strip"],
                "open_threads": [], "translation_notes": [],
            }, ensure_ascii=False)

        def _terms(self, user_prompt):
            self.calls["terms"] += 1
            return json.dumps([
                {"Source": "Tidelines", "Target": "潮线"}], ensure_ascii=False)

    texts = [
        "Tidelines at dawn. Mara Kestrel crossed the Strip before dawn.",
        "Mara Kestrel met Kestrel in Undershaft. The Strip was flooded.",
        "Kestrel guided the crew into Undershaft. Mara Kestrel watched.",
        "Beyond Undershaft lay a bad patch. Mara Kestrel returned to the Strip.",
    ]
    buffer = io.BytesIO()
    document = Document()
    for text in texts:
        document.add_paragraph(text)
    document.save(buffer)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", _DigestProvider())
    state = core.run_job_pipeline(
        "termbible795", "book.docx", buffer.getvalue(),
        provider="DeepSeek", api_key="k", model="m",
        target_lang="简体中文", auto_term=True, enable_report=False,
        enable_review=False, use_tm=False, mode="quick",
        enable_understanding=True, translation_theory="",
        user_glossary=[{
            "source": "Undershaft", "target": "下井区",
            "preferred": "下井区", "status": "locked",
            "behavior": "translate",
        }],
    )
    assert state["p2_done"] is True
    by_source = {entry["source"]: entry for entry in state["auto_term_entries"]}
    assert by_source["Tidelines"]["target"] == "潮线"
    assert by_source["Mara Kestrel"]["target"] == ""
    assert "待核实" in by_source["Mara Kestrel"]["note"]
    assert "Undershaft" not in by_source
    assert state["auto_terms"] == {"Tidelines": "潮线"}
    glossary = {entry["source"]: entry for entry in state["glossary"]}
    assert glossary["Undershaft"]["status"] == "locked"
    assert glossary["Undershaft"]["target"] == "下井区"
    assert glossary["Mara Kestrel"]["target"] == ""
    for source in ("Mara Kestrel", "the Strip", "bad patch"):
        assert source in glossary

    workbook = load_workbook(io.BytesIO(core.glossary_to_excel(
        state["glossary"], state["auto_terms"]).getvalue()))
    rows = list(workbook.active.iter_rows(values_only=True))
    header = rows[0]
    source_col, target_col, note_col = (
        header.index("Source"), header.index("Target"), header.index("Note"))
    exported = {row[source_col]: row for row in rows[1:]}
    assert "Mara Kestrel" in exported
    assert not exported["Mara Kestrel"][target_col]
    assert "待核实" in (exported["Mara Kestrel"][note_col] or "")
    assert exported["Undershaft"][target_col] == "下井区"
