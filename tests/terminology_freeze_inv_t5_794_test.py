"""#794 Slice 1：拉丁语词形归并、高频核心术语预冻结与输出侧 INV-T5 硬校验。

覆盖三项核心契约（全程离线，零外部网络调用）：
1. 词形变体归并匹配（冠词剥离、规则单复数、所有格）在提示词注入、频次统计与合规校验间一致生效，
   同时不误伤短缩写（AI/US/IT/WHO）与 CJK 术语，不改写原始显示名；
2. 非严格模式下对高频自动抽取核心术语执行保守自动预冻结（>= 3 段命中、无歧义、非同形），
   严格模式 / 旧任务重开 / 已有用户锁定词条时绝不虚假冻结或覆盖人工锁定词条；
3. INV-T5 输出侧硬校验闭环：锁定术语原文残留产出 blocking ``glossary_source_leak``，
   触发 ``translate_stage`` 的 ``repair_batch`` 定向修复；持续违背则留存 finding、阻断可信 TM 晋升
   与未审交付；人工已编辑段落（``human_edited=True``）永不被静默改写（INV-H1）。
"""
from __future__ import annotations

import io
import json
import re
from pathlib import Path

import docx
import pytest

import core
from folith import delivery, models, terminology
from folith.engine import glossary_checks, glossary_ops, triage_resolution
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal


@pytest.fixture
def job_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    journal.reset_dir_cache()
    terminology.reset_compiled_glossary_cache()
    terminology.reset_segment_matcher_cache()
    terminology.reset_term_pattern_cache()
    try:
        yield tmp_path
    finally:
        repo.invalidate_cache()
        journal.reset_dir_cache()
        terminology.reset_compiled_glossary_cache()
        terminology.reset_segment_matcher_cache()
        terminology.reset_term_pattern_cache()


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    doc = docx.Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _numbered_segments(user_prompt: str) -> list[tuple[int, str]]:
    matches = [
        (int(m.group(1)), m.group(2).strip())
        for m in re.finditer(r"^【(?:条目|待译条目|待译项|ITEM-TAG)\s*(\d+)】\n([^\n]+)", user_prompt, re.M)
    ]
    if not matches:
        matches = [
            (int(m.group(1)), m.group(2).strip())
            for m in re.finditer(r"^\s*(\d+)\.\s+(.+?)\s*$", user_prompt, re.M)
        ]
    matches.sort(key=lambda item: item[0])
    return matches


def _entry(source: str, target: str, **extra) -> models.GlossaryEntry:
    raw = {
        "source": source,
        "target": target,
        "preferred": extra.pop("preferred", target),
        "behavior": "translate",
        "status": "locked",
        "scope": "document",
    }
    raw.update(extra)
    entry = models.normalize_glossary_entry(raw)
    assert entry is not None
    return entry


# ---------------------------------------------------------------------------
# 1. 拉丁语词形变体归并匹配
# ---------------------------------------------------------------------------


def test_morphological_source_forms_articles_plurals_possessives_and_guards():
    ghetti_forms = terminology.morphological_source_forms("iGhetti")
    assert ghetti_forms[0] == "iGhetti"
    assert {"iGhetti", "iGhettis", "iGhetti's", "iGhetti’s"} <= set(ghetti_forms)

    the_ghetti = terminology.morphological_source_forms("the iGhetti")
    assert the_ghetti[0] == "the iGhetti"
    assert {"the iGhetti", "iGhetti", "iGhettis", "iGhetti's", "iGhetti’s"} <= set(the_ghetti)

    strip_forms = terminology.morphological_source_forms("the Strip")
    assert strip_forms[0] == "the Strip"
    assert {"the Strip", "Strip", "Strips", "Strip's"} <= set(strip_forms)

    gauf_forms = terminology.morphological_source_forms("Gauf")
    assert {"Gauf", "Gaufs", "Gauf's", "Gauf’s"} <= set(gauf_forms)

    brother_forms = terminology.morphological_source_forms("Gauf brother")
    assert {"Gauf brother", "Gauf brothers", "Gauf brother's", "Gauf brother’s"} <= set(brother_forms)

    brothers_forms = terminology.morphological_source_forms("Gauf brothers")
    assert {"Gauf brothers", "Gauf brother", "Gauf brother's", "Gauf brother’s"} <= set(brothers_forms)

    the_brothers = terminology.morphological_source_forms("the Gauf brothers")
    assert {"the Gauf brothers", "Gauf brothers", "Gauf brother", "Gauf brother's"} <= set(the_brothers)

    # 规则复数变化（辅音+y -> ies / -ch -> +es）与 -ss/-us/-is 保护
    assert "cities" in terminology.morphological_source_forms("city")
    assert "city" in terminology.morphological_source_forms("cities")
    assert "churches" in terminology.morphological_source_forms("church")
    assert "church" in terminology.morphological_source_forms("churches")
    assert "boxes" in terminology.morphological_source_forms("box")
    assert "glasse" not in terminology.morphological_source_forms("glass")
    assert "glas" not in terminology.morphological_source_forms("glass")
    assert "campu" not in terminology.morphological_source_forms("campus")
    assert "crisi" not in terminology.morphological_source_forms("crisis")
    assert "ga" not in terminology.morphological_source_forms("gas")

    # 护栏：短全大写缩写、CJK、符号、带数字/下划线标识符、过短冠词核心词不得误扩展
    for guarded in ("AI", "US", "IT", "WHO", "the AI", "the one",
                    "目的论", "BERT模型", "C++", "term_2", "foo_bar", "co-op"):
        assert terminology.morphological_source_forms(guarded) == [guarded], guarded


