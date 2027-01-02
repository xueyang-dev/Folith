"""Table-driven dialogue-punctuation regressions across quote conventions."""
from __future__ import annotations

import json

import pytest

import core
from folith.engine import quality_tuning as qt


# (name, sources, targets, target_lang, expected_actionable_indexes)
DIALOGUE_SEQUENCE_CASES = [
    # True positives: marks vanish from some spoken lines.
    ("en_partial_loss", [
        '"Hello," she said.',
        '"Goodbye," he said.',
    ], [
        "“你好，”她说。",
        "再见，他说。",
    ], "简体中文", [1]),
    ("ru_dash_partial_loss", [
        "— Привет, — сказал он.",
        "— Как дела?",
    ], [
        "“你好，”他说。",
        "你好吗？",
    ], "简体中文", [1]),
    ("classical_corner_partial_loss", [
        "「學而時習之。」",
        "「溫故而知新。」",
    ], [
        "“学习了并且按时温习。”",
        "温故而知新。",
    ], "简体中文", [1]),
    ("zh_en_partial_loss", [
        "「你好。」",
        "「再見。」",
    ], [
        '"Hello."',
        "Goodbye.",
    ], "English", [1]),
    ("guillemets_all_loss", [
        "« Bonjour. »",
        "« Au revoir. »",
    ], [
        "你好。",
        "再见。",
    ], "简体中文", [0, 1]),
    ("multi_line_inside_one_segment", [
        '"Hello," she said.\n"Goodbye," he said.',
    ], [
        "“你好，”她说。\n再见，他说。",
    ], "简体中文", [0]),

    # False positives removed: different conventions and spanning speech.
    ("en_quotes_target_curly", [
        '"Hello."',
        '"Goodbye."',
    ], [
        "“你好。”",
        "“再见。”",
    ], "简体中文", []),
    ("en_quotes_target_dash", [
        '"Hello."',
        '"Goodbye."',
    ], [
        "—你好。",
        "—再见。",
    ], "简体中文", []),
    ("ru_dash_target_quotes", [
        "— Привет!",
        "— Как дела?",
    ], [
        "“你好！”",
        "“你好吗？”",
    ], "简体中文", []),
    ("classical_corner_target_curly", [
        "「學而時習之。」",
        "「溫故而知新。」",
    ], [
        "“学习了并且按时温习。”",
        "“温故而知新。”",
    ], "简体中文", []),
    ("zh_corner_target_english_straight", [
        "「你好。」",
        "「再見。」",
    ], [
        '"Hello."',
        '"Goodbye."',
    ], "English", []),
    ("en_spanning_segments", [
        "“Hello,",
        "my friend,",
        "goodbye.”",
    ], [
        "“你好，",
        "我的朋友，",
        "再见。”",
    ], "简体中文", []),
    ("ru_guillemets_spanning_segments", [
        "« Привет,",
        "мой друг,",
        "до свидания.»",
    ], [
        "“你好，",
        "我的朋友，",
        "再见。”",
    ], "简体中文", []),
    ("classical_spanning_segments", [
        "「學而時習之，",
        "不亦說乎？」",
    ], [
        "“学习了并且按时温习，",
        "不也很快乐吗？”",
    ], "简体中文", []),
    ("zh_spanning_segments_to_english", [
        "「你好，",
        "我的朋友，",
        "再见。」",
    ], [
        '"Hello,',
        "my friend,",
        'goodbye."',
    ], "English", []),
]


@pytest.mark.parametrize(
    "name,sources,targets,target_lang,expected_indexes",
    DIALOGUE_SEQUENCE_CASES,
    ids=[case[0] for case in DIALOGUE_SEQUENCE_CASES],
)
def test_dialogue_sequence_detection(name, sources, targets, target_lang,
                                     expected_indexes):
    findings = qt.check_dialogue_quote_sequence(
        sources, targets, target_lang)
    actionable = [item["segment_index"] for item in findings
                  if item["severity"] == "actionable"
                  and item["kind"] == "quote_missing"]
    assert sorted(actionable) == sorted(expected_indexes), (name, findings)

    batch = core.check_translation_batch(sources, targets, [], target_lang)
    batch_quotes = [item for item in batch
                    if item.get("kind") == "quote_missing"]
    if expected_indexes:
        assert any(item["severity"] == "actionable" for item in batch_quotes)
        assert not any(item["severity"] == "informational"
                       and item["segment_index"] in expected_indexes
                       for item in batch_quotes)
    else:
        assert not [item for item in batch_quotes
                    if item["severity"] == "actionable"]


@pytest.mark.parametrize("source,target", [
    ("— Привет.", "你好。"),
    ("« Bonjour. »", "你好。"),
    ("„Hallo.“", "你好。"),
    ("‹Ciao›", "你好。"),
    ("‘Hello.’", "你好。"),
    ("「你好。」", "你好。"),
    ('"Hello."', "你好。"),
])
def test_quote_preservation_covers_other_dialogue_conventions(source, target):
    findings = qt.check_quote_preservation(source, target, "简体中文", 0)
    assert len(findings) == 1
    assert findings[0]["kind"] == "quote_missing"
    assert findings[0]["severity"] == "informational"


def test_isolated_quote_still_informational_but_sequence_is_repaired(tmp_path, monkeypatch):
    isolated = qt.check_quote_preservation(
        "“You must leave.”", "你必须离开。", "简体中文", 0)
    assert [item["severity"] for item in isolated] == ["informational"]

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    calls = []

    def llm(_provider, _key, _model, system, user, **_kwargs):
        if "翻译流知识抽取器" in system:
            return "[]"
        if "问题清单" in user:
            calls.append("repair")
            return json.dumps([
                "“你好，”她说。",
                "“再见，”他说。",
            ], ensure_ascii=False)
        calls.append("translate")
        return json.dumps([
            "“你好，”她说。",
            "再见，他说。",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", llm)
    state = core.new_job_state("dialogue.docx")
    state["paras"] = ['"Hello," she said.', '"Goodbye," he said.']
    state["pipeline_config"] = {"batch_strategy": "paragraph"}
    result = core.translate_stage(
        state, "dialogue-quotes", [], "DeepSeek", "k", "m", "简体中文", "",
        enable_review=False, use_tm=False, use_translation_cache=False,
    )
    assert "repair" in calls
    assert [pair["target"] for pair in result["pairs"]] == [
        "“你好，”她说。",
        "“再见，”他说。",
    ]
