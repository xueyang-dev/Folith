"""Column role suggestion, mapping validation, and visible length check tests (#1098)."""
from __future__ import annotations

import copy

import pytest

from folith.tabular import Entry, mapping


@pytest.mark.parametrize(
    ("case_name", "headers", "rows", "expected_roles"),
    [
        (
            "english_standard",
            ["ID", "Source", "Target", "Comment", "Max Length", "Context", "Status"],
            [["k1", "Start", "开始", "Main menu button", "12", "TitleScreen", "open"]],
            ["id", "source", "target", "comment", "max_length", "context", "ignore"],
        ),
        (
            "chinese_standard",
            ["编号", "原文", "译文", "备注", "字数上限", "场景", "状态"],
            [["001", "Play", "开始游戏", "主界面", "10", "大厅", "待审"]],
            ["id", "source", "target", "comment", "max_length", "context", "ignore"],
        ),
        (
            "japanese_standard",
            ["キー", "原文", "訳文", "コメント", "最大文字数", "話者", "ステータス"],
            [["btn_ok", "OK", "決定", "ボタン", "8", "ナレーター", "確認済"]],
            ["id", "source", "target", "comment", "max_length", "context", "ignore"],
        ),
        (
            "german_standard",
            ["Schlüssel", "Quelltext", "Übersetzung", "Kommentar", "Zeichenlimit", "Kontext", "Status"],
            [["m1", "Save", "Speichern", "Menü", "20", "Dialog", "offen"]],
            ["id", "source", "target", "comment", "max_length", "context", "ignore"],
        ),
        (
            "french_standard",
            ["Clé", "Texte source", "Traduction", "Commentaire", "Limite de caractères", "Contexte", "Statut"],
            [["m1", "Cancel", "Annuler", "Bouton", "15", "Écran", "brouillon"]],
            ["id", "source", "target", "comment", "max_length", "context", "ignore"],
        ),
        (
            "spanish_standard",
            ["Clave", "Texto origen", "Traducción", "Comentario", "Longitud máxima", "Contexto", "Estado"],
            [["m1", "Exit", "Salir", "Botón", "12", "Pantalla", "nuevo"]],
            ["id", "source", "target", "comment", "max_length", "context", "ignore"],
        ),
        (
            "game_localization_english",
            ["String_ID", "Original Text", "Localized Text", "Translator Note", "Char_Limit", "Speaker", "DNT"],
            [["dlg_01", "Watch out!", "", "Shouting", "30", "Hero", "false"]],
            ["id", "source", "target", "comment", "max_length", "context", "ignore"],
        ),
        (
            "explicit_source_plus_lang_target",
            ["Key", "Source", "zh-CN", "Notes"],
            [["k1", "Settings", "设置", "Top bar"]],
            ["id", "source", "target", "comment"],
        ),
        (
            "untranslated_lang_pair_en_to_zh",
            ["key", "en-US", "zh-CN", "memo"],
            [["k1", "Hello", "", "Greeting"], ["k2", "Bye", "", "Farewell"]],
            ["id", "source", "target", "comment"],
        ),
        (
            "ambiguous_both_filled_lang_pair",
            ["key", "en", "ja"],
            [["k1", "Hello", "こんにちは"], ["k2", "Bye", "さようなら"]],
            ["id", "undecided", "undecided"],
        ),
        (
            "no_header_row_never_guesses",
            None,
            [["k1", "Hello", "", ""], ["k2", "World", "", ""]],
            ["undecided", "undecided", "ignore", "ignore"],
        ),
        (
            "duplicate_column_headers_marked_undecided",
            ["ID", "Source", "Source", "Target"],
            [["k1", "Hello", "Hello alt", "你好"]],
            ["id", "undecided", "undecided", "target"],
        ),
        (
            "all_empty_columns_vs_empty_target_column",
            ["ID", "Source", "Target", "", "Scratchpad"],
            [["k1", "Hello", "", "", ""], ["k2", "World", "", "", ""]],
            ["id", "source", "target", "ignore", "ignore"],
        ),
        (
            "conflicting_distinct_source_headers_marked_undecided",
            ["Key", "Source", "Original", "Translation"],
            [["k1", "Hi", "Hi old", "你好"]],
            ["id", "undecided", "undecided", "target"],
        ),
        (
            "non_numeric_max_length_column_marked_undecided",
            ["ID", "Source", "Target", "Max Length"],
            [["k1", "Hello", "你好", "unlimited"]],
            ["id", "source", "target", "undecided"],
        ),
    ],
)
def test_suggest_15_real_world_header_patterns(case_name, headers, rows, expected_roles):
    result = mapping.suggest(headers, rows)
    assert [item["role"] for item in result] == expected_roles, f"{case_name}: {result}"
    for idx, item in enumerate(result):
        assert item["index"] == idx
        assert item["role"] in mapping.ROLES
        assert isinstance(item["reason"], str) and item["reason"].isascii() and item["reason"]