def test_morphological_variants_shared_across_selection_occurrences_and_compliance():
    entries = [
        _entry("the iGhetti", "伊盖蒂人"),
        _entry("Gauf", "高夫"),
        _entry("Gauf brothers", "高夫兄弟"),
        _entry("AI", "人工智能"),
        _entry("目的论", "Skopos"),
    ]
    matcher = terminology.compiled_glossary(entries)

    # 原始显示名与 prompt 注入文案不被词形列表弄脏
    assert terminology.source_forms(entries[0]) == ["the iGhetti"]
    block = terminology.glossary_block([entries[0], entries[2]], include_ids=False)
    assert "- the iGhetti -> 伊盖蒂人" in block
    assert "- Gauf brothers -> 高夫兄弟" in block
    assert "iGhetti's" not in block

    # find_occurrences 跨词形命中
    paras = [
        "The iGhetti lived beyond the wall.",
        "Nobody trusted iGhetti's claim.",
        "Both Gaufs arrived before noon.",
        "The Gauf brother spoke first, then the Gauf brothers left.",
        "AIs and MAIN must never trigger short acronym.",
        "这里讨论目的但未出现完整术语。",
    ]
    assert terminology.find_occurrences("the iGhetti", paras) == [0, 1]
    assert terminology.find_occurrences("Gauf", paras) == [2, 3]
    assert terminology.find_occurrences("Gauf brothers", paras) == [3]
    assert terminology.find_occurrences("AI", paras) == []
    assert terminology.find_occurrences("目的论", paras) == []

    # select_glossary_for_segments 与 entry_matches（带/不带 CompiledGlossary）共享变体匹配
    for seg, expected_source in [
        ("We met iGhetti's envoy at dawn.", "the iGhetti"),
        ("Gauf’s workshop stayed open.", "Gauf"),
        ("The Gaufs crossed the river.", "Gauf"),
        ("The Gauf brother waited outside.", "Gauf brothers"),
    ]:
        selected, _ = terminology.select_glossary_for_segments([seg], entries)
        selected_sources = {e["source"] for e in selected}
        assert expected_source in selected_sources, (seg, selected_sources)
        target_entry = next(e for e in entries if e["source"] == expected_source)
        assert terminology.entry_matches(target_entry, seg)
        assert terminology.entry_matches(target_entry, seg, matcher)

    # 短缩写与 CJK 无误命中
    ai_selected, _ = terminology.select_glossary_for_segments(
        ["AIs and MAIN systems work.", "这里只有目的。"], entries)
    assert ai_selected == []

    # 合规校验同样识别词形变体
    hit = terminology.check_glossary_compliance(
        "The Gauf brother arrived early.", "这位兄弟来得很早。", entries, segment_id=0)
    assert any(f["source_span"] == "Gauf brothers" for f in hit)
    ok = terminology.check_glossary_compliance(
        "The Gauf brother arrived early.", "高夫兄弟来得很早。", entries, segment_id=0)
    assert not any(f["source_span"] == "Gauf brothers" for f in ok)


# ---------------------------------------------------------------------------
# 2. 高频核心术语自动预冻结
# ---------------------------------------------------------------------------


