"""OC-408: deterministic detection of garbled Latin fragments in Chinese targets."""
from __future__ import annotations

import pytest

import core
from folith import garble_check

LANG = "简体中文"

B2_206_SOURCE = "The distinction had, perhaps, been felt too strongly."
B2_206_TARGET = "这份荣耀，他或许感受得过于强烈了oment。"
B2_207_SOURCE = (
    "It had given him a disgust to his business and to his residence in a "
    "small market town; and, quitting them both, he had removed with his "
    "family to a house about a mile from Meryton, denominated from that "
    "period Lucas Lodge; where he could think with pleasure of his own "
    "importance, and, unshackled by business, occupy himself solely in being "
    "civil to all the world."
)
B2_207_TARGET = (
    "这使得他对自己的生意和小集镇的居所都心生厌倦；于是他两样都抛开，带着家眷迁到"
    "离麦里顿约一英里 NPs 的一处arithm宅子，从那时起，这宅子便得名卢卡斯 NIH 庄；"
    "在那里，他可以 sometimes 欣然想着自己的显要，又不受生意羁绊plement00。"
)


@pytest.fixture(autouse=True)
def _isolated_output(tmp_path, monkeypatch):
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path / "out"))


def _garble_findings(source, target, *, glossary=(), lang=LANG):
    findings = core.check_translation_batch(
        [source], [target], list(glossary), lang)
    return [item for item in findings if item.get("kind") == "garbled_output"]


def test_b2_segments_206_and_207_are_reported():
    finding_206 = garble_check.check_garbled_output(
        B2_206_SOURCE, B2_206_TARGET, LANG, 206)
    finding_207 = garble_check.check_garbled_output(
        B2_207_SOURCE, B2_207_TARGET, LANG, 207)
    assert len(finding_206) == 1 and len(finding_207) == 1
    assert finding_206[0]["segment_index"] == 206
    assert finding_207[0]["segment_index"] == 207
    assert "oment" in finding_206[0]["detected_text"]
    for token in ("arithm", "sometimes", "plement00"):
        assert token in finding_207[0]["detected_text"]

    findings = _garble_findings(B2_206_SOURCE, B2_206_TARGET)
    assert len(findings) == 1
    assert findings[0]["severity"] == "informational"
    assert findings[0]["category"] == "translation_completion"
    assert findings[0]["detected_text"] == "oment"


def test_b2_207_finding_points_to_the_paragraph():
    findings = _garble_findings(B2_207_SOURCE, B2_207_TARGET)
    assert len(findings) == 1
    finding = findings[0]
    assert finding["segment_index"] == 0
    assert finding["detected_text"] == "arithm、sometimes、plement00"
    assert finding["target_span"] in B2_207_TARGET


def test_accented_name_and_transliteration_are_not_reported():
    for source in ("Mueller wrote it.", "Muller wrote it."):
        assert _garble_findings(source, "Müller 写了这本书。") == []
    assert _garble_findings("mueller wrote it.", "müller 写了这本书。") == []


def test_coffee_house_to_cafe_is_allowed_by_loanword_whitelist():
    assert _garble_findings(
        "The coffee house was quiet.", "咖啡馆 café 很安静。") == []


def test_all_caps_source_to_accented_name_is_not_reported():
    assert _garble_findings("ELODIE sang loudly.", "Élodie 大声唱歌。") == []
    assert _garble_findings("elodie sang loudly.", "élodie 大声唱歌。") == []


def test_extended_latin_smorrebrod_is_not_split_or_reported():
    assert _garble_findings(
        "They served smorrebrod for lunch.",
        "他们午餐端上了 smørrebrød。") == []


def test_nfd_and_nfc_spellings_compare_equal():
    for source, target in (
            ("café is open.", "cafe\u0301 开门了。"),
            ("cafe\u0301 is open.", "café 开门了。"),
            ("naïve idea.", "nai\u0308ve 想法。"),
            ("nai\u0308ve idea.", "naïve 想法。")):
        assert _garble_findings(source, target) == []


def test_ligature_and_curly_apostrophe_normalize_to_source():
    assert _garble_findings("The final answer.", "这是 ﬁnal 答案。") == []
    assert _garble_findings("The final answer.", "这是 final 答案。") == []
    assert _garble_findings("Meet me at o'clock.", "在 o’clock 见。") == []
    assert _garble_findings("Meet me at o’clock.", "在 o'clock 见。") == []


def test_dialogue_quotes_containing_han_are_reported():
    for opener, closer in (
            ("“", "”"), ("「", "」"), ("『", "』"), ("‘", "’"),
            ('"', '"'), ("'", "'")):
        target = f"{opener}好的arithm，{closer}他说。"
        findings = _garble_findings("他说了句好话。", target)
        assert len(findings) == 1, target
        assert findings[0]["detected_text"] == "arithm", target


def test_wholly_foreign_quotes_are_still_masked():
    for opener, closer in (
            ("“", "”"), ("「", "」"), ("『", "』"), ("‘", "’"),
            ('"', '"'), ("'", "'")):
        target = f"他写了{opener}good morning{closer}就走了。"
        assert _garble_findings(
            "He wrote something and left.", target) == [], target


def test_parentheses_square_and_book_title_masks_keep_current_behavior():
    for target in (
            "他来了（好的arithm）。",
            "他来了[好的arithm]。",
            "他看了《好的arithm》。"):
        assert _garble_findings("他来了。", target) == [], target


