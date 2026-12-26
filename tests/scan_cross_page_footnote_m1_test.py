"""Synthetic M1 tests for cross-page scanned body interrupted by footnotes/captions (#970).

Uses purely synthetic ``SemanticBlock`` sequences and blank PyMuPDF pages — no
network calls, no vision/translation models, and no real book assets.
"""
from __future__ import annotations

import random
import threading

import fitz
import pytest

import core
from folith.document_ir import PageEnvelope, PageUnderstanding, SemanticBlock
from folith.document_understanding import (
    PageFailed,
    VisualDocumentAssembler,
    _continues_across_page,
    _join_continuation,
)
from folith.spatial_index import SpatialTextIndex, align_blocks
from folith.streaming_ingest import ScanStream


def _blank_pdf(pages: int) -> bytes:
    with fitz.open() as doc:
        for _ in range(pages):
            doc.new_page(width=200, height=300)
        return doc.tobytes()


def _assemble_with_snapshots(pages: list[list[SemanticBlock]]):
    asm = VisualDocumentAssembler("synth.pdf")
    snapshots: list[list[str]] = []
    for idx, blocks in enumerate(pages):
        env = PageEnvelope("synth.pdf", f"p{idx + 1}", idx, 200, 300, 0)
        sem = PageUnderstanding(blocks, "vlm", {"model": "synthetic"})
        sp = SpatialTextIndex(env.page_id)
        asm.add_page(env, (sem, align_blocks(env, blocks, sp), sp, 0.0))
        committed = asm.committed_paragraph_count()
        snapshots.append(list(asm.paragraphs[:committed]))
    final_paras, doc = asm.finish()
    return snapshots, final_paras, doc


class _StaticPageProvider:
    """Offline synthetic vision provider returning fixed SemanticBlocks per page."""

    cache_identity = None

    def __init__(
        self,
        pages: list[list[SemanticBlock]],
        gates: dict[int, threading.Event] | None = None,
    ):
        self._pages = pages
        self._gates = dict(gates or {})

    def understand_page(self, envelope):
        gate = self._gates.get(envelope.page_index)
        if gate is not None:
            gate.wait(timeout=10.0)
        return PageUnderstanding(
            list(self._pages[envelope.page_index]),
            "vlm",
            {"model": "synthetic"},
        )


def _stream_first_window_and_final(pages: list[list[SemanticBlock]]):
    data = _blank_pdf(len(pages))
    release_page_two = threading.Event()
    stream = ScanStream(
        "synth.pdf",
        data,
        _StaticPageProvider(pages, gates={1: release_page_two}),
        workers=1,
        first_window_pages=1,
        window_pages=1,
    )
    try:
        stream.wait_for_pages(1)
        first_snap = stream.snapshot()
        release_page_two.set()
        stream.wait_for_pages(len(pages))
        while not stream.finished:
            stream.wait_for_pages(len(pages))
        final_snap = stream.snapshot()
        return first_snap, final_snap
    finally:
        release_page_two.set()
        stream.close()


# ---------------------------------------------------------------------------
# Ordinary passing guard tests: scenarios that already behave correctly
# ---------------------------------------------------------------------------


def test_cross_page_continuation_without_footnotes_en_zh_ar_and_hyphen():
    """Without page-bottom footnotes, EN, ZH (no space), AR, and hyphenated word
    breaks already join across pages and defer committing the open paragraph.
    """
    # English
    snaps, final, doc = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "This English paragraph is cut off at the bottom and goes on")],
        [SemanticBlock("paragraph", "into the second page cleanly.")],
    ])
    assert snaps[0] == []
    assert final == ["This English paragraph is cut off at the bottom and goes on into the second page cleanly."]
    assert {s["page_id"] for s in doc["blocks"][0]["source_anchor"]["source_spans"]} == {"p1", "p2"}

    # Chinese (must join without inserting an ASCII space)
    snaps_zh, final_zh, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "这一段中文正文在第一页页底尚未说完而且还要继续")],
        [SemanticBlock("paragraph", "写到第二页才正式结束。")],
    ])
    assert snaps_zh[0] == []
    assert final_zh == ["这一段中文正文在第一页页底尚未说完而且还要继续写到第二页才正式结束。"]

    # Arabic
    snaps_ar, final_ar, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "بدأت هذه الفقرة في أسفل الصفحة الأولى واستمرت دون توقف إلى")],
        [SemanticBlock("paragraph", "الصفحة الثانية حيث اكتملت الجملة بنجاح.")],
    ])
    assert snaps_ar[0] == []
    assert final_ar == [
        "بدأت هذه الفقرة في أسفل الصفحة الأولى واستمرت دون توقف إلى "
        "الصفحة الثانية حيث اكتملت الجملة بنجاح."
    ]

    # Hyphenated word break
    snaps_hy, final_hy, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "The committee carefully reviewed the cross-page recon-")],
        [SemanticBlock("paragraph", "struction rules before publication.")],
    ])
    assert snaps_hy[0] == []
    assert final_hy == ["The committee carefully reviewed the cross-page reconstruction rules before publication."]


