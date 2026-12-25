"""#885: Markdown tasks get a Markdown original-format delivery.

The export writes translations back into the source syntax: only text runs are
replaced, and a re-import must see the same paragraph count and block structure.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_QT_NONINTERACTIVE", "1")

import core  # noqa: E402
from folith import markdown_export as markdown_module  # noqa: E402
from folith.application import task_setup  # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

SOURCE = '''---
title: 技术文档
description: 演示文档
tags: [demo]
---

# 安装指南

运行 `make build` 完成构建，参见 [文档](https://example.com/docs)。

## 步骤

1. 下载 `pkg.tar.gz`
2. 解压并安装

- 列表一
- 列表二 `x`

| 名称 | 说明 |
|---|---|
| `foo` | 第一行 |

![架构图](https://example.com/arch.png)

```yaml
steps:
  - name: install
    run: make build
```

> 引用。
'''

TRANSLATIONS = {
    "安装指南": "Installation Guide",
    "运行 make build 完成构建，参见 文档。": "Run make build to build; see docs.",
    "步骤": "Steps",
    "下载 pkg.tar.gz": "Download pkg.tar.gz",
    "解压并安装": "Unpack and install",
    "列表一": "Item one",
    "列表二 x": "Item two x",
    "名称 | 说明 |": "Name | Description |",
    "foo | 第一行 |": "foo | First line |",
    "引用。": "Quote.",
}

FRONT_MATTER = "title: 技术文档\ndescription: 演示文档\ntags: [demo]"


def extraction():
    return core.extract_document_paragraphs_with_report("doc.md", SOURCE.encode())


def _state(paragraphs, targets, filename="doc.md"):
    return {
        "filename": filename,
        "target_lang": "English",
        "source_paras": list(paragraphs),
        "source_paragraphs": list(paragraphs),
        "segmentation": {
            "mode": "paragraph",
            "paragraph_ranges": [
                {"index": index, "start": index, "end": index + 1,
                 "separators": []}
                for index in range(len(paragraphs))
            ],
        },
        "pairs": [{"source": source, "target": target}
                  for source, target in zip(paragraphs, targets)],
    }


def translated_state():
    paragraphs, _warnings, _report = extraction()
    targets = [TRANSLATIONS.get(text, f"译文{index}")
               for index, text in enumerate(paragraphs)]
    return _state(paragraphs, targets), paragraphs


def structure(markdown: str):
    """The token skeleton: block types/tags/levels, without inline content."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").enable("table").parse(markdown)
    return [(token.type, token.tag, token.level) for token in tokens
            if token.type != "inline"]


def test_export_keeps_source_syntax_and_replaces_only_text():
    state, paragraphs = translated_state()
    exported, report = markdown_module.build_translation_markdown(
        state, SOURCE.encode("utf-8"))
    text = exported.decode("utf-8")

    assert "# Installation Guide" in text
    assert "## Steps" in text
    assert "1. Download `pkg.tar.gz`" in text
    assert "2. Unpack and install" in text
    assert "- Item one" in text
    assert "- Item two `x`" in text
    assert "| Name | Description |" in text
    assert "| `foo` | First line |" in text
    assert '[↗](https://example.com/docs "文档")' in text
    assert report["appended_link_count"] == 1
    assert "`make build`" in text
    assert "![架构图](https://example.com/arch.png)" in text
    # Fenced code is byte-for-byte; front matter is not translated.
    assert "```yaml\nsteps:\n  - name: install\n    run: make build\n```" in text
    assert FRONT_MATTER in text
    assert text.index(FRONT_MATTER) < text.index("# Installation Guide")
    assert "> Quote." in text

    assert report["paragraph_count"] == len(paragraphs)
    assert report["translated_block_count"] == len(paragraphs) - 1  # front matter opaque
    assert report["untranslated_paragraph_count"] == 0
    assert report["front_matter_preserved"] is True
    assert report["fenced_code_blocks"] == 1
    assert "front_matter_preserved" in report["structure_notes"]
    assert report["mapping"] == "index"


def test_export_reimports_with_the_same_paragraph_count_and_structure():
    state, paragraphs = translated_state()
    exported, _report = markdown_module.build_translation_markdown(
        state, SOURCE.encode("utf-8"))
    reimported, _warnings, reimport_report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)

    assert len(reimported) == len(paragraphs)
    assert structure(exported.decode("utf-8")) == structure(SOURCE)
    assert all(block["kind"] in {"image", "code"}
               for block in reimport_report["unsupported"])
    assert "Installation Guide" in "\n".join(reimported)


def test_missing_translation_keeps_the_source_text_and_reports_it():
    paragraphs, _warnings, _report = extraction()
    state = _state(paragraphs, [""] * len(paragraphs))
    exported, report = markdown_module.build_translation_markdown(
        state, SOURCE.encode("utf-8"))
    assert exported.decode("utf-8") == SOURCE
    assert report["translated_block_count"] == 0
    assert report["untranslated_paragraph_count"] == len(paragraphs)


