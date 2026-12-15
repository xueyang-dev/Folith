"""Tests for #793 deterministic Chinese literary style & pollution QA checks."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import zh_literary_qa as zqa  # noqa: E402
from folith.engine import quality_tuning as qt  # noqa: E402

LITERARY_PROFILE = {"domain": "文学", "genre": "长篇小说"}
MEMOIR_PROFILE = {"domain": "自然文学", "genre": "回忆录"}
ESSAY_PROFILE = {"domain": "文学", "genre": "散文随笔"}
BIOGRAPHY_PROFILE = {"domain": "文学", "genre": "人物传记"}
ACADEMIC_PROFILE = {"domain": "计算机科学", "genre": "学术论文"}
TECHNICAL_PROFILE = {"domain": "软件工程", "genre": "技术手册"}
LEGAL_PROFILE = {"domain": "法学", "genre": "法律合同"}
BUSINESS_PROFILE = {"domain": "商业", "genre": "商业报告"}


# ---------------------------------------------------------------------------
# Rule 1: duplicate em-dash pollution
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,expected_span", [
    ("Dear Philip —", "亲爱的菲利普—— ——", "—— ——"),
    ("Wait —", "等等——  ——", "——  ——"),
    ("Pause —", "停顿———", "———"),
    ("Silence —", "沉默————", "————"),
])
def test_duplicate_em_dash_detects_pollution(src, tgt, expected_span):
    findings = zqa.check_duplicate_em_dash(src, tgt, "简体中文", 0)
    assert len(findings) == 1
    f = findings[0]
    assert f["kind"] == "duplicate_em_dash"
    assert f["severity"] == "actionable"
    assert f["category"] == "style_and_formatting"
    assert f["detector"] == "Chinese Literary QA"
    assert f["target_span"] == expected_span
    assert f["reason"]


def test_duplicate_em_dash_exempts_clean_and_source_matched():
    # Standard single Chinese double em-dash is clean.
    assert zqa.check_duplicate_em_dash("Dear Philip —", "亲爱的菲利普——", "简体中文", 0) == []
    assert zqa.check_duplicate_em_dash(
        "He paused — briefly — and left.",
        "他停顿了一下——很短暂——然后离开了。",
        "简体中文", 0,
    ) == []
    # When the source itself contains duplicate em-dashes, do not false-positive.
    assert zqa.check_duplicate_em_dash("Dear Philip — —", "亲爱的菲利普—— ——", "简体中文", 0) == []
    assert zqa.check_duplicate_em_dash("Pause ———", "停顿———", "简体中文", 0) == []
    # Non-Chinese target is never checked.
    assert zqa.check_duplicate_em_dash("Dear Philip —", "Dear Philip —— ——", "English", 0) == []


def test_duplicate_em_dash_applies_outside_literary_domain():
    # Rule 1 applies to all Chinese targets, including academic/technical docs.
    findings = core.check_translation_batch(
        ["Note —"], ["说明—— ——"], [], "简体中文",
        document_profile=ACADEMIC_PROFILE,
    )
    assert any(f.get("kind") == "duplicate_em_dash" for f in findings)


def test_duplicate_em_dash_exempts_ascii_source_runs():
    # English manuscripts use ASCII dashes: "Wait -- --" and "Wait ---".
    assert zqa.check_duplicate_em_dash(
        "Wait -- --", "等等—— ——", "简体中文", 0,
    ) == []
    assert zqa.check_duplicate_em_dash(
        "Wait ---", "等等———", "简体中文", 0,
    ) == []
    # A single source "--" is only one dash; a split target is still pollution.
    assert len(zqa.check_duplicate_em_dash(
        "Wait --", "等等—— ——", "简体中文", 0,
    )) == 1


# ---------------------------------------------------------------------------
# Rule 2: heading bilingual gloss & untranslated Latin heading
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,expected_span,expected_src_span", [
    ("Part One: War in Heaven —", "第一部分：War in Heaven（天堂之战）——",
     "War in Heaven（天堂之战）", "War in Heaven"),
    ("Tidelines —", "Tidelines（潮线）——", "Tidelines（潮线）", "Tidelines"),
    ("Chapter 3: The Storm", "第三章：The Storm (风暴)", "The Storm (风暴)", "The Storm"),
])
def test_heading_bilingual_gloss_detects_793_samples(src, tgt, expected_span, expected_src_span):
    findings = zqa.check_heading_bilingual_gloss(
        src, tgt, "简体中文", 2, document_profile=LITERARY_PROFILE,
    )
    assert len(findings) == 1
    f = findings[0]
    assert f["segment_index"] == 2
    assert f["kind"] == "heading_bilingual_gloss"
    assert f["severity"] == "actionable"
    assert f["category"] == "style_and_formatting"
    assert f["detector"] == "Chinese Literary QA"
    assert f["target_span"] == expected_span
    assert f["source_span"] == expected_src_span
    assert f["reason"]


def test_heading_bilingual_gloss_respects_section_profile_and_exemptions():
    # Explicit heading section_profile triggers even without heuristic markers.
    findings = zqa.check_heading_bilingual_gloss(
        "The shore", "The shore（海岸）", "简体中文", 0,
        section_profile={"role": "heading"},
        document_profile=LITERARY_PROFILE,
    )
    assert len(findings) == 1
    assert findings[0]["kind"] == "heading_bilingual_gloss"

    # Source already containing corresponding parenthetical gloss is allowed.
    assert zqa.check_heading_bilingual_gloss(
        "Tidelines (潮线)", "Tidelines（潮线）", "简体中文", 0,
        document_profile=LITERARY_PROFILE,
    ) == []
    assert zqa.check_heading_bilingual_gloss(
        "Tidelines (A Memoir)", "Tidelines（回忆录）", "简体中文", 0,
        document_profile=LITERARY_PROFILE,
    ) == []

    # Acronym expansion or appendix letter in headings does not false-positive.
    assert zqa.check_heading_bilingual_gloss(
        "Chapter 1: AI", "第一章：AI（人工智能）", "简体中文", 0,
        document_profile=LITERARY_PROFILE,
    ) == []
    assert zqa.check_heading_bilingual_gloss(
        "Appendix A", "附录 A（术语表）", "简体中文", 0,
        document_profile=LITERARY_PROFILE,
    ) == []

    # Clean translated heading does not fire.
    assert zqa.check_heading_bilingual_gloss(
        "Part One: War in Heaven", "第一部分：天堂之战", "简体中文", 0,
        document_profile=LITERARY_PROFILE,
    ) == []


def test_heading_bilingual_gloss_exempts_non_literary_and_preserved_headings():
    # Technical/academic headings commonly use "English（中文说明）".
    assert zqa.check_heading_bilingual_gloss(
        "Kubernetes", "Kubernetes（容器编排）", "简体中文", 0,
        document_profile=TECHNICAL_PROFILE,
    ) == []
    assert zqa.check_heading_bilingual_gloss(
        "Kubernetes", "Kubernetes（容器编排）", "简体中文", 0,
        document_profile=ACADEMIC_PROFILE,
    ) == []
    # With no reliable genre the literary heading rule stays off.
    assert zqa.check_heading_bilingual_gloss(
        "Kubernetes", "Kubernetes（容器编排）", "简体中文", 0,
    ) == []

    # A locked preserve heading is exempt even under a literary profile.
    locked = [{
        "source": "Kubernetes", "target": "Kubernetes",
        "behavior": "preserve", "status": "locked",
    }]
    assert zqa.check_heading_bilingual_gloss(
        "Kubernetes", "Kubernetes（容器编排）", "简体中文", 0,
        document_profile=LITERARY_PROFILE, glossary=locked,
    ) == []
    # The same glossary through the unified entrypoint and core batch.
    assert zqa.check_zh_literary_qa(
        "Kubernetes", "Kubernetes（容器编排）", "简体中文", 0,
        document_profile=LITERARY_PROFILE, glossary=locked,
    ) == []
    batch = core.check_translation_batch(
        ["Kubernetes"], ["Kubernetes（容器编排）"], locked, "简体中文",
        document_profile=LITERARY_PROFILE,
    )
    assert not any(f.get("kind") == "heading_bilingual_gloss" for f in batch)


def test_untranslated_heading_detects_793_sample_and_variants():
    findings = zqa.check_untranslated_heading("Easy jets", "Easy jets ——", "简体中文", 3)
    assert len(findings) == 1
    f = findings[0]
    assert f["segment_index"] == 3
    assert f["kind"] == "untranslated_heading"
    assert f["severity"] == "actionable"
    assert f["category"] == "translation_completion"
    assert f["detector"] == "Chinese Literary QA"
    assert f["source_span"] == "Easy jets"
    assert f["target_span"] == "Easy jets ——"
    assert f["reason"]

    # Chapter prefix translated, title body still untranslated English.
    prefixed = zqa.check_untranslated_heading(
        "Part One: War in Heaven", "第一部分：War in Heaven ——", "简体中文", 0,
    )
    assert len(prefixed) == 1
    assert prefixed[0]["kind"] == "untranslated_heading"


def test_untranslated_heading_exemptions():
    # Translated heading / Roman numerals / empty target.
    assert zqa.check_untranslated_heading("Chapter IV", "第四章", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("Chapter IV", "第四章 IV", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("Part I", "", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("Part I", "第一部分", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("IV", "IV ——", "简体中文", 0) == []
    assert zqa.check_untranslated_heading("2024", "2024 ——", "简体中文", 0) == []

    # URL / DOI / email.
    assert zqa.check_untranslated_heading(
        "https://example.com", "https://example.com ——", "简体中文", 0,
    ) == []
    assert zqa.check_untranslated_heading(
        "10.1234/abc.efg", "10.1234/abc.efg ——", "简体中文", 0,
    ) == []
    assert zqa.check_untranslated_heading(
        "editor@example.com", "editor@example.com ——", "简体中文", 0,
    ) == []

    # Locked preserve glossary entry matching whole source.
    locked_glossary = [{
        "source": "Easy jets", "target": "Easy jets",
        "behavior": "preserve", "status": "locked",
    }]
    assert zqa.check_untranslated_heading(
        "Easy jets", "Easy jets ——", "简体中文", 0, glossary=locked_glossary,
    ) == []
    batch_locked = core.check_translation_batch(
        ["Easy jets"], ["Easy jets ——"], locked_glossary, "简体中文",
    )
    assert not any(f.get("kind") == "untranslated_heading" for f in batch_locked)

    # Exact src == tgt is already reported by core's whole-segment copy-through
    # check; untranslated_heading must not emit a duplicate finding.
    assert zqa.check_untranslated_heading("Easy jets", "Easy jets", "简体中文", 0) == []
    batch_same = core.check_translation_batch(["Easy jets"], ["Easy jets"], [], "简体中文")
    tc_findings = [f for f in batch_same if f.get("category") == "translation_completion"]
    assert len(tc_findings) == 1
    assert tc_findings[0].get("kind") != "untranslated_heading"


def test_untranslated_heading_does_not_flag_short_body_dialogue():
    # A trailing dash is not enough: "Okay —" is body dialogue, not a heading.
    assert zqa.check_untranslated_heading(
        "Okay —", "Okay ——", "简体中文", 0,
    ) == []
    assert zqa.check_untranslated_heading(
        "Wait —", "Wait ——", "简体中文", 0,
    ) == []
    # A real short heading is still detected.
    assert len(zqa.check_untranslated_heading(
        "Easy jets", "Easy jets ——", "简体中文", 0,
    )) == 1


# ---------------------------------------------------------------------------
# Rule 3: literary extraneous English parenthetical glosses
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,expected_span,expected_src_span", [
    ("The Strip is another tideline.", "条带区（Strip）是另一种潮线",
     "（Strip）", "Strip"),
    ("A few benders —", "几间棚屋（benders）——",
     "（benders）", "benders"),
    ("(They actually called themselves ‘Vinegar Rain’...",
     "（他们竟然自称‘醋雨’（Vinegar Rain）……",
     "（Vinegar Rain）", "Vinegar Rain"),
    ("(They actually called themselves ‘Vinegar Rain’)",
     "（他们竟然自称‘醋雨’（Vinegar Rain）",
     "（Vinegar Rain）", "Vinegar Rain"),
])
def test_literary_english_gloss_detects_793_samples(src, tgt, expected_span, expected_src_span):
    findings = zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 1, document_profile=LITERARY_PROFILE,
    )
    assert len(findings) == 1
    f = findings[0]
    assert f["segment_index"] == 1
    assert f["kind"] == "literary_english_gloss"
    assert f["severity"] == "actionable"
    assert f["category"] == "style_and_formatting"
    assert f["detector"] == "Chinese Literary QA"
    assert f["target_span"] == expected_span
    assert f["source_span"] == expected_src_span
    assert f["reason"]


@pytest.mark.parametrize("profile", [
    None,
    ACADEMIC_PROFILE,
    TECHNICAL_PROFILE,
    LEGAL_PROFILE,
    BUSINESS_PROFILE,
    {"domain": "文学", "genre": "学术专著"},
])
def test_literary_english_gloss_suppressed_for_non_literary_or_missing_profile(profile):
    src = "Gradient Descent is widely used in optimization."
    tgt = "梯度下降（Gradient Descent）在优化中被广泛使用。"
    assert zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, document_profile=profile,
    ) == []


def test_literary_english_gloss_supports_section_profile_and_explicit_flag():
    src = "The Strip is another tideline."
    tgt = "条带区（Strip）是另一种潮线"

    # Explicit literary=True enables even without document_profile.
    assert len(zqa.check_literary_english_gloss(src, tgt, "简体中文", 0, literary=True)) == 1
    # A section-level fiction genre enables it; section-level academic overrides
    # document literary.  A bare "literary" style is ambiguous, so the
    # conservative default keeps the rule on (with content-level exemptions).
    assert len(zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, section_profile={"genre": "短篇小说"},
    )) == 1
    assert len(zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, section_profile={"style": "literary"},
    )) == 1
    assert zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0,
        document_profile=LITERARY_PROFILE,
        section_profile={"style": "academic"},
    ) == []
    # Memoir/essay/biography are literary but nonfiction: explanatory glosses
    # for names, works and the author's own terms are legitimate there (#849).
    for profile in (MEMOIR_PROFILE, ESSAY_PROFILE, BIOGRAPHY_PROFILE):
        assert zqa.check_literary_english_gloss(
            src, tgt, "简体中文", 0, document_profile=profile,
        ) == []
    # A generic literary domain/style has no reliable fiction genre: the rule
    # stays on conservatively, so the #793 true positive still fires.
    for profile in ({"domain": "文学"}, {"style": "literary"}):
        assert len(zqa.check_literary_english_gloss(
            src, tgt, "简体中文", 0, document_profile=profile,
        )) == 1


#: #849 review evidence: an offline replay of ``check_literary_english_gloss``
#: over a real nonfiction manuscript (memoir/essay, 3,347 segments) reported
#: these 15 parenthetical glosses, and a proofread revision kept every one of
#: them: person names, work titles, theoretical terms and the author's own
#: quoted wording are useful apparatus for nonfiction readers.  The rule must
#: stay silent here instead of sending them to automatic repair.
REAL_MANUSCRIPT_GLOSS_FALSE_POSITIVES = [
    ('I thought of my father’s story when I watched the viral video of David Dao being dragged out of a crowded United Airlines plane by a security guard.',
     '我看到戴维·陶（David Dao）被一名安保人员从拥挤的联合航空客机上拖下来的疯传视频时，想起了我父亲的这个故事。',
     '（David Dao）'),
    ('In the mid-aughts, there was even a short-lived movement called New Sincerity, where artists and writers thought that it would be a radical idea to feel.',
     '在2000年代中期，甚至有过一场短命的“新真诚”（New Sincerity）运动，艺术家和作家认为，“去感受”会是一种激进的想法。',
     '（New Sincerity）'),
    ('Like a de Chirico painting, it was an austere open space, with no trees, interrupted only by the stark sundialed shadows cast by the handball board and tetherball poles, which I avoided because the taller kids whipped the untouchable balls high into the air.',
     '它像一幅德·基里科（de Chirico）的画，是一片冷峻开阔的空地，没有树木，只有手球板和绳球杆投下的清晰如日晷的影子将其打破；我避开那块地方，因为高个子孩子会把碰不得的球高高抽到空中。',
     '（de Chirico）'),
    ('I wrote a companion poem to Coleridge’s “Kubla Khan” as a salesman’s pitch; wrote an epic narrative poem in my own invented pidgin.',
     '我把柯勒律治《忽必烈汗》（“Kubla Khan”）的伴诗写成推销员的说辞；用我自创的皮钦语写了一首史诗叙事诗。',
     '（“Kubla Khan”）'),
    ('Eventually, she ran away, riding north atop a freight train nicknamed “the Beast,” so called because untold numbers of stowaways had been maimed or killed falling off it.',
     '最终，她逃走了，坐在一列绰号“野兽”（the Beast）的货运列车顶上向北而去；它之所以得名，是因为不计其数的偷乘者从车上摔下，落得伤残或丧命。',
     '（the Beast）'),
    ('The local women at first feel out of place, overwhelmed by these cool queers whose idea of camp is avant-garde rather than old-school glamour, but then they grow to love Wildness.',
     '当地女性起初觉得自己格格不入，被这些很酷的酷儿弄得不知所措——他们心目中的坎普（camp）是先锋的，而非老派魅力——但后来她们渐渐爱上了Wildness。',
     '（camp）'),
    ('In Cruising Utopia: The Then and There of Queer Futurity, José Esteban Muñoz wrote, “We must enact new and better pleasures, other ways of being in this world. Queerness is a longing that propels us onward, beyond romances of the negative and toiling in the present.”',
     '在《巡游乌托邦：酷儿未来的此时此地》（Cruising Utopia: The Then and There of Queer Futurity）中，何塞·埃斯特班·穆尼奥斯写道：“我们必须创造新的、更好的愉悦，创造在这个世界上存在的其他方式。酷儿性是一种渴望，推动我们向前，超越对否定性的浪漫想象，也超越在当下的苦熬。”',
     '（Cruising Utopia: The Then and There of Queer Futurity）'),
    ('Art is to dream, however temporarily, of this not-yet.',
     '艺术就是去梦想这个“尚未”（not-yet），哪怕只是暂时地。',
     '（not-yet）'),
    ('In his book White Flights, the writer Jess Row says that “America’s great and possibly catastrophic failure is its failure to imagine what it means to live together.”',
     '作家杰斯·罗（Jess Row）在他的《白色航班》一书中说：“美国的一大失败，或许还是灾难性的失败，就是它未能想象共同生活意味着什么。”',
     '（Jess Row）'),
    ('As Helen and Erin were pontificating about Dasein, I thought, We have no clue what any of this means.',
     '海伦和Erin高谈阔论着此在（Dasein），我心想：我们根本不知道这些到底是什么意思。',
     '（Dasein）'),
    ('The critic, schooled in the post-structural pieties of separating text from author, has been careful to emphasize that Dictee is a rejection of autobiography, a manuscript of missives washed up on the shore for her dissection.',
     '这位批评家受过后结构主义把文本与作者分离的正统观念熏陶，一直小心翼翼地强调，《听写》（Dictee）是对自传的拒斥，是一叠被冲上岸供她解剖的书信手稿。',
     '（Dictee）'),
    ('This lack of coverage, I suspect, is because she was—as the police described her—“an Oriental Jane Doe.”',
     '我猜想，缺乏报道是因为她——如警方所描述——是“一个东方无名女尸”（Oriental Jane Doe）。',
     '（Oriental Jane Doe）'),
    ('Specificity is the hallmark of good writing except when too much detail becomes lurid, gratuitous, and turns Cha, after years of dedicated labor by her critics and curators, back into “Oriental Jane Doe.”',
     '具体性是优秀写作的标志，除非过多细节变得耸动骇人、毫无必要，并在她的批评者和策展人多年尽心竭力之后，又把Cha变回“东方无名女尸”（Oriental Jane Doe）。',
     '（Oriental Jane Doe）'),
    ('In the chapter “Melpomene/Tragedy,” Cha gives a dramatic account of the mass demonstration in April 1960 when South Koreans rose up against the authoritarian leader Syngman Rhee, who was appointed by the United States after Japan lost control over Korea.',
     '在“Melpomene/Tragedy”一章中，Cha戏剧性地叙述了1960年4月的大规模示威，当时韩国人奋起反抗独裁领导人李承晚（Syngman Rhee）；日本失去对朝鲜的控制后，美国扶植了他。',
     '（Syngman Rhee）'),
    ('At my sister’s, when we were already drunk, they proposed a drinking game and I suggested we play “Never Have I Ever.”',
     '在姐姐家，我们已经喝醉了，他们提议玩喝酒游戏，我便建议玩“我从未”（Never Have I Ever）。',
     '（Never Have I Ever）'),
]


#: Every genre/profiles bucket the #849 review used as a counterexample:
#: explicit fiction, the three nonfiction genres, ambiguous literary profiles,
#: poetry, and no profile at all.  The 15 real glosses must stay silent in all
#: of them (#849 round 2).
ALL_GLOSS_PROFILES = [
    LITERARY_PROFILE,
    MEMOIR_PROFILE,
    ESSAY_PROFILE,
    BIOGRAPHY_PROFILE,
    {"domain": "文学"},
    {"style": "literary"},
    {"domain": "文学", "genre": "诗集"},
    {"domain": "文学", "genre": ""},
    ACADEMIC_PROFILE,
    TECHNICAL_PROFILE,
    LEGAL_PROFILE,
    BUSINESS_PROFILE,
    None,
]


@pytest.mark.parametrize("src,tgt,would_be_span", REAL_MANUSCRIPT_GLOSS_FALSE_POSITIVES)
def test_literary_english_gloss_silent_on_real_nonfiction_manuscript(src, tgt, would_be_span):
    # Each example is a real gloss finding that the proofread revision kept.
    # After round 2 the content-level proper-name/term exemptions must hold in
    # *fiction* too, not just behind the nonfiction gate.
    assert would_be_span in tgt
    for profile in ALL_GLOSS_PROFILES:
        assert zqa.check_literary_english_gloss(
            src, tgt, "简体中文", 0, document_profile=profile,
        ) == []


@pytest.mark.parametrize("profile,expected", [
    (LITERARY_PROFILE, True),
    ({"domain": "文学", "genre": ""}, True),
    ({"domain": "文学", "style": "literary"}, True),
    ({"domain": "文学", "genre": "诗集"}, True),
    (MEMOIR_PROFILE, False),
    ({"domain": "文学", "genre": "novel studies"}, False),
    ({"domain": "文学", "genre": "fiction writing"}, False),
    ({"domain": "文学", "genre": "drama criticism"}, False),
    ({"domain": "文学", "genre": "novel theory"}, False),
    ({"domain": "文学", "genre": "小说理论"}, False),
    ({"domain": "文学", "genre": "小说研究"}, False),
    ({"domain": "文学", "genre": "短篇报道"}, False),
    ({"domain": "文学", "genre": "短篇新闻"}, False),
    (ACADEMIC_PROFILE, False),
    (TECHNICAL_PROFILE, False),
])
def test_english_gloss_context_table_driven(profile, expected):
    # R3 report B2 inputs: ambiguous literary profiles must not silently turn
    # the rule off; nonfiction *about* literature / reportage must.
    assert zqa.is_english_gloss_context(document_profile=profile) is expected
    src = "The Strip is another tideline."
    tgt = "条带区（Strip）是另一种潮线"
    findings = zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, document_profile=profile,
    )
    assert bool(findings) is expected


def test_style_profile_fiction_contract_covers_about_literature_genres():
    # The zh QA gate and the product's auto style switch share this contract.
    from folith import style_profile

    for genre in ("novel studies", "fiction writing", "drama criticism",
                  "novel theory", "小说理论", "小说研究", "短篇报道", "短篇新闻"):
        assert style_profile.is_fiction_profile({"genre": genre}) is False
    assert style_profile.is_fiction_profile({"genre": "长篇小说"}) is True
    assert style_profile.is_fiction_profile({"genre": "诗集"}) is True


def test_english_gloss_context_section_overrides_document():
    # Explicit section nonfiction overrides a literary document.
    assert zqa.is_english_gloss_context(
        document_profile=LITERARY_PROFILE,
        section_profile={"genre": "回忆录"},
    ) is False
    # Explicit section fiction overrides a nonfiction document.
    assert zqa.is_english_gloss_context(
        document_profile=MEMOIR_PROFILE,
        section_profile={"genre": "短篇小说"},
    ) is True
    # A non-literary section style wins over a literary document.
    assert zqa.is_english_gloss_context(
        document_profile=LITERARY_PROFILE,
        section_profile={"style": "academic"},
    ) is False


@pytest.mark.parametrize("src,tgt,span", [
    ("As Helen and Erin were pontificating about Dasein, I thought, We have no clue what any of this means.",
     "海伦和Erin高谈阔论着此在（Dasein），我心想：我们根本不知道这些到底是什么意思。",
     "（Dasein）"),
    ("The local women at first feel out of place, overwhelmed by these cool queers whose idea of camp is avant-garde rather than old-school glamour, but then they grow to love Wildness.",
     "当地女性起初觉得自己格格不入，被这些很酷的酷儿弄得不知所措——他们心目中的坎普（camp）是先锋的，而非老派魅力——但后来她们渐渐爱上了Wildness。",
     "（camp）"),
    ("Art is to dream, however temporarily, of this not-yet.",
     "艺术就是去梦想这个“尚未”（not-yet），哪怕只是暂时地。",
     "（not-yet）"),
    ("In his book White Flights, the writer Jess Row says that “America’s great and possibly catastrophic failure is its failure to imagine what it means to live together.”",
     "作家杰斯·罗（Jess Row）在他的《白色航班》一书中说：“美国的一大失败，或许还是灾难性的失败，就是它未能想象共同生活意味着什么。”",
     "（Jess Row）"),
])
def test_literary_english_gloss_fiction_exempts_foreign_terms_and_person_names(src, tgt, span):
    assert span in tgt
    assert zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, document_profile=LITERARY_PROFILE,
    ) == []


def test_literary_english_gloss_exempts_locked_preserve_term():
    locked = [{
        "source": "Dasein", "target": "此在",
        "behavior": "preserve", "status": "locked",
    }]
    src = "As Helen and Erin were pontificating about Dasein, I thought, We have no clue."
    tgt = "海伦和Erin高谈阔论着此在（Dasein），我心想：我们根本不知道这些到底是什么意思。"
    assert zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0,
        document_profile=LITERARY_PROFILE, glossary=locked,
    ) == []


def test_core_check_translation_batch_silent_on_real_nonfiction_manuscript():
    sources = [src for src, _tgt, _span in REAL_MANUSCRIPT_GLOSS_FALSE_POSITIVES]
    targets = [tgt for _src, tgt, _span in REAL_MANUSCRIPT_GLOSS_FALSE_POSITIVES]
    findings = core.check_translation_batch(
        sources, targets, [], "简体中文", document_profile=MEMOIR_PROFILE,
    )
    assert not any(
        f.get("kind") == "literary_english_gloss" for f in findings)


def test_literary_english_gloss_exempts_work_title_and_quoted_original_in_fiction():
    # A Chinese title followed by the original title in parentheses is standard
    # nonfiction/fiction apparatus, not an extraneous gloss.
    assert zqa.check_literary_english_gloss(
        "In Dictee, Cha rejects autobiography.",
        "在《听写》（Dictee）中，车拒绝自传。",
        "简体中文", 0, document_profile=LITERARY_PROFILE,
    ) == []
    # A parenthesized quotation of the original wording is a citation.
    assert zqa.check_literary_english_gloss(
        "He read “Kubla Khan” aloud.",
        "他朗读了《忽必烈汗》（“Kubla Khan”）。",
        "简体中文", 0, document_profile=LITERARY_PROFILE,
    ) == []
    # The #793 true positives remain actionable in fiction.
    assert len(zqa.check_literary_english_gloss(
        "The Strip is another tideline.",
        "条带区（Strip）是另一种潮线",
        "简体中文", 0, document_profile=LITERARY_PROFILE,
    )) == 1


@pytest.mark.parametrize("token", [
    "DNA", "AI", "GDP", "PDF", "HTTP", "UNESCO", "NASA",
    "ISO 9001", "Fig. 1", "p. 42", "et al.", "1980s", "vs.", "e.g.",
    "km/h", "m/s",
])
def test_literary_english_gloss_exempts_acronyms_codes_citations_and_decades(token):
    src = f"She mentioned {token} in her journal."
    tgt = f"她在日记中提到了相关内容（{token}）。"
    assert zqa.check_literary_english_gloss(
        src, tgt, "简体中文", 0, document_profile=LITERARY_PROFILE,
    ) == []


def test_literary_english_gloss_exempts_source_parenthetical():
    assert zqa.check_literary_english_gloss(
        "The coastal marsh (Strip) is another tideline.",
        "沿海沼泽（Strip）是另一种潮线。",
        "简体中文", 0, document_profile=LITERARY_PROFILE,
    ) == []
    assert zqa.check_literary_english_gloss(
        "They built shelters (called benders) near the shore.",
        "他们在岸边搭起棚屋（benders）。",
        "简体中文", 0, document_profile=LITERARY_PROFILE,
    ) == []


# ---------------------------------------------------------------------------
# Rule 4: outer curly single quotes in Chinese targets
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,expected_span", [
    ("They called it ‘Vinegar Rain’.", "他们称它为‘醋雨’。", "‘醋雨’"),
    ("They walked through ‘the Old Town’.", "他们穿过‘the Old Town’。", "‘the Old Town’"),
    ("(They actually called themselves ‘Vinegar Rain’...",
     "（他们竟然自称‘醋雨’（Vinegar Rain）……", "‘醋雨’"),
    ("He muttered ‘it’s fine’.", "他嘟囔着‘it’s fine’。", "‘it’s fine’"),
])
def test_zh_curly_single_quote_detects_outer_single_quotes(src, tgt, expected_span):
    findings = zqa.check_zh_curly_single_quote(src, tgt, "简体中文", 0)
    assert len(findings) == 1
    f = findings[0]
    assert f["kind"] == "zh_curly_single_quote"
    assert f["severity"] == "actionable"
    assert f["category"] == "style_and_formatting"
    assert f["detector"] == "Chinese Literary QA"
    assert f["target_span"] == expected_span
    assert f["reason"]


def test_zh_curly_single_quote_exemptions():
    # Nested single quotes inside Chinese double quotes are standard and valid.
    assert zqa.check_zh_curly_single_quote(
        '“He said ‘yes’.”', "“他说‘好’。”", "简体中文", 0,
    ) == []
    assert zqa.check_zh_curly_single_quote(
        '“She called it ‘Vinegar Rain’ and laughed.”',
        "“她称之为‘醋雨’，然后笑了起来。”",
        "简体中文", 0,
    ) == []

    # English apostrophes / possessives (U+2019 without opening U+2018) are clean.
    assert zqa.check_zh_curly_single_quote(
        "Don’t say it’s O’Brien’s or the students’ fault.",
        "别说 don’t、it’s、O’Brien 或 students’ 有问题。",
        "简体中文", 0,
    ) == []

    # Traditional Chinese corner brackets: nested is clean, outer curly single quote is flagged.
    assert zqa.check_zh_curly_single_quote(
        "「He said ‘yes’.」", "「他說『好』。」", "繁体中文", 0,
    ) == []
    assert zqa.check_zh_curly_single_quote(
        "「He said ‘yes’.」", "「他說‘好’。」", "繁体中文", 0,
    ) == []
    trad_outer = zqa.check_zh_curly_single_quote(
        "They called it ‘Vinegar Rain’.", "他們自稱‘醋雨’。", "繁体中文", 0,
    )
    assert len(trad_outer) == 1
    assert trad_outer[0]["kind"] == "zh_curly_single_quote"

    # Non-Chinese targets (e.g. British English using ‘...’) must never trigger.
    assert zqa.check_zh_curly_single_quote(
        "He said ‘the Old Town’.", "He said ‘the Old Town’.", "English", 0,
    ) == []
    assert zqa.check_zh_curly_single_quote(
        "He said ‘the Old Town’.", "He said ‘the Old Town’.", "en-GB", 0,
    ) == []


def test_zh_curly_single_quote_flags_only_outer_when_mixed_with_nested():
    tgt = "“他说‘好’。”后来他们自称‘醋雨’。"
    findings = zqa.check_zh_curly_single_quote("...", tgt, "简体中文", 0)
    assert [f["target_span"] for f in findings] == ["‘醋雨’"]


def test_zh_curly_single_quote_ignores_lone_nested_inside_ascii_double_quotes():
    # ASCII straight double quotes are a valid outer level (#849 B3c).
    assert zqa.check_zh_curly_single_quote(
        'He said "‘yes’".', '他说"‘好’"。', "简体中文", 0,
    ) == []
    # Only the genuinely outer pair is reported when mixed with a nested one.
    mixed = '他说"‘好’"。后来他们自称‘醋雨’。'
    assert [f["target_span"] for f in zqa.check_zh_curly_single_quote(
        "...", mixed, "简体中文", 0,
    )] == ["‘醋雨’"]


# ---------------------------------------------------------------------------
# Integration: quality_tuning.check_quality_rules & core.check_translation_batch
# ---------------------------------------------------------------------------

def test_quality_tuning_check_quality_rules_orchestrates_existing_and_new_rules():
    # Quote preservation still runs via check_quality_rules.
    quote_findings = qt.check_quality_rules(
        "“You must leave.”", "你必须离开。", "简体中文", 0,
    )
    assert any(f.get("kind") == "quote_missing" for f in quote_findings)

    # Partial copy-through still runs via check_quality_rules.
    leak_findings = qt.check_quality_rules(
        "She walked into the room and realized that nobody was waiting for her there.",
        "她走进房间，and realized that nobody was waiting for her there。",
        "简体中文", 0,
    )
    assert any(f.get("kind") == "partial_copy_through" for f in leak_findings)

    # Chinese literary QA runs when document_profile is literary.
    lit_findings = qt.check_quality_rules(
        "The Strip is another tideline.",
        "条带区（Strip）是另一种潮线",
        "简体中文", 0,
        document_profile=LITERARY_PROFILE,
    )
    assert any(f.get("kind") == "literary_english_gloss" for f in lit_findings)


def test_core_check_translation_batch_end_to_end_793_samples():
    sources = [
        "Part One: War in Heaven —",
        "Tidelines —",
        "Easy jets",
        "Dear Philip —",
        "The Strip is another tideline.",
        "A few benders —",
        "(They actually called themselves ‘Vinegar Rain’...",
        "They wandered through ‘the Old Town’.",
    ]
    targets = [
        "第一部分：War in Heaven（天堂之战）——",
        "Tidelines（潮线）——",
        "Easy jets ——",
        "亲爱的菲利普—— ——",
        "条带区（Strip）是另一种潮线",
        "几间棚屋（benders）——",
        "（他们竟然自称‘醋雨’（Vinegar Rain）……",
        "他们穿过‘the Old Town’。",
    ]

    findings = core.check_translation_batch(
        sources, targets, [], "简体中文", document_profile=LITERARY_PROFILE,
    )
    by_seg = {}
    for item in findings:
        if item.get("detector") == "Chinese Literary QA":
            by_seg.setdefault(item["segment_index"], []).append(item)

    assert [f["kind"] for f in by_seg[0]] == ["heading_bilingual_gloss"]
    assert [f["kind"] for f in by_seg[1]] == ["heading_bilingual_gloss"]
    assert [f["kind"] for f in by_seg[2]] == ["untranslated_heading"]
    assert [f["kind"] for f in by_seg[3]] == ["duplicate_em_dash"]
    assert [f["kind"] for f in by_seg[4]] == ["literary_english_gloss"]
    assert [f["kind"] for f in by_seg[5]] == ["literary_english_gloss"]
    assert {f["kind"] for f in by_seg[6]} == {"literary_english_gloss", "zh_curly_single_quote"}
    assert [f["kind"] for f in by_seg[7]] == ["zh_curly_single_quote"]


def test_core_check_translation_batch_academic_and_default_backward_compat():
    src = ["Gradient Descent is a first-order iterative optimization algorithm."]
    tgt = ["梯度下降（Gradient Descent）是一种一阶迭代优化算法。"]

    # Default call without document_profile stays backward-compatible and quiet on glosses.
    default_findings = core.check_translation_batch(src, tgt, [], "简体中文")
    assert not any(f.get("kind") == "literary_english_gloss" for f in default_findings)

    # Academic document_profile also suppresses literary_english_gloss.
    academic_findings = core.check_translation_batch(
        src, tgt, [], "简体中文", document_profile=ACADEMIC_PROFILE,
    )
    assert not any(f.get("kind") == "literary_english_gloss" for f in academic_findings)


def test_translate_stage_forwards_document_profile_to_deterministic_qa(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    seen_profiles = []
    real_check = core.check_translation_batch

    def _spy(*args, **kwargs):
        seen_profiles.append(kwargs.get("document_profile"))
        return real_check(*args, **kwargs)

    def _fake_llm(provider, api_key, model, system_prompt, user_prompt, **kwargs):
        if "问题清单" in (user_prompt or ""):
            return json.dumps(["条带区是另一种潮线。"], ensure_ascii=False)
        if "专业翻译人员" in (system_prompt or ""):
            return json.dumps(["条带区（Strip）是另一种潮线"], ensure_ascii=False)
        return "[]"

    monkeypatch.setattr(core, "check_translation_batch", _spy)
    monkeypatch.setattr(core, "call_llm", _fake_llm)

    state = core.new_job_state("novel.txt")
    state["paras"] = ["The Strip is another tideline."]
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["document_profile"] = dict(LITERARY_PROFILE)
    state["style_rules"] = ""

    core.translate_stage(
        state, "job-793-lit", [], "Benchmark", "key", "model",
        "简体中文", "", enable_review=False, use_tm=False,
        document_profile=dict(LITERARY_PROFILE),
        batch_size=1, max_batch_chars=10000, translation_concurrency=1,
    )
    assert seen_profiles
    assert all(p == LITERARY_PROFILE for p in seen_profiles)
    # #857: the repair drops "Strip", so it stays pending review and the
    # literary_english_gloss finding remains visible.
    assert state["pairs"][0]["target"] == "条带区（Strip）是另一种潮线"
    assert state["repair_overlays"][0]["status"] == "needs_review"
    assert any(f.get("kind") == "literary_english_gloss"
               for f in state["findings"])


def test_check_translation_batch_document_profile_is_keyword_only_and_last():
    import inspect

    sig = inspect.signature(core.check_translation_batch)
    params = list(sig.parameters.values())
    assert params[-1].name == "document_profile"
    assert params[-1].kind is inspect.Parameter.KEYWORD_ONLY
    source_links = sig.parameters["source_links"]
    assert source_links.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD

    # The old sixth positional argument still means source_links; it must not
    # silently become document_profile (R3 compatibility gap).
    findings = core.check_translation_batch(
        ["The Strip is another tideline."],
        ["条带区（Strip）是另一种潮线"],
        [], "简体中文", None, None,
        document_profile=LITERARY_PROFILE,
    )
    assert any(f.get("kind") == "literary_english_gloss" for f in findings)


def test_validate_translation_pairs_forwards_document_profile():
    from folith.engine import delivery_state

    report = delivery_state.validate_translation_pairs(
        [{
            "source": "The Strip is another tideline.",
            "target": "条带区（Strip）是另一种潮线",
        }],
        [], "简体中文", document_profile=LITERARY_PROFILE,
    )
    assert any(
        f.get("kind") == "literary_english_gloss"
        for f in report.get("qa_findings") or []
    )
