"""Project style guide as a persisted project asset (#477)."""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest

import core  # noqa: E402
from folith import project_style as style  # noqa: E402
from folith import project_style_assets as assets  # noqa: E402


@pytest.fixture()
def output_dir():
    tmp = Path(tempfile.mkdtemp(prefix="project-style-"))
    old = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp
    try:
        yield tmp
    finally:
        core.OUTPUT_DIR = old
        shutil.rmtree(tmp, ignore_errors=True)


def test_project_starts_with_an_empty_style_guide(output_dir):
    project = core.create_project("风格项目", target_lang="简体中文")
    assert project["style_guide"] == style.empty_style_guide()
    assert assets.load(project["project_id"]) == style.empty_style_guide()


def test_save_and_load_project_style_guide(output_dir):
    project = core.create_project("风格项目", target_lang="简体中文")
    guide = style.normalize_style_guide({
        "register": "正式", "person": "第三人称",
        "numbers_units": "千分位", "banned_words": ["进行"],
        "free_notes": "保留作者原注。",
    })
    assert assets.save(project["project_id"], guide) == guide
    assert assets.load(project["project_id"]) == guide
    # Stored on the project record itself, next to the glossary.
    reloaded = core.load_project(project["project_id"])
    assert reloaded["style_guide"] == guide


def test_import_markdown_updates_the_project_and_returns_warnings(output_dir, tmp_path):
    project = core.create_project("风格项目", target_lang="简体中文")
    path = tmp_path / "style.md"
    path.write_text(
        "# 项目风格指南\n\n## 语域\n正式。\n\n## 禁用词\n- 进行\n\n## 附录\n作者原注。\n",
        encoding="utf-8")
    result = assets.import_from_path(project["project_id"], str(path))
    assert result["guide"]["register"] == "正式。"
    assert result["guide"]["banned_words"] == ["进行"]
    assert "作者原注。" in result["guide"]["free_notes"]
    assert any(w.startswith("unrecognized_section:") for w in result["warnings"])


def test_export_markdown_writes_a_roundtrippable_file(output_dir, tmp_path):
    project = core.create_project("风格项目", target_lang="简体中文")
    assets.save(project["project_id"], {"register": "正式", "banned_words": ["进行"]})
    path = tmp_path / "out.md"
    text = assets.export_markdown_path(project["project_id"], str(path))
    assert path.read_text(encoding="utf-8") == text
    assert "## 语域" in text and "- 进行" in text


def test_new_job_injection_contains_the_bounded_style_guide(output_dir):
    project = core.create_project("风格项目", target_lang="简体中文")
    assets.save(project["project_id"], {
        "register": "正式、克制",
        "banned_words": ["进行", "一个"],
        "free_notes": "保留作者原注。",
    })
    _entries, style_text, meta = core._project_memory_injection(
        {"project_id": project["project_id"], "target_lang": "简体中文"},
        target_lang="简体中文")
    assert "【项目风格指南】" in style_text
    assert "语域：正式、克制" in style_text
    assert "禁用词：进行、一个" in style_text
    assert len(style_text) <= style.MAX_PROMPT_CHARS
    assert meta["style_guide"]["register"] == "正式、克制"


def test_new_job_injection_does_not_change_when_guide_is_empty(output_dir):
    project = core.create_project("普通项目", target_lang="简体中文")
    _entries, style_text, meta = core._project_memory_injection(
        {"project_id": project["project_id"], "target_lang": "简体中文"},
        target_lang="简体中文")
    assert style_text == ""
    assert meta["style_guide"] == style.empty_style_guide()


def test_review_persists_project_style_guide_findings(output_dir):
    state = core.new_job_state("style-review.docx")
    state.update(
        paras=["We need to do this."],
        pairs=[{"source": "We need to do this.", "target": "我们需要进行这项操作。"}],
        p1_done=True, p2_done=True, target_lang="简体中文", use_tm=False,
        project_memory={"style_guide": {
            "banned_words": ["进行"], "numbers_units": "千分位"}},
    )
    core.save_job_state("style-review", state)
    core.review_translation_segments(
        "style-review", [0], "p", "k", "m", "简体中文",
        call_llm_fn=lambda *args, **kwargs: "[]", max_in_flight=1)
    reloaded = core.load_job_state("style-review")
    kinds = [f.get("kind") for f in reloaded.get("findings") or []]
    assert "project_style_banned_word" in kinds
    finding = next(f for f in reloaded["findings"]
                   if f.get("kind") == "project_style_banned_word")
    assert finding["severity"] == "actionable"
    assert "项目风格指南" in finding["rule_source"]


def test_injection_for_caps_confirmed_rules_plus_long_guide(output_dir):
    project = core.create_project("预算项目", target_lang="简体中文")
    project = {
        **project,
        "style_rules": [
            {"rule": f"确认规则 {index}：" + "甲" * 86, "status": "confirmed"}
            for index in range(40)
        ],
        "style_guide": style.normalize_style_guide({
            "register": "乙" * 2000, "banned_words": ["进行"],
        }),
    }
    injection = core._project.injection_for(project)
    assert len(injection["style_rules"]) <= style.MAX_PROMPT_CHARS
    assert injection["style_rules"].startswith("确认规则 0：")


def test_injection_for_empty_guide_is_unchanged_by_style_guide(output_dir):
    project = core.create_project("空指南项目", target_lang="简体中文")
    project = {
        **project,
        "style_rules": [{"rule": "保持短句", "status": "confirmed"}],
    }
    injection = core._project.injection_for(project)
    assert injection["style_rules"] == "保持短句"


def test_system_project_style_guide_is_never_injected(output_dir):
    system = core.ensure_system_project()
    assets.save(system["project_id"], {"register": "不应注入"})
    _entries, style_text, meta = core._project_memory_injection(
        {"project_id": system["project_id"], "target_lang": "简体中文"},
        target_lang="简体中文")
    assert style_text == ""
    assert meta == {}


def test_direction_mismatch_style_guide_is_never_injected(output_dir):
    project = core.create_project(
        "英文项目", source_lang="简体中文", target_lang="English")
    assets.save(project["project_id"], {"register": "English register"})
    _entries, style_text, meta = core._project_memory_injection(
        {"project_id": project["project_id"], "target_lang": "简体中文"},
        target_lang="简体中文")
    assert style_text == ""
    assert meta == {}
    good_entries, good_text, good_meta = core._project_memory_injection(
        {"project_id": project["project_id"], "target_lang": "English"},
        target_lang="English")
    assert "English register" in good_text
    assert good_meta["style_guide"]["register"] == "English register"