def test_cleanup_origins_and_sentence_segments_are_mapped_back():
    source = "第一句。第二句。\n\n下一段。\n"
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    assert paragraphs == ["第一句。第二句。", "下一段。"]
    state = _state(paragraphs, ["", ""])
    state["segmentation"] = {
        "mode": "sentence",
        "paragraph_ranges": [
            {"index": 0, "start": 0, "end": 2, "separators": [""]},
            {"index": 1, "start": 2, "end": 3, "separators": []},
        ],
    }
    state["source_cleanup"] = {"output_input_indices": [[0], [1]]}
    state["pairs"] = [
        {"source": "第一句。", "target": "First. "},
        {"source": "第二句。", "target": "Second."},
        {"source": "下一段。", "target": "Next paragraph."},
    ]
    exported, report = markdown_module.build_translation_markdown(
        state, source.encode("utf-8"))
    text = exported.decode("utf-8")
    assert "First. Second." in text
    assert "Next paragraph." in text
    assert report["mapping"] == "index"
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == len(paragraphs)


def test_table_row_without_pipe_separators_keeps_the_cell_count():
    source = "| A | B |\n|---|---|\n| C | D |\n"
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    state = _state(paragraphs, ["甲 乙", "丙 丁"])
    exported, report = markdown_module.build_translation_markdown(
        state, source.encode("utf-8"))
    text = exported.decode("utf-8")
    assert text.count("|") == source.count("|")
    assert "table_row_split" in report["structure_notes"]
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == len(paragraphs)


def test_export_report_is_attached_only_to_markdown_sources():
    state, _paragraphs = translated_state()
    bundle, skipped = {}, {}
    markdown_module.append_delivery_assets(
        bundle, skipped, {"deliver_markdown": True}, state, SOURCE.encode())
    assert "translation.md" in bundle
    assert "markdown_export_report.json" in bundle
    report = json.loads(bundle["markdown_export_report.json"])
    assert report["format"] == "Markdown"
    assert not skipped

    bundle, skipped = {}, {}
    markdown_module.append_delivery_assets(
        bundle, skipped, {"deliver_markdown": True},
        dict(state, filename="book.epub"), b"PK")
    assert not bundle
    assert "translation.md" in skipped

    bundle, skipped = {}, {}
    markdown_module.append_delivery_assets(
        bundle, skipped, {"deliver_markdown": False}, state, SOURCE.encode())
    assert not bundle and not skipped


@pytest.fixture()
def data_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    return data_dir


def _finished_job(job_id: str, paragraphs, targets, *, enabled=True,
                  filename="doc.md") -> dict:
    state = core.new_job_state(filename)
    state.update({
        "p1_done": True, "p2_done": True, "target_lang": "English",
        "paras": list(paragraphs), "source_paras": list(paragraphs),
        "source_paragraphs": list(paragraphs),
        "segmentation": {
            "mode": "paragraph",
            "paragraph_ranges": [
                {"index": index, "start": index, "end": index + 1}
                for index in range(len(paragraphs))
            ],
        },
        "pairs": [{"source": source, "target": target}
                  for source, target in zip(paragraphs, targets)],
        "delivery_config": dict(core.default_delivery_config(),
                                deliver_markdown=enabled,
                                deliver_plain_docx=False,
                                deliver_bilingual_docx=False,
                                deliver_terms_xlsx=False,
                                deliver_evidence=False,
                                deliver_review_report=False),
    })
    core.save_job_state(job_id, state)
    core.save_source(job_id, SOURCE.encode("utf-8"))
    return state


def test_delivery_bundle_contains_translation_md(data_env):
    paragraphs, _warnings, _report = extraction()
    targets = [TRANSLATIONS.get(text, f"译文{index}")
               for index, text in enumerate(paragraphs)]
    state = _finished_job("md-export", paragraphs, targets)
    bundle = core.build_delivery_assets("md-export", state)

    assert "translation.md" in bundle
    assert "markdown_export_report.json" in bundle
    assert "# Installation Guide" in bundle["translation.md"].decode("utf-8")
    manifest = json.loads(bundle["delivery_manifest.json"])
    assert "translation.md" in manifest["generated_assets"]
    assert "translation.md" not in (manifest.get("skipped_assets") or {})


def test_default_off_produces_no_markdown(data_env):
    paragraphs, _warnings, _report = extraction()
    targets = [TRANSLATIONS.get(text, f"译文{index}")
               for index, text in enumerate(paragraphs)]
    _finished_job("md-off", paragraphs, targets, enabled=False)
    bundle = core.build_delivery_assets(
        "md-off", core.load_job_state("md-off"))
    assert "translation.md" not in bundle
    manifest = json.loads(bundle["delivery_manifest.json"])
    assert "translation.md" not in (manifest.get("skipped_assets") or {})


def test_config_catalog_and_source_filter():
    key = "deliver_markdown"
    assert core.DELIVERY_CONFIG_DEFAULTS[key] is False
    assert core.normalize_delivery_config({key: True})[key] is True
    assert key in task_setup.DELIVERY_OUTPUT_KEYS
    assert key in task_setup.DELIVERY_WIDGET_KEYS
    assert key in task_setup.CLIENT_DELIVERY_DEFAULT_KEYS
    assert task_setup.delivery_config_for_outputs(key)[key] is True
    assert "translation.md" in task_setup.expected_delivery_asset_names(
        {key: True}, source_filename="doc.md")
    assert "translation.md" not in task_setup.expected_delivery_asset_names(
        {key: True}, source_filename="doc.docx")
    assert "translation.md" not in task_setup.expected_delivery_asset_names(
        {key: True}, include_markdown=False)

    items = task_setup.DELIVERY_TRANSLATION_ITEMS
    row = next(item for item in items if item["key"] == key)
    assert row["md_only"] is True
    keys = lambda markdown: {i["key"] for i in task_setup.delivery_items_for_source(
        items, False, False, markdown)}
    assert key in keys(True)
    assert key not in keys(False)


