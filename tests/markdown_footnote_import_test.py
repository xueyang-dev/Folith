"""Regression tests for Markdown footnote definition ingestion (#1097).

Self-contained against main (no 0.9.3-only imports) so Commit 1 can be
cherry-picked cleanly onto main.

Covers:
1. Space-free / single-token footnote definitions (Chinese, Ibid., URL, CJK
   label, 0-3 leading spaces) enter body text instead of being silently dropped
   as CommonMark link reference definitions, and body refs keep ``[^label]``.
2. Fenced code blocks (``` / ~~~), indented code blocks (4+ spaces / tab), and
   single-line & multi-line inline code spans are never altered.
3. Regular link reference definitions ``[a]: https://...`` keep exact CommonMark
   behavior.
4. Multi-word English footnotes match prior extraction character-for-character;
   consecutive footnotes, continuation lines, CRLF, CJK labels, and missing
   trailing newlines are all preserved.
5. Existing pre-fix jobs keep saved paragraphs/translations intact on load &
   resume, and source-update classifies newly visible footnotes as added
   paragraphs without misaligning surrounding paragraphs.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import source_outline, text_import  # noqa: E402
from folith.source_update import plan as source_update_plan  # noqa: E402


def _extract_md(raw: str | bytes) -> tuple[list[str], list[dict], dict]:
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    return text_import.extract_text_source("doc.md", data)


def test_single_token_footnotes_are_not_dropped_in_import_or_outline():
    """[^1]: 中文 / Ibid. / URL must enter body text and body [^1] must stay [^1]."""
    md = (
        "# Chapter One\n\n"
        "First claim[^1], second[^2], third[^3], fourth[^注].\n\n"
        "[^1]: 这是中文脚注。\n\n"
        "  [^2]: Ibid.\n\n"
        "   [^3]: https://example.com/ref\n\n"
        "[^注]: 中文标签脚注内容。\n"
    )
    paras, _unsup, _facts = _extract_md(md)
    assert paras == [
        "Chapter One",
        "First claim[^1], second[^2], third[^3], fourth[^注].",
        "[^1]: 这是中文脚注。",
        "[^2]: Ibid.",
        "[^3]: https://example.com/ref",
        "[^注]: 中文标签脚注内容。",
    ]

    outline = source_outline.parse_source_outline("doc.md", md.encode("utf-8"))
    assert outline["paragraphs"] == paras


def test_code_blocks_indented_code_and_inline_code_are_never_altered():
    """Fenced code, indented code, and single/multi-line inline code must keep
    literal ``[^1]: ...`` without any injected backslash.
    """
    md = (
        "# Code Preservation\n\n"
        "Inline `[^1]: 这是行内代码` stays literal.\n\n"
        "Multi-line `code start\n"
        "[^2]: 行内代码跨行` ends here.\n\n"
        "```markdown\n"
        "[^3]: 围栏代码块里的脚注\n"
        "```\n\n"
        "~~~\n"
        "[^4]: 波浪线围栏代码块\n"
        "~~~\n\n"
        "    [^5]: 缩进四格代码块\n\n"
        "Real footnote[^6].\n\n"
        "[^6]: 真正的中文脚注。\n"
    )
    paras, _unsup, facts = _extract_md(md)
    assert "Inline [^1]: 这是行内代码 stays literal." in paras
    assert "Multi-line code start [^2]: 行内代码跨行 ends here." in paras
    assert "Real footnote[^6]." in paras
    assert "[^6]: 真正的中文脚注。" in paras
    # Backslash must never leak into any paragraph or verbatim code block
    assert all("\\[^" not in p for p in paras), paras
    vblocks = facts.get("verbatim_blocks") or []
    vtexts = [str(b.get("text") or "") for b in vblocks]
    assert any("[^3]: 围栏代码块里的脚注" in t and "\\[^" not in t for t in vtexts), vtexts
    assert any("[^4]: 波浪线围栏代码块" in t and "\\[^" not in t for t in vtexts), vtexts
    assert any("[^5]: 缩进四格代码块" in t and "\\[^" not in t for t in vtexts), vtexts


def test_regular_link_reference_definitions_keep_commonmark_behavior():
    """Normal link reference definitions ``[a]: https://...`` must still resolve as links."""
    md = (
        "Read [the guide][a] and see [b] for details.\n\n"
        "[a]: https://example.com/guide\n"
        "[b]: https://example.com/more\n"
    )
    paras, _unsup, _facts = _extract_md(md)
    assert paras == ["Read the guide and see b for details."]
    outline = source_outline.parse_source_outline("doc.md", md.encode("utf-8"))
    assert outline["paragraphs"] == paras


