"""#673 item 1: the prompt budget must not spend local continuity first.

The old renderer appended sections in one greedy pass under a 7,200-char cap:
up to ~11.5k chars of document-level sections (profile, style rules, glossary,
section digest, synopsis) could sit in front of entity hints, neighbour source
and the accepted previous translations, so on a rich book those were clipped or
dropped first — exactly the material a translator needs most.

After #673:

* document-level sections come first, then section-level ones, then the per-batch
  (dynamic) block — that ordering is also what makes the prefix cacheable (#657);
* entity hints, previous/next source and the accepted previous translations have
  a reserved floor, so greedy truncation cannot reach them;
* ``section_digest["open_threads"]`` and ``document_synopsis["translation_notes"]``
  are rendered in a compact bounded form (they were persisted but never sent).
"""
from __future__ import annotations

import sys

import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import context  # noqa: E402

STATIC_TITLES = ("【文档画像】", "【文体与翻译规则】", "【全文概要】", "【全文翻译提示】")
SECTION_TITLES = ("【当前语义单元摘要】", "【当前单元翻译提示】", "【当前单元叙事线索】")
DYNAMIC_TITLES = ("【锁定术语与范围规则（项目人工锁定优先）】",
                  "【专名/实体连续性提示（仅作建议；人工实体选择优先）】",
                  "【前文原文上下文】", "【前文已接受译文连续性】", "【后文原文上下文】")


def _rich_packet(budget: int, *, glossary_lines: int = 200,
                 glossary_text: str = "") -> dict:
    """A deliberately over-budget book: rich profile + large glossary + long synopsis.

    ``glossary_lines`` lets the ordering/caching tests use a small glossary: the
    glossary allowance is reserved whole (CX-102), so a 2,200-char one leaves no
    room for the section-level sections on purpose.
    """
    return context.compile_context_packet(
        document_profile={
            "domain": "历史档案", "genre": "学术专著", "audience": "研究者",
            "register": "正式", "style_constraints": "保持书面语" * 40,
        },
        document_synopsis={
            "summary": "全文概要" * 600,
            "translation_notes": ["保留年份", "统一人名", "脚注编号跟随原书"],
        },
        section_digest={
            "summary": "本节摘要" * 320,
            "translation_notes": ["术语按术语表", "人名首次出现括注原文"],
            "open_threads": ["北岸档案的来源仍未交代", "洪水后的扩建时间"],
        },
        glossary_text=(glossary_text
                       or "【术语】\n" + "- 术语条目 -> 译名\n" * glossary_lines),
        previous_source=["前文原文甲" * 20, "前文原文乙" * 20],
        previous_target=[{"segment_index": 7, "level": "reviewed",
                          "source": "前文原文乙" * 20,
                          "target": "前文译文乙" * 20}],
        next_source=["后文原文丙" * 20],
        current_batch=["本批段一"],
        style_rules="正式克制" * 200,
        entity_hints=[{"source_form": "Meridian Institute",
                       "preferred_target": "梅里迪安研究所"}],
        context_budget_chars=budget,
    )


def test_tight_budget_never_drops_local_continuity():
    """富画像 + 大术语表 + 长概要把预算挤满时，局部连续性别被静默丢掉。"""
    for budget in (7200, 5200, 4000):
        rendered, stats = context.render_context_packet_with_stats(
            _rich_packet(budget))
        assert stats["context_truncated"] is True, budget
        assert "梅里迪安研究所" in rendered, f"entity hints dropped at {budget}"
        assert "前文原文乙" in rendered, f"previous source dropped at {budget}"
        assert "前文译文乙" in rendered, f"previous target dropped at {budget}"
        assert "后文原文丙" in rendered, f"next source dropped at {budget}"
        # The advertised budget stays a hard bound for the context prefix.
        assert stats["context_prefix_chars"] <= stats["context_budget_chars"], budget