def test_delivery_matrix_and_panel_group_expose_markdown():
    from folith.qt import delivery_panel, delivery_selector

    assert delivery_selector._CELL_KEYS[("original", "MD")] == "deliver_markdown"
    assert "deliver_markdown" in delivery_selector._ALL_KEYS
    signalled = delivery_selector._structural_reason(
        "original", "MD", is_pdf=False, is_docx=False, is_markdown=False)
    assert signalled
    assert not delivery_selector._structural_reason(
        "original", "MD", is_pdf=False, is_docx=False, is_markdown=True)
    assert delivery_panel.asset_group("translation.md")[0] == "translation"


def test_all_seven_catalogs_translate_the_markdown_entry():
    from folith import i18n

    root = Path(__file__).resolve().parent.parent / "folith" / "resources" / "locales"
    keys = [
        "Markdown（原格式）",
        "保留标题层级、列表、链接与行内代码，只替换可译文本。",
        "仅 Markdown 任务可用：保留标题层级、列表、链接与行内代码，只替换可译文本。",
        "仅 Markdown 任务可用。",
    ]
    prev_lang = i18n.language()
    try:
        for code in ("zh-CN", "en", "es", "ru", "ar", "fr", "de"):
            catalog = json.loads((root / f"qt-{code}.json").read_text(encoding="utf-8"))
            i18n.set_language(code)
            for key in keys:
                assert catalog.get(key), (code, key)
                rendered = i18n.tr_dynamic(key)
                assert rendered, (code, key)
                if code != "zh-CN":
                    assert rendered != key, (code, key, rendered)
    finally:
        i18n.set_language(prev_lang)


def test_identity_translation_preserves_markdown_structure():
    """Identity acceptance: target == source produces structurally identical Markdown."""
    paragraphs, _warnings, _report = extraction()
    state = _state(paragraphs, list(paragraphs))
    exported, report = markdown_module.build_translation_markdown(
        state, SOURCE.encode("utf-8"))
    text = exported.decode("utf-8")
    assert structure(text) == structure(SOURCE)
    assert "```yaml\nsteps:\n  - name: install\n    run: make build\n```" in text
    assert "[文档](https://example.com/docs)" in text
    assert "`make build`" in text
    reimported, _warnings, _reimport_report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert reimported == paragraphs
    assert report["untranslated_paragraph_count"] == 0


def test_legacy_markdown_state_without_new_fields_opens_and_exports(data_env):
    """Legacy Markdown job (no deliver_markdown / no verbatim_blocks) still opens & exports."""
    paragraphs, _warnings, _report = extraction()
    targets = [TRANSLATIONS.get(text, f"译文{index}")
               for index, text in enumerate(paragraphs)]
    legacy_state = {
        "filename": "legacy.md",
        "target_lang": "English",
        "p1_done": True,
        "p2_done": True,
        "paras": list(paragraphs),
        "source_paras": list(paragraphs),
        "pairs": [{"source": s, "target": t} for s, t in zip(paragraphs, targets)],
        "delivery_config": {
            "deliver_plain_docx": True,
            "deliver_bilingual_docx": False,
            "deliver_terms_xlsx": False,
            "deliver_evidence": False,
        },
    }
    core.save_job_state("md-legacy", legacy_state)
    core.save_source("md-legacy", SOURCE.encode("utf-8"))

    # Default legacy delivery succeeds without deliver_markdown key.
    bundle = core.build_delivery_assets("md-legacy", core.load_job_state("md-legacy"))
    assert "translation.docx" in bundle
    assert "translation.md" not in bundle

    # Supplementing deliver_markdown on the legacy task also produces translation.md.
    loaded = core.load_job_state("md-legacy")
    loaded["delivery_config"]["deliver_markdown"] = True
    bundle_md = core.build_delivery_assets("md-legacy", loaded)
    assert "translation.md" in bundle_md
    assert "# Installation Guide" in bundle_md["translation.md"].decode("utf-8")


_SUPERVISOR_REPRO = (
    "A *soft* and **strong** word, ~~gone~~, <https://example.com>, a_b c*d.\n"
    "Second line of same paragraph.\n\n"
    "- [ ] todo item\n"
    "- [x] done item\n\n"
    "Term[^1] here.\n\n"
    "[^1]: The note.\n"
)


def test_identity_roundtrip_is_byte_for_byte_identical_on_rich_markdown():
    """Identity write-back (target == source) must match source bytes exactly."""
    raw, _w, _rep = core.extract_document_paragraphs_with_report(
        "repro.md", _SUPERVISOR_REPRO.encode("utf-8"))
    state = _state(raw, list(raw), filename="repro.md")
    exported, report = markdown_module.build_translation_markdown(
        state, _SUPERVISOR_REPRO.encode("utf-8"))
    assert exported.decode("utf-8") == _SUPERVISOR_REPRO
    assert report["untranslated_paragraph_count"] == 0


