"""OC-282 / #676: controlled English inflection runtime matching.

Covers plural/possessive/-ed/-ing variants in term_matches, CompiledGlossary,
select_glossary_for_segments, source hit, leak detection, occurrence-count
alignment and exact/longest priority when both base and inflected terms exist.
"""
from __future__ import annotations

import time

from folith import models, terminology


def _entry(source, target="译名", **extra):
    base = {"source": source, "target": target, "preferred": target,
            "status": "locked", "behavior": "translate", "scope": "global"}
    base.update(extra)
    return models.normalize_glossary_entry(base)


# ---------------- direct term_matches / term_spans ----------------

def test_plural_possessive_and_ing_forms_match():
    assert terminology.term_matches("algorithm", "Many algorithms exist.")
    assert terminology.term_matches("algorithm", "algorithms")
    assert terminology.term_matches("Smith", "Smith's book")
    assert terminology.term_matches("Smith", "Smith’s book")
    assert terminology.term_matches("tokenize", "a tokenizing step")
    assert terminology.term_matches("tokenize", "a tokenized step")
    # 双向受控规则：已屈折的术语也能匹配基形
    assert terminology.term_matches("algorithms", "one algorithm")
    assert terminology.term_matches("tokenizing", "tokenize this")
    assert terminology.term_spans("Smith", "Smith's book") == [(0, 7)]
    assert terminology.term_spans("tokenize", "tokenizing") == [(0, 10)]


def test_unrelated_similar_words_do_not_match():
    assert terminology.term_matches("category", "cat") is False
    assert terminology.term_matches("cat", "category") is False
    assert terminology.term_matches("category", "categories") is True
    assert terminology.term_matches("cat", "cats") is True


# ---------------- CompiledGlossary / exact priority ----------------

def test_compiled_glossary_matches_controlled_forms():
    compiled = terminology.compiled_glossary([_entry("algorithm")])
    assert compiled.matches("algorithm", "algorithms") is True
    assert compiled.matches("algorithm", "algorithmed") is True
    assert compiled.matches("Smith", "Smith's") is True
    assert compiled.matches("tokenize", "tokenizing") is True
    assert compiled.matches("algorithm", "category") is False


def test_exact_term_wins_when_both_algorithm_and_algorithms_are_present():
    both = terminology.compiled_glossary([
        _entry("algorithm", "算法"), _entry("algorithms", "算法集")])
    assert both.matches("algorithm", "algorithms") is False
    assert both.matches("algorithms", "algorithms") is True
    assert both.matches("algorithms", "algorithm") is False
    assert both.matches("algorithm", "algorithm") is True
    # 术语表只有其中一个时，受控词形仍可命中
    only_base = terminology.compiled_glossary([_entry("algorithm", "算法")])
    assert only_base.matches("algorithm", "algorithms") is True
    only_plural = terminology.compiled_glossary([_entry("algorithms", "算法集")])
    assert only_plural.matches("algorithms", "algorithm") is True


def test_compiled_glossary_exact_priority_for_possessive():
    both = terminology.compiled_glossary([
        _entry("Smith", "史密斯"), _entry("Smith's", "史密斯的")])
    assert both.matches("Smith", "Smith's") is False
    assert both.matches("Smith's", "Smith's") is True
    only_base = terminology.compiled_glossary([_entry("Smith", "史密斯")])
    assert only_base.matches("Smith", "Smith's") is True


# ---------------- selection / compliance / leak / counts ----------------

def test_selection_matches_inflected_forms_and_respects_exact_terms():
    entries = [_entry("algorithm", "算法"), _entry("Smith", "史密斯"),
               _entry("tokenize", "分词")]
    for text, expected in [
        ("We compare algorithms.", "algorithm"),
        ("Smith's paper is here.", "Smith"),
        ("A tokenizing step follows.", "tokenize"),
    ]:
        selected, _ = terminology.select_glossary_for_segments([text], entries)
        assert [entry["source"] for entry in selected] == [expected], (text, selected)

    assert terminology.select_glossary_for_segments(["cat"], [_entry("category")])[0] == []

    both = [_entry("algorithm", "算法"), _entry("algorithms", "算法集")]
    selected, _ = terminology.select_glossary_for_segments(["algorithms"], both)
    assert [entry["source"] for entry in selected] == ["algorithms"]
    selected, _ = terminology.select_glossary_for_segments(["algorithm"], both)
    assert [entry["source"] for entry in selected] == ["algorithm"]
    selected, _ = terminology.select_glossary_for_segments(
        ["algorithm and algorithms"], both)
    assert sorted(entry["source"] for entry in selected) == ["algorithm", "algorithms"]