def test_english_spaced_footnotes_consecutive_continuations_crlf_and_no_eof_newline():
    """Spaced English footnotes match existing output verbatim; consecutive footnotes,
    continuation lines, CRLF, CJK labels, and missing trailing newline all survive.
    """
    # 1. Spaced English footnote — exact same extraction as before
    eng = "Body[^1].\n\n[^1]: This is an ordinary English footnote with spaces.\n"
    eng_paras, _, _ = _extract_md(eng)
    assert eng_paras == [
        "Body[^1].",
        "[^1]: This is an ordinary English footnote with spaces.",
    ]

    # 2. Consecutive footnotes without blank line + continuation line
    consec = (
        "Intro[^1][^2].\n\n"
        "[^1]: 第一条。\n"
        "    第一条续行。\n"
        "[^2]: 第二条。"
    )
    consec_paras, _, _ = _extract_md(consec)
    joined = "\n".join(consec_paras)
    assert "Intro[^1][^2]." in joined
    assert "[^1]: 第一条。" in joined
    assert "第一条续行。" in joined
    assert "[^2]: 第二条。" in joined

    # 3. CRLF + CJK label + no trailing newline
    crlf_md = "正文[^注1]。\r\n\r\n[^注1]: 第一条中文脚注。\r\n\r\n[^注2]: 第二条无结尾换行"
    crlf_paras, _, _ = _extract_md(crlf_md)
    assert crlf_paras == [
        "正文[^注1]。",
        "[^注1]: 第一条中文脚注。",
        "[^注2]: 第二条无结尾换行",
    ]
    crlf_outline = source_outline.parse_source_outline("doc.md", crlf_md.encode("utf-8"))
    assert crlf_outline["paragraphs"] == crlf_paras


def test_existing_legacy_job_keeps_translations_on_resume_and_source_update_aligns(
    tmp_path: Path, monkeypatch
):
    """A job saved by an earlier version (which dropped the single-token footnote)
    must keep saved paragraphs/translations intact on load & resume, and source update
    must report the recovered footnote as an added paragraph without misaligning others.
    """
    data_dir = tmp_path / "legacy_data"
    data_dir.mkdir()
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)

    md_source = (
        "# Chapter Title\n\n"
        "Body paragraph[^1].\n\n"
        "[^1]: 这是中文脚注。\n\n"
        "Closing paragraph.\n"
    ).encode("utf-8")

    # Simulate exact state saved by pre-fix Folith (footnote was dropped, [^1] became ^1)
    legacy_raw = ["Chapter Title", "Body paragraph^1.", "Closing paragraph."]
    job_id = "legacy-md-fn-job"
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
    state["p2_done"] = False
    state["target_lang"] = "简体中文"
    # First 2 paragraphs already translated and saved
    state["pairs"] = [
        {"source": "Chapter Title", "target": "章节标题", "reviewed": True, "target_provenance": "generated"},
        {"source": "Body paragraph^1.", "target": "正文段落^1。", "reviewed": True, "target_provenance": "generated"},
    ]
    core.save_source(job_id, md_source)
    core.save_job_state(job_id, state)

    # 1. Reloading keeps saved paras & pairs unchanged
    reloaded = core.load_job_state(job_id)
    assert reloaded["paras"] == legacy_raw
    assert [p["target"] for p in reloaded["pairs"]] == ["章节标题", "正文段落^1。"]

    # 2. Resuming translates ONLY the remaining 3rd paragraph ("Closing paragraph.") without drift
    called_sources: list[str] = []

    def fake_llm(_p, _k, _m, _sp, up, **_kw):
        marker = "【待翻译段落（按序号返回等长数组）】\n"
        idx = up.rfind(marker)
        srcs: list[str] = []
        for ln in up[idx + len(marker) :].splitlines():
            m = re.match(r"^\d+\.\s+(.*)$", ln)
            if m:
                srcs.append(m.group(1))
            elif srcs and ln.startswith("【"):
                break
        called_sources.extend(srcs)
        return json.dumps(["结束段落。" for _s in srcs], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    core.translate_stage(
        reloaded,
        job_id,
        [],
        "OpenAI",
        "sk-fake",
        "gpt-fake",
        "简体中文",
        "",
        False,
        batch_size=2,
        use_tm=False,
        use_translation_cache=False,
        knowledge_feedback=False,
        translation_concurrency=1,
    )
    reloaded["p2_done"] = True
    core.save_job_state(job_id, reloaded)
    done_state = core.load_job_state(job_id)
    assert called_sources == ["Closing paragraph."]
    assert [p["target"] for p in done_state["pairs"]] == [
        "章节标题",
        "正文段落^1。",
        "结束段落。",
    ]

    # 3. Source update on this legacy job with the same file sees the recovered footnote
    #    as an added paragraph while keeping Chapter Title and Closing paragraph matched
    new_raw, _w, _rep = core.extract_document_paragraphs_with_report("legacy.md", md_source)
    assert "[^1]: 这是中文脚注。" in new_raw
    update_plan = source_update_plan.create_source_update_plan(done_state, new_raw, job_id=job_id)
    by_v2 = {entry.v2_index: entry for entry in update_plan.entries if entry.v2_index is not None}
    fn_idx = new_raw.index("[^1]: 这是中文脚注。")
    title_idx = new_raw.index("Chapter Title")
    closing_idx = new_raw.index("Closing paragraph.")

    assert by_v2[title_idx].classification == "unchanged" and by_v2[title_idx].v1_index == 0
    assert by_v2[closing_idx].classification == "unchanged" and by_v2[closing_idx].v1_index == 2
    assert by_v2[fn_idx].classification == "added" and by_v2[fn_idx].v1_index is None