def test_explicit_new_paragraph_on_next_page_stays_separate_even_with_footnote():
    """When page 1 closes cleanly and page 2 starts an explicit new paragraph,
    the two body paragraphs stay separate and the footnote stays intact.
    """
    _snaps, final, _doc = _assemble_with_snapshots([
        [
            SemanticBlock("paragraph", "First paragraph ends properly at the bottom of page one."),
            SemanticBlock("footnote", "1. Reference note."),
        ],
        [
            SemanticBlock(
                "paragraph",
                "Second paragraph is explicitly a new paragraph.",
                continues_previous=False,
            ),
        ],
    ])
    assert final == [
        "First paragraph ends properly at the bottom of page one.",
        "1. Reference note.",
        "Second paragraph is explicitly a new paragraph.",
    ]


def test_heading_on_next_page_never_joins_previous_open_paragraph():
    """A heading starting page 2 must never be merged into an open page-1 paragraph."""
    _snaps, final, _doc = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "This paragraph has no period at the bottom of the first page")],
        [SemanticBlock("heading", "Chapter Two")],
    ])
    assert final == [
        "This paragraph has no period at the bottom of the first page",
        "Chapter Two",
    ]


# ---------------------------------------------------------------------------
# M1 cross-page footnote/caption scenarios (formerly xfail)
# ---------------------------------------------------------------------------


def test_en_body_interrupted_by_page_bottom_footnote_joins_and_defers_commit():
    pages = [
        [
            SemanticBlock("paragraph", "This English paragraph is cut off at the bottom and goes on"),
            SemanticBlock("footnote", "1. See chapter two for details."),
        ],
        [
            SemanticBlock("paragraph", "into the second page cleanly."),
        ],
    ]
    snaps, final, doc = _assemble_with_snapshots(pages)
    # Page 1 snapshot must hold both the open body paragraph and its trailing footnote
    assert snaps[0] == []
    assert final == [
        "This English paragraph is cut off at the bottom and goes on into the second page cleanly.",
        "1. See chapter two for details.",
    ]
    blocks_by_id = {b["block_id"]: b for b in doc["blocks"]}
    body_block = blocks_by_id[doc["translation_block_ids"][0]]
    fn_block = blocks_by_id[doc["translation_block_ids"][1]]
    assert {s["page_id"] for s in body_block["source_anchor"]["source_spans"]} == {"p1", "p2"}
    assert {s["page_id"] for s in fn_block["source_anchor"]["source_spans"]} == {"p1"}

    # Streaming ScanStream must agree with non-streaming assembly and never commit broken prefix
    first_snap, final_snap = _stream_first_window_and_final(pages)
    assert first_snap["paragraphs"] == []
    assert final_snap["paragraphs"] == final


def test_three_consecutive_pages_with_footnotes_join_body_and_keep_each_footnote():
    pages = [
        [
            SemanticBlock("paragraph", "First part of a long argument that starts on page one and continues"),
            SemanticBlock("footnote", "1. Note on page one."),
        ],
        [
            SemanticBlock("paragraph", "through the middle of the second page while still developing"),
            SemanticBlock("footnote", "2. Note on page two."),
        ],
        [
            SemanticBlock("paragraph", "and finally concludes on page three."),
            SemanticBlock("footnote", "3. Note on page three."),
        ],
    ]
    snaps, final, doc = _assemble_with_snapshots(pages)
    assert snaps[0] == []
    assert snaps[1] == []
    assert final == [
        "First part of a long argument that starts on page one and continues "
        "through the middle of the second page while still developing "
        "and finally concludes on page three.",
        "1. Note on page one.",
        "2. Note on page two.",
        "3. Note on page three.",
    ]
    blocks_by_id = {b["block_id"]: b for b in doc["blocks"]}
    body_block = blocks_by_id[doc["translation_block_ids"][0]]
    assert {s["page_id"] for s in body_block["source_anchor"]["source_spans"]} == {"p1", "p2", "p3"}


def test_footnote_spanning_across_pages_joins_into_one_footnote():
    pages = [
        [
            SemanticBlock("paragraph", "A complete sentence on page one."),
            SemanticBlock("footnote", "1. This lengthy footnote begins at the bottom of page one and continues"),
        ],
        [
            SemanticBlock("footnote", "onto the second page before finishing properly."),
            SemanticBlock("paragraph", "A new body paragraph on page two."),
        ],
    ]
    snaps, final, doc = _assemble_with_snapshots(pages)
    # Page 1 closed body can commit once known closed, but the open footnote must wait
    assert "1. This lengthy footnote begins at the bottom of page one and continues" not in snaps[0]
    assert final == [
        "A complete sentence on page one.",
        "1. This lengthy footnote begins at the bottom of page one and continues "
        "onto the second page before finishing properly.",
        "A new body paragraph on page two.",
    ]
    blocks_by_id = {b["block_id"]: b for b in doc["blocks"]}
    fn_block = blocks_by_id[doc["translation_block_ids"][1]]
    assert {s["page_id"] for s in fn_block["source_anchor"]["source_spans"]} == {"p1", "p2"}


