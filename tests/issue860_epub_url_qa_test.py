"""#860: EPUB display URLs, real hrefs and whole-segment bare domains.

The first two tests deliberately go through the real EPUB importer and the
normal ``core.check_translation_batch`` entry point.  They are not helper-only
tests: the paragraph containing U+200B and the ``href`` metadata both come from
the fixture archive, and the second test fails unless the checker compares the
translation with the actual href rather than the visible text.
"""
from __future__ import annotations

import io
import json
import zipfile

import core
from folith import translation_candidates as candidates


def _epub(*paragraphs: str) -> bytes:
    body = "".join(paragraphs)
    xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head>'
        f"<body>{body}</body></html>")
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:title>t</dc:title><dc:language>en</dc:language></metadata>"
        '<manifest><item id="c" href="c.xhtml" '
        'media-type="application/xhtml+xml"/></manifest>'
        '<spine><itemref idref="c"/></spine></package>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="EPUB/content.opf"/></rootfiles>'
            "</container>")
        archive.writestr("EPUB/content.opf", opf)
        archive.writestr("EPUB/c.xhtml", xhtml)
    return buffer.getvalue()


def _import(*paragraphs: str):
    text, _warnings, report = core.extract_document_paragraphs_with_report(
        "book.epub", _epub(*paragraphs))
    return text, report


def test_epub_import_keeps_the_visible_break_and_qa_uses_the_clean_href():
    source, report = _import(
        '<p>See <a href="https://example.org/1234">'
        "https://example.org/\u200b1234</a> for details.</p>",
        "<p>example.org</p>")
    bare = source[1]
    assert len(source) == 2
    # The importer must not rewrite the source display text.
    assert "\u200b" in source[0]
    assert bare == "example.org"
    assert report["source_links"] == [
        {"text": "https://example.org/\u200b1234",
         "href": "https://example.org/1234", "paragraph": 0},
    ]

    findings = core.check_translation_batch(
        source,
        ["详情见 https://example.org/1234 。", "example.org"],
        [], "简体中文", source_links=report["source_links"])
    assert findings == []


def test_epub_href_is_the_comparison_target_not_just_the_visible_text():
    source, report = _import(
        '<p>See <a href="https://example.org/9999">'
        "https://example.org/\u200b1234</a> for details.</p>")
    source = source[0]
    links = report["source_links"]

    wrong_destination = core.check_translation_batch(
        [source], ["详情见 https://example.org/1234 。"], [], "简体中文",
        source_links=links)
    assert any(f.get("category") == "format_integrity"
               and f.get("kind") == "url" for f in wrong_destination)

    real_destination = core.check_translation_batch(
        [source], ["详情见 https://example.org/9999 。"], [], "简体中文",
        source_links=links)
    assert real_destination == []


def test_duplicate_visible_urls_do_not_borrow_another_paragraphs_href():
    source, report = _import(
        '<p>First see <a href="https://example.org/one">'
        "https://example.org/alias</a> for details.</p>",
        '<p>Second see <a href="https://example.org/two">'
        "https://example.org/alias</a> for details.</p>")
    assert [link["href"] for link in report["source_links"]] == [
        "https://example.org/one", "https://example.org/two"]

    # The same display text has two destinations.  With no paragraph context in
    # the QA payload, the second paragraph's href must not satisfy the first.
    findings = core.check_translation_batch(
        [source[0]], ["详情见 https://example.org/two 。"], [], "简体中文",
        source_links=report["source_links"])
    assert any(f.get("category") == "format_integrity"
               and f.get("kind") == "url" for f in findings)

    # Ambiguity falls back to the visible URL, which is what both paragraphs
    # actually display.
    visible = core.check_translation_batch(
        [source[0]], ["详情见 https://example.org/alias 。"], [], "简体中文",
        source_links=report["source_links"])
    assert visible == []