def test_auto_freeze_promotes_only_high_frequency_provisional_terms(job_env):
    job_id = "autofreeze-core-794"
    paras = [
        "The iGhetti gathered at the square.",
        "iGhetti's elders remembered the treaty and SlashTerm.",
        "Every iGhetti carried a lantern past Echo.",
        "The Gauf brother met the iGhetti at the gate with SlashTerm and Echo.",
        "Both Gauf brothers watched iGhetti's ships leave near SlashTerm, Echo, and Zephyr.",
        "Gauf brother's notebook mentioned SlashTerm and Echo again.",
    ]
    state = core.new_job_state("book.docx")
    state["paras"] = paras
    state["auto_term_entries"] = [
        models.normalize_glossary_entry({
            "source": "the iGhetti", "target": "伊盖蒂人", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
        models.normalize_glossary_entry({
            "source": "Gauf brothers", "target": "高夫兄弟", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
        models.normalize_glossary_entry({
            "source": "Zephyr", "target": "微风", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
        models.normalize_glossary_entry({
            "source": "SlashTerm", "target": "译法甲/译法乙", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
        models.normalize_glossary_entry({
            "source": "Echo", "target": "Echo", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
    ]

    working = glossary_ops.prepare_working_glossary(
        job_id, state, [], strict_terminology_governance=False)

    by_source = {e["source"]: e for e in working}
    # 出现 >= 3 段且无歧义的高频自动术语自动晋升为 locked 并带可审计 origin
    assert by_source["the iGhetti"]["status"] == "locked"
    assert by_source["the iGhetti"].get("origin") == "auto_frozen"
    assert by_source["the iGhetti"]["occurrences"] == [0, 1, 2, 3, 4]
    assert by_source["Gauf brothers"]["status"] == "locked"
    assert by_source["Gauf brothers"].get("origin") == "auto_frozen"
    assert by_source["Gauf brothers"]["occurrences"] == [3, 4, 5]

    # 低频词（1 段）、斜杠歧义词、原文照抄词保持 provisional，不自动锁定
    assert by_source["Zephyr"]["status"] == "provisional"
    assert "origin" not in by_source["Zephyr"]
    assert by_source["SlashTerm"]["status"] == "provisional"
    assert by_source["Echo"]["status"] == "provisional"

    frozen = state.get("glossary_frozen")
    assert frozen is not None
    assert frozen["version"] == 1
    assert frozen["frozen_by"] == "auto"
    assert frozen["glossary_hash"]
    assert models.validate_frozen_glossary(frozen) == []
    # models.normalize_glossary 往返后仍保留 origin，且不破坏旧条目的哈希语义
    legacy = {"source": "Alpha", "target": "阿尔法", "status": "locked"}
    assert models.glossary_hash([legacy]) == models.glossary_hash([{**legacy, "origin": ""}])


def test_auto_freeze_respects_strict_mode_legacy_pairs_and_user_locked_entries(job_env):
    paras = [f"Segment {i}: the iGhetti walked through the city." for i in range(5)]
    auto_entry = models.normalize_glossary_entry({
        "source": "iGhetti", "target": "伊盖蒂人", "status": "candidate",
        "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
    })

    # 1) 严格术语治理模式：绝不自动冻结，必须留给人工审核门禁
    strict_state = core.new_job_state("strict.docx")
    strict_state["paras"] = paras
    strict_state["auto_term_entries"] = [dict(auto_entry)]
    strict_working = glossary_ops.prepare_working_glossary(
        "strict-job", strict_state, [], strict_terminology_governance=True)
    assert strict_state.get("glossary_frozen") is None
    assert strict_working[0]["status"] == "candidate"

    # 2) 已有译文的旧任务重开：绝不虚假冻结
    legacy_state = core.new_job_state("legacy.docx")
    legacy_state["paras"] = paras
    legacy_state["pairs"] = [{"source": paras[0], "target": "已有旧译文。"}]
    legacy_state["auto_term_entries"] = [dict(auto_entry)]
    legacy_working = glossary_ops.prepare_working_glossary(
        "legacy-job", legacy_state, [], strict_terminology_governance=False)
    assert legacy_state.get("glossary_frozen") is None
    assert legacy_working[0]["status"] == "provisional"

    # 3) 已有用户锁定词条：绝不覆盖人工锁定译名，且保持 glossary_frozen 原样不动
    user_locked_state = core.new_job_state("user-locked.docx")
    user_locked_state["paras"] = paras
    user_locked_state["auto_term_entries"] = [
        dict(auto_entry),
        models.normalize_glossary_entry({
            "source": "city", "target": "城市", "status": "candidate",
        }),
    ]
    user_glossary = [{
        "source": "iGhetti", "target": "人工伊盖蒂", "preferred": "人工伊盖蒂",
        "behavior": "translate", "status": "locked",
        "evidence": [{"evidence_type": "user", "source_name": "人工术语表"}],
    }]
    user_working = glossary_ops.prepare_working_glossary(
        "user-locked-job", user_locked_state, user_glossary,
        strict_terminology_governance=False)
    locked_ighetti = [
        e for e in user_working
        if e["source"] == "iGhetti" and e["status"] == "locked"
    ]
    assert len(locked_ighetti) == 1
    assert locked_ighetti[0]["target"] == "人工伊盖蒂"
    assert "origin" not in locked_ighetti[0]
    assert not any(e.get("origin") == "auto_frozen" for e in user_working)
    assert user_locked_state.get("glossary_frozen") is None

    # 4) 短文档（仅 2 段 < 3 门槛）：不触发自动冻结
    short_state = core.new_job_state("short.docx")
    short_state["paras"] = paras[:2]
    short_state["auto_term_entries"] = [dict(auto_entry)]
    short_working = glossary_ops.prepare_working_glossary(
        "short-job", short_state, [], strict_terminology_governance=False)
    assert short_state.get("glossary_frozen") is None
    assert short_working[0]["status"] == "provisional"


def test_auto_freeze_skips_work_title_targets_and_ordinary_noun_collisions(job_env):
    """返修回归（PR #851）：书名号译法与普通名词同形用法不得被自动冻结。

    真实任务回放里 ``Poetry -> 《诗歌》``（刊物名）被自动冻结，随后 46 段普通
    ``poetry`` 被报成术语违规并触发自动修订。这里固定三条护栏：
    - 译名带书名号的词条不自动冻结；
    - 源词的小写形态也在正文出现（专名/普通词同形）时不自动冻结；
    - 单词小写普通名词与冠词开头的普通短语（无专名证据）不自动冻结。
    真正的高频专名仍需照常冻结，不能因噎废食。
    """
    paras = [
        "Poetry Quarterly published three essays that spring.",
        "She wrote poetry every morning before dawn.",
        "The poetry of the city felt heavy in winter.",
        "Citizen was reviewed in the same issue of Poetry.",
        "Every citizen paid the tax without complaint.",
        "The city council met to discuss poetry and citizenship.",
        "Citizen readers wrote letters about the city.",
        "The iGhetti gathered near the old harbor.",
        "iGhetti's boats returned before the storm.",
        "Every iGhetti child learned the harbor songs.",
    ]
    state = core.new_job_state("work-title-collision.docx")
    state["paras"] = paras
    state["auto_term_entries"] = [
        models.normalize_glossary_entry({
            "source": "Poetry", "target": "《诗歌》", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
        models.normalize_glossary_entry({
            "source": "Citizen", "target": "《公民》", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
        models.normalize_glossary_entry({
            "source": "city", "target": "城市", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
        models.normalize_glossary_entry({
            "source": "the city", "target": "这座城市", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
        models.normalize_glossary_entry({
            "source": "iGhetti", "target": "伊盖蒂人", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
    ]

    working = glossary_ops.prepare_working_glossary(
        "work-title-collision-job", state, [], strict_terminology_governance=False)
    by_source = {e["source"]: e for e in working}

    # 书名号译法：即使命中频次很高也不自动冻结，留给人工确认。
    assert by_source["Poetry"]["status"] == "provisional"
    assert "origin" not in by_source["Poetry"]
    assert by_source["Citizen"]["status"] == "provisional"
    assert "origin" not in by_source["Citizen"]
    # 单词小写普通名词、冠词开头的普通短语：没有专名证据，不自动冻结。
    assert by_source["city"]["status"] == "provisional"
    assert "origin" not in by_source["city"]
    assert by_source["the city"]["status"] == "provisional"
    assert "origin" not in by_source["the city"]
    # 真正的高频专名照常晋升。
    assert by_source["iGhetti"]["status"] == "locked"
    assert by_source["iGhetti"].get("origin") == "auto_frozen"

    frozen = state.get("glossary_frozen")
    assert frozen is not None
    frozen_locked = {e["source"] for e in frozen["entries"] if e["status"] == "locked"}
    assert frozen_locked == {"iGhetti"}

    # 用冻结后的术语表逐段检查：普通 poetry/citizen/city 段不得产生任何 finding。
    findings = []
    for index, para in enumerate(paras):
        target = "伊盖蒂人。" if index >= 7 else "占位译文。"
        findings.extend(terminology.check_glossary_compliance(
            para, target, frozen["entries"], segment_id=index,
            target_lang="简体中文"))
    assert findings == []
    # 未自动冻结的三个词条仍可用，但只是 provisional（不参与合规拦截）。
    assert all(by_source[src]["status"] == "provisional"
               for src in ("Poetry", "Citizen", "city", "the city"))


def test_work_title_entries_exclude_ordinary_lowercase_usage(job_env):
    """返修回归（PR #851）：书名号译法接受标题大小写变体，只排除普通小写用法。"""
    glossary = [
        _entry("Poetry", "《诗歌》"),
        _entry("Citizen", "《公民》"),
    ]

    # 普通小写用法：不是专名，完全不该产生术语 finding。
    for index, (src, tgt) in enumerate([
        ("She wrote poetry every morning before dawn.", "她每天清晨写诗。"),
        ("Every citizen paid the tax without complaint.", "每个公民都毫无怨言地交了税。"),
        ("The poetry of the city felt heavy in winter.", "这座城市的诗意在冬天显得沉重。"),
    ]):
        findings = terminology.check_glossary_compliance(
            src, tgt, glossary, segment_id=index, target_lang="简体中文")
        assert findings == [], (src, findings)

    # 标题大小写的作品名：仍是锁定术语，未用首选译名要报 actionable。
    miss = terminology.check_glossary_compliance(
        "Poetry Quarterly published three essays that spring.",
        "诗歌季刊那年春天发表了三篇文章。",
        glossary, segment_id=10, target_lang="简体中文")
    assert len(miss) == 1
    assert miss[0]["severity"] == "actionable"
    assert miss[0].get("kind") != "glossary_source_leak"
    assert miss[0]["source_span"] == "Poetry"

    # 标题大小写的作品名残留原文：仍是 blocking glossary_source_leak。
    leak = terminology.check_glossary_compliance(
        "Poetry Quarterly published three essays that spring.",
        "Poetry 季刊那年春天发表了三篇文章。",
        glossary, segment_id=11, target_lang="简体中文")
    assert len(leak) == 1
    assert leak[0]["severity"] == "blocking"
    assert leak[0]["kind"] == "glossary_source_leak"
    assert leak[0]["target_span"] == "Poetry"

    # 小写普通用法的译文残留 "poetry" 不应被当成作品名残留。
    ordinary_leak = terminology.check_glossary_compliance(
        "She wrote poetry every morning before dawn.",
        "她每天清晨写 poetry。",
        glossary, segment_id=12, target_lang="简体中文")
    assert ordinary_leak == []

    # 跨段冲突扫描同样只看作品名段：普通小写段不参与。
    conflicts = terminology.detect_glossary_conflicts(
        [
            {"source": "Poetry Quarterly published three essays.",
             "target": "诗歌季刊发表了三篇文章。"},
            {"source": "She wrote poetry every morning.",
             "target": "她每天清晨写诗。"},
        ],
        glossary,
    )
    assert conflicts == []


def test_work_title_uppercase_variants_are_still_enforced(job_env):
    """B1（R4 复核）：全大写/标题大小写变体仍是同一作品名，不得静默漏报。

    exact-case 只用于自动冻结与普通名词判定；合规、残留、冲突检测要把
    ``Poetry`` / ``POETRY`` / ``PoEtRy`` 当作同一作品名，只排除普通小写 ``poetry``。
    """
    glossary = [_entry("Poetry", "《诗歌》")]

    # 全大写标题漏用首选译名 -> actionable
    uppercase_miss = terminology.check_glossary_compliance(
        "POETRY QUARTERLY published three essays.",
        "诗歌季刊发表了三篇文章。",
        glossary, segment_id=0, target_lang="简体中文")
    assert len(uppercase_miss) == 1, uppercase_miss
    assert uppercase_miss[0]["severity"] == "actionable"
    assert uppercase_miss[0].get("kind") != "glossary_source_leak"
    assert uppercase_miss[0]["source_span"] == "Poetry"

    # 全大写标题残留源词 -> blocking glossary_source_leak
    uppercase_leak = terminology.check_glossary_compliance(
        "POETRY QUARTERLY published three essays.",
        "POETRY 季刊发表了三篇文章。",
        glossary, segment_id=1, target_lang="简体中文")
    assert len(uppercase_leak) == 1, uppercase_leak
    assert uppercase_leak[0]["severity"] == "blocking"
    assert uppercase_leak[0]["kind"] == "glossary_source_leak"
    assert uppercase_leak[0]["target_span"] == "POETRY"

    # 实际批次入口（core.check_translation_batch）同样命中，不是测试函数特有路径
    batch = core.check_translation_batch(
        ["POETRY QUARTERLY published three essays."],
        ["诗歌季刊发表了三篇文章。"], glossary, "简体中文")
    assert [f for f in batch
            if f.get("category") == "terminology_consistency"], batch

    # 反向：词条 source 全大写，正文标题大小写也是同一作品
    uppercase_entry = [_entry("POETRY", "《诗歌》")]
    reverse = terminology.check_glossary_compliance(
        "Poetry Quarterly published three essays.",
        "诗歌季刊发表了三篇文章。",
        uppercase_entry, segment_id=2, target_lang="简体中文")
    assert len(reverse) == 1, reverse
    assert reverse[0]["severity"] == "actionable"

    # 混合大小写（非全小写）同样按作品名处理
    mixed = terminology.check_glossary_compliance(
        "PoEtRy Quarterly published three essays.",
        "诗歌季刊发表了三篇文章。",
        glossary, segment_id=3, target_lang="简体中文")
    assert len(mixed) == 1, mixed
    assert mixed[0]["severity"] == "actionable"

    # 普通小写仍完全放过（V-1 的目标，不能被本轮改回去）
    for index, (src, tgt) in enumerate([
        ("She wrote poetry every morning.", "她每天清晨写诗。"),
        ("She wrote poetry every morning.", "她每天清晨写 poetry。"),
    ], start=10):
        assert terminology.check_glossary_compliance(
            src, tgt, glossary, segment_id=index,
            target_lang="简体中文") == []


def test_work_title_uppercase_and_title_case_conflict_is_reported(job_env):
    """B1：全大写段与标题大小写段使用不同译法时，跨段冲突必须报出。"""
    glossary = [_entry("Poetry", "《诗歌》")]

    conflicts = terminology.detect_glossary_conflicts(
        [
            {"source": "POETRY QUARTERLY published three essays.",
             "target": "诗歌季刊发表了三篇文章。"},
            {"source": "Poetry Quarterly published three essays.",
             "target": "《诗歌》季刊发表了三篇文章。"},
        ],
        glossary,
    )
    assert conflicts, conflicts
    assert {finding["segment_id"] for finding in conflicts} == {0, 1}


def test_auto_freeze_mixed_case_paragraph_counts_as_ordinary_usage(job_env):
    """非阻断 §2.1：同一段既有 ``Poetry`` 又有 ``poetry`` 时不算专名证据。"""
    mixed = "Poetry Quarterly publishes poetry in every issue."
    state = core.new_job_state("mixed-case.docx")
    state["paras"] = [mixed, mixed, mixed]
    state["auto_term_entries"] = [
        models.normalize_glossary_entry({
            "source": "Poetry", "target": "诗歌", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
    ]
    working = glossary_ops.prepare_working_glossary(
        "mixed-case-job", state, [], strict_terminology_governance=False)
    assert working[0]["status"] == "provisional"
    assert state.get("glossary_frozen") is None

    # 自动冻结仍走严格逐字节口径：只有全大写标题（无精确 Poetry）也不冻结。
    upper = "POETRY QUARTERLY publishes essays."
    upper_state = core.new_job_state("uppercase.docx")
    upper_state["paras"] = [upper, upper, upper]
    upper_state["auto_term_entries"] = [
        models.normalize_glossary_entry({
            "source": "Poetry", "target": "诗歌", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
    ]
    upper_working = glossary_ops.prepare_working_glossary(
        "uppercase-job", upper_state, [], strict_terminology_governance=False)
    assert upper_working[0]["status"] == "provisional"


def test_auto_freeze_tolerates_sentence_start_article_capitalization(job_env):
    """返修回归（PR #851）：句首冠词大写（The Strip）不算「小写普通用法」，照常冻结。"""
    paras = [
        "The Strip was quiet at dawn.",
        "At noon, the Strip filled with vendors.",
        "By dusk the Strip emptied again.",
    ]
    state = core.new_job_state("article-case.docx")
    state["paras"] = paras
    state["auto_term_entries"] = [
        models.normalize_glossary_entry({
            "source": "the Strip", "target": "长廊", "status": "candidate",
            "evidence": [{"evidence_type": "model_knowledge", "note": "自动抽取"}],
        }),
    ]
    working = glossary_ops.prepare_working_glossary(
        "article-case-job", state, [], strict_terminology_governance=False)
    assert working[0]["status"] == "locked"
    assert working[0].get("origin") == "auto_frozen"
    assert working[0]["occurrences"] == [0, 1, 2]


def test_run_job_pipeline_auto_freezes_and_binds_delivery_manifest(job_env, monkeypatch):
    paras = [
        "The iGhetti built stone towers along the ridge.",
        "iGhetti's scouts watched the harbor every winter.",
        "Merchants traded salt with the iGhetti before dusk.",
        "Young iGhetti learned the old maps by heart.",
        "Only one traveler mentioned Zephyr in the diary.",
    ]
    docx_bytes = _make_docx_bytes(paras)

    def fake_llm(provider, api_key, model, system_prompt, user_prompt, temperature=0.1):
        if "术语编辑" in system_prompt:
            return json.dumps([
                {"Source": "the iGhetti", "Target": "伊盖蒂人"},
                {"Source": "Zephyr", "Target": "微风"},
            ], ensure_ascii=False)
        if "翻译审校专家" in system_prompt or "独立审校" in system_prompt:
            return "[]"
        if "文档画像" in system_prompt:
            return json.dumps({"domain": "文学", "genre": "长篇小说", "confidence": 0.9},
                              ensure_ascii=False)
        if "专业翻译人员" in system_prompt:
            segs = _numbered_segments(user_prompt)
            out = []
            for _idx, text in segs:
                if "Zephyr" in text:
                    out.append("只有一位旅人在日记里提到了微风。")
                else:
                    out.append("伊盖蒂人守望着古老的山脊与港湾。")
            return json.dumps(out, ensure_ascii=False)
        return "[]"

    monkeypatch.setattr(core, "call_llm", fake_llm)
    job_id = "pipeline-autofreeze-794"
    state = core.run_job_pipeline(
        job_id, "novel.docx", docx_bytes,
        provider="DeepSeek", api_key="k", model="deepseek-chat",
        target_lang="简体中文", auto_term=True, enable_report=False,
        translation_theory="", enable_review=False, enable_understanding=False,
        enable_annotate=False, use_tm=False, strict_terminology_governance=False,
        knowledge_feedback=False,
    )
    assert state["p2_done"] is True
    frozen = state.get("glossary_frozen")
    assert frozen is not None and frozen["version"] == 1
    assert frozen["frozen_by"] == "auto"
    assert frozen["glossary_hash"]
    assert all(p.get("glossary_hash_used") == frozen["glossary_hash"] for p in state["pairs"])

    by_src = {e["source"]: e for e in state["glossary"]}
    assert by_src["the iGhetti"]["status"] == "locked"
    assert by_src["the iGhetti"].get("origin") == "auto_frozen"
    assert by_src["Zephyr"]["status"] == "provisional"

    bundle = core.build_delivery_assets(job_id, state)
    manifest = json.loads(bundle["delivery_manifest.json"].decode("utf-8"))
    assert manifest["frozen_glossary"]["version"] == 1
    assert manifest["frozen_glossary"]["glossary_hash"] == frozen["glossary_hash"]
    assert manifest["frozen_glossary"]["entry_count"] == len(frozen["entries"])


# ---------------------------------------------------------------------------
# 3. INV-T5 端到端守护测试
# ---------------------------------------------------------------------------


def test_inv_t5_locked_term_source_leak_blocking_and_auto_repair(job_env, monkeypatch):
    """INV-T5：残留原文产出 blocking 并触发修订；按 #857 删拉丁词的修复转待核。"""
    glossary = [
        _entry("the iGhetti", "伊盖蒂人"),
        _entry("BERT", "BERT模型"),
    ]

    # 1) check_translation_batch 与 glossary_checks 均直接拦截原文残留为 blocking
    leak_findings = core.check_translation_batch(
        ["The iGhetti's ship landed on the ridge."],
        ["iGhetti的飞船着陆在山脊上。"],
        glossary, "简体中文",
    )
    leaks = [f for f in leak_findings if f.get("kind") == "glossary_source_leak"]
    assert len(leaks) == 1, leak_findings
    leak = leaks[0]
    assert leak["severity"] == "blocking"
    assert leak["category"] == "terminology_consistency"
    assert leak["source_span"] == "the iGhetti"
    assert leak["target_span"] == "iGhetti"
    assert leak["preferred_target"] == "伊盖蒂人"
    assert leak["summary"] == "锁定术语「the iGhetti」残留原文，未使用首选译名「伊盖蒂人」"

    # 通过 glossary_checks 透传 target_lang 行为一致
    via_wrapper = glossary_checks.check_glossary_compliance(
        "The iGhetti's ship landed on the ridge.",
        "iGhetti的飞船着陆在山脊上。",
        glossary, segment_id=0, target_lang="简体中文",
    )
    assert any(f.get("kind") == "glossary_source_leak" and f["severity"] == "blocking"
               for f in via_wrapper)

    # 未残留原文仅未使用首选译名 -> 保持 actionable
    non_leak = terminology.check_glossary_compliance(
        "The iGhetti's ship landed on the ridge.",
        "异乡人的飞船着陆在山脊上。",
        glossary, segment_id=0, target_lang="简体中文",
    )
    assert len(non_leak) == 1
    assert non_leak[0]["severity"] == "actionable"
    assert non_leak[0].get("kind") != "glossary_source_leak"

    # 首选译名本身包含源词（BERT -> BERT模型）时，不误报为 glossary_source_leak
    bert_miss = terminology.check_glossary_compliance(
        "BERT encodes bidirectional context.",
        "BERT编码双向语境。",
        glossary, segment_id=0, target_lang="简体中文",
    )
    assert len(bert_miss) == 1
    assert bert_miss[0]["severity"] == "actionable"
    assert bert_miss[0].get("kind") != "glossary_source_leak"

    # 2) translate_stage 闭环：残留 iGhetti 触发 repair_batch，但删拉丁词不自动采用
    job_id = "inv-t5-auto-repair"
    state = core.new_job_state("inv-t5.docx")
    state["paras"] = ["The iGhetti's ship landed near the harbor at dusk."]
    state["glossary"] = glossary
    core.save_job_state(job_id, state)
    core.freeze_glossary(job_id, entries=glossary, frozen_by="user")
    state = core.load_job_state(job_id)

    calls = {"translate": 0, "repair": 0}
    repair_prompts: list[str] = []

    def fake_llm(provider, api_key, model, system_prompt, user_prompt, temperature=0.1):
        if "以下译文未通过检查" in user_prompt or "问题清单：" in user_prompt:
            calls["repair"] += 1
            repair_prompts.append(user_prompt)
            return json.dumps(["黄昏时分，伊盖蒂人的飞船降落在港湾附近。"], ensure_ascii=False)
        calls["translate"] += 1
        return json.dumps(["黄昏时分，iGhetti的飞船降落在港湾附近。"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    core.translate_stage(
        state, job_id, glossary, "DeepSeek", "k", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False,
        knowledge_feedback=False, translation_concurrency=1,
    )

    assert calls["translate"] == 1
    assert calls["repair"] == 1, "glossary_source_leak 必须触发 repair_batch 定向修复"
    assert "[blocking]" in repair_prompts[0] and "残留原文" in repair_prompts[0]
    assert state["pairs"][0]["target"] == "黄昏时分，iGhetti的飞船降落在港湾附近。"
    assert state["has_blocking"] is True
    assert [f for f in state["findings"] if f.get("kind") == "glossary_source_leak"]
    overlay = state["repair_overlays"][0]
    assert overlay["status"] == "needs_review"
    assert overlay["repair_decisions"][0]["candidate"] == "黄昏时分，伊盖蒂人的飞船降落在港湾附近。"


def test_inv_t5_persistent_locked_term_violation_blocks_delivery_and_tm(job_env, monkeypatch):
    """INV-T5：模型在修复轮仍违背锁定术语（原文残留或使用禁用译名）时，finding 保持打开并阻断 TM 晋升与交付。"""
    glossary = [
        _entry("iGhetti", "伊盖蒂人", forbidden=["伊格蒂"]),
        _entry("Gauf brothers", "高夫兄弟", forbidden=["高夫家兄弟"]),
    ]
    job_id = "inv-t5-persist-violation"
    state = core.new_job_state("inv-t5-fail.docx")
    state["paras"] = [
        "The iGhetti refused to leave the canyon before dawn.",
        "The Gauf brother signed the charter in silence.",
    ]
    state["glossary"] = glossary
    core.save_job_state(job_id, state)
    core.freeze_glossary(job_id, entries=glossary, frozen_by="user")
    state = core.load_job_state(job_id)

    calls = {"translate": 0, "repair": 0, "review": 0}

    def stubborn_llm(provider, api_key, model, system_prompt, user_prompt, temperature=0.1):
        if "翻译审校专家" in system_prompt or "独立审校" in system_prompt:
            calls["review"] += 1
            return "[]"
        if "以下译文未通过检查" in user_prompt or "问题清单：" in user_prompt:
            calls["repair"] += 1
            # 顽固模型：修复轮依然残留 iGhetti 且依然使用禁用译名「高夫家兄弟」
            return json.dumps([
                "黎明前，iGhetti拒绝离开峡谷。",
                "高夫家兄弟沉默地签署了宪章。",
            ], ensure_ascii=False)
        calls["translate"] += 1
        return json.dumps([
            "黎明前，iGhetti拒绝离开峡谷。",
            "高夫家兄弟沉默地签署了宪章。",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", stubborn_llm)
    core.translate_stage(
        state, job_id, glossary, "DeepSeek", "k", "deepseek-chat",
        "简体中文", "", enable_review=True, use_tm=True,
        knowledge_feedback=False, translation_concurrency=1,
    )

    assert calls["translate"] == 1
    assert calls["repair"] == 1
    assert state["repair_overlays"][0]["status"] == "rejected"
    assert state["repair_overlays"][0]["rejection"] == "deterministic_qa"

    # 段 0：blocking glossary_source_leak 留在 findings；段 1：禁用译名 finding 留在 findings
    seg0_leaks = [
        f for f in state["findings"]
        if f.get("segment_index") == 0
        and f.get("kind") == "glossary_source_leak"
        and f.get("severity") == "blocking"
        and not f.get("resolved")
    ]
    seg1_forbidden = [
        f for f in state["findings"]
        if f.get("segment_index") == 1
        and f.get("target_span") == "高夫家兄弟"
        and not f.get("resolved")
    ]
    assert seg0_leaks, state["findings"]
    assert seg1_forbidden, state["findings"]

    # blocking 阻断自动交付与静默晋升可信 TM
    assert state["has_blocking"] is True
    state["p1_done"] = True
    state["p2_done"] = True
    core.save_job_state(job_id, state)
    assert delivery.compute_delivery_status(state) == "review_required"
    _after, approved_ok, _errors = core.approve_delivery(job_id, actor="user")
    assert approved_ok is False, "存在未决 blocking glossary_source_leak 时不得通过默认交付门禁"
    for pair in state["pairs"]:
        assert pair["reviewed"] is False
        assert pair["review_status"] == "reviewed_with_findings"
    tm = core.load_tm()
    for para in state["paras"]:
        hit, _ = core.tm_lookup(tm, para, target_lang="简体中文")
        assert hit is None, f"违背锁定术语的译文不得静默进入可信 TM：{para}"


def test_inv_t5_human_edited_segment_is_never_silently_overwritten(job_env, monkeypatch):
    """INV-T5 + INV-H1：人工已编辑段即使与锁定术语不一致，也绝不被自动修复或术语修订静默改写。"""
    glossary = [_entry("iGhetti", "伊盖蒂人")]
    job_id = "inv-t5-human-protected"
    human_text = "人工审定保留的 iGhetti 文学原名表达。"
    state = core.new_job_state("inv-t5-human.docx")
    state.update(
        p1_done=True,
        p2_done=False,
        target_lang="简体中文",
        paras=[
            "The iGhetti spoke softly in the courtyard.",
            "The iGhetti crossed the bridge before midnight.",
        ],
        pairs=[{
            "source": "The iGhetti spoke softly in the courtyard.",
            "target": human_text,
            "initial_target": "伊盖蒂人在庭院中低声交谈。",
            "human_edited": True,
            "target_provenance": "human_edit",
            "reviewed": False,
            "review_status": "not_reviewed",
            "from_tm": False,
            "segment_uid": "seg-human-0",
        }],
        glossary=glossary,
    )
    core.save_job_state(job_id, state)
    core.freeze_glossary(job_id, entries=glossary, frozen_by="user")

    # 1) 术语复核只产出 finding 供人工查看，绝不改写人工文本
    revalidated = core.revalidate_terminology_conflicts(job_id)
    assert revalidated["pairs"][0]["target"] == human_text
    assert revalidated["pairs"][0]["human_edited"] is True
    leak_finding = next(
        f for f in revalidated["findings"]
        if f.get("segment_index") == 0 and f.get("kind") == "glossary_source_leak"
    )
    assert leak_finding["severity"] == "blocking"

    # 2) 术语修订暂存跳过人工已编辑段落
    staged = core.stage_term_revision(job_id, "iGhetti", "iGhetti", "伊盖蒂人")
    assert all(item["segment_index"] != 0 for item in staged["created"])
    assert core.load_job_state(job_id)["pairs"][0]["target"] == human_text

    # 3) 自动分诊提交拒绝覆盖 blocking / 人工编辑段
    triage_result = triage_resolution.commit_auto_resolution(
        job_id, delivery.finding_id(leak_finding))
    assert triage_result["committed"] is False
    assert core.load_job_state(job_id)["pairs"][0]["target"] == human_text

    # 4) 继续翻译剩余未译段（batch_size=1）时，已提交的人工编辑段保持原样且不被覆盖
    def fake_llm(provider, api_key, model, system_prompt, user_prompt, temperature=0.1):
        return json.dumps(["午夜前，伊盖蒂人穿过了那座桥。"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    current = core.load_job_state(job_id)
    core.translate_stage(
        current, job_id, glossary, "DeepSeek", "k", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False,
        batch_size=1, knowledge_feedback=False, translation_concurrency=1,
    )
    assert current["pairs"][0]["target"] == human_text
    assert current["pairs"][0]["human_edited"] is True
    assert current["pairs"][1]["target"] == "午夜前，伊盖蒂人穿过了那座桥。"