def test_page_bottom_caption_or_table_source_does_not_break_cross_page_body():
    pages = [
        [
            SemanticBlock("paragraph", "The chart below demonstrates that industrial production expanded rapidly across"),
            SemanticBlock("caption", "Figure 1. Industrial output, 1990-2020. Source: Annual Statistics."),
        ],
        [
            SemanticBlock("paragraph", "all major coastal provinces during the decade."),
        ],
    ]
    snaps, final, _doc = _assemble_with_snapshots(pages)
    assert snaps[0] == []
    assert final == [
        "The chart below demonstrates that industrial production expanded rapidly across "
        "all major coastal provinces during the decade.",
        "Figure 1. Industrial output, 1990-2020. Source: Annual Statistics.",
    ]


def test_zh_body_interrupted_by_page_bottom_footnote_joins_without_space():
    pages = [
        [
            SemanticBlock("paragraph", "这一段中文正文在第一页页底尚未说完而且还要继续"),
            SemanticBlock("footnote", "① 参见前文关于页底脚注的说明。"),
        ],
        [
            SemanticBlock("paragraph", "写到第二页才正式结束。"),
        ],
    ]
    snaps, final, _doc = _assemble_with_snapshots(pages)
    assert snaps[0] == []
    assert final == [
        "这一段中文正文在第一页页底尚未说完而且还要继续写到第二页才正式结束。",
        "① 参见前文关于页底脚注的说明。",
    ]


def test_ar_body_interrupted_by_page_bottom_footnote_joins():
    pages = [
        [
            SemanticBlock("paragraph", "بدأت هذه الفقرة في أسفل الصفحة الأولى واستمرت دون توقف إلى"),
            SemanticBlock("footnote", "١. انظر المرجع الأول في نهاية الفصل."),
        ],
        [
            SemanticBlock("paragraph", "الصفحة الثانية حيث اكتملت الجملة بنجاح."),
        ],
    ]
    snaps, final, _doc = _assemble_with_snapshots(pages)
    assert snaps[0] == []
    assert final == [
        "بدأت هذه الفقرة في أسفل الصفحة الأولى واستمرت دون توقف إلى "
        "الصفحة الثانية حيث اكتملت الجملة بنجاح.",
        "١. انظر المرجع الأول في نهاية الفصل.",
    ]


def test_hyphenated_word_break_interrupted_by_footnote_rejoins_word():
    pages = [
        [
            SemanticBlock("paragraph", "The committee carefully reviewed the cross-page recon-"),
            SemanticBlock("footnote", "1. Drafted in March 2026."),
        ],
        [
            SemanticBlock("paragraph", "struction rules before publication."),
        ],
    ]
    snaps, final, _doc = _assemble_with_snapshots(pages)
    assert snaps[0] == []
    assert final == [
        "The committee carefully reviewed the cross-page reconstruction rules before publication.",
        "1. Drafted in March 2026.",
    ]


# ---------------------------------------------------------------------------
# Top-of-page caption, 4 ScanStream + _commit_scan_stream resume cases,
# streaming vs non-streaming parity, and 300-doc regression parity
# ---------------------------------------------------------------------------


def test_top_of_next_page_caption_skips_only_when_previous_body_clearly_open():
    """A figure+caption at the top of page 2 does not break a clearly unfinished
    body paragraph from page 1, but a closed or ambiguous page-1 line stays separate.
    """
    # Clearly open body on page 1 -> skip page-2 leading figure/caption and join
    open_pages = [
        [SemanticBlock("paragraph", "The experiment confirmed that under high pressure the alloy slowly")],
        [
            SemanticBlock("figure", ""),
            SemanticBlock("caption", "Figure 2. Cross-section of the alloy specimen."),
            SemanticBlock("paragraph", "deforms along grain boundaries before fracturing."),
        ],
    ]
    snaps_open, final_open, doc_open = _assemble_with_snapshots(open_pages)
    assert snaps_open[0] == []
    assert final_open == [
        "The experiment confirmed that under high pressure the alloy slowly "
        "deforms along grain boundaries before fracturing.",
        "Figure 2. Cross-section of the alloy specimen.",
    ]
    blocks_by_id = {b["block_id"]: b for b in doc_open["blocks"]}
    body_blk = blocks_by_id[doc_open["translation_block_ids"][0]]
    assert {s["page_id"] for s in body_blk["source_anchor"]["source_spans"]} == {"p1", "p2"}

    # Closed body on page 1 -> conservative, do NOT skip caption
    closed_pages = [
        [SemanticBlock("paragraph", "The experiment ended cleanly at room temperature.")],
        [
            SemanticBlock("caption", "Figure 2. Experimental apparatus."),
            SemanticBlock("paragraph", "Further observations were recorded later."),
        ],
    ]
    _snaps_c, final_c, _ = _assemble_with_snapshots(closed_pages)
    assert final_c == [
        "The experiment ended cleanly at room temperature.",
        "Figure 2. Experimental apparatus.",
        "Further observations were recorded later.",
    ]

    # Ambiguous short unpunctuated line on page 1 -> conservative, do NOT skip caption
    short_pages = [
        [SemanticBlock("paragraph", "Short label")],
        [
            SemanticBlock("caption", "Figure 2. Experimental apparatus."),
            SemanticBlock("paragraph", "continues below without clear openness."),
        ],
    ]
    _snaps_s, final_s, _ = _assemble_with_snapshots(short_pages)
    assert final_s == [
        "Short label",
        "Figure 2. Experimental apparatus.",
        "continues below without clear openness.",
    ]