def test_document_static_sections_precede_per_batch_sections():
    """文档级静态段 → 本节静态段 → 每批动态段；前缀缓存与预算都依赖这个顺序。"""
    # 12,000 是生产预算的上限（`min(12000, effective_max_chars * 3)`）；这里要
    # 所有标题都在场才能断言顺序，所以用上限而不是默认的 7,200。
    rendered, _stats = context.render_context_packet_with_stats(
        _rich_packet(12000, glossary_lines=4))
    positions = [rendered.find(title) for title in
                 STATIC_TITLES + SECTION_TITLES + DYNAMIC_TITLES]
    assert all(position >= 0 for position in positions), positions
    assert positions == sorted(positions), "段顺序不是「静态 → 本节 → 每批」"
    # 术语表是每批动态段，必须排在文档级静态段之后（旧顺序把它放在第 3 段）。
    assert rendered.find("【全文概要】") < rendered.find(
        "【锁定术语与范围规则（项目人工锁定优先）】")


def test_prefix_is_stable_across_batches_of_the_same_section():
    """同一节里只有动态段不同时，动态段之前的前缀逐字节相同（#657 前缀缓存）。"""
    first = _rich_packet(7200, glossary_lines=4)
    second = dict(first)
    second["current_batch"] = ["另一批段一", "另一批段二"]
    second["previous_source_context"] = ["另一段前文"]
    second["previous_accepted_target_context"] = []
    second["locked_glossary"] = "【术语】\n- 另一个条目 -> 另一个译名"

    marker = DYNAMIC_TITLES[0]
    assert context.render_context_packet(first).split(marker)[0] == \
        context.render_context_packet(second).split(marker)[0]


def test_open_threads_and_translation_notes_are_rendered_compactly():
    """两个已落盘却从未进过 prompt 的连续性字段（#673）。"""
    # 12,000（生产上限）才放得下整段静态上下文；这条用例测的是两段新字段渲染，
    # 不是预算压力。
    packet = _rich_packet(12000, glossary_lines=4)
    rendered = context.render_context_packet(packet)
    assert "【当前单元叙事线索】" in rendered
    assert "北岸档案的来源仍未交代" in rendered
    assert "【全文翻译提示】" in rendered
    assert "脚注编号跟随原书" in rendered

    # 都是精简版：条数与字符数都有上限，不能变成吃预算的大段。
    many = dict(packet)
    many["section_digest"] = {
        "summary": "摘要", "open_threads": [f"线索 {index}" for index in range(40)],
    }
    many["document_synopsis"] = {
        "summary": "概要", "translation_notes": [f"提示 {index}" for index in range(40)],
    }
    body = context.render_context_packet(many)
    assert body.count("- 线索 ") <= context.OPEN_THREADS_LIMIT
    assert body.count("- 提示 ") <= context.TRANSLATION_NOTES_LIMIT

    # 没有这两组字段时一段都不渲染（空字符串不会变成空标题）。
    bare = context.compile_context_packet(
        document_profile={}, document_synopsis={"summary": "概要"},
        section_digest={"summary": "摘要"}, glossary_text="", previous_source=[],
        previous_target=[], next_source=[], current_batch=["段一"])
    bare_body = context.render_context_packet(bare)
    assert "【当前单元叙事线索】" not in bare_body
    assert "【全文翻译提示】" not in bare_body


def _two_batches(budget: int) -> tuple:
    """同一节的两批：唯一区别是待译句子，锁定的术语在两边都命中。"""
    glossary = ("【术语】\n- Aurelia archive -> 奥雷利亚专藏\n"
                + "- 占位条目 -> 占位译名\n" * 60)
    common = dict(
        document_profile={"domain": "历史档案", "genre": "学术专著",
                          "audience": "研究者", "register": "正式",
                          "style_constraints": "保持书面语" * 60},
        document_synopsis={"summary": "全文概要" * 600},
        section_digest={"summary": "本节摘要" * 320,
                        "translation_notes": ["术语按术语表"]},
        glossary_text=glossary,
        previous_source=["前文原文甲" * 20],
        previous_target=[{"segment_index": 3, "level": "reviewed",
                          "source": "前文原文乙", "target": "前文译文乙"}],
        next_source=["后文原文丙" * 20],
        style_rules="正式克制" * 200,
        entity_hints=[{"source_form": "Meridian Institute",
                       "preferred_target": "梅里迪安研究所"}],
        context_budget_chars=budget,
    )
    first = context.compile_context_packet(
        current_batch=["Aurelia archive opens today.",
                       "A visitor walks in.", "The guide speaks."], **common)
    second = context.compile_context_packet(
        current_batch=["A catalogue describes the Aurelia archive.",
                       "A scholar checks it.", "The archive closes."], **common)
    return first, second