def test_unchanged_paragraph_is_kept_verbatim_while_changed_paragraphs_translate():
    """Only changed paragraphs are rewritten; unchanged ones stay byte-for-byte."""
    raw, _w, _rep = core.extract_document_paragraphs_with_report(
        "repro.md", _SUPERVISOR_REPRO.encode("utf-8"))
    targets = list(raw)
    targets[1] = "[ ] 待办事项"
    state = _state(raw, targets, filename="repro.md")
    exported, _report = markdown_module.build_translation_markdown(
        state, _SUPERVISOR_REPRO.encode("utf-8"))
    text = exported.decode("utf-8")
    assert "A *soft* and **strong** word, ~~gone~~, <https://example.com>, a_b c*d.\nSecond line of same paragraph." in text
    assert "- [ ] 待办事项" in text
    assert "- [x] done item" in text
    assert "Term[^1] here." in text
    assert "[^1]: The note." in text


def test_translated_rich_markdown_preserves_syntax_punctuation_and_minimal_escaping():
    """Translated text keeps softbreak, autolink punctuation, strikethrough, checkboxes, footnotes, and a_b."""
    raw, _w, _rep = core.extract_document_paragraphs_with_report(
        "repro.md", _SUPERVISOR_REPRO.encode("utf-8"))
    prefixed = [f"译文：{p}" for p in raw]
    state = _state(raw, prefixed, filename="repro.md")
    exported, _report = markdown_module.build_translation_markdown(
        state, _SUPERVISOR_REPRO.encode("utf-8"))
    text = exported.decode("utf-8")

    # Strikethrough, autolink punctuation, intraword underscore, softbreak punctuation
    assert "\\~\\~" not in text
    assert "~~gone~~" in text
    assert "<https://example.com>, ," not in text
    assert "<https://example.com>, " in text
    assert "a_b" in text and "a\\_b" not in text
    assert "\n." not in text
    # Task list checkboxes not duplicated or escaped
    assert "- [ ] 译文：todo item" in text
    assert "- [x] 译文：done item" in text
    assert "\\[ \\]" not in text and "\\[x\\]" not in text
    # Footnote ref and definition stay unescaped and valid
    assert "[^1]" in text and "\\[^1\\]" not in text
    assert "\n[^1]: " in text

    # Also test full Chinese translation without literal ~~ or [ ]
    zh_targets = [
        "一个柔和且有力的词，已删除，https://example.com，a_b c*d。同一段的第二行。",
        "待办事项",
        "已完成事项",
        "这里有术语。",
        "这是注释内容。",
    ]
    state_zh = _state(raw, zh_targets, filename="repro.md")
    exported_zh, report_zh = markdown_module.build_translation_markdown(
        state_zh, _SUPERVISOR_REPRO.encode("utf-8"))
    zh_text = exported_zh.decode("utf-8")
    assert "已删除" in zh_text and "\\~\\~" not in zh_text
    assert report_zh["dropped_style_count"] >= 1
    assert "<https://example.com>" in zh_text
    assert "a_b" in zh_text and "a\\_b" not in zh_text
    assert "\n。" not in zh_text
    assert "- [ ] 待办事项" in zh_text
    assert "- [x] 已完成事项" in zh_text
    assert "[^1]" in zh_text and "\\[^1\\]" not in zh_text
    assert "\n[^1]: 这是注释内容。" in zh_text
    assert "footnote_ref_reattached" in report_zh["structure_notes"]


def test_legacy_contract_without_deliver_markdown_does_not_invalidate_review_or_force_retranslate(data_env):
    """Adding deliver_markdown to the job contract must not invalidate legacy review or force retranslation."""
    from folith import translation_evidence
    from folith.application import JobConfig
    from folith.application import workspace
    from folith.translation_core import fingerprint as core_fingerprint

    source = "# Legacy Heading\n\nBody paragraph.\n".encode("utf-8")
    raw, _w, rep = core.extract_document_paragraphs_with_report("legacy_contract.md", source)
    legacy_delivery = {
        "deliver_plain_docx": True,
        "deliver_bilingual_docx": False,
        "deliver_pdf": False,
        "deliver_original_pdf": False,
        "deliver_original_docx": False,
        "deliver_epub": False,
        "deliver_bilingual_epub": False,
        "deliver_terms_xlsx": False,
        "deliver_tbx": False,
        "deliver_tmx": False,
        "deliver_jsonl": False,
        "deliver_evidence": False,
        "deliver_cases": False,
        "deliver_academic_workspace": False,
        "deliver_review_report": False,
        "enable_annotate": False,
        "enable_report": False,
    }
    assert "deliver_markdown" not in legacy_delivery

    state = core.new_job_state("legacy_contract.md")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "target_lang": "简体中文",
        "translation_core_review_required": True,
        "enable_review": True,
        "extraction_report": rep,
        "paras": list(raw),
        "source_paras": list(raw),
        "source_paragraphs": list(raw),
        "pairs": [
            {"source": raw[0], "target": "旧标题", "reviewed": True,
             "review_status": "reviewed_clean", "target_provenance": "reviewed"},
            {"source": raw[1], "target": "旧正文段落。", "reviewed": True,
             "review_status": "reviewed_clean", "target_provenance": "reviewed"},
        ],
        "review_evidence": [
            {
                "phase": "formal_review",
                "review_scope": "current_translation",
                "review_event_id": f"ev-{idx}",
                "segment_ids": [idx],
                "decision": "clean",
                "freshness_status": "current",
                "stale_segment_ids": [],
                "completion_receipt": {"status": "completed", "reviewed_segment_ids": [idx]},
                "translation_core": {
                    "final_consumed_input_fingerprint": core_fingerprint({"segment": idx, "v": 1})
                },
            }
            for idx in range(len(raw))
        ],
        "findings": [],
        "human_actions": [],
        "pipeline_config": {
            "provider": "OpenAI",
            "model": "gpt-5.1",
            "target_lang": "简体中文",
            "enable_review": True,
            "delivery_config": dict(legacy_delivery),
        },
        "delivery_config": dict(legacy_delivery),
    })
    core.save_job_state("legacy-contract-job", state)
    core.save_source("legacy-contract-job", source)

    loaded = core.load_job_state("legacy-contract-job")
    # 1. Resuming via JobConfig normalizes deliver_markdown=False without breaking saved fields.
    cfg = JobConfig.from_frontend(
        {"provider": "OpenAI", "model": "gpt-5.1", "api_key": "sk-test", "target_lang": "简体中文"},
        state=loaded,
    )
    assert cfg.delivery_config["deliver_markdown"] is False
    assert cfg.delivery_config["deliver_plain_docx"] is True

    # 2. Review readiness stays current & ready (NOT stale / NOT invalidated).
    readiness = translation_evidence.translation_review_readiness(loaded)
    assert readiness["ready"] is True
    assert readiness["status"] == "current"

    # 3. Delivery preview stays deliverable and re-exports cleanly without re-translation.
    preview = workspace.delivery_preview("legacy-contract-job", state=loaded)
    assert preview["can_deliver"] is True
    assert preview["blocking_count"] == 0
    assert "translation.md" not in preview["asset_names"]
    bundle = core.build_delivery_assets("legacy-contract-job", loaded)
    assert "translation.docx" in bundle
    assert "translation.md" not in bundle