def _run_stream_commit(pages, *, known_paragraphs=None, initial_state=None, late_pages=None):
    data = _blank_pdf(len(pages))
    state = initial_state if initial_state is not None else core.new_job_state("scan.pdf")
    if known_paragraphs is not None and not state.get("source_paragraphs"):
        state["source_paragraphs"] = list(known_paragraphs)
        state["source_paras"] = list(known_paragraphs)
        state["paras"] = list(known_paragraphs)
        state["segmentation"] = {
            "mode": "paragraph",
            "input_paragraph_count": len(known_paragraphs),
            "split_paragraph_count": 0,
            "preserved_paragraph_count": len(known_paragraphs),
            "output_segment_count": len(known_paragraphs),
            "paragraph_ranges": [
                {"paragraph_index": i, "start": i, "end": i + 1, "separators": []}
                for i in range(len(known_paragraphs))
            ],
        }
        state["segment_source_spans"] = [[] for _ in known_paragraphs]
        state["segment_source_marks"] = [[] for _ in known_paragraphs]
    stream = ScanStream(
        "scan.pdf",
        data,
        _StaticPageProvider(pages),
        workers=1,
        first_window_pages=1,
        window_pages=1,
        late_pages=late_pages,
        known_paragraphs=known_paragraphs,
    )
    try:
        previous_pages = int(((state.get("streaming_ingest") or {}).get("pages_done") or 0))
        start_target = max(1, previous_pages)
        for target in range(start_target, len(pages) + 1):
            stream.wait_for_pages(target)
            snap = stream.snapshot()
            core._commit_scan_stream(
                state,
                snap,
                filename="scan.pdf",
                facts={"pages": len(pages)},
                segmentation_mode="paragraph",
                ocr_mode="force",
                warnings=[],
            )
        while not stream.finished:
            stream.wait_for_pages(len(pages))
        final_snap = stream.snapshot()
        core._commit_scan_stream(
            state,
            final_snap,
            filename="scan.pdf",
            facts={"pages": len(pages)},
            segmentation_mode="paragraph",
            ocr_mode="force",
            warnings=[],
        )
        return state, final_snap
    finally:
        stream.close()


def test_resume_from_legacy_prefix_body_and_footnote_when_next_page_has_fn_cont_then_body_cont():
    """Legacy job stopped at [half_body, open_footnote]; next page has
    [footnote_cont, body_cont].  Must keep committed prefix verbatim without raising.
    """
    half_body = "This English paragraph is cut off at the bottom and goes on"
    open_fn = "1. This lengthy footnote begins at the bottom of page one and continues"
    fn_cont = "onto the second page before finishing properly."
    body_cont = "into the second page cleanly."
    pages = [
        [SemanticBlock("paragraph", half_body), SemanticBlock("footnote", open_fn)],
        [SemanticBlock("footnote", fn_cont), SemanticBlock("paragraph", body_cont)],
    ]
    committed = [half_body, open_fn]
    state, _snap = _run_stream_commit(pages, known_paragraphs=committed)
    assert state["source_paragraphs"][:2] == committed
    assert state["source_paragraphs"] == [half_body, open_fn, fn_cont, body_cont]
    assert len(state["paras"]) == 4


def test_resume_from_legacy_prefix_body_and_footnote_when_next_page_has_body_cont_only():
    """Legacy job stopped at [half_body, footnote]; next page has only [body_cont]."""
    half_body = "This English paragraph is cut off at the bottom and goes on"
    fn1 = "1. Reference note on page one."
    body_cont = "into the second page cleanly."
    pages = [
        [SemanticBlock("paragraph", half_body), SemanticBlock("footnote", fn1)],
        [SemanticBlock("paragraph", body_cont)],
    ]
    committed = [half_body, fn1]
    state, _snap = _run_stream_commit(pages, known_paragraphs=committed)
    assert state["source_paragraphs"][:2] == committed
    assert state["source_paragraphs"] == [half_body, fn1, body_cont]
    assert len(state["paras"]) == 3


