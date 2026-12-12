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
    assert "[docs](https://example.com/docs)" in text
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
    root = Path(__file__).resolve().parent.parent / "folith" / "resources" / "locales"
    keys = [
        "Markdown（原格式）",
        "仅 Markdown",
        "保留标题层级、列表、链接与行内代码，只替换可译文本。",
        "仅 Markdown 任务可用：保留标题层级、列表、链接与行内代码，只替换可译文本。",
        "仅 Markdown 任务可用：需要 .md 源文件作为结构基础。",
    ]
    for code in ("zh-CN", "en", "es", "ru", "ar", "fr", "de"):
        catalog = json.loads((root / f"{code}.json").read_text(encoding="utf-8"))
        for key in keys:
            assert catalog.get(key), (code, key)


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
    assert "[docs]" in text
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == len(paragraphs)