@pytest.mark.parametrize("source_md,translation,expected_md", [
    (
        "Use the **Export** button to *quickly* save your file.\n",
        "点击“导出”按钮可以快速保存文件。",
        "点击“导出”按钮可以快速保存文件。\n",
    ),
    (
        "He used GitHub and **GitLab** daily.\n",
        "他每天都用 GitHub 和 GitLab。",
        "他每天都用 GitHub 和 **GitLab**。\n",
    ),
    (
        "See the [installation guide](https://a.b/c) before you start.\n",
        "开始之前请先阅读安装指南。",
        '开始之前请先阅读安装指南。[↗](https://a.b/c "installation guide")\n',
    ),
    (
        "Run `npm install` first, then open `config.json`.\n",
        "先打开 config.json，再运行 npm install。",
        "先打开 `config.json`，再运行 `npm install`。\n",
    ),
    (
        "**Note:** the server must be restarted.\n",
        "**注意：**必须重启服务器。",
        "<strong>注意：</strong>必须重启服务器。\n",
    ),
    (
        "Price is 3 * 4 and **bold** x.\n",
        "价格是 3 * 4，加粗 * 号。",
        "价格是 3 * 4，加粗 * 号。\n",
    ),
])
def test_director_six_no_guessing_cases(source_md, translation, expected_md):
    """Director decision: never guess inline positions by length."""
    raw, _w, _rep = core.extract_document_paragraphs_with_report(
        "case.md", source_md.encode("utf-8"))
    assert len(raw) == 1
    state = _state(raw, [translation], filename="case.md")
    exported, _report = markdown_module.build_translation_markdown(
        state, source_md.encode("utf-8"))
    assert exported.decode("utf-8") == expected_md


def test_supplement_offers_markdown_only_for_markdown_sources(data_env):
    from folith.qt import adapter

    paragraphs, _warnings, _report = extraction()
    targets = [TRANSLATIONS.get(text, f"译文{index}")
               for index, text in enumerate(paragraphs)]
    _finished_job("md-supplement", paragraphs, targets, enabled=False)
    offered = {item["key"] for item in
               adapter.supplementable_outputs("md-supplement")}
    assert "deliver_markdown" in offered
    view = adapter.delivery_supplement_view(
        "md-supplement", core.load_job_state("md-supplement"))
    assert view["is_markdown"] is True


def test_link_destination_with_parentheses_survives_the_round_trip():
    source = "# 标题\n\n见 [文档](https://example.com/a(b))。\n"
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    state = _state(paragraphs, ["Title", "See docs."])
    exported, _report = markdown_module.build_translation_markdown(
        state, source.encode("utf-8"))
    text = exported.decode("utf-8")
    assert "https://example.com/a(b)" in text
    assert '[↗](<https://example.com/a(b)> "文档")' in text
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == len(paragraphs)


def _windows_state(text):
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", text.encode("utf-8"))
    targets = [TRANSLATIONS.get(value, f"译文{index}")
               for index, value in enumerate(paragraphs)]
    return _state(paragraphs, targets), paragraphs


@pytest.mark.parametrize("newline", ["\r\n", "\r"])
def test_source_line_endings_are_restored(newline):
    text = SOURCE.replace("\n", newline)
    state, paragraphs = _windows_state(text)
    exported, report = markdown_module.build_translation_markdown(
        state, text.encode("utf-8"))
    marker = newline.encode()
    assert report["newline"] == ("crlf" if marker == b"\r\n" else "cr")
    assert marker in exported
    assert b"\n" not in exported.replace(b"\r\n", b"")
    # Fenced code and front matter keep the source's own line ending too.
    assert (newline.join(["```yaml", "steps:",
                          "  - name: install",
                          "    run: make build", "```"])).encode() in exported
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == len(paragraphs)
    assert structure(exported.decode("utf-8")) == structure(SOURCE)