def test_resume_from_new_m1_committed_boundary_matches_uninterrupted():
    """Resuming from a new-logic committed prefix preserves prefix verbatim and
    still joins subsequent cross-page paragraphs cleanly.
    """
    pages = [
        [
            SemanticBlock("paragraph", "First paragraph starts on page one and continues"),
            SemanticBlock("footnote", "1. First page footnote."),
        ],
        [
            SemanticBlock("paragraph", "to finish on page two."),
            SemanticBlock("paragraph", "Second paragraph starts on page two and keeps going"),
            SemanticBlock("footnote", "2. Second page footnote."),
        ],
        [
            SemanticBlock("paragraph", "onto page three where it ends."),
        ],
    ]
    # Run pass 1 and stop deterministically right after page 2 commits [first_joined, fn1]
    data = _blank_pdf(len(pages))
    state = core.new_job_state("scan.pdf")
    release_page_three = threading.Event()
    s1 = ScanStream(
        "scan.pdf", data, _StaticPageProvider(pages, gates={2: release_page_three}),
        workers=1, first_window_pages=2, window_pages=1,
    )
    try:
        s1.wait_for_pages(2)
        snap2 = s1.snapshot()
        assert snap2["finished"] is False
        core._commit_scan_stream(
            state, snap2, filename="scan.pdf", facts={"pages": len(pages)},
            segmentation_mode="paragraph", ocr_mode="force", warnings=[],
        )
    finally:
        release_page_three.set()
        s1.close()

    prefix = list(state["source_paragraphs"])
    assert prefix == [
        "First paragraph starts on page one and continues to finish on page two.",
        "1. First page footnote.",
    ]

    # Resume with known_paragraphs=prefix on all 3 pages
    resumed_state, _final_snap = _run_stream_commit(
        pages, known_paragraphs=prefix, initial_state=state,
    )
    assert resumed_state["source_paragraphs"][:len(prefix)] == prefix
    assert resumed_state["source_paragraphs"] == [
        "First paragraph starts on page one and continues to finish on page two.",
        "1. First page footnote.",
        "Second paragraph starts on page two and keeps going onto page three where it ends.",
        "2. Second page footnote.",
    ]


def test_resume_with_failed_page_later_recovered_via_late_pass():
    """A page that failed on pass 1 and is recovered later must not mutate the
    committed prefix and must append its paragraphs without loss or duplication.
    """
    pages = [
        [
            SemanticBlock("paragraph", "Page one paragraph ends without a period at the bottom"),
            SemanticBlock("footnote", "1. Page one note."),
        ],
        [
            SemanticBlock("paragraph", "Page two recovered text that was missing earlier."),
            SemanticBlock("footnote", "2. Page two note."),
        ],
        [
            SemanticBlock("paragraph", "Page three independent paragraph."),
        ],
    ]

    class _FailOnceProvider:
        cache_identity = None

        def __init__(self, fail_page: int | None):
            self.fail_page = fail_page

        def understand_page(self, envelope):
            if self.fail_page is not None and envelope.page_index == self.fail_page:
                from folith.document_understanding import DocumentUnderstandingError

                raise DocumentUnderstandingError(
                    "transient timeout",
                    diagnostics={"error_code": "timeout", "http_status": 504},
                )
            return PageUnderstanding(list(pages[envelope.page_index]), "vlm", {"model": "synthetic"})

    data = _blank_pdf(len(pages))
    state = core.new_job_state("scan.pdf")
    s1 = ScanStream(
        "scan.pdf", data, _FailOnceProvider(fail_page=1),
        workers=1, first_window_pages=3, window_pages=3,
    )
    try:
        while not s1.finished:
            s1.wait_for_pages(len(pages))
        snap1 = s1.snapshot()
        core._commit_scan_stream(
            state, snap1, filename="scan.pdf", facts={"pages": len(pages)},
            segmentation_mode="paragraph", ocr_mode="force", warnings=[],
        )
    finally:
        s1.close()

    prefix = list(state["source_paragraphs"])
    assert prefix == [
        "Page one paragraph ends without a period at the bottom",
        "1. Page one note.",
        "Page three independent paragraph.",
    ]
    assert [row["page"] for row in snap1["failed_pages"]] == [2]

    # Resume with page 2 scheduled as late_pages and now succeeding
    s2 = ScanStream(
        "scan.pdf", data, _FailOnceProvider(fail_page=None),
        workers=1, first_window_pages=3, window_pages=3,
        late_pages={1: {"page": 2, "code": "timeout"}},
        known_paragraphs=prefix,
    )
    try:
        while not s2.finished:
            s2.wait_for_pages(len(pages))
        snap2 = s2.snapshot()
        core._commit_scan_stream(
            state, snap2, filename="scan.pdf", facts={"pages": len(pages)},
            segmentation_mode="paragraph", ocr_mode="force", warnings=[],
        )
    finally:
        s2.close()

    assert state["source_paragraphs"][:len(prefix)] == prefix
    assert state["source_paragraphs"] == [
        "Page one paragraph ends without a period at the bottom",
        "1. Page one note.",
        "Page three independent paragraph.",
        "Page two recovered text that was missing earlier.",
        "2. Page two note.",
    ]
    assert state["streaming_ingest"]["paragraph_pages"] == [0, 0, 2, 1, 1]


