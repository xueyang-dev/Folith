"""#861 E3: Noteref ⟦fnK⟧ placeholder protection, multi-paragraph footnote <aside> merging,
multi-citation return links, and linear='no' endnote chapter handling (new & legacy tasks).
"""
from __future__ import annotations

import io
import json
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree as ET

import core
from epub_export_test import synthetic_epub
from folith.epub import build_translation_epub

XHTML = "{http://www.w3.org/1999/xhtml}"
EPUB_TYPE = "{http://www.idpf.org/2007/ops}type"


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return {name: book.read(name) for name in book.namelist()}


def _assert_no_dangling_hrefs(files: dict[str, bytes]) -> None:
    ids_by_file: dict[str, set[str]] = {}
    for name, raw in files.items():
        if name.endswith(".xhtml"):
            root = ET.fromstring(raw)
            ids_by_file[name] = {str(el.get("id")) for el in root.iter() if el.get("id")}
    for name, raw in files.items():
        if not name.endswith(".xhtml"):
            continue
        base_dir = name.rsplit("/", 1)[0] if "/" in name else ""
        root = ET.fromstring(raw)
        for anchor in root.iter(f"{XHTML}a"):
            href = str(anchor.get("href") or "").strip()
            if not href or href.startswith(("http://", "https://", "mailto:")):
                continue
            target_file, sep, fragment = href.partition("#")
            target_file = unquote(target_file)
            resolved = f"{base_dir}/{target_file}" if target_file and base_dir else (target_file or name)
            assert resolved in files, f"dangling file href {href!r} in {name}"
            if sep and fragment:
                assert fragment in ids_by_file.get(resolved, set()), (
                    f"dangling fragment {href!r} in {name}; available={ids_by_file.get(resolved)}"
                )


def _all_links(files: dict[str, bytes]) -> list[dict]:
    links: list[dict] = []
    for name, raw in sorted(files.items()):
        if not name.endswith(".xhtml") or name.endswith("nav.xhtml"):
            continue
        root = ET.fromstring(raw)
        for a in root.iter(f"{XHTML}a"):
            href = str(a.get("href") or "")
            if href:
                links.append({
                    "file": name,
                    "href": href,
                    "id": str(a.get("id") or ""),
                    "text": "".join(a.itertext()),
                    "epub_type": str(a.get(EPUB_TYPE) or ""),
                    "class": str(a.get("class") or ""),
                })
    return links


def _resolve_target(files: dict[str, bytes], source_file: str, href: str):
    base_dir = source_file.rsplit("/", 1)[0] if "/" in source_file else ""
    target_file, _sep, fragment = href.partition("#")
    target_file = unquote(target_file)
    resolved = f"{base_dir}/{target_file}" if target_file and base_dir else (target_file or source_file)
    root = ET.fromstring(files[resolved])
    for el in root.iter():
        if el.get("id") == fragment:
            return resolved, el
    return resolved, None


def _make_state(source: bytes, job_id: str) -> dict:
    paras, _w, report = core.extract_document_paragraphs_with_report("book.epub", source)
    state = core.new_job_state("book.epub")
    state["job_id"] = job_id
    state["source_lang"] = "English"
    state["target_lang"] = "简体中文"
    state["source_paras"] = list(paras)
    units, _seg = core._apply_source_segmentation(state, list(paras), mode="paragraph")
    state["paras"] = list(units)
    state["extraction_report"] = report
    state["pairs"] = []
    state["glossary"] = []
    state["document_profile"] = {}
    return state


# ---------------------------------------------------------------------------
# 1. Cross-chapter EPUB 3 & EPUB 2 noterefs protected via ⟦fn1⟧ during translation
# ---------------------------------------------------------------------------