def test_compliance_source_preferred_leak_and_occurrence_alignment():
    entry = _entry("algorithm", "算法")
    assert terminology.check_glossary_compliance(
        "Two algorithms are compared.", "比较两个算法。", [entry], segment_id=0) == []
    assert terminology.check_glossary_compliance(
        "A tokenizing step.", "分词步骤。", [_entry("tokenize", "分词")],
        segment_id=0) == []
    assert terminology.check_glossary_compliance(
        "Smith's paper.", "史密斯的论文。", [_entry("Smith", "史密斯")],
        segment_id=0) == []

    # 首选译名（英文目标语）同样接受受控词形
    en_entry = _entry("算法", "algorithm")
    assert terminology.check_glossary_compliance(
        "算法", "Two algorithms.", [en_entry], segment_id=0) == []

    # 源词残留检测使用同一词形规则
    leak = terminology.check_glossary_compliance(
        "algorithm here", "algorithms here", [entry], segment_id=0)
    assert leak and leak[0]["kind"] == "glossary_source_leak"
    assert leak[0]["target_span"] == "algorithms"

    # 同段出现次数对齐：algorithm + algorithms 计 2 次
    findings = terminology.check_glossary_compliance(
        "algorithm and algorithms", "一个算法。", [entry], segment_id=0)
    assert any(item.get("kind") == "glossary_occurrence_mismatch"
               for item in findings), findings

    # 两个词条并存时各管各的：algorithms 只属于 algorithms 词条
    both = [_entry("algorithm", "算法"), _entry("algorithms", "算法集")]
    assert terminology.check_glossary_compliance(
        "algorithms", "算法集", both, segment_id=0) == []
    assert terminology.check_glossary_compliance(
        "algorithm", "算法", both, segment_id=0) == []


# ---------------- director-requested counterexamples (OC-288) ----------------

def test_short_word_counterexamples_do_not_match():
    false_cases = [
        ("art", "article"), ("art", "party"), ("art", "artist"),
        ("cat", "category"), ("cat", "cattle"),
        ("Smith", "Smithson"),
        ("use", "user"), ("use", "useful"), ("use", "used-to"),
        ("tin", "tinder"), ("tin", "tiny"), ("tin", "tint"),
        ("man", "many"), ("man", "manner"), ("man", "manage"),
        ("sing", "singer"), ("sing", "single"), ("sing", "singular"),
    ]
    for term, text in false_cases:
        assert terminology.term_matches(term, text) is False, (term, text)
        assert terminology.term_spans(term, text) == [], (term, text)

    for term, text in [
        ("Smith", "Smith's book"), ("Smith", "Smith’s book"),
        ("use", "uses"), ("use", "used"), ("use", "using"),
        ("art", "arts"), ("cat", "cats"), ("tin", "tins"),
        ("sing", "sings"), ("sing", "singing"),
    ]:
        assert terminology.term_matches(term, text) is True, (term, text)
        assert terminology.term_spans(term, text), (term, text)


def test_short_word_counterexamples_across_source_hit_leak_and_compliance():
    # 源词命中路径：term_matches / entry_source_hit / CompiledGlossary / selection
    for term, text in [
        ("art", "article"), ("cat", "category"), ("Smith", "Smithson"),
        ("use", "user"), ("use", "used-to"), ("tin", "tinder"),
        ("man", "many"), ("sing", "singer"),
    ]:
        entry = _entry(term)
        assert terminology.entry_matches(entry, text) is False, (term, text)
        assert terminology.entry_source_hit(entry, text) is False, (term, text)
        compiled = terminology.compiled_glossary([entry])
        assert compiled.matches(term, text) is False, (term, text)
        selected, _ = terminology.select_glossary_for_segments([text], [entry])
        assert selected == [], (term, text, selected)

    assert terminology.entry_source_hit(_entry("use"), "uses") is True
    assert terminology.entry_source_hit(_entry("Smith"), "Smith's") is True

    # 泄漏检测路径：无关词不能当原文残留
    use_entry = _entry("use", "使用")
    findings = terminology.check_glossary_compliance(
        "use here", "used-to here", [use_entry], segment_id=0)
    assert not any(item.get("kind") == "glossary_source_leak"
                   for item in findings), findings
    art_entry = _entry("art", "艺术")
    findings = terminology.check_glossary_compliance(
        "art here", "article here", [art_entry], segment_id=0)
    assert not any(item.get("kind") == "glossary_source_leak"
                   for item in findings), findings
    # 正例：真实屈折残留仍会被检出
    leak = terminology.check_glossary_compliance(
        "use here", "uses here", [use_entry], segment_id=0)
    assert any(item.get("kind") == "glossary_source_leak" for item in leak), leak

    # 合规检查路径：源文/译文中只有无关词时不产生术语违规
    assert terminology.check_glossary_compliance(
        "article here", "文章在这里。", [art_entry], segment_id=0) == []
    assert terminology.check_glossary_compliance(
        "used-to here", "过去常常在这里。", [use_entry], segment_id=0) == []
    assert terminology.check_glossary_compliance(
        "many people", "许多人。", [_entry("man", "男人")], segment_id=0) == []
    assert terminology.check_glossary_compliance(
        "a singer", "一位歌手。", [_entry("sing", "唱")], segment_id=0) == []