def test_utf8_bom_is_preserved():
    source = b"\xef\xbb\xbf" + SOURCE.encode("utf-8")
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source)
    targets = [TRANSLATIONS.get(text, f"译文{index}")
               for index, text in enumerate(paragraphs)]
    state = _state(paragraphs, targets)
    exported, report = markdown_module.build_translation_markdown(state, source)
    assert report["bom"] is True
    assert exported.startswith(b"\xef\xbb\xbf")
    assert b"# Installation Guide" in exported
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == len(paragraphs)


@pytest.mark.parametrize("target,escaped", [
    ("# 标题", "\\# 标题"),
    ("- 项目", "\\- 项目"),
    ("+ 项目", "\\+ 项目"),
    ("* 项目", "\\* 项目"),
    ("> 引用", "\\> 引用"),
    ("1. 项目", "1\\. 项目"),
    ("= 标题", "\\= 标题"),
    ("| 单元格", "\\| 单元格"),
    ("```", "\\`\\`\\`"),
])
def test_line_start_markers_are_escaped(target, escaped):
    assert markdown_module._escape_text(target, line_start=True) == escaped


def test_a_translation_after_a_softbreak_drops_softbreak():
    source = "第一行\n第二行\n"
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    assert paragraphs == ["第一行 第二行"]
    state = _state(paragraphs, ["第一行#标题"])
    exported, _report = markdown_module.build_translation_markdown(
        state, source.encode("utf-8"))
    text = exported.decode("utf-8")
    assert text == "第一行#标题\n"
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == 1
    assert structure(exported.decode("utf-8")) == structure(source)


def test_a_translation_after_a_hardbreak_is_escaped_when_aligned_and_dropped_otherwise():
    source = "第一行  \n第二行\n"
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    # Unaligned translation drops hardbreak cleanly and counts it.
    state_drop = _state(paragraphs, ["第一行#标题"])
    exported_drop, report_drop = markdown_module.build_translation_markdown(
        state_drop, source.encode("utf-8"))
    assert exported_drop.decode("utf-8") == "第一行#标题\n"
    assert report_drop["dropped_hardbreak_count"] == 1
    # 1-to-1 line break keeps hardbreak and escapes line-start marker on line 2.
    state_keep = _state(paragraphs, ["第一行\n#标题"])
    exported_keep, report_keep = markdown_module.build_translation_markdown(
        state_keep, source.encode("utf-8"))
    text = exported_keep.decode("utf-8")
    assert "\\#标题" in text
    assert text.count("\\\n") == 1
    assert report_keep["dropped_hardbreak_count"] == 0
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported_keep)
    assert len(reimported) == 1
    assert structure(exported_keep.decode("utf-8")) == structure(source)


def test_table_cells_with_literal_pipes_keep_their_column_count():
    source = "| A | B |\n|---|---|\n| x \\| y | z |\n"
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    assert paragraphs[-1] == "x | y | z |"
    state = _state(paragraphs, ["名称 | 值 |", "x | y | z"])
    exported, report = markdown_module.build_translation_markdown(
        state, source.encode("utf-8"))
    text = exported.decode("utf-8")
    assert "| x \\| y | z |" in text
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert reimported[-1] == "x | y | z |"
    assert len(reimported) == len(paragraphs)


def test_escaped_pipe_in_the_translation_stays_literal():
    source = "| A | B |\n|---|---|\n| x | y |\n"
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    state = _state(paragraphs, ["A | B |", "x \\| y | z"])
    exported, _report = markdown_module.build_translation_markdown(
        state, source.encode("utf-8"))
    text = exported.decode("utf-8")
    assert "| x \\| y | z |" in text
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert reimported[-1] == "x | y | z |"


def test_reference_links_titles_images_and_inline_html_survive():
    source = (
        "# 标题\n\n"
        "参见 [文档][ref] 与 ![图 *alt*](https://example.com/a.png \"图片标题\")，"
        "还有 <span class=\"k\">行内 HTML</span> 和 ***嵌套强调***。\n\n"
        "[ref]: https://example.com/docs \"引用标题\"\n")
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    state = _state(paragraphs, ["Title", "See docs and the image, inline HTML and nested emphasis."])
    exported, _report = markdown_module.build_translation_markdown(
        state, source.encode("utf-8"))
    text = exported.decode("utf-8")
    assert "https://example.com/docs" in text
    assert "引用标题" in text
    assert "https://example.com/a.png" in text
    assert "图片标题" in text and "图 *alt*" in text
    assert '[↗](https://example.com/docs "文档")' in text
    assert _report["appended_link_count"] == 1
    assert _report["dropped_style_count"] >= 1
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == len(paragraphs)
    assert structure(exported.decode("utf-8")) == structure(source)


def test_director_review_italic_and_unparseable_marker_cases():
    """Director review: em_open/em_close recognition + HTML fallback for unparseable Rule 1 markers."""
    cases = [
        ("The *cat* ran.\n", "猫跑了。", "猫跑了。\n", 1, {"strong": 0, "emph": 1, "s": 0}),
        (
            "A *new* and *old* thing.\n",
            "新旧东西 *重点* 。",
            "新旧东西 *重点* 。\n",
            1,
            {"strong": 0, "emph": 1, "s": 0},
        ),
        (
            "He read *Emma* twice.\n",
            "他读了两遍 Emma。",
            "他读了两遍 *Emma*。\n",
            0,
            {"strong": 0, "emph": 0, "s": 0},
        ),
        (
            "**Note:** the server must be restarted.\n",
            "**注意：**必须重启服务器。",
            "<strong>注意：</strong>必须重启服务器。\n",
            0,
            {"strong": 0, "emph": 0, "s": 0},
        ),
    ]
    for source_md, translation, expected_md, expected_dropped, expected_by_kind in cases:
        raw, _w, _rep = core.extract_document_paragraphs_with_report(
            "review.md", source_md.encode("utf-8"))
        state = _state(raw, [translation], filename="review.md")
        exported, report = markdown_module.build_translation_markdown(
            state, source_md.encode("utf-8"))
        assert exported.decode("utf-8") == expected_md
        assert report["dropped_style_count"] == expected_dropped
        assert report["dropped_style_counts"] == expected_by_kind