def test_cross_chapter_epub3_and_epub2_noterefs_use_fn_placeholder_and_roundtrip(monkeypatch):
    source = synthetic_epub([
        {"href": "text/ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>EPUB 3 claim.<a id="r1" href="../notes/endnotes.xhtml#fn1" epub:type="noteref"><sup>1</sup></a></p>'
            '<p>EPUB 2 claim.<a id="r2" href="../notes/endnotes.xhtml#fn2"><sup>2</sup></a></p>'
        )},
        {"href": "notes/endnotes.xhtml", "body": (
            '<h1>Notes</h1>'
            '<aside id="fn1" epub:type="footnote"><p>First endnote explanation. <a href="../text/ch1.xhtml#r1">↩</a></p></aside>'
            '<p id="fn2">Second EPUB 2 note. <a href="../text/ch1.xhtml#r2">↩</a></p>'
        )},
    ], title="Cross Chapter Notes")
    state = _make_state(source, "job-e3-cross-ch")
    assert state["extraction_report"].get("inline_noterefs"), state["extraction_report"]

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        assert "⟦fn1⟧" in user_prompt
        assert "EPUB 3 claim.⟦fn1⟧" in user_prompt
        assert "EPUB 2 claim.⟦fn1⟧" in user_prompt
        assert "角标占位" in sys_prompt
        return json.dumps([
            "第一章",
            "EPUB 3 论点。⟦fn1⟧",
            "EPUB 2 论点。⟦fn1⟧",
            "注释",
            "第一条尾注说明。↩",
            "第二条 EPUB 2 注释。↩",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    out = core.translate_stage(
        state, "job-e3-cross-ch", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=20,
        use_translation_cache=False, knowledge_feedback=False,
    )
    # Persisted target text stays clean plain prose without ⟦fn1⟧
    for p in out["pairs"]:
        assert "⟦" not in p["target"] and "⟧" not in p["target"], p
    assert out["pairs"][1]["target"] == "EPUB 3 论点。"
    assert out["pairs"][1].get("inline_noterefs")

    epub_bytes, rep = build_translation_epub(out, source)
    files = _unzip(epub_bytes)
    _assert_no_dangling_hrefs(files)
    assert rep["footnote_ref_count"] == 2
    assert rep["footnote_ref_appended_count"] == 0
    assert rep["footnote_backlink_count"] == 2
    links = _all_links(files)
    noterefs = [lk for lk in links if lk["epub_type"] == "noteref"]
    backlinks = [lk for lk in links if lk["epub_type"] == "backlink"]
    assert len(noterefs) == 2 and len(backlinks) == 2
    for nr, bl in zip(noterefs, backlinks):
        _nf, note_el = _resolve_target(files, nr["file"], nr["href"])
        assert note_el is not None
        _bf, ref_el = _resolve_target(files, bl["file"], bl["href"])
        assert ref_el is not None and ref_el.get("id") == nr["id"]


# ---------------------------------------------------------------------------
# 2. linear="no" endnote chapter: new task imports & translates; legacy task strips link & never leaks raw source
# ---------------------------------------------------------------------------

def test_nonlinear_endnote_chapter_imported_translated_for_new_task_and_stripped_for_legacy(monkeypatch):
    source = synthetic_epub([
        {"href": "text/ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>Main narrative sentence.<a id="r1" href="../notes/rear.xhtml#en1" epub:type="noteref"><sup>1</sup></a></p>'
        )},
        {"href": "notes/rear.xhtml", "linear": "no", "body": (
            '<h1>Endnotes</h1>'
            '<aside id="en1" epub:type="endnote"><p>UNTRANSLATED_REAR_NOTE_TEXT <a href="../text/ch1.xhtml#r1">↩</a></p></aside>'
        )},
    ], title="Nonlinear Notes Book")

    # (A) New task imports the linear="no" note chapter AFTER body chapters and translates it
    state = _make_state(source, "job-e3-nonlinear-new")
    assert state["extraction_report"].get("include_nonlinear_notes") is True
    assert any("UNTRANSLATED_REAR_NOTE_TEXT" in p for p in state["paras"])
    # Note chapter paragraphs come AFTER body chapter paragraphs
    body_idx = next(i for i, p in enumerate(state["paras"]) if "Main narrative" in p)
    note_idx = next(i for i, p in enumerate(state["paras"]) if "UNTRANSLATED_REAR_NOTE_TEXT" in p)
    assert note_idx > body_idx

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        return json.dumps([
            "第一章",
            "正文主叙述句。⟦fn1⟧",
            "尾注",
            "已翻译的尾注内容。↩",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    out = core.translate_stage(
        state, "job-e3-nonlinear-new", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=20,
        use_translation_cache=False, knowledge_feedback=False,
    )
    epub_bytes, rep = build_translation_epub(out, source)
    files = _unzip(epub_bytes)
    _assert_no_dangling_hrefs(files)
    all_text = "".join(
        "".join(ET.fromstring(raw).itertext())
        for name, raw in files.items()
        if name.endswith(".xhtml") and not name.endswith("nav.xhtml")
    )
    assert "已翻译的尾注内容。" in all_text
    assert "UNTRANSLATED_REAR_NOTE_TEXT" not in all_text
    assert rep["footnote_ref_count"] == 1
    assert rep["footnote_backlink_count"] == 1
    assert rep["unmapped_link_count"] == 0

    # (B) Legacy task (imported when linear="no" was skipped: no include_nonlinear_notes, only body paras)
    legacy_state = core.new_job_state("book.epub")
    legacy_state.update({
        "job_id": "job-e3-nonlinear-legacy",
        "source_lang": "English",
        "target_lang": "简体中文",
        "source_paras": ["Chapter 1", "Main narrative sentence.1"],
        "source_paragraphs": ["Chapter 1", "Main narrative sentence.1"],
        "paras": ["Chapter 1", "Main narrative sentence.1"],
        "pairs": [
            {"source": "Chapter 1", "target": "第一章"},
            {"source": "Main narrative sentence.1", "target": "正文主叙述句。1"},
        ],
        "extraction_report": {"chapters": 1},
    })
    leg_bytes, leg_rep = build_translation_epub(legacy_state, source)
    leg_files = _unzip(leg_bytes)
    _assert_no_dangling_hrefs(leg_files)
    leg_text = "".join(
        "".join(ET.fromstring(raw).itertext())
        for name, raw in leg_files.items()
        if name.endswith(".xhtml") and not name.endswith("nav.xhtml")
    )
    # CRITICAL: zero untranslated note text leaked into legacy translation EPUB
    assert "UNTRANSLATED_REAR_NOTE_TEXT" not in leg_text
    assert "Endnotes" not in leg_text
    # Link pointing to unimported linear="no" note is stripped and reported
    assert leg_rep["footnote_ref_count"] == 0
    assert leg_rep["unmapped_link_count"] >= 1
    assert any("链接" in w for w in leg_rep["warnings"])


# ---------------------------------------------------------------------------
# 3. Multi-paragraph footnote merges into ONE <aside>
# ---------------------------------------------------------------------------

def test_two_paragraph_footnote_merges_into_single_aside():
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>Opening claim.<a id="r1" href="#fn1" epub:type="noteref"><sup>1</sup></a></p>'
            '<p>Second claim.<a id="r2" href="#fn2" epub:type="noteref"><sup>2</sup></a></p>'
            '<aside id="fn1" epub:type="footnote">'
            '<p>First paragraph of note one.</p>'
            '<p>Second paragraph of note one. <a href="#r1">↩</a></p>'
            '</aside>'
            '<aside id="fn2" epub:type="footnote">'
            '<p>Single paragraph of note two. <a href="#r2">↩</a></p>'
            '</aside>'
        )},
    ], title="Multi Para Footnote")
    state = _make_state(source, "job-e3-multipara")
    translations = [
        "第一章",
        "开篇论点。1",
        "第二论点。2",
        "注释一第一段。",
        "注释一第二段。↩",
        "注释二单段。↩",
    ]
    state["pairs"] = [{"source": s, "target": t} for s, t in zip(state["paras"], translations)]
    epub_bytes, rep = build_translation_epub(state, source)
    files = _unzip(epub_bytes)
    _assert_no_dangling_hrefs(files)

    root = ET.fromstring(files["EPUB/chapter-0001.xhtml"])
    asides = list(root.iter(f"{XHTML}aside"))
    assert len(asides) == 2, f"expected 2 <aside> elements (merged fn1 + fn2), got {len(asides)}"
    aside1_text = "".join(asides[0].itertext())
    assert "注释一第一段。" in aside1_text and "注释一第二段。" in aside1_text
    assert len(list(asides[0].iter(f"{XHTML}p"))) == 2
    aside2_text = "".join(asides[1].itertext())
    assert "注释二单段。" in aside2_text
    assert rep["footnote_ref_count"] == 2
    assert rep["footnote_backlink_count"] == 2