def _instruction_packet(budget: int, instruction: str) -> dict:
    """The CX-97 shape: full synopsis + section summary + long neighbours.

    Long neighbours and entity hints make the continuity floors unfittable, so
    the old renderer let a floor overshoot the reserve by hundreds of chars; the
    final guard then paid for the overrun by cutting the appended instruction —
    two retranslations with opposite instructions became the same request.
    """
    packet = context.compile_context_packet(
        document_profile={"domain": "历史档案", "genre": "学术专著",
                          "audience": "研究者", "register": "正式",
                          "style_constraints": "保持书面语" * 60},
        document_synopsis={"summary": "全文概要" * 600},
        section_digest={"summary": "本节摘要" * 320,
                        "translation_notes": ["术语按术语表"]},
        glossary_text="【术语】\n- Aurelia archive -> 奥雷利亚专藏\n",
        previous_source=["前文原文" * 60] * 5,
        previous_target=[{"segment_index": index, "level": "reviewed",
                          "source": "前文原文" * 40, "target": "前文译文" * 40}
                         for index in range(3)],
        next_source=["后文原文" * 60] * 5,
        current_batch=["本批段一"],
        style_rules="正式克制" * 200,
        entity_hints=[{"source_form": f"Entity {i}", "preferred_target": f"实体 {i}"}
                      for i in range(6)],
        context_budget_chars=budget,
        instruction=instruction,
    )
    packet["tm_context"] = [{"similarity": 0.9, "source": "记忆原文" * 50,
                             "target": "记忆译文" * 50} for _ in range(3)]
    packet["distant_context"] = [{"source": "远距离原文" * 50} for _ in range(3)]
    packet["project_knowledge"] = ["知识条目" * 40 for _ in range(3)]
    return packet


def test_locked_terms_survive_a_rich_context():
    """CX-97 阻断 1：富上下文下，人工锁定的术语不能被整段挤掉。

    段序调整后术语段排在静态段之后；此前只给局部连续性留了保底，5,200 与 7,200
    两种预算下的请求都可能整段缺少术语段，模型只能猜译名。
    """
    for budget in (5200, 7200):
        for index, packet in enumerate(_two_batches(budget)):
            rendered, stats = context.render_context_packet_with_stats(packet)
            assert "奥雷利亚专藏" in rendered, \
                f"budget {budget} batch {index}: 锁定术语被丢掉"
            assert context.GLOSSARY_TITLE in rendered, \
                f"budget {budget} batch {index}: 术语段整段缺失"
            assert stats["context_prefix_chars"] <= budget


def test_opposite_instructions_stay_whole_and_distinct_under_truncation():
    """CX-97 阻断 2：预算逼到必须截断时，用户要求不能被切成同一份请求。"""
    tail = "请按下面的要求处理本段的附注与括注：" + "细节说明" * 110
    for budget in (5200, 7200):
        first, first_stats = context.render_context_packet_with_stats(
            _instruction_packet(budget, tail + "删去附注。"))
        second, second_stats = context.render_context_packet_with_stats(
            _instruction_packet(budget, tail + "保留附注。"))
        assert "删去附注。" in first, f"budget {budget}: 用户要求被截断"
        assert "保留附注。" in second, f"budget {budget}: 用户要求被截断"
        assert first != second, f"budget {budget}: 两条相反的指令变成了同一份 prompt"
        assert first_stats["context_prefix_chars"] <= budget
        assert second_stats["context_prefix_chars"] <= budget