def test_url_changes_still_report_without_href_metadata():
    source = "See https://example.org/report?id=7 for details."
    for target in (
            "详情见 https://example.net/report?id=7 。",
            "详情见 https://example.org/other?id=7 。",
            "详情见 https://example.org/report?id=8 。"):
        findings = core.check_translation_batch([source], [target], [], "简体中文")
        assert any(f.get("category") == "format_integrity"
                   and f.get("kind") == "url" for f in findings), target
    kept = core.check_translation_batch(
        [source], ["详情见 https://example.org/report?id=7 。"], [], "简体中文")
    assert kept == []

    # A longer domain is not a prefix match, while sentence punctuation after
    # the same URL is fine.
    assert core.check_translation_batch(
        ["See https://example.org for details."],
        ["详情见 https://example.org.cn 。"], [], "简体中文")
    assert core.check_translation_batch(
        ["See https://example.org for details."],
        ["详情见 https://example.org。"], [], "简体中文") == []


def test_complete_url_tokens_reject_suffixes_that_look_like_punctuation():
    for source, target in (
            ("See https://example.org for details.",
             "详情见 https://example.org.invalid 。"),
            ("See https://example.org/report for details.",
             "详情见 https://example.org/report.pdf 。"),
            ("See https://example.org/report?id=7 for details.",
             "详情见 https://example.org/report?id=7;page=2 。")):
        findings = core.check_translation_batch([source], [target], [], "简体中文")
        assert any(f.get("category") == "format_integrity"
                   and f.get("kind") == "url" for f in findings), target

    # Sentence-final period/comma belongs to the prose, not the URL; quotes
    # likewise delimit the link instead of extending it.
    for target in (
            "详情见 https://example.org. 。",
            "详情见 https://example.org, 。",
            "详情见 “https://example.org”。"):
        assert core.check_translation_batch(
            ["See https://example.org for details."], [target], [],
            "简体中文") == [], target

    # PRESERVE_RE may put the sentence period/comma in the source token; it is
    # still the same link.
    assert core.check_translation_batch(
        ["See https://example.org."], ["详情见 https://example.org 。"], [],
        "简体中文") == []
    assert core.check_translation_batch(
        ["See https://example.org,"], ["详情见 https://example.org 。"], [],
        "简体中文") == []


def test_bare_domain_is_allowed_but_a_changed_domain_still_reports():
    assert core.check_translation_batch(["example.org"], ["example.org"], [],
                                        "简体中文") == []
    findings = core.check_translation_batch(["example.org"], ["example.com"], [],
                                            "简体中文")
    assert any(f.get("category") == "format_integrity"
               and f.get("kind") == "url" for f in findings)


def test_normal_copy_and_untranslated_headings_still_fire():
    for source in ("Keep this text now.", "Introduction to the volume", "Another line goes here."):
        findings = core.check_translation_batch([source], [source], [], "简体中文")
        assert any(f.get("category") == "translation_completion" for f in findings), source


# ---------------------------------------------------------------------------
# #860 consumers: the same saved href metadata must reach every QA path.
# ---------------------------------------------------------------------------

VISIBLE_HREF = "https://example.org/\u200b1234"
REAL_HREF = "https://example.org/9999"


def _epub_job(tmp_path, monkeypatch, job_id: str, target: str):
    """Save one imported EPUB paragraph with a visible URL and a real href."""
    source, report = _import(
        f'<p>See <a href="{REAL_HREF}">{VISIBLE_HREF}</a> for details.</p>')
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state(f"{job_id}.epub")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "paras": list(source),
        "pairs": [{
            "source": source[0],
            "target": target,
            "reviewed": False,
            "review_status": "not_reviewed",
            "target_provenance": "generated",
            "from_tm": False,
        }],
        "target_lang": "简体中文",
        "use_tm": False,
        "extraction_report": report,
    })
    core.save_job_state(job_id, state)
    return source, report, state