def test_suggest_reason_codes_for_special_cases():
    no_hdr = mapping.suggest([], [["a", "b", ""]])
    assert no_hdr[0]["reason"] == "missing_header"
    assert no_hdr[2]["reason"] == "empty_column"

    dup = mapping.suggest(["Key", "Target", "Target"], [["k", "a", "b"]])
    assert dup[1]["reason"] == "duplicate_header" and dup[2]["reason"] == "duplicate_header"

    ambig_lang = mapping.suggest(["en", "fr"], [["Hi", "Salut"]])
    assert ambig_lang[0]["reason"] == "ambiguous_language_direction"
    assert ambig_lang[1]["reason"] == "ambiguous_language_direction"

    unrec = mapping.suggest(["ID", "Source", "MysteryCol"], [["1", "Hi", "Data"]])
    assert unrec[2]["role"] == "undecided" and unrec[2]["reason"] == "unrecognized_header"


def test_validate_mapping_rules():
    # Valid mappings (dict col->role, list from suggest(), and dict role->col)
    assert mapping.validate({0: "id", 1: "source", 2: "target", 3: "comment"})["ok"] is True
    sug = mapping.suggest(["编号", "原文", "译文", "备注"], [["1", "Hi", "你好", ""]])
    assert mapping.validate(sug)["ok"] is True
    assert mapping.validate({"id": 0, "source": 1, "target": 2})["ok"] is True

    # Missing source column
    res_no_src = mapping.validate({0: "id", 1: "target"})
    assert res_no_src["ok"] is False
    assert any(e["code"] == "missing_source_column" for e in res_no_src["errors"])

    # Multiple source columns
    res_multi_src = mapping.validate({0: "source", 1: "source", 2: "target"})
    assert res_multi_src["ok"] is False
    assert any(e["code"] == "multiple_source_columns" for e in res_multi_src["errors"])

    # Target equals source
    res_same = mapping.validate({"source": 1, "target": 1})
    assert res_same["ok"] is False
    codes = {e["code"] for e in res_same["errors"]}
    assert "target_equals_source" in codes
    assert "duplicate_column_role" in codes

    # Same column assigned two different roles (sequence form)
    res_dup_col = mapping.validate([
        {"index": 0, "role": "source"},
        {"index": 1, "role": "target"},
        {"index": 1, "role": "comment"},
    ])
    assert res_dup_col["ok"] is False
    assert any(e["code"] == "duplicate_column_role" and e["column"] == 1 for e in res_dup_col["errors"])

    # Unknown role & invalid column index
    res_bad = mapping.validate({0: "source", -1: "target", 2: "bogus"})
    assert res_bad["ok"] is False
    bad_codes = {e["code"] for e in res_bad["errors"]}
    assert "invalid_column_index" in bad_codes
    assert "unknown_role" in bad_codes