def test_streaming_and_non_streaming_agree_on_paragraphs_pages_and_spans_with_footnotes():
    """Streaming ScanStream + _commit_scan_stream must produce the exact same
    paragraphs, paragraph_pages, and page spans as non-streaming assembly.
    """
    pages = [
        [
            SemanticBlock("heading", "Part I"),
            SemanticBlock("paragraph", "This body paragraph starts on page one and continues"),
            SemanticBlock("footnote", "1. First page note."),
        ],
        [
            SemanticBlock("caption", "Figure 1. Overview diagram."),
            SemanticBlock("paragraph", "across page two after the top figure and still goes on"),
            SemanticBlock("footnote", "2. Second page note that also spans"),
        ],
        [
            SemanticBlock("footnote", "into the third page before closing."),
            SemanticBlock("paragraph", "to finish cleanly on page three."),
        ],
    ]
    _snaps, non_stream_paras, non_stream_doc = _assemble_with_snapshots(pages)
    stream_state, final_snap = _run_stream_commit(pages)

    assert stream_state["source_paragraphs"] == non_stream_paras
    assert final_snap["paragraphs"] == non_stream_paras

    non_stream_blocks = {b["block_id"]: b for b in non_stream_doc["blocks"]}
    non_stream_pages = [
        {s["page_id"] for s in non_stream_blocks[bid]["source_anchor"]["source_spans"]}
        for bid in non_stream_doc["translation_block_ids"]
    ]
    stream_pages = [
        {s["page_id"] for s in spans}
        for spans in stream_state["segment_source_spans"]
    ]
    assert stream_pages == non_stream_pages


def _legacy_single_tail_assemble(pages_with_flags):
    """Exact pre-M1 single-tail assembler for 300-doc parity checking (no footnote/caption)."""
    untranslated = frozenset({"header", "footer", "page_number", "figure"})
    paragraphs: list[str] = []
    paragraph_pages: list[int] = []
    span_pages: list[set[str]] = []
    committed_history: list[int] = []
    tail = None

    for page_idx, entry in enumerate(pages_with_flags):
        pid = f"p{page_idx + 1}"
        if entry == "failed" or entry is None:
            tail = None
            committed_history.append(len(paragraphs))
            continue
        blocks, late = entry
        if late:
            tail = None
        first_trans = next(
            (i for i, b in enumerate(blocks) if b.text and b.type not in untranslated),
            None,
        )
        for order, block in enumerate(blocks):
            translatable = bool(block.text) and block.type not in untranslated
            joins = (
                tail is not None
                and translatable
                and block.type == "paragraph"
                and order == first_trans
                and _continues_across_page(tail[0], tail[2], block)
            )
            if joins:
                old_text, p_i, _ = tail
                new_text = _join_continuation(old_text, block.text)
                paragraphs[p_i] = new_text
                span_pages[p_i].add(pid)
                tail = (new_text, p_i, block.continues_next)
                continue
            if block.type == "table":
                for cell in block.cells:
                    if cell["text"].strip():
                        paragraphs.append(cell["text"])
                        paragraph_pages.append(page_idx)
                        span_pages.append({pid})
                tail = None
            elif translatable:
                paragraphs.append(block.text)
                paragraph_pages.append(page_idx)
                span_pages.append({pid})
                tail = (block.text, len(paragraphs) - 1, block.continues_next) if block.type == "paragraph" else None
        committed = len(paragraphs) - 1 if (tail is not None and tail[1] == len(paragraphs) - 1) else len(paragraphs)
        committed_history.append(committed)
    return paragraphs, paragraph_pages, span_pages, committed_history