def test_targeted_retranslation_candidate_uses_the_saved_epub_href(
        tmp_path, monkeypatch):
    job_id = "epub-candidate"
    _source, _report, _state = _epub_job(
        tmp_path, monkeypatch, job_id, "详情见 https://example.org/1234 。")
    calls = []

    def llm(provider, api_key, model, system_prompt, user_prompt,
            temperature=0.1, **extra):
        calls.append((system_prompt, user_prompt))
        return json.dumps([f"详情见 {REAL_HREF} 。"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", llm)
    state, created = core.retranslate_segments(
        job_id, [0], "DeepSeek", "k", "model", "简体中文")

    records = candidates.pending_records(state)
    assert created == [0]
    assert len(records) == 1
    assert records[0]["candidate_target"] == f"详情见 {REAL_HREF} 。"
    # Without the saved href this URL comparison reports actionable and the
    # candidate path spends a second request on repair.
    assert records[0]["checks"] == {
        "blocking": 0, "actionable": 0, "informational": 0}
    assert len(calls) == 1


def test_manual_review_batch_uses_the_saved_epub_href(tmp_path, monkeypatch):
    job_id = "epub-manual-review"
    _source, _report, _state = _epub_job(
        tmp_path, monkeypatch, job_id, f"详情见 {REAL_HREF} 。")

    state, result = core.review_translation_segments(
        job_id, [0], "p", "k", "m", "简体中文",
        call_llm_fn=lambda *args, **kwargs: "[]")

    assert result["reviewed_segment_ids"] == [0]
    assert state["pairs"][0]["review_status"] == "reviewed_clean"


def test_batch_review_suggestion_uses_the_saved_epub_href(tmp_path, monkeypatch):
    source, report, state = _epub_job(
        tmp_path, monkeypatch, "epub-batch-review",
        "详情见 https://example.org/1234 。")
    pair = dict(state["pairs"][0])
    suggested = f"详情见 {REAL_HREF} 。"
    deterministic = core.check_translation_batch(
        [source[0]], [pair["target"]], [], "简体中文",
        source_links=report["source_links"])
    review_context = core._runtime_review_context(
        state, 0, 1, "", "", "简体中文")
    packet = core._translation_evidence.build_runtime_review_packet(
        state, [pair], [0], [], deterministic_checks=deterministic,
        review_context=review_context)
    evidence_index = core._translation_evidence.TranslationEvidenceIndex(
        [source[0]], [pair], [], state.get("document_profile"),
        state.get("document_synopsis"), state.get("section_digests"), [])
    snapshot = core._review_scheduler.BatchReviewSnapshot.create(
        batch_index=0,
        offset=0,
        batch_pairs=[pair],
        glossary=[],
        glossary_text="",
        glossary_ids=[],
        glossary_hash="",
        style_rules="",
        target_lang="简体中文",
        section_profile={},
        deterministic_findings=deterministic,
        blocked_local_indexes=set(),
        review_context=review_context,
        formal_segment_ids=[0],
        evidence_index=evidence_index,
        formal_packet=packet,
        paras=list(source),
        committed_pairs=[dict(pair)],
        findings_all=[],
        document_profile=state.get("document_profile") or {},
        document_synopsis=state.get("document_synopsis") or {},
        section_digests=state.get("section_digests") or [],
        state_ref=state,
    )
    calls = []

    def reviewer(provider, api_key, model, system_prompt, user_prompt,
                 temperature=0.1, **extra):
        calls.append((system_prompt, user_prompt))
        if len(calls) == 1:
            return json.dumps({
                "findings": [{
                    "segment_id": 0,
                    "category": "semantic_accuracy",
                    "severity": "actionable",
                    "summary": "链接目标需要按真实 href 保留",
                    "explanation": "建议译文使用 EPUB 记录的真实 href。",
                    "recommendation": "保留真实目标地址。",
                    "suggested_target": suggested,
                }],
                "evidence_requests": [],
            }, ensure_ascii=False)
        return json.dumps({"findings": [], "evidence_requests": []})

    result = core._formal_review.execute_batch_review(
        snapshot, reviewer, {"provider": "p", "api_key": "k", "model": "m"},
        "epub-batch-review", True)

    assert result.accepted_suggestions == {0: suggested}
    accepted = [item for item in result.repair_overlays
                if item.get("status") == "accepted"]
    assert accepted and accepted[0]["deterministic_findings"] == []
    assert len(calls) == 2, "clean recheck must reach the blind confirmation round"