# ---------------------------------------------------------------------------
# 4. One footnote cited by two chapters: unique fnrefs & NO fabricated extra backlinks
# ---------------------------------------------------------------------------

def test_shared_footnote_cited_by_two_chapters_keeps_unique_fnrefs_and_exact_source_backlinks():
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>Chapter one cites shared note.<a id="r1" href="notes.xhtml#fn1" epub:type="noteref"><sup>1</sup></a></p>'
        )},
        {"href": "ch2.xhtml", "body": (
            '<h1>Chapter 2</h1>'
            '<p>Chapter two also cites shared note.<a id="r2" href="notes.xhtml#fn1" epub:type="noteref"><sup>1</sup></a></p>'
        )},
        {"href": "notes.xhtml", "body": (
            '<h1>Notes</h1>'
            '<aside id="fn1" epub:type="footnote"><p>Shared note body. <a href="ch1.xhtml#r1">↩</a></p></aside>'
        )},
    ], title="Shared Footnote")
    state = _make_state(source, "job-e3-shared-fn")
    translations = [
        "第一章",
        "第一章引用共享注释。1",
        "第二章",
        "第二章同样引用共享注释。1",
        "注释",
        "共享注释正文。↩",
    ]
    state["pairs"] = [{"source": s, "target": t} for s, t in zip(state["paras"], translations)]
    epub_bytes, rep = build_translation_epub(state, source)
    files = _unzip(epub_bytes)
    _assert_no_dangling_hrefs(files)

    links = _all_links(files)
    noterefs = [lk for lk in links if lk["epub_type"] == "noteref"]
    backlinks = [lk for lk in links if lk["epub_type"] == "backlink"]
    assert len(noterefs) == 2
    assert noterefs[0]["id"] != noterefs[1]["id"]
    assert noterefs[0]["file"] != noterefs[1]["file"]
    # Both citations point to the same footnote aside
    assert noterefs[0]["href"] == noterefs[1]["href"]
    # Director refinement #3: source has 1 backlink -> export has EXACTLY 1 backlink pointing to first citation
    assert len(backlinks) == 1
    bf, ref_el = _resolve_target(files, backlinks[0]["file"], backlinks[0]["href"])
    assert bf == noterefs[0]["file"]
    assert ref_el is not None and ref_el.get("id") == noterefs[0]["id"]
    assert rep["footnote_ref_count"] == 2
    assert rep["footnote_backlink_count"] == 1