def test_300_random_books_without_footnotes_or_captions_match_legacy_byte_for_byte():
    """300 seeded multi-page synthetic books containing no footnotes or captions
    must yield identical paragraphs, page numbers, source-span page sets, and
    per-page committed counts compared to the pre-M1 single-tail algorithm.
    """
    open_en = [
        "The survey team carefully documented the northern coastal basin and continued",
        "Researchers compared measurements across fourteen stations before concluding",
        "The archival committee reviewed the cross-page recon-",
    ]
    closed_en = [
        "Each region recorded stable temperatures throughout the winter season.",
        "Final figures were verified by two independent auditors.",
        "Short title",
    ]
    cont_en = [
        "to map every tributary along the valley floor.",
        "struction notes with remarkable care.",
        "Then a new sentence began clearly.",
        '"Wait," she replied quietly.',
    ]
    open_zh = ["这一段中文正文在当前页底并没有写完而且仍然需要继续"]
    cont_zh = ["在下一页完整地结束这一段论述。"]

    for seed in range(300):
        rng = random.Random(20260970 + seed)
        num_pages = rng.randint(2, 6)
        spec = []
        for p_idx in range(num_pages):
            roll = rng.random()
            if p_idx > 0 and roll < 0.08:
                spec.append("failed")
                continue
            if p_idx > 0 and roll < 0.14:
                spec.append(None)
                continue
            blocks: list[SemanticBlock] = []
            if rng.random() < 0.5:
                blocks.append(SemanticBlock("page_number", str(p_idx + 1)))
            if rng.random() < 0.25:
                blocks.append(SemanticBlock("header", f"Running Head {p_idx + 1}"))
            count = rng.randint(1, 4)
            for b_i in range(count):
                kind = rng.choices(
                    ["paragraph", "heading", "equation", "list_item", "code", "figure"],
                    weights=[65, 10, 6, 8, 5, 6],
                )[0]
                if kind == "figure":
                    blocks.append(SemanticBlock("figure", ""))
                elif kind == "heading":
                    blocks.append(SemanticBlock("heading", f"Section {seed}.{p_idx}.{b_i}"))
                elif kind == "equation":
                    blocks.append(SemanticBlock("equation", "x^2 + y^2 = z^2"))
                elif kind == "list_item":
                    blocks.append(SemanticBlock("list_item", f"- Item {b_i} detail."))
                elif kind == "code":
                    blocks.append(SemanticBlock("code", f"return {b_i}"))
                else:
                    pool = cont_en + cont_zh if b_i == 0 and p_idx > 0 else open_en + closed_en + open_zh
                    text = rng.choice(pool)
                    cp = rng.choice([None, None, True, False])
                    cn = rng.choice([None, None, True, False])
                    blocks.append(SemanticBlock("paragraph", text, continues_previous=cp, continues_next=cn))
            spec.append((blocks, False))

        exp_paras, exp_pages, exp_spans, exp_committed = _legacy_single_tail_assemble(spec)

        asm = VisualDocumentAssembler("parity.pdf")
        got_committed: list[int] = []
        for p_idx, entry in enumerate(spec):
            env = PageEnvelope("parity.pdf", f"p{p_idx + 1}", p_idx, 200, 300, 0)
            if entry == "failed":
                asm.add_page(env, PageFailed(p_idx, env.page_id, "timeout", 504, "timeout"))
            elif entry is None:
                asm.add_page(env, None)
            else:
                blocks, late = entry
                sem = PageUnderstanding(blocks, "vlm", {})
                sp = SpatialTextIndex(env.page_id)
                asm.add_page(env, (sem, align_blocks(env, blocks, sp), sp, 0.0), late=late)
            got_committed.append(asm.committed_paragraph_count())
        got_paras, got_doc = asm.finish()
        got_blocks = {b["block_id"]: b for b in got_doc["blocks"]}
        got_spans = [
            {s["page_id"] for s in got_blocks[bid]["source_anchor"]["source_spans"]}
            for bid in got_doc["translation_block_ids"]
        ]

        assert got_paras == exp_paras, f"seed={seed}: paragraph mismatch"
        assert asm.paragraph_pages == exp_pages, f"seed={seed}: paragraph_pages mismatch"
        assert got_spans == exp_spans, f"seed={seed}: span pages mismatch"
        assert got_committed == exp_committed, f"seed={seed}: committed_paragraph_count mismatch"


# ---------------------------------------------------------------------------
# Distinct footnotes across pages must not merge without explicit positive signals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "next_footnote",
    [
        "〔2〕参见李四《近代史研究》商务印书馆",
        "（2）参见李四《近代史研究》商务印书馆",
        "［2］参见李四《近代史研究》商务印书馆",
        "【2】参见李四《近代史研究》商务印书馆",
        "¹ 参见李四《近代史研究》商务印书馆",
        "² See Jones, Archive of Trade, p. 12",
        "注2：参见李四《近代史研究》商务印书馆",
        "[a] See Jones on the earlier manuscript",
        "a) See Jones on the earlier manuscript",
        "a. See Jones on the earlier manuscript",
        "ii. See Jones on the earlier manuscript",
        "2、参见李四《近代史研究》商务印书馆",
        "2．参见李四《近代史研究》商务印书馆",
        "２．参见李四《近代史研究》商务印书馆",
        "۲. به کتاب دوم مراجعه شود",
        "note 2: See Jones on the earlier manuscript",
    ],
)
def test_distinct_footnotes_with_any_marker_style_never_merge(next_footnote):
    """Unpunctuated footnote on page 1 followed by any recognised footnote marker
    on page 2 must stay two distinct footnotes (even if continues_next=True)."""
    first = "〔1〕参见张三《世界通史稿》北京大学出版社"
    _snaps, final_default, _doc = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "正文第一段。"), SemanticBlock("footnote", first)],
        [SemanticBlock("footnote", next_footnote), SemanticBlock("paragraph", "正文第二段。")],
    ])
    assert final_default == ["正文第一段。", first, next_footnote, "正文第二段。"]

    # Even with a positive continuation signal, a recognised new marker blocks merge
    _snaps_pos, final_pos, _doc_pos = _assemble_with_snapshots([
        [
            SemanticBlock("paragraph", "正文第一段。"),
            SemanticBlock("footnote", first, continues_next=True),
        ],
        [
            SemanticBlock("footnote", next_footnote, continues_previous=True),
            SemanticBlock("paragraph", "正文第二段。"),
        ],
    ])
    assert final_pos == ["正文第一段。", first, next_footnote, "正文第二段。"]


