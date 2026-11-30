"""C-84 / #656：整段多模式匹配器的差分等价与前后耗时证据。

差分 oracle 是改造前 `select_glossary_for_segments` 的逐条形状：
`any(entry_matches(entry, segment) for segment in segments)`。
只用随机合成术语表 × 段落（含大小写、全半角、词边界、Unicode IGNORECASE 特例），
不读取任何真实数据目录。耗时用例打印 2000 / 10000 条术语的前后对比。
"""
from __future__ import annotations

import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from folith import models, terminology  # noqa: E402


def _oracle(entries, segments, *, max_provisional=5,
            section_profile=None, segment_ids=None):
    """改造前的筛选逻辑：逐条 entry_matches() × 每个段落。"""
    if not segments or not entries:
        return [], []
    selected, seen, provisional = [], set(), 0
    for e in entries:
        if e["status"] == "rejected":
            continue
        if not any(terminology.entry_matches(e, s) for s in segments):
            continue
        scope = (e.get("scope") or "").strip()
        if scope and scope != "global":
            if scope == "document":
                pass
            elif scope.startswith("section:"):
                if not section_profile or section_profile.get("section_id") != scope[8:]:
                    continue
            elif scope.startswith("segment:"):
                seg_id = scope[8:]
                ids = segment_ids if segment_ids is not None else range(len(segments))
                if not any(str(i) == seg_id for i in ids):
                    continue
            else:
                continue
        if e["status"] == "provisional":
            if provisional >= max_provisional:
                continue
            provisional += 1
        if e["id"] in seen:
            continue
        seen.add(e["id"])
        selected.append(e)
    return selected, sorted(seen)


def _check(entries, segments, **kwargs):
    terms = terminology.select_glossary_for_segments(segments, entries, **kwargs)
    expect = _oracle(models.normalize_glossary(entries), segments, **kwargs)
    assert [e["id"] for e in terms[0]] == [e["id"] for e in expect[0]]
    assert terms[1] == expect[1]


def _reset():
    terminology.reset_segment_matcher_cache()
    terminology.reset_compiled_glossary_cache()
    terminology.reset_term_pattern_cache()
    re.purge()


# ---------------- 1. 定点边角 ----------------

def test_matcher_curated_edge_cases():
    _reset()
    sources = ["AI", "MT", "a-b", "C++", "term_2", "术语A", "ＣＡＩ", "café",
               "İstanbul", "ſ", "µ", "K", "Foo"]
    entries = [{"id": f"e{i}", "source": s, "source_aliases": ["Alias" + str(i)],
                "target": f"T{i}", "status": "locked", "behavior": "translate"}
               for i, s in enumerate(sources)]
    entries.append({"id": "alias", "source": "Bar", "source_aliases": ["术语A", "AI"],
                    "target": "X", "status": "locked", "behavior": "translate"})
    segments = [
        "MAIN MTI AI AI-model 术语A; ＣＡＩ café CAFÉ Straße STRASSE "
        "İstanbul ıstanbul ſ s µ Μ K k A_B a-b C++ term_2 term_20 Bar",
        "中文术语A 出现；AI 在 MAIN 里；低调 term1234",
        "aib AIx _AI AI_ xAIx 术语A术语A Alias3 bar",
    ]
    for src, seg in zip(sources, segments):
        entry = [{"id": "solo", "source": src, "target": "T", "status": "locked",
                  "behavior": "translate"}]
        _check(entry, [seg])
    _check(entries, segments)
    _check(entries, segments, max_provisional=2,
           section_profile={"section_id": "s9"}, segment_ids=[3, 7])


def test_ignorecase_word_boundary_extras():
    """`[A-Za-z0-9_]` 在 IGNORECASE 下还匹配 İ/ı/ſ/K；必须与原实现一致。"""
    _reset()
    for term, text in [
        ("a", "_ıa"), ("B", "ſBA1"), ("1", "ı1"), ("AI", "İAI"),
        ("term", "ſterm"), ("a", "aK"), ("1", "1ſ"), ("AI", "AIı"),
    ]:
        entries = [{"id": "edge", "source": term, "target": "T",
                    "status": "locked", "behavior": "translate"}]
        _check(entries, [text])


def test_empty_inputs_and_scopes_unchanged():
    _reset()
    entries = [{"id": "a", "source": "AI", "target": "T", "status": "locked",
                "behavior": "translate", "scope": "section:s9"}]
    assert terminology.select_glossary_for_segments([], entries) == ([], [])
    assert terminology.select_glossary_for_segments(["AI"], []) == ([], [])
    _check(entries, ["AI"], section_profile={"section_id": "s1"})
    _check(entries, ["AI"], section_profile={"section_id": "s9"})
    entries[0]["scope"] = "segment:3"
    _check(entries, ["AI"], segment_ids=[3])
    _check(entries, ["AI"], segment_ids=[4])


# ---------------- 2. 随机差分 ----------------

