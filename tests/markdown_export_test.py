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
    from folith import i18n

    root = Path(__file__).resolve().parent.parent / "folith" / "resources" / "locales"
    keys = [
        "Markdown（原格式）",
        "保留标题层级、列表、链接与行内代码，只替换可译文本。",
        "仅 Markdown 任务可用：保留标题层级、列表、链接与行内代码，只替换可译文本。",
        "仅 Markdown 任务可用：需要 .md 源文件作为结构基础。",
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
    assert "~~" in zh_text and "\\~\\~" not in zh_text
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


def test_a_translation_after_a_softbreak_is_escaped_at_line_start():
    source = "第一行\n第二行\n"
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    assert paragraphs == ["第一行 第二行"]
    state = _state(paragraphs, ["第一行#标题"])
    exported, _report = markdown_module.build_translation_markdown(
        state, source.encode("utf-8"))
    text = exported.decode("utf-8")
    assert "\\#标题" in text
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == 1
    assert structure(exported.decode("utf-8")) == structure(source)


def test_a_translation_after_a_hardbreak_is_escaped_at_line_start():
    source = "第一行  \n第二行\n"
    paragraphs, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", source.encode())
    state = _state(paragraphs, ["第一行#标题"])
    exported, _report = markdown_module.build_translation_markdown(
        state, source.encode("utf-8"))
    text = exported.decode("utf-8")
    assert "\\#标题" in text
    assert text.count("\\\n") == 1
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == 1
    assert structure(exported.decode("utf-8")) == structure(source)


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
    assert '<span class="k">' in text
    assert "***" in text
    reimported, _warnings, _report = \
        core.extract_document_paragraphs_with_report("doc.md", exported)
    assert len(reimported) == len(paragraphs)
    assert structure(exported.decode("utf-8")) == structure(source)