def test_leading_colon_label_and_cjk_flanking_html_fallback():
    """Leading colon label wraps up to colon and uses <strong> when CommonMark flanking fails."""
    from markdown_it import MarkdownIt

    source = "**Note:** the server must be restarted.\n"
    raw, _w, _rep = core.extract_document_paragraphs_with_report("c.md", source.encode("utf-8"))
    state = _state(raw, ["注意：必须重启服务器。"], filename="c.md")
    exported, report = markdown_module.build_translation_markdown(state, source.encode("utf-8"))
    out = exported.decode("utf-8")
    assert out == "<strong>注意：</strong>必须重启服务器。\n"
    assert report["dropped_style_count"] == 0
    html = MarkdownIt("commonmark").renderInline(out.strip())
    assert "<strong>注意：</strong>" in html
    assert " <strong>" not in out and "</strong> " not in out


def test_translated_property_200_random_paragraphs_fixed_seed():
    """200 random paragraphs (fixed seed): plain text equals translation (minus ↗/autolinks), all URLs & images survive."""
    import random
    import re
    from html.parser import HTMLParser
    from markdown_it import MarkdownIt

    class _PlainText(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts: list[str] = []
            self.style_counts = {"strong": 0, "emph": 0, "s": 0}

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                self._cur_a = True
                self._a_buf = []
            elif tag == "strong":
                self.style_counts["strong"] += 1
            elif tag == "em":
                self.style_counts["emph"] += 1
            elif tag in {"s", "del"}:
                self.style_counts["s"] += 1

        def handle_endtag(self, tag):
            if tag == "a" and getattr(self, "_cur_a", False):
                txt = "".join(self._a_buf)
                if txt != "↗":
                    self.parts.append(txt)
                self._cur_a = False

        def handle_data(self, data):
            if getattr(self, "_cur_a", False):
                self._a_buf.append(data)
            else:
                self.parts.append(data)

    md = MarkdownIt("commonmark").enable("strikethrough")
    rng = random.Random(20261225)
    en_words = ["alpha", "beta", "gamma", "GitLab", "Export", "server", "client", "widget", "token", "build"]
    zh_words = ["系统", "按钮", "保存", "配置", "服务", "安装", "文档", "数据", "节点", "模块"]
    codes = ["npm install", "config.json", "make build", "foo_bar", "x=1"]

    for idx in range(200):
        src_parts: list[str] = []
        tr_parts: list[str] = []
        expected_urls: list[str] = []
        expected_imgs: list[str] = []
        appended_autolink_urls: list[str] = []

        if rng.random() < 0.25:
            img_url = f"https://img.example.com/s{idx}.png"
            src_parts.append(f"![s{idx}]({img_url})")
            expected_imgs.append(img_url)

        if rng.random() < 0.35:
            src_parts.append("**Note:**")
            tr_parts.append("注意：" if rng.random() < 0.5 else "**注意：**")

        n_elems = rng.randint(2, 5)
        used_codes: list[str] = []
        for j in range(n_elems):
            kind = rng.choice(["plain", "strong", "emph", "strike", "link", "autolink", "code", "stars"])
            if kind == "plain":
                src_parts.append(rng.choice(en_words))
                tr_parts.append(rng.choice(zh_words))
            elif kind == "strong":
                w = rng.choice(["GitLab", "Export", "important"])
                src_parts.append(f"**{w}**")
                if rng.random() < 0.4:
                    tr_parts.append(w)
                elif rng.random() < 0.4:
                    tr_parts.append(f"“{rng.choice(zh_words)}”")
                else:
                    tr_parts.append(rng.choice(zh_words))
            elif kind == "emph":
                w = rng.choice(["quickly", "GitHub", "alpha"])
                src_parts.append(f"*{w}*")
                tr_parts.append(w if rng.random() < 0.35 else rng.choice(zh_words))
            elif kind == "strike":
                src_parts.append("~~obsolete~~")
                tr_parts.append("obsolete" if rng.random() < 0.3 else "已废弃")
            elif kind == "link":
                url = f"https://example.com/p{idx}_{j}"
                expected_urls.append(url)
                ltxt = f"guide_{idx}_{j}" if rng.random() < 0.4 else "installation guide"
                src_parts.append(f"[{ltxt}]({url})")
                tr_parts.append(ltxt if rng.random() < 0.4 else "安装指南")
            elif kind == "autolink":
                url = f"https://auto.example.com/a{idx}_{j}"
                expected_urls.append(url)
                src_parts.append(f"<{url}>")
                if rng.random() < 0.5:
                    tr_parts.append(url)
                else:
                    tr_parts.append("官网链接")
                    appended_autolink_urls.append(url)
            elif kind == "code":
                c = rng.choice(codes)
                src_parts.append(f"`{c}`")
                used_codes.append(c)
            elif kind == "stars":
                src_parts.append("3 * 4")
                tr_parts.append("3 * 4 和 * 号" if rng.random() < 0.5 else "a*b*c 与 x_y")

        # Insert codes into translation in possibly swapped order (or omit some)
        rng.shuffle(used_codes)
        for c in used_codes:
            if rng.random() < 0.8:
                pos = rng.randint(0, len(tr_parts))
                tr_parts.insert(pos, c)

        if rng.random() < 0.25:
            img_url = f"https://img.example.com/e{idx}.png"
            src_parts.append(f"![e{idx}]({img_url})")
            expected_imgs.append(img_url)

        src_para = " ".join(src_parts) + ".\n"
        tr_para = "，".join(tr_parts) + "。"
        raw, _w, _rep = core.extract_document_paragraphs_with_report(f"p{idx}.md", src_para.encode("utf-8"))
        assert len(raw) == 1

        # Identity export must stay byte-for-byte identical.
        id_state = _state(raw, list(raw), filename=f"p{idx}.md")
        id_out, _ = markdown_module.build_translation_markdown(id_state, src_para.encode("utf-8"))
        assert id_out == src_para.encode("utf-8")

        # Translated export invariants.
        tr_state = _state(raw, [tr_para], filename=f"p{idx}.md")
        out_bytes, _rep = markdown_module.build_translation_markdown(tr_state, src_para.encode("utf-8"))
        out_text = out_bytes.decode("utf-8").strip()

        for url in expected_urls:
            assert url in out_text, f"case {idx}: missing URL {url} in {out_text!r}"
        for img_url in expected_imgs:
            assert img_url in out_text, f"case {idx}: missing image {img_url} in {out_text!r}"

        # Compare plain text rendered by MarkdownIt against expected translation
        # (ignoring appended ↗ links, appended <url> autolinks, and user-provided **...** markers).
        html = md.renderInline(out_text)
        parser = _PlainText()
        parser.feed(html)
        got_plain = "".join(parser.parts)
        for aurl in appended_autolink_urls:
            got_plain = got_plain.replace(aurl, "")
        got_plain = re.sub(r"\s+", " ", got_plain).strip()

        if "**注意：**" in tr_para:
            # Rule 1 keeps user's **注意：** as Markdown; its plain text strips the ** markers.
            exp_plain = tr_para.replace("**注意：**", "注意：")
        else:
            exp_plain = tr_para
        exp_plain = re.sub(r"\s+", " ", exp_plain).strip()
        # Verify per-kind style accounting: kept + dropped == source styles per kind.
        src_tokens = md.parseInline(src_para.strip(), {})
        src_style_counts = {"strong": 0, "emph": 0, "s": 0}
        for ch in getattr(src_tokens[0], "children", None) or ():
            if ch.type == "strong_open":
                src_style_counts["strong"] += 1
            elif ch.type == "em_open":
                src_style_counts["emph"] += 1
            elif ch.type == "s_open":
                src_style_counts["s"] += 1
        dropped_by_kind = _rep.get("dropped_style_counts") or {}
        for style_kind in ("strong", "emph", "s"):
            assert (
                parser.style_counts[style_kind] + int(dropped_by_kind.get(style_kind) or 0)
                == src_style_counts[style_kind]
            ), (
                f"case {idx} style count mismatch for {style_kind}:\n"
                f"  src={src_para!r}\n  tr ={tr_para!r}\n  out={out_text!r}\n"
                f"  kept={parser.style_counts} dropped={dropped_by_kind} src={src_style_counts}"
            )

        assert got_plain == exp_plain, (
            f"case {idx} plain text mismatch:\n  src={src_para!r}\n  tr ={tr_para!r}\n  out={out_text!r}\n  got={got_plain!r}\n  exp={exp_plain!r}"
        )


def test_markdown_fallback_delivery_note_localized_all_7_locales():
    """Structured MARKDOWN_EXPORT_FALLBACK note renders cleanly in all 7 locales."""
    import re
    from folith import delivery_notes
    from folith.qt import delivery_notes as qt_delivery_notes
    from folith.qt import i18n

    note = delivery_notes.note(
        delivery_notes.MARKDOWN_EXPORT_FALLBACK,
        dropped_styles=3,
        appended_links=2,
        dropped_code=0,
        dropped_hardbreaks=0,
    )
    prev = i18n.language()
    try:
        i18n.set_language("zh-CN")
        zh_lines = qt_delivery_notes.render_notes([note])
        assert zh_lines == ["Markdown：3 处强调没有保留，2 处链接放在段末，请核对。"]

        full_note = delivery_notes.note(
            delivery_notes.MARKDOWN_EXPORT_FALLBACK,
            dropped_styles=1,
            appended_links=2,
            dropped_code=3,
            dropped_hardbreaks=4,
        )
        cjk_re = re.compile(r"[\u4e00-\u9fff]")
        for loc in ("en", "es", "ru", "ar", "fr", "de"):
            i18n.set_language(loc)
            rendered = qt_delivery_notes.render_notes([full_note])
            assert len(rendered) == 1
            assert not cjk_re.search(rendered[0]), f"CJK leaked in {loc}: {rendered[0]!r}"
            assert "1" in rendered[0] and "2" in rendered[0] and "3" in rendered[0] and "4" in rendered[0]
    finally:
        i18n.set_language(prev)