#: CX-102：一条待译段里点名 25 个档案，每个都有已锁定的译名。
#: 名称长度按 CX 的复现取（术语块约 1,850 字符，仍低于 2,200 上限）。
ARCHIVE_NAMES = [
    "Aurelia archive of the northern coastal survey, volume 01",
    "Borealis archive of the river survey commission, volume 02",
    "Cassiopeia archive of the flood relief records, volume 03",
    "Delphinus archive of the salt marsh inventory, volume 04",
    "Eridanus archive of the harbour ledger series, volume 05",
    "Fornax archive of the lighthouse register, volume 06",
    "Grus archive of the boundary commission, volume 07",
    "Hercules archive of the quarry accounts, volume 08",
    "Indus archive of the shipping manifests, volume 09",
    "Juno archive of the coastal defence plans, volume 10",
    "Kepler archive of the astronomical plates, volume 11",
    "Lacerta archive of the vineyard census, volume 12",
    "Mensa archive of the topographic survey, volume 13",
    "Norma archive of the railway concessions, volume 14",
    "Orion archive of the customs receipts, volume 15",
    "Pavo archive of the telegraph records, volume 16",
    "Quercus archive of the forestry inventory, volume 17",
    "Reticulum archive of the tide gauge readings, volume 18",
    "Scorpius archive of the mining claims, volume 19",
    "Taurus archive of the pasture leases, volume 20",
    "Ursa archive of the reservoir plans, volume 21",
    "Virgo archive of the parish registers, volume 22",
    "Wolf archive of the estate surveys, volume 23",
    "Xenon archive of the harbour dues, volume 24",
    "Yildun archive of the coastal maps, volume 25",
]


def _locked_archives() -> list:
    from folith import models

    return [models.normalize_glossary_entry({
        "source": name,
        "target": f"档案 {index:02d} 号藏卷",
        "preferred": f"档案 {index:02d} 号藏卷",
        "status": "locked",
        "scope": "document",
    }) for index, name in enumerate(ARCHIVE_NAMES, 1)]


def _glossary_of_length(target: int) -> tuple:
    """A production glossary block of exactly ``target`` characters.

    The padding goes into the **last source name**, never into a target: a block
    that is one character too long must lose filler, not a locked translation, so
    the test can tell "the cap was applied" from "a term was dropped".
    """
    from folith import models
    from folith.terminology import glossary_block, select_glossary_for_segments

    def entries_with(pad: int):
        body = [models.normalize_glossary_entry({
            "source": name, "target": f"档案 {index:02d} 号藏卷",
            "preferred": f"档案 {index:02d} 号藏卷",
            "status": "locked", "scope": "document"})
            for index, name in enumerate(ARCHIVE_NAMES, 1)]
        body[-1] = models.normalize_glossary_entry({
            "source": ARCHIVE_NAMES[-1] + "x" * pad,
            "target": "档案 25 号藏卷", "preferred": "档案 25 号藏卷",
            "status": "locked", "scope": "document"})
        return body

    def block_for(pad: int) -> tuple:
        entries = entries_with(pad)
        segment = "The survey cites " + ", ".join(
            entry["source"] for entry in entries) + "."
        selected, _ids = select_glossary_for_segments([segment], entries, {}, {})
        return glossary_block(selected), segment, len(selected)

    base, _segment, _count = block_for(0)
    pad = target - len(base)
    assert pad >= 0, (len(base), target)
    block, segment, count = block_for(pad)
    assert len(block) == target and count == len(ARCHIVE_NAMES), (len(block), count)
    return block, segment


def _production_glossary_text(segment: str) -> tuple:
    """Run the production selection → block path for one segment."""
    from folith.terminology import glossary_block, select_glossary_for_segments

    entries = _locked_archives()
    selected, _ids = select_glossary_for_segments([segment], entries, {}, {})
    return glossary_block(selected), selected


def test_every_selected_locked_term_reaches_the_request():
    """CX-102 阻断：25 个锁定译名在富上下文里只能发 16 个。

    生产路径是「按段选术语 → 渲染术语块（上限 2,200）→ 装进上下文包」，
    批次系统提示不带术语，模型只从用户消息看到它们——少一条就少一条。
    """
    segment = "The survey cites " + ", ".join(ARCHIVE_NAMES) + "."
    glossary_text, selected = _production_glossary_text(segment)
    assert len(selected) == len(ARCHIVE_NAMES), "生产选择器应当选中全部 25 条"
    assert len(glossary_text) <= context.GLOSSARY_CHARS_LIMIT

    for budget in (5200, 7200):
        packet = _rich_packet(budget, glossary_text=glossary_text)
        rendered, stats = context.render_context_packet_with_stats(packet)
        missing = [index for index, _name in enumerate(ARCHIVE_NAMES, 1)
                   if f"档案 {index:02d} 号藏卷" not in rendered]
        assert not missing, f"budget {budget}: 缺锁定译名 {missing}"
        assert stats["context_prefix_chars"] <= budget