# ---------------- performance benchmark ----------------

def test_glossary_selection_performance_10k_segments_300_terms():
    terms = [f"algorithm{i}" for i in range(300)]
    terms += ["algorithm", "Smith", "tokenize", "category", "cat"]
    entries = models.normalize_glossary([
        {"source": source, "target": f"译{i}", "status": "locked",
         "behavior": "translate"}
        for i, source in enumerate(terms)
    ])
    segments = [
        f"Segment {i} mentions algorithms and Smith's tokenizing."
        for i in range(10000)
    ]
    terminology.reset_segment_matcher_cache()
    terminology.reset_compiled_glossary_cache()
    terminology.reset_term_pattern_cache()
    start = time.perf_counter()
    selected, _ = terminology.select_glossary_for_segments(
        segments, entries, segment_ids=list(range(len(segments))))
    elapsed = time.perf_counter() - start
    assert selected, "inflected terms should still be selected"
    print(f"  · 10k segments × {len(terms)} terms: {elapsed:.3f}s")
    assert elapsed < 2.0, f"10k segments × 300 terms took {elapsed:.3f}s"


# ---------------- OC-300: proper-noun inflections keep their case ----------------

def test_capitalized_terms_do_not_match_lowercase_inflections():
    """#1125 回归：大写开头的专名不做小写屈折匹配，小写术语行为不变。

    取舍：大写术语 ``Violet`` 的句首/标题大写屈折 ``Violets`` 与所有格
    ``Violet's`` 命中；小写普通词 ``violets``（花）不命中。全小写术语仍按
    原有双向受控词形匹配（``algorithm`` ↔ ``algorithms``）。
    """
    assert terminology.term_matches("Violet", "violets") is False
    assert terminology.term_matches(
        "Violet", "The garden is full of violets in early spring.") is False
    assert terminology.term_spans("Violet", "violets") == []
    assert terminology.term_matches("Violet", "Violets bloom") is True
    assert terminology.term_matches("Violet", "Violet's letter") is True
    assert terminology.term_matches("Violet", "Violet’s letter") is True
    assert terminology.term_spans("Violet", "Violets bloom") == [(0, 7)]
    assert terminology.term_matches("Violet", "violet's letter") is False
    assert terminology.term_matches("Violet", "VIOLETS bloom") is False

    # Lowercase terms keep the original case-insensitive controlled matching.
    assert terminology.term_matches("algorithm", "algorithms") is True
    assert terminology.term_matches("algorithm", "Algorithms") is True
    assert terminology.term_matches("algorithms", "one algorithm") is True

    # Every runtime path applies the same rule: entries, compiled view,
    # segment matcher/selection, find_occurrences and compliance.
    entry = _entry("Violet", "紫罗兰")
    assert terminology.entry_matches(entry, "violets") is False
    assert terminology.entry_source_hit(entry, "violets") is False
    assert terminology.entry_matches(entry, "Violets") is True
    assert terminology.entry_source_hit(entry, "Violets") is True

    compiled = terminology.compiled_glossary([entry])
    assert compiled.matches("Violet", "violets") is False
    assert compiled.matches("Violet", "Violets") is True
    assert compiled.matches("Violet", "Violet's") is True

    matcher = terminology.segment_matcher([entry])
    assert matcher.matching_terms("violets") == frozenset()
    assert "Violets" in matcher.matching_terms("Violets bloom")

    selected, _ = terminology.select_glossary_for_segments(["violets"], [entry])
    assert selected == []
    selected, _ = terminology.select_glossary_for_segments(["Violets"], [entry])
    assert [item["source"] for item in selected] == ["Violet"]

    assert terminology.find_occurrences(
        "Violet", ["The garden is full of violets.", "Violets bloom."]) == [1]

    assert terminology.check_glossary_compliance(
        "violets in the garden.", "花园里的花。", [entry], segment_id=0) == []
    findings = terminology.check_glossary_compliance(
        "Violets bloom.", "花开了。", [entry], segment_id=0)
    assert findings and findings[0]["severity"] == "actionable"
    assert findings[0]["source_span"] == "Violet"