def test_footnote_ending_with_page_number_does_not_merge_unnumbered_next_note():
    """An English bibliographic footnote ending with a page number or year must
    not absorb an unnumbered next-page footnote."""
    first = "1. See Smith, History, p. 4"
    second_upper = "See also Jones on the same point"
    _snaps, final_upper, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "Body one."), SemanticBlock("footnote", first)],
        [SemanticBlock("footnote", second_upper), SemanticBlock("paragraph", "Body two.")],
    ])
    assert final_upper == ["Body one.", first, second_upper, "Body two."]

    # Even lowercase next block must not merge when previous footnote ends with a digit
    second_lower = "and compare Jones on the same point"
    _snaps_l, final_lower, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "Body one."), SemanticBlock("footnote", first)],
        [SemanticBlock("footnote", second_lower), SemanticBlock("paragraph", "Body two.")],
    ])
    assert final_lower == ["Body one.", first, second_lower, "Body two."]


def test_footnote_merges_only_on_four_positive_signals_and_normal_words_not_markers():
    """Verify each of the four positive continuation signals merges a genuine
    cross-page footnote, and normal words like 'a ' or 'in ' are not misread as markers."""
    # Signal 1: explicit continues_previous=True
    _s1, final1, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "Body."), SemanticBlock("footnote", "〔1〕参见张三《通史》第一卷")],
        [SemanticBlock("footnote", "第二章亦有详述。", continues_previous=True)],
    ])
    assert final1 == ["Body.", "〔1〕参见张三《通史》第一卷第二章亦有详述。"]

    # Signal 2: explicit continues_next=True
    _s2, final2, _ = _assemble_with_snapshots([
        [
            SemanticBlock("paragraph", "Body."),
            SemanticBlock("footnote", "〔1〕参见张三《通史》第一卷", continues_next=True),
        ],
        [SemanticBlock("footnote", "第二章亦有详述。")],
    ])
    assert final2 == ["Body.", "〔1〕参见张三《通史》第一卷第二章亦有详述。"]

    # Signal 3: previous footnote ends with hyphen, comma, or ideographic comma
    _s3a, final3a, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "Body."), SemanticBlock("footnote", "1. See the archival recon-")],
        [SemanticBlock("footnote", "struction notes.")],
    ])
    assert final3a == ["Body.", "1. See the archival reconstruction notes."]

    _s3b, final3b, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "Body."), SemanticBlock("footnote", "1. See Smith,")],
        [SemanticBlock("footnote", "History of Trade, p. 12.")],
    ])
    assert final3b == ["Body.", "1. See Smith, History of Trade, p. 12."]

    _s3c, final3c, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "Body."), SemanticBlock("footnote", "〔1〕参见张三、")],
        [SemanticBlock("footnote", "李四合著《通史》。")],
    ])
    assert final3c == ["Body.", "〔1〕参见张三、李四合著《通史》。"]

    # Signal 4: lowercase start + no terminal + not ending with digit
    # Also ensures 'a ' and 'in ' are NOT misclassified as letter/Roman markers.
    _s4a, final4a, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "Body."), SemanticBlock("footnote", "1. This note explains")],
        [SemanticBlock("footnote", "a subtle archival discrepancy.")],
    ])
    assert final4a == ["Body.", "1. This note explains a subtle archival discrepancy."]

    _s4b, final4b, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "Body."), SemanticBlock("footnote", "1. This note explains the variant")],
        [SemanticBlock("footnote", "in the second edition.")],
    ])
    assert final4b == ["Body.", "1. This note explains the variant in the second edition."]


def test_footnote_with_positive_signal_stays_separate_when_next_has_new_marker():
    """Even when previous footnote ends with a comma or has continues_next=True,
    a next-page footnote starting with a new marker must remain separate."""
    _s1, final1, _ = _assemble_with_snapshots([
        [SemanticBlock("paragraph", "Body."), SemanticBlock("footnote", "1. See Smith,")],
        [SemanticBlock("footnote", "2. See Jones.")],
    ])
    assert final1 == ["Body.", "1. See Smith,", "2. See Jones."]

    _s2, final2, _ = _assemble_with_snapshots([
        [
            SemanticBlock("paragraph", "Body."),
            SemanticBlock("footnote", "1. See Smith on trade", continues_next=True),
        ],
        [SemanticBlock("footnote", "ii. Second note in Roman numerals.")],
    ])
    assert final2 == ["Body.", "1. See Smith on trade", "ii. Second note in Roman numerals."]