def test_randomized_differential_equivalence():
    rng = random.Random(656)
    ascii_atoms = ["AI", "MT", "alpha", "C++", "term_2", "a-b", "Foo", "x.y",
                   "NASA", "v1.2", "İstanbul", "ſ", "µ", "K", "Straße", "café",
                   "ＡＩ", "ＧＰＴ", "Ｒ", " Medical "]
    cjk_atoms = ["术语", "术语A", "翻译", "目的论", "草之墓標", "ＡＩ模型", "中文/English"]
    fillers = ["MAIN", "MTI", "alphabet", "C+++", "term_20", "a--b", "FooBar",
               "İ", "ı", "s", "S", "Μ", "µ", "K", "K", "Ａ", "ＡＩ", "ГПТ",
               "术语翻译", "中文/English版", "Café", "CAFÉ", "STRASSE"]
    statuses = ["locked", "provisional", "rejected", "candidate"]
    scopes = ["", "global", "document", "section:s9", "segment:3", "unknown"]
    for trial in range(40):
        _reset()
        entries = []
        for i in range(rng.randint(1, 18)):
            src = rng.choice(ascii_atoms + cjk_atoms)
            aliases = rng.sample(ascii_atoms + cjk_atoms, rng.randint(0, 2))
            entries.append({
                "id": f"t{trial}-{i}", "source": src, "source_aliases": aliases,
                "target": f"译{i}", "status": rng.choice(statuses),
                "behavior": rng.choice(["translate", "preserve"]),
                "scope": rng.choice(scopes),
            })
        segments = []
        for _ in range(rng.randint(1, 4)):
            pieces = [rng.choice(ascii_atoms + cjk_atoms + fillers)
                      for _ in range(rng.randint(3, 12))]
            segments.append(" ".join(pieces))
        _check(entries, segments,
               max_provisional=rng.randint(0, 5),
               section_profile={"section_id": rng.choice(["s9", "s1"])},
               segment_ids=[0, 3, 7])


# ---------------- 3. 缓存按术语表版本隔离 ----------------

def test_matcher_cache_keyed_by_glossary_revision():
    _reset()
    a = [{"id": "a", "source": "Alpha", "target": "T", "status": "locked",
          "behavior": "translate"}]
    b = [{"id": "b", "source": "Beta", "target": "T", "status": "locked",
          "behavior": "translate"}]
    ma, mb = terminology.segment_matcher(models.normalize_glossary(a)), \
             terminology.segment_matcher(models.normalize_glossary(b))
    assert ma.revision != mb.revision
    assert 0 in ma.matching_entry_indexes("Alpha here")
    assert 0 not in mb.matching_entry_indexes("Alpha here")
    # 修订号只包含真正进树的字符串：改 target 不影响，改 status/aliases 会换 revision
    c = [dict(a[0], target="另一个译名", status="locked")]
    assert terminology.segment_matcher(models.normalize_glossary(c)).revision == ma.revision
    d = [dict(a[0], status="rejected")]
    assert terminology.segment_matcher(models.normalize_glossary(d)).revision != ma.revision
    assert terminology.segment_matcher_cache_info()["stat_hits"] >= 1
    _check(d, ["Alpha here"])
    e = [dict(a[0], source_aliases=["AlphaAlias"])]
    assert terminology.segment_matcher(models.normalize_glossary(e)).revision != ma.revision


# ---------------- 4. 前后耗时（合成数据）----------------

def _bench_entries(count, rng):
    entries = []
    for i in range(count):
        if i % 5 == 0:
            src = f"术语{i}"
        elif i % 7 == 0:
            src = f"ＡＩ{i}"          # 全角
        elif i % 11 == 0:
            src = f"Term-{i}"         # ASCII + 连字符边界
        else:
            src = f"term{i}"          # ASCII 词
        entries.append({"id": f"b{i}", "source": src, "target": f"译{i}",
                        "status": "locked", "behavior": "translate"})
    return entries


def test_benchmark_2000_and_10000_terms(capsys=None):
    """打印 G=2000 / 10000 的前后耗时；阈值只要求新实现不慢于旧实现。"""
    rng = random.Random(65600)
    for count in (2000, 10000):
        entries = models.normalize_glossary(_bench_entries(count, rng))
        segments = [" ".join(rng.choice(["term1", "术语3", "ＡＩ5", "Term-7",
                                         "filler", "MAIN", "MTI"])
                             for _ in range(80)) for _ in range(8)]
        # before: 逐条 entry_matches × 每段（原实现的形状）
        _reset()
        start = time.perf_counter()
        for _ in range(3):
            before_hits = {e["id"] for e in entries
                           if any(terminology.entry_matches(e, s) for s in segments)}
        before_ms = (time.perf_counter() - start) * 1000 / 3
        # after: 新实现（首轮含构建，后续批次命中 revision 缓存）
        _reset()
        start = time.perf_counter()
        for _ in range(3):
            selected, _ = terminology.select_glossary_for_segments(segments, entries)
            hit_ids = {e["id"] for e in selected}
        after_ms = (time.perf_counter() - start) * 1000 / 3
        assert hit_ids == before_hits
        msg = (f"BENCH G={count}: before(entry_matches) {before_ms:.1f} ms / "
               f"after(segment matcher, incl. build) {after_ms:.1f} ms / "
               f"speedup {before_ms / max(after_ms, 1e-9):.1f}x")
        print(msg)
        if capsys is not None:
            capsys.write(msg + "\n")
        assert after_ms <= before_ms, msg
