"""译名文字不属于目标语言的自动术语，不锁定也不注入（#1062）。"""
import json
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import document_profile, script_leak, terminology  # noqa: E402
from folith.glossary_human_edits import (  # noqa: E402
    HUMAN_GLOSSARY_ACTION_NAMES, human_modified_glossary_ids)
from folith.engine import glossary_ops  # noqa: E402

PARAS = [f"Mr Fogg and the BERT model left London, part {i}." for i in range(4)]


def _state(tmp_path, monkeypatch, target_lang):
    monkeypatch.setattr(core, "OUTPUT_DIR", Path(tempfile.mkdtemp(dir=tmp_path)))
    state = core.new_job_state("book.txt")
    state.update(target_lang=target_lang, paras=PARAS)
    core.save_job_state("job", state)
    return state


def _auto(source, target, **extra):
    return {"id": source, "source": source, "target": target, "preferred": target,
            "status": "provisional", "behavior": "translate", "scope": "document",
            "source_status": "auto", "occurrences": [0, 1, 2, 3], **extra}


def _freeze(state, *entries):
    picked = glossary_ops.auto_freeze_core_glossary("job", state, list(entries), PARAS)
    selected, _ids = terminology.select_glossary_for_segments(PARAS[:1], picked)
    return {e["source"]: e["status"] for e in picked}, terminology.glossary_block(selected)


@pytest.mark.parametrize("language, good, bad", [
    ("English", "Phileas Fogg", "斐利亚·福克"),
    ("日语", "フォッグ", "Фогг"),
    ("简体中文", "福克", "Фогг"),
    ("俄语", "Фогг", "福克"),
])
def test_only_target_script_translations_are_locked(tmp_path, monkeypatch, language, good, bad):
    state = _state(tmp_path, monkeypatch, language)
    status, block = _freeze(state, _auto("Mr Fogg", bad))
    assert status["Mr Fogg"] != "locked" and bad not in block
    state = _state(tmp_path, monkeypatch, language)
    status, block = _freeze(state, _auto("Mr Fogg", good))
    assert status["Mr Fogg"] == "locked" and good in block


def test_latin_terms_and_user_entries_are_left_alone(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch, "简体中文")
    status, block = _freeze(state, _auto("BERT", "BERT 模型"), _auto("London", "London"))
    assert status["BERT"] == "locked" and "BERT 模型" in block
    state = _state(tmp_path, monkeypatch, "English")
    manual = _auto("Mr Fogg", "福克", status="locked")
    manual.pop("source_status")
    status, block = _freeze(state, manual)
    assert status["Mr Fogg"] == "locked" and "福克" in block


def test_locked_terms_of_old_tasks_are_not_touched(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch, "English")
    status, block = _freeze(state, _auto("Mr Fogg", "福克", status="locked", origin="auto_frozen"))
    assert status["Mr Fogg"] == "locked" and "福克" in block


@pytest.mark.parametrize("language, bad", [("English", "福克"), ("简体中文", "Фогг")])
def test_extraction_marks_off_script_translations_for_confirmation(language, bad):
    def llm(*_args, **_kwargs):
        return json.dumps([{"Source": "Mr Fogg", "Target": bad}], ensure_ascii=False)

    entries, _warnings = terminology.extract_auto_terms_v2(
        PARAS, language, "p", "k", "m", call_llm=llm)
    assert [e["source_status"] for e in entries] == ["unapproved"]


def test_prompt_example_follows_the_target_language():
    chinese = terminology._extract_system_prompt("简体中文", 3)
    assert '"Target": "中文专业译名1"' in chinese
    assert terminology._extract_system_prompt("繁体中文", 3).count("中文专业译名1") == 1
    for language in ("English", "日语", "俄语"):
        prompt = terminology._extract_system_prompt(language, 3)
        assert "中文专业译名" not in prompt and f"<{language} 译名 1>" in prompt


@pytest.mark.parametrize("language, source, target", [
    ("简体中文", "beta particle", "β粒子"),
    ("简体中文", "gamma ray", "γ射线"),
    ("简体中文", "alpha helix", "α螺旋"),
    ("简体中文", "pi", "π"),
    ("简体中文", "micrometre", "µm"),
    ("简体中文", "ohm", "Ω"),
    ("简体中文", "Omega-3", "ω-3脂肪酸"),
    ("俄语", "alpha decay", "α-распад"),
    ("English", "beta particle", "β particle"),
])
def test_greek_and_unit_notation_is_not_a_foreign_language(language, source, target):
    assert not script_leak.target_off_script(source, target, language)


@pytest.mark.parametrize("target", ["福克", "Mr. 福克"])
def test_chinese_name_in_an_english_book_is_still_caught(target):
    assert script_leak.target_off_script("Mr Fogg", target, "English")


def test_imported_entry_without_a_status_column_is_not_touched(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch, "English")
    imported = _auto("Mr Fogg", "福克")
    imported.pop("source_status")
    picked = glossary_ops.auto_freeze_core_glossary("job", state, [imported], PARAS)
    assert picked[0].get("source_status") != "unapproved"


def test_auto_term_edited_by_the_user_is_not_touched(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch, "English")
    state["human_actions"] = [{
        "action": sorted(HUMAN_GLOSSARY_ACTION_NAMES)[0],
        "finding_id": "glossary:Mr Fogg", "actor": "user"}]
    assert "Mr Fogg" in human_modified_glossary_ids(state)
    status, block = _freeze(state, _auto("Mr Fogg", "福克"))
    assert status["Mr Fogg"] == "locked" and "福克" in block


def test_section_topics_stay_in_the_source_language_for_other_targets():
    neutral = document_profile._profile_system_prompt("")
    chinese = document_profile._profile_system_prompt("简体中文")
    assert chinese == neutral.replace("【文档画像】", "【文档画像】（目标语言：简体中文）")
    assert "不要译成中文" not in chinese
    for language in ("English", "日语", "俄语"):
        assert "topic 用原文语言书写" in document_profile._profile_system_prompt(language)
