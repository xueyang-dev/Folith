"""CLI source-language detection, --source/--style, and literary style rules."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for entry in (str(ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import core  # noqa: E402
from folith import source_languages, style_profile  # noqa: E402
from folith.application import cli_run, commands, inspection  # noqa: E402
from folith.application.settings import (  # noqa: E402
    DEFAULT_STYLE_RULES, SettingsSources,
)
from folith.engine import quality_tuning  # noqa: E402
from offline_provider import OfflineProvider  # noqa: E402

ENGLISH = (
    "He went to the store and bought a book. It was a good day for a walk "
    "in the park with his family."
)
FRENCH = (
    "Il était une fois un homme qui vivait dans une petite maison avec sa "
    "famille. Chaque matin, il allait au marché."
)
LITERARY_BASE = style_profile.profile_to_rules({"selected": "literary"})
BLOCK = style_profile.LITERARY_ZH_BLOCK
RULES = style_profile.LITERARY_ZH_RULES


def _write_provider(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "OpenAI", "model": "gpt-5", "api_key": "sk-test",
        "base_url": "http://127.0.0.1:9/v1",
    }), encoding="utf-8")


def _run_pipeline(tmp_path, monkeypatch, text, *, style_rules=DEFAULT_STYLE_RULES,
                  source_lang=None, target_lang="简体中文",
                  profile=None):
    captured = []
    offline = OfflineProvider()

    def llm(provider, api_key, model, system_prompt, user_prompt, *args, **kwargs):
        if "专业翻译人员" in (system_prompt or ""):
            captured.append((system_prompt or "", user_prompt or ""))
        return offline(provider, api_key, model, system_prompt, user_prompt,
                       *args, **kwargs)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", llm)
    monkeypatch.setattr(core, "_project_memory_injection",
                        lambda state, target_lang=None: ([], "", {}))
    if profile is not None:
        from folith import document_profile
        monkeypatch.setattr(document_profile, "profile_document",
                            lambda *args, **kwargs: (profile, []))
    job = "cli-style-pipeline"
    state = core.new_job_state("story.md")
    state["target_lang"] = target_lang
    if source_lang is not None:
        state["source_lang"] = source_lang
    core.save_source(job, (text + "\n").encode("utf-8"))
    core.save_job_state(job, state)
    core.run_job_pipeline(
        job, "story.md", core.load_source(job), provider="DeepSeek",
        api_key="k", model="m", target_lang=target_lang, auto_term=False,
        enable_report=False, translation_theory="", user_glossary=[],
        style_rules=style_rules, enable_review=False, enable_annotate=False,
        use_tm=False, enable_understanding=profile is not None,
        enable_source_cleanup=False, delivery_config={"deliver_report": False})
    assert captured, "pipeline did not capture a translation request"
    return core.load_job_state(job), "\n".join(captured[0])


def test_source_language_catalogue_detects_scripts_and_latin_languages():
    assert source_languages.detect(ENGLISH) == "English"
    assert source_languages.detect(FRENCH) == "Français"
    assert source_languages.detect("彼は店に行って本を買いました。") == "日本語"
    assert source_languages.detect("他去了商店，给家人买了一本书。") == "简体中文"
    assert source_languages.detect("Он пошёл в магазин и купил книгу.") == "Русский"
    assert source_languages.detect("") == ""


def test_english_literary_cli_defaults_include_base_and_five_rules(tmp_path, monkeypatch):
    saved, prompt = _run_pipeline(
        tmp_path, monkeypatch, ENGLISH, source_lang=None,
        profile={"domain": "文学", "genre": "回忆录"})
    assert saved["source_lang"] == "English"
    assert saved["source_lang_source"] == "detected"
    assert inspection._effective_settings(saved)["source_lang"] == {
        "value": "English", "source": "detected"}
    assert all(rule in prompt for rule in RULES)
    assert style_profile.STYLE_PROFILES["literary"]["rules"][0] in prompt
    assert BLOCK in prompt
    assert BLOCK in saved["style_rules"]


def test_non_english_or_non_simplified_direction_keeps_existing_output(
        tmp_path, monkeypatch):
    saved, prompt = _run_pipeline(
        tmp_path, monkeypatch, FRENCH, source_lang=None,
        profile={"domain": "文学", "genre": "长篇小说"})
    assert saved["source_lang"] == "Français"
    assert saved["source_lang_source"] == "detected"
    assert saved["style_rules"] == LITERARY_BASE
    assert BLOCK not in prompt and all(rule not in prompt for rule in RULES)
    assert LITERARY_BASE in prompt
    old_prompt = quality_tuning.build_translator_system(
        "", LITERARY_BASE, "简体中文", source_text=FRENCH)
    assert all(rule not in old_prompt for rule in RULES)


@pytest.mark.parametrize("kwargs,expected_source,expected_style,expected", [
    ({}, "English", "", DEFAULT_STYLE_RULES),
    ({"style": "literary", "source_lang": "French"}, "Français", "literary",
     style_profile.profile_to_rules({"selected": "literary"})),
    ({"style": "literary", "source_lang": "English"}, "English", "literary",
     style_profile.profile_to_rules(
         {"selected": "literary"}, target_lang="简体中文",
         source_lang="English")),
])
def test_cli_run_plan_exposes_source_style_and_default_rules(
        tmp_path, monkeypatch, kwargs, expected_source, expected_style, expected):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = tmp_path / "book.txt"
    book.write_text(ENGLISH + "\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    result = cli_run.run_job(
        str(book), data_dir, target_lang="简体中文", dry_run=True, **kwargs)
    plan = result["plan"]
    assert plan["source_lang"] == expected_source
    assert plan["effective_config"]["style_rules"] == expected
    assert plan["style"] == expected_style


def test_cli_run_rejects_unknown_source_and_style(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = tmp_path / "book.txt"
    book.write_text(ENGLISH + "\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    with pytest.raises(cli_run.CliCommandError) as bad_source:
        cli_run.run_job(str(book), data_dir, source_lang="Klingon", dry_run=True)
    assert bad_source.value.code == "invalid_arguments"
    with pytest.raises(cli_run.CliCommandError) as bad_style:
        cli_run.run_job(str(book), data_dir, style="unknown", dry_run=True)
    assert bad_style.value.code == "invalid_arguments"


class _StopStart(Exception):
    pass


def test_cli_run_defaults_style_and_persists_source_language(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = tmp_path / "book.txt"
    book.write_text(ENGLISH + "\n", encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    captured = {}

    def fake_start(job_id, values, **kwargs):
        captured["values"] = values
        captured["state"] = core.load_job_state(job_id)
        raise _StopStart()

    monkeypatch.setattr(cli_run, "start_job", fake_start)
    with pytest.raises(_StopStart):
        cli_run.run_job(str(book), data_dir, target_lang="简体中文")
    assert captured["values"].explicit["style_rules"] == DEFAULT_STYLE_RULES
    assert captured["state"]["style_rules"] == DEFAULT_STYLE_RULES
    assert not captured["state"].get("source_lang")

    captured.clear()
    book2 = tmp_path / "book2.txt"
    book2.write_text(ENGLISH + " He smiled.\n", encoding="utf-8")
    with pytest.raises(_StopStart):
        cli_run.run_job(str(book2), data_dir, target_lang="简体中文",
                        source_lang="French", style="literary")
    assert captured["values"].explicit["source_lang"] == "Français"
    assert captured["state"]["source_lang"] == "Français"
    assert captured["state"]["source_lang_source"] == "explicit"
    assert captured["state"]["style_rules"] == LITERARY_BASE


def test_import_document_records_explicit_source_and_show_displays_it(
        tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    imported = commands.import_document(
        "story.txt", (ENGLISH + "\n").encode("utf-8"),
        SettingsSources(explicit={
            "target_lang": "简体中文",
            "style_rules": DEFAULT_STYLE_RULES,
            "source_lang": "English",
        }))
    state = core.load_job_state(imported.job_id)
    assert state["source_lang"] == "English"
    assert state["source_lang_source"] == "explicit"
    assert state["style_rules"] == DEFAULT_STYLE_RULES
    shown = inspection.job_show_view(imported.job_id, data_dir)
    assert shown["effective_settings"]["source_lang"] == {
        "value": "English", "source": "explicit"}