def test_grapheme_length_chinese_arabic_combining_and_emoji():
    # Chinese
    assert mapping.grapheme_len("你好世界") == 4

    # Latin decomposed combining mark: "café" with e + U+0301 = 4 perceived chars, not 5
    decomposed = "cafe\u0301"
    assert len(decomposed) == 5
    assert mapping.grapheme_len(decomposed) == 4

    # Arabic with combining harakat diacritics: مَرْحَبًا = 5 base letters (9 code points)
    arabic_diacritics = "م\u064eر\u0652ح\u064eب\u064bا"
    assert len(arabic_diacritics) == 9
    assert mapping.grapheme_len(arabic_diacritics) == 5

    # Emoji with Fitzpatrick skin-tone modifier: 👍🏽 = 1 perceived char (2 code points)
    thumbs_skin = "\U0001F44D\U0001F3FD"
    assert len(thumbs_skin) == 2
    assert mapping.grapheme_len(thumbs_skin) == 1

    # Emoji with variation selector: ❤️ = 1 perceived char
    heart = "\u2764\uFE0F"
    assert len(heart) == 2
    assert mapping.grapheme_len(heart) == 1

    # ZWJ family emoji: 👨‍👩‍👧‍👦 = 1 perceived char (7 code points)
    family = "\U0001F468\u200D\U0001F469\u200D\U0001F467\u200D\U0001F466"
    assert len(family) == 7
    assert mapping.grapheme_len(family) == 1

    # ZWJ + skin-tone profession emoji: 👩🏽‍💻 = 1 perceived char (4 code points)
    dev_emoji = "\U0001F469\U0001F3FD\u200D\U0001F4BB"
    assert len(dev_emoji) == 4
    assert mapping.grapheme_len(dev_emoji) == 1

    # Regional-indicator flag pairs: 🇯🇵🇺🇸 = 2 perceived chars (4 code points)
    flags = "\U0001F1EF\U0001F1F5\U0001F1FA\U0001F1F8"
    assert len(flags) == 4
    assert mapping.grapheme_len(flags) == 2


def test_length_issues_excludes_variables_and_tags_and_is_read_only():
    family = "\U0001F468\u200D\U0001F469\u200D\U0001F467\u200D\U0001F466"
    thumbs = "\U0001F44D\U0001F3FD"
    arabic = "م\u064eر\u0652ح\u064eب\u064bا"  # 5 graphemes

    entries = [
        # Visible text after stripping {name} and <color=#fff>...</color>: "你好！" = 3 chars (<= 5 -> OK)
        Entry(entry_id="zh_var", start=0, end=0, source="Hi {name}!", target="<color=#fff>你好</color>{name}！"),
        # Visible text after stripping %1$s: "欢迎来到新世界！" = 8 chars (> 5 -> EXCEEDS by 3)
        Entry(entry_id="zh_over", start=0, end=0, source="Welcome %1$s", target="欢迎来到新世界！%1$s"),
        # Arabic 5 graphemes (<= 5 -> OK, even though len() == 9!)
        Entry(entry_id="ar_ok", start=0, end=0, source="Hello", target=arabic),
        # Emoji + text: "Hi " (3) + family (1) + thumbs (1) = 5 graphemes (<= 5 -> OK, even though len() == 12!)
        Entry(entry_id="emoji_ok", start=0, end=0, source="Team", target=f"Hi {family}{thumbs}"),
        # Emoji + text exceeding limit: "Hi " (3) + family (1) + thumbs (1) + "!" (1) = 6 (> 5 -> EXCEEDS by 1)
        Entry(entry_id="emoji_over", start=0, end=0, source="Team!", target=f"Hi {family}{thumbs}!"),
    ]
    before = copy.deepcopy(entries)

    issues = mapping.length_issues(entries, 5, fmt="csv")
    # Strictly read-only
    assert entries == before

    by_id = {it["entry_id"]: it for it in issues}
    assert set(by_id.keys()) == {"zh_over", "emoji_over"}
    assert by_id["zh_over"] == {
        "code": "exceeds_max_length",
        "entry_id": "zh_over",
        "length": 8,
        "limit": 5,
        "excess": 3,
    }
    assert by_id["emoji_over"] == {
        "code": "exceeds_max_length",
        "entry_id": "emoji_over",
        "length": 6,
        "limit": 5,
        "excess": 1,
    }

    # Per-entry limits dict + Ren'Py format stripping {b}[hero]{/b}
    rpy_entries = [
        {"entry_id": "r1", "target": "{b}[hero]{/b}出发"},   # visible: "出发" = 2 <= 2 -> OK
        {"entry_id": "r2", "target": "{b}[hero]{/b}出发吧"},  # visible: "出发吧" = 3 > 2 -> EXCEEDS
    ]
    rpy_issues = mapping.length_issues(rpy_entries, {"r1": 2, "r2": 2}, fmt="rpy")
    assert rpy_issues == [
        {
            "code": "exceeds_max_length",
            "entry_id": "r2",
            "length": 3,
            "limit": 2,
            "excess": 1,
        }
    ]