def test_name_particles_next_to_capitalized_latin_are_not_reported():
    for name in (
            "Ludwig van Beethoven", "Otto von Bismarck",
            "Charles de Gaulle", "Leonardo da Vinci",
            "Johann Wolfgang von der Berg"):
        assert _garble_findings(
            "Он слушал музыку.", f"他在听 {name} 的音乐。") == [], name


def test_standalone_name_particles_are_still_reported():
    for particle in (
            "van", "von", "der", "den", "del", "della", "des", "bin", "ibn"):
        assert garble_check.foreign_fragments(
            "Он купил машину.", f"他买了一辆 {particle}。", LANG) == [particle]


def test_mixed_english_words_in_chinese_sentence_are_reported():
    findings = _garble_findings(
        "那天天气不好，他很早就回家了。",
        "他那天很早 because of the weather 回家了。")
    assert len(findings) == 1
    assert findings[0]["detected_text"] == "because、the、weather"


def test_common_loanwords_are_whitelisted_and_ordinary_words_are_not():
    whitelist = garble_check._LATIN_LOANWORD_WHITELIST
    assert 30 <= len(whitelist) <= 40
    expected = {
        "email", "app", "blog", "vlog", "wifi", "web", "logo", "emoji",
        "demo", "bug", "podcast", "café", "online", "offline", "pdf",
        "html", "npm",
    }
    assert expected <= whitelist
    target = (
        "这个 email、app、blog、vlog、wifi、web、logo、emoji、demo、bug、"
        "podcast、café、online、offline、pdf、html、npm 都可以用。")
    assert garble_check.foreign_fragments(
        "这些东西都很好用。", target, LANG) == []
    for word in ("sometimes", "because", "the"):
        assert word not in whitelist


def test_mixed_case_fragments_nps_nih_are_not_reported():
    assert garble_check.foreign_fragments(
        "他去了市场。", "他去了 NPs 和 NIH 市场。", LANG) == []


def test_reported_fragment_keeps_original_target_spelling_and_span():
    target = "他觉得这里 nai\u0308ve 很奇怪。"
    findings = _garble_findings("他觉得这里很奇怪。", target)
    assert len(findings) == 1
    assert findings[0]["detected_text"] == "nai\u0308ve"
    assert findings[0]["target_span"] == "nai\u0308ve"
    assert findings[0]["target_span"] in target


def test_foreign_quote_is_not_reported_even_when_absent_from_source():
    assert _garble_findings(
        "He greeted her warmly and left.",
        "他说“good morning”就走了，还用了（bonjour）。") == []
    assert _garble_findings(
        "She quoted the line in English.",
        "她引用了『to be or not to be』这句话。") == []


def test_formula_is_not_reported():
    assert _garble_findings(
        "The formula shows the relation between energy and mass.",
        "公式显示了能量与质量的关系：E = mc²，费用为 $x + y$ 和 \\alpha + \\beta。") == []
    assert _garble_findings(
        "The relation is known.",
        "关系式为 $e^{i\\pi}+1=0$，变量 a_i 与 b_j 相邻。") == []


def test_code_and_markup_are_not_reported():
    assert _garble_findings(
        "Use the helper to calculate the total.",
        "使用 `calculate_total_value()` 计算 value_count，例如 foo_bar、"
        "print(value) 与 v2。") == []
    assert _garble_findings(
        "The tag was left in the sentence.",
        "句子里残留了<em>强调</em>标签和&nbsp;空格。") == []


def test_proper_names_and_abbreviations_are_not_reported():
    assert _garble_findings(
        "The doctor works for the national agency.",
        "这位博士在 NASA 和 UN 工作，还提到了 Mr. Bennet。") == []
    assert _garble_findings(
        "Boulanger sold bread there.",
        "Boulanger 在那里面包店卖面包。") == []


def test_source_words_urls_units_and_preserve_glossary_are_not_reported():
    assert _garble_findings(
        "A rendezvous at the buffet cost 5 km.",
        "在 buffet 自助餐 rendezvous，距离 5 km，链接 "
        "https://example.org/foo_bar 和 foo@example.com。") == []
    glossary = [{
        "source": "这个工具", "target": "folith",
        "behavior": "preserve", "status": "locked",
    }]
    assert _garble_findings(
        "这个工具很重要。", "这个 folith 工具很重要。", glossary=glossary) == []
    assert _garble_findings(
        "这个工具很重要。", "这个 folith 工具很重要。") != []


def test_non_chinese_targets_are_not_checked():
    for lang in ("English", "Deutsch", "Français", "日本語", "한국어", "Klingon", ""):
        assert garble_check.foreign_fragments(
            "你好世界", "你好 bizarreword 世界", lang) == [], lang


def test_finding_is_report_only_not_blocking_and_not_forced_review():
    from folith import delivery, review_gate

    findings = _garble_findings(B2_206_SOURCE, B2_206_TARGET)
    assert len(findings) == 1
    finding = findings[0]
    assert finding["severity"] not in ("blocking", "actionable")
    signals = review_gate.batch_signals_from_context(
        findings=findings,
        batch_pairs=[{"source": B2_206_SOURCE, "target": B2_206_TARGET}],
        segment_ids=[0],
    )
    assert review_gate.should_run_independent_review(signals) == (
        False, "clean_deterministic")
    state = {
        "findings": findings,
        "pairs": [{"source": B2_206_SOURCE, "target": B2_206_TARGET}],
        "target_lang": LANG,
    }
    assert delivery.unresolved_blocking(state) == []