def test_the_batch_request_itself_carries_every_locked_term():
    """同一条，走真实批次入口：系统提示不带术语，用户消息必须带全 25 条。"""
    import json

    segment = "The survey cites " + ", ".join(ARCHIVE_NAMES) + "."
    glossary_text, selected = _production_glossary_text(segment)
    assert len(selected) == len(ARCHIVE_NAMES)

    captured = {}

    def stub(provider, key, model, system, user, temperature=0.1, **extra):
        captured["system"] = system
        captured["user"] = user
        return json.dumps([segment], ensure_ascii=False)

    for budget in (5200, 7200):
        packet = _rich_packet(budget, glossary_text=glossary_text)
        # 批次入口按包里的预算渲染：与真实管线同一条路径。
        core.translate_batch(
            [segment], [], [], "", "", "简体中文", "DeepSeek", "k", "model",
            context_packet=packet, call_llm_fn=stub)
        missing = [index for index, _name in enumerate(ARCHIVE_NAMES, 1)
                   if f"档案 {index:02d} 号藏卷" not in captured["user"]]
        assert not missing, f"budget {budget}: 请求里缺锁定译名 {missing}"
        # 术语只从用户消息进模型：系统提示里没有它们。
        assert "档案 01 号藏卷" not in captured["system"]


LOCKED_TARGETS = [f"档案 {index:02d} 号藏卷" for index in range(1, 26)]


def _boundary_packet(budget: int, glossary_text: str) -> dict:
    """Rich context with all four continuity sections present (CX-106 shape)."""
    return context.compile_context_packet(
        document_profile={"domain": "历史档案", "genre": "学术专著",
                          "audience": "研究者", "register": "正式",
                          "style_constraints": "保持书面语" * 60},
        document_synopsis={"summary": "全文概要" * 900},
        section_digest={"summary": "本节摘要" * 600,
                        "translation_notes": ["术语按术语表"]},
        glossary_text=glossary_text,
        previous_source=["前文原文" * 80] * 3,
        previous_target=[{"segment_index": index, "level": "reviewed",
                          "source": "前文原文" * 60, "target": "前文译文" * 60}
                         for index in range(3)],
        next_source=["后文原文" * 80] * 3,
        current_batch=["本批段一"],
        style_rules="正式克制" * 300,
        entity_hints=[{"source_form": f"Entity {i}", "preferred_target": f"实体 {i}"}
                      for i in range(4)],
        context_budget_chars=budget,
    )


def _rendered_glossary_body(rendered: str) -> str:
    tail = rendered.split(context.GLOSSARY_TITLE, 1)[1]
    return tail.split("\n\n【", 1)[0].lstrip("\n")


@pytest.mark.parametrize("body_chars", (2199, 2200, 2201))
def test_the_2200_char_limit_is_a_hard_boundary(body_chars):
    """CX-106：正文正好 2,200 字符时，第 25 条锁定译名不能被裁掉。

    旧的固定预留只给正文上限加了 4 个字符，而标题本身就有 22 个字符：富上下文把
    额度用满后，术语段被二次裁剪到 2,180，最后一条锁定译名只剩半行。
    """
    glossary_text, _segment = _glossary_of_length(body_chars)
    for budget in (5200, 7200):
        rendered, stats = context.render_context_packet_with_stats(
            _boundary_packet(budget, glossary_text))
        missing = [target for target in LOCKED_TARGETS if target not in rendered]
        assert not missing, f"正文 {body_chars}、预算 {budget}：缺 {missing}"
        body = _rendered_glossary_body(rendered)
        assert len(body) <= context.GLOSSARY_CHARS_LIMIT, (body_chars, len(body))
        assert stats["context_prefix_chars"] <= budget