# ---------------------------------------------------------------------------
# 5. Model drops ⟦fn1⟧ -> safe noteref-appended without turning prose numbers into links
# ---------------------------------------------------------------------------

def test_dropped_fn_placeholder_appends_safely_without_touching_prose_digits(monkeypatch):
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>In 1945 he had 1 son.<a id="r1" href="#fn1" epub:type="noteref"><sup>1</sup></a></p>'
            '<aside id="fn1" epub:type="footnote"><p>Biographical note. <a href="#r1">↩</a></p></aside>'
        )},
    ], title="Dropped FN Marker")
    state = _make_state(source, "job-e3-dropped-fn")

    def dropping_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        assert "⟦fn1⟧" in user_prompt
        return json.dumps([
            "第一章",
            "1945年他有1个儿子。",  # Model dropped ⟦fn1⟧ completely
            "生平注释。↩",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", dropping_llm)
    out = core.translate_stage(
        state, "job-e3-dropped-fn", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    assert out["pairs"][1]["target"] == "1945年他有1个儿子。"
    assert "⟦" not in out["pairs"][1]["target"]

    epub_bytes, rep = build_translation_epub(out, source)
    files = _unzip(epub_bytes)
    _assert_no_dangling_hrefs(files)
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "1945年他有1个儿子。" in ch_xml
    assert "noteref-appended" in ch_xml
    assert rep["footnote_ref_appended_count"] == 1
    assert any("脚注标号" in w for w in rep["warnings"])


# ---------------------------------------------------------------------------
# 6. Batch without noterefs or emphasis keeps system & user prompt byte-for-byte identical
# ---------------------------------------------------------------------------

def test_batch_without_noterefs_has_byte_identical_prompt():
    from folith.engine import quality_tuning as _qt

    plain_segments = ["The harbour was calm that morning.", "A small boat crossed the bay."]
    baseline_sys = _qt.build_translator_system(
        "", "", "简体中文", source_text="\n".join(plain_segments)
    )
    captured: list[tuple[str, str]] = []

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        captured.append((sys_prompt, user_prompt))
        return json.dumps(["那天早上港口风平浪静。", "一艘小船横渡海湾。"], ensure_ascii=False)

    targets = core.translate_batch(
        plain_segments, [], [], "", "", "简体中文",
        "DeepSeek", "sk-test", "deepseek-chat",
        call_llm_fn=fake_llm,
    )
    assert targets == ["那天早上港口风平浪静。", "一艘小船横渡海湾。"]
    assert captured[0][0] == baseline_sys
    assert "⟦" not in captured[0][0] and "⟦" not in captured[0][1]
    assert "角标占位" not in captured[0][0]
