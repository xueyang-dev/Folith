"""Export and fidelity regression tests for Markdown single-token footnotes and front matter (#1097)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.fidelity import inspect_delivery_fidelity  # noqa: E402
from folith.markdown_export import build_translation_markdown  # noqa: E402


def test_markdown_export_translates_single_token_footnotes_with_exact_labels_and_positions():
    """Single-token footnotes (Chinese, Ibid., URL, CJK label) must be located,
    translated in place, keep their labels, and never emit stray backslashes.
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

    raw, _w, report = core.extract_document_paragraphs_with_report("doc.md", src)
    state = core.new_job_state("doc.md")
    state["source_paras"] = raw
    units, _ = core._apply_source_segmentation(state, raw, mode="paragraph")
    translations = {
        "Heading One": "标题一",
        "Body claim[^1], next[^2], url[^3], cjk[^注].": "正文主张[^1]，其次[^2]，链接[^3]，中文[^注]。",
        "[^1]: 这是中文脚注。": "[^1]: 译后第一条脚注。",
        "[^2]: Ibid.": "[^2]: 同上。",
        "[^3]: https://example.com/a": "[^3]: 参考链接https://example.com/a",
        "[^注]: 原中文注释。": "[^注]: 译后中文标签注释。",
    }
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

    # Fidelity: front matter not counted as heading, footnotes not counted as links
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


def test_markdown_export_on_legacy_job_does_not_misalign_paragraphs():
    """Exporting a pre-fix legacy job (which dropped the single-token footnote in
    source_paras) must keep surrounding paragraphs aligned and preserve the footnote.
    """
    src = (
        "# Chapter Title\n\n"
        "Body paragraph[^1].\n\n"
        "[^1]: 这是中文脚注。\n\n"
        "Closing paragraph.\n"
    ).encode("utf-8")
    legacy_raw = ["Chapter Title", "Body paragraph^1.", "Closing paragraph."]
    state = core.new_job_state("legacy.md")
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
        {"source": "Chapter Title", "target": "章节标题", "reviewed": True},
        {"source": "Body paragraph^1.", "target": "正文段落^1。", "reviewed": True},
        {"source": "Closing paragraph.", "target": "结束段落。", "reviewed": True},
    ]

    exported, _rep = build_translation_markdown(state, src)
    out_text = exported.decode("utf-8")
    assert "# 章节标题" in out_text
    assert "[^1]: 这是中文脚注。" in out_text
    assert "结束段落。" in out_text
    # Closing paragraph translation must never overwrite the footnote line
    assert "[^1]: 结束段落。" not in out_text
