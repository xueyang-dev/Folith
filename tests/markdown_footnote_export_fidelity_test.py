"""Export and fidelity regression tests for Markdown footnotes and front matter (#1097)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import delivery_notes  # noqa: E402
from folith.fidelity import inspect_delivery_fidelity  # noqa: E402
from folith.markdown_export import (  # noqa: E402
    append_delivery_assets,
    build_translation_markdown,
)
from folith.qt import delivery_notes as qt_delivery_notes  # noqa: E402
from folith.qt import i18n  # noqa: E402
from folith.text_import import extract_text_source  # noqa: E402


def _make_state(filename: str, src: bytes, translations: dict[str, str]) -> dict:
    raw, _w, report = core.extract_document_paragraphs_with_report(filename, src)
    state = core.new_job_state(filename)
    state["source_paras"] = raw
    units, _ = core._apply_source_segmentation(state, raw, mode="paragraph")
    state.update(
        paras=units,
        extraction_report=report,
        target_lang="简体中文",
        p1_done=True,
        p2_done=True,
        pairs=[
            {"source": u, "target": translations.get(u, u), "reviewed": True}
            for u in units
        ],
    )
    return state


def test_markdown_export_translates_single_token_footnotes_with_exact_labels_and_positions():
    """Single-token footnotes (Chinese, Ibid., URL, CJK label) must be located,
    translated in place, keep their labels, and pass fidelity without front-matter
    or link miscounts.
    """
    src = (
        "---\n"
        "title: Demo\n"
        "author: Tester\n"
        "---\n\n"
        "# Heading One\n\n"
        "Body claim[^1], next[^2], url[^3], cjk[^注].\n\n"
        "[^1]: 这是中文脚注。\n\n"
        "  [^2]: Ibid.\n\n"
        "[^3]: https://example.com/a\n\n"
        "[^注]: 原中文注释。\n"
    ).encode("utf-8")

    state = _make_state(
        "doc.md",
        src,
        {
            "Heading One": "标题一",
            "Body claim[^1], next[^2], url[^3], cjk[^注].": "正文主张[^1]，其次[^2]，链接[^3]，中文[^注]。",
            "[^1]: 这是中文脚注。": "[^1]: 译后第一条脚注。",
            "[^2]: Ibid.": "[^2]: 同上。",
            "[^3]: https://example.com/a": "[^3]: 参考链接https://example.com/a",
            "[^注]: 原中文注释。": "[^注]: 译后中文标签注释。",
        },
    )

    exported, exp_report = build_translation_markdown(state, src)
    out_text = exported.decode("utf-8")
    assert r"\[^" not in out_text
    assert "# 标题一" in out_text
    assert "正文主张[^1]，其次[^2]，链接[^3]，中文[^注]。" in out_text
    assert "[^1]: 译后第一条脚注。" in out_text
    assert "  [^2]: 同上。" in out_text
    assert "[^3]: 参考链接https://example.com/a" in out_text
    assert "[^注]: 译后中文标签注释。" in out_text
    assert exp_report["unmapped_blocks"] == []

    fid = inspect_delivery_fidelity(
        state,
        src,
        exported,
        source_filename="doc.md",
        exported_filename="translation.md",
        exporter_report=exp_report,
    )
    by_kind = {r["kind"]: r for r in fid["rows"]}
    assert fid["ok"] is True, fid["rows"]
    assert by_kind["heading"]["source_count"] == 1
    assert by_kind["heading"]["exported_count"] == 1
    assert by_kind["link"]["source_count"] == 0
    assert by_kind["link"]["exported_count"] == 0
    assert by_kind["footnote"]["source_count"] == 4
    assert by_kind["footnote"]["exported_count"] == 4

    # Deliberately dropping one footnote definition must still be caught
    broken = out_text.replace("[^注]: 译后中文标签注释。", "").encode("utf-8")
    fid_broken = inspect_delivery_fidelity(
        state,
        src,
        broken,
        source_filename="doc.md",
        exported_filename="translation.md",
    )
    by_broken = {r["kind"]: r for r in fid_broken["rows"]}
    assert fid_broken["ok"] is False
    assert by_broken["footnote"]["status"] == "pending"
    assert by_broken["footnote"]["exported_count"] == 3


def test_markdown_export_and_fidelity_handle_footnotes_in_blockquotes_and_lists():
    """Footnotes inside blockquotes and lists must be translated in place,
    counted by fidelity, and flagged if deliberately deleted.
    """
    src = (
        "# Section\n\n"
        "See [docs](https://example.com) and notes[^1][^2][^3][^4].\n\n"
        "> [^1]: 引用里的中文脚注。\n\n"
        "- [^2]: 无序列表里的脚注。\n\n"
        "1. [^3]: 有序列表里的脚注。\n\n"
        "> - [^4]: 嵌套里的脚注。\n\n"
        "```markdown\n"
        "[^fake]: 代码块里的不是脚注。\n"
        "```\n"
    ).encode("utf-8")

    state = _make_state(
        "containers.md",
        src,
        {
            "Section": "章节",
            "See docs and notes[^1][^2][^3][^4].": "参见 docs 与注释[^1][^2][^3][^4]。",
            "[^1]: 引用里的中文脚注。": "[^1]: 译后引用脚注。",
            "[^2]: 无序列表里的脚注。": "[^2]: 译后无序列表脚注。",
            "[^3]: 有序列表里的脚注。": "[^3]: 译后有序列表脚注。",
            "[^4]: 嵌套里的脚注。": "[^4]: 译后嵌套脚注。",
        },
    )

    exported, exp_report = build_translation_markdown(state, src)
    out_text = exported.decode("utf-8")
    assert "# 章节" in out_text
    assert "> [^1]: 译后引用脚注。" in out_text
    assert "- [^2]: 译后无序列表脚注。" in out_text
    assert "1. [^3]: 译后有序列表脚注。" in out_text
    assert "> - [^4]: 译后嵌套脚注。" in out_text
    assert "[^fake]: 代码块里的不是脚注。" in out_text
    assert exp_report["unmapped_blocks"] == []

    fid = inspect_delivery_fidelity(
        state,
        src,
        exported,
        source_filename="containers.md",
        exported_filename="translation.md",
        exporter_report=exp_report,
    )
    by_kind = {r["kind"]: r for r in fid["rows"]}
    assert fid["ok"] is True, fid["rows"]
    assert by_kind["link"]["source_count"] == 1
    assert by_kind["link"]["exported_count"] == 1
    assert by_kind["footnote"]["source_count"] == 4
    assert by_kind["footnote"]["exported_count"] == 4

    # Deleting a blockquote footnote or a list footnote must both be caught
    for snippet in ("> [^1]: 译后引用脚注。", "- [^2]: 译后无序列表脚注。"):
        broken = out_text.replace(snippet, "").encode("utf-8")
        fid_broken = inspect_delivery_fidelity(
            state,
            src,
            broken,
            source_filename="containers.md",
            exported_filename="translation.md",
        )
        by_broken = {r["kind"]: r for r in fid_broken["rows"]}
        assert fid_broken["ok"] is False
        assert by_broken["footnote"]["status"] == "pending"
        assert by_broken["footnote"]["exported_count"] == 3


@pytest.mark.parametrize("recorded", [True, False])
def test_markdown_export_legacy_job_aligns_preserves_footnotes_and_notes_delivery(recorded):
    """Pre-0.9.1 Markdown tasks (missing single-token footnotes) must align with
    their old paragraphs, preserve omitted footnotes verbatim, avoid corrupting
    footnote refs into links, and emit a delivery note stating they are untranslated.
    """
    src = (
        "# Chapter Title\n\n"
        "Body paragraph[^1] and [^2].\n\n"
        "[^1]: 这是中文脚注。\n\n"
        "> [^2]: 引用里的脚注。\n\n"
        "Closing paragraph.\n"
    ).encode("utf-8")
    legacy_raw = extract_text_source("legacy.md", src, keep_footnotes=False)[0]
    assert legacy_raw == ["Chapter Title", "Body paragraph^1 and ^2.", "Closing paragraph."]

    state = core.new_job_state("legacy.md")
    if recorded:
        state["source_paras"] = list(legacy_raw)
    else:
        state.pop("source_paras", None)
    state["paras"] = list(legacy_raw)
    state["segmentation"] = {
        "mode": "paragraph",
        "paragraph_ranges": [
            {"paragraph_index": i, "start": i, "end": i + 1, "separators": []}
            for i in range(len(legacy_raw))
        ],
    }
    state["p1_done"] = True
    state["p2_done"] = True
    state["pairs"] = [
        {"source": "Chapter Title", "target": "章节标题", "reviewed": True},
        {"source": "Body paragraph^1 and ^2.", "target": "正文段落^1和^2。", "reviewed": True},
        {"source": "Closing paragraph.", "target": "结束段落。", "reviewed": True},
    ]

    exported, report = build_translation_markdown(state, src)
    out_text = exported.decode("utf-8")
    assert "# 章节标题" in out_text
    assert "正文段落[^1]和[^2]。" in out_text
    assert "[^1]: 这是中文脚注。" in out_text
    assert "> [^2]: 引用里的脚注。" in out_text
    assert "结束段落。" in out_text
    assert "[^1]: 结束段落。" not in out_text
    assert "%E8%BF%99" not in out_text
    assert report["mapping"] == "index"
    assert report["legacy_untranslated_footnote_count"] == 2
    assert "legacy_footnotes_untranslated" in report["structure_notes"]

    # Delivery note must clearly state untranslated legacy footnotes in all 7 locales
    bundle: dict = {}
    skipped: dict = {}
    renderer_notes: list = []
    append_delivery_assets(
        bundle, skipped, {"deliver_markdown": True}, state, src, renderer_notes
    )
    assert "translation.md" in bundle
    legacy_notes = [
        n for n in renderer_notes
        if isinstance(n, dict)
        and n.get("code") == delivery_notes.MARKDOWN_LEGACY_FOOTNOTES_UNTRANSLATED
    ]
    assert legacy_notes == [
        delivery_notes.note(delivery_notes.MARKDOWN_LEGACY_FOOTNOTES_UNTRANSLATED, count=2)
    ]

    prev = i18n.language()
    try:
        i18n.set_language("zh-CN")
        zh_rendered = qt_delivery_notes.render_notes(legacy_notes)
        assert len(zh_rendered) == 1
        assert "2" in zh_rendered[0] and "脚注" in zh_rendered[0] and "未翻译" in zh_rendered[0]

        cjk_re = re.compile(r"[\u4e00-\u9fff]")
        for loc in ("en", "es", "ru", "ar", "fr", "de"):
            i18n.set_language(loc)
            rendered = qt_delivery_notes.render_notes(legacy_notes)
            assert len(rendered) == 1
            assert not cjk_re.search(rendered[0]), f"CJK leaked in {loc}: {rendered[0]!r}"
            assert "2" in rendered[0]
    finally:
        i18n.set_language(prev)


def test_markdown_export_legacy_job_keeps_real_reference_links_alongside_omitted_footnotes():
    """A legacy job with both a real reference link and an omitted footnote in
    the same paragraph must preserve the link URL and the footnote ref cleanly.
    """
    src = (
        "Read [site] carefully[^1].\n\n"
        "[site]: https://example.com/guide\n\n"
        "[^1]: 这是中文脚注。\n"
    ).encode("utf-8")
    legacy_raw = extract_text_source("mix.md", src, keep_footnotes=False)[0]
    assert legacy_raw == ["Read site carefully^1."]

    state = core.new_job_state("mix.md")
    state["source_paras"] = list(legacy_raw)
    state["paras"] = list(legacy_raw)
    state["p1_done"] = True
    state["p2_done"] = True
    state["pairs"] = [
        {"source": "Read site carefully^1.", "target": "请仔细阅读 site^1。", "reviewed": True},
    ]

    exported, report = build_translation_markdown(state, src)
    out_text = exported.decode("utf-8")
    assert "[site](https://example.com/guide)" in out_text
    assert "[^1]" in out_text
    assert "[^1]: 这是中文脚注。" in out_text
    assert report["legacy_untranslated_footnote_count"] == 1


def _make_legacy_state(filename: str, src: bytes, targets: list[str]) -> dict:
    legacy_raw = extract_text_source(filename, src, keep_footnotes=False)[0]
    assert len(legacy_raw) == len(targets), (legacy_raw, targets)
    state = core.new_job_state(filename)
    state["source_paras"] = list(legacy_raw)
    state["paras"] = list(legacy_raw)
    state["segmentation"] = {
        "mode": "paragraph",
        "paragraph_ranges": [
            {"paragraph_index": i, "start": i, "end": i + 1, "separators": []}
            for i in range(len(legacy_raw))
        ],
    }
    state["p1_done"] = True
    state["p2_done"] = True
    state["pairs"] = [
        {"source": s, "target": t, "reviewed": True}
        for s, t in zip(legacy_raw, targets)
    ]
    return state


def test_legacy_footnote_restore_preserves_homographic_body_text():
    """Homographic body text like ``m^1`` must not be rewritten into ``m[^1]``."""
    src = "面积 m^1，见[^1]。\n\n[^1]: 这是中文脚注。\n".encode("utf-8")
    state = _make_legacy_state("area.md", src, ["area m^1 see^1."])

    exported, report = build_translation_markdown(state, src)
    out_text = exported.decode("utf-8")
    assert "area m^1 see[^1]." in out_text
    assert "m[^1]" not in out_text
    assert "[^1]: 这是中文脚注。" in out_text
    assert report["legacy_unrestored_footnote_count"] == 0


@pytest.mark.parametrize("target_text", [
    "area m^1.",
    "area m^1 x^1 see^1.",
])
def test_legacy_footnote_restore_aborts_whole_paragraph_on_count_mismatch(target_text):
    """When target ^label count differs from legacy source, keep paragraph verbatim
    (no guessing at end), record in report, and emit a localized delivery note.
    """
    src = "面积 m^1，见[^1]。\n\n[^1]: 这是中文脚注。\n".encode("utf-8")
    state = _make_legacy_state("mismatch.md", src, [target_text])

    exported, report = build_translation_markdown(state, src)
    out_text = exported.decode("utf-8")
    assert out_text.startswith(target_text + "\n")
    assert "[^1]." not in out_text
    assert "m[^1]" not in out_text
    assert "[^1]: 这是中文脚注。" in out_text
    assert report["legacy_unrestored_footnote_count"] == 1
    assert "legacy_footnote_ref_unrestored" in report["structure_notes"]

    bundle: dict = {}
    skipped: dict = {}
    renderer_notes: list = []
    append_delivery_assets(
        bundle, skipped, {"deliver_markdown": True}, state, src, renderer_notes
    )
    unrestored_notes = [
        n for n in renderer_notes
        if isinstance(n, dict)
        and n.get("code") == delivery_notes.MARKDOWN_LEGACY_FOOTNOTE_REFS_UNRESTORED
    ]
    assert unrestored_notes == [
        delivery_notes.note(delivery_notes.MARKDOWN_LEGACY_FOOTNOTE_REFS_UNRESTORED, count=1)
    ]

    prev = i18n.language()
    try:
        i18n.set_language("zh-CN")
        zh = qt_delivery_notes.render_notes(unrestored_notes)
        assert len(zh) == 1 and "1" in zh[0] and "脚注" in zh[0]
        cjk_re = re.compile(r"[\u4e00-\u9fff]")
        for loc in ("en", "es", "ru", "ar", "fr", "de"):
            i18n.set_language(loc)
            rendered = qt_delivery_notes.render_notes(unrestored_notes)
            assert len(rendered) == 1
            assert not cjk_re.search(rendered[0]), f"CJK leaked in {loc}: {rendered[0]!r}"
            assert "1" in rendered[0]
    finally:
        i18n.set_language(prev)


def test_legacy_footnote_restore_multiple_labels_repeated_labels_and_table_cells():
    """Multiple labels (^1, ^12, ^注), repeated labels in one paragraph, and
    table cells (both matching and mismatching) must all restore accurately.
    """
    src = (
        "值 x^1 与 y^12，见[^1]、[^12]、[^注]，再见[^1]。\n\n"
        "| 指标 | 说明 |\n"
        "| --- | --- |\n"
        "| 面积 | 面积 m^1，见[^1] |\n"
        "| 体积 | 体积 v^12，见[^12] |\n\n"
        "[^1]: 第一条脚注。\n"
        "[^12]: 第十二条脚注。\n"
        "[^注]: 中文标签脚注。\n"
    ).encode("utf-8")
    state = _make_legacy_state(
        "multi.md",
        src,
        [
            "val x^1 and y^12, see ^1, ^12, ^注, again ^1.",
            "Metric | Description |",
            "Area | area m^1, see^1 |",
            "Volume | volume v^12 |",  # mismatch: only 1 occurrence of ^12 instead of 2
        ],
    )

    exported, report = build_translation_markdown(state, src)
    out_text = exported.decode("utf-8")
    assert "val x^1 and y^12, see [^1], [^12], [^注], again [^1]." in out_text
    assert "| Area | area m^1, see[^1] |" in out_text
    assert "| Volume | volume v^12 |" in out_text
    assert "v[^12]" not in out_text
    assert "[^1]: 第一条脚注。" in out_text
    assert "[^12]: 第十二条脚注。" in out_text
    assert "[^注]: 中文标签脚注。" in out_text
    assert report["legacy_unrestored_footnote_count"] == 1
    assert "legacy_footnote_ref_unrestored" in report["structure_notes"]


def test_legacy_footnote_restore_partial_label_mismatch_aborts_entire_paragraph():
    """If a paragraph has two labels and one mismatches, neither label is restored."""
    src = (
        "见[^1]以及 y^12 与[^12]。\n\n"
        "[^1]: 第一条。\n"
        "[^12]: 第十二条。\n"
    ).encode("utf-8")
    # ^1 count matches (1 == 1), but ^12 count mismatches (1 != 2)
    state = _make_legacy_state("partial.md", src, ["see^1 and y^12."])

    exported, report = build_translation_markdown(state, src)
    out_text = exported.decode("utf-8")
    assert out_text.startswith("see^1 and y^12.\n")
    assert "[^1]" not in out_text.splitlines()[0]
    assert "[^12]" not in out_text.splitlines()[0]
    assert report["legacy_unrestored_footnote_count"] == 1
    assert "legacy_footnote_ref_unrestored" in report["structure_notes"]
