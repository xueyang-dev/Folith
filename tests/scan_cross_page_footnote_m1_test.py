"""Synthetic M1 reproduction & guard tests for cross-page scanned body interrupted by footnotes (#970).

Uses purely synthetic ``SemanticBlock`` sequences and blank PyMuPDF pages — no
network calls, no vision/translation models, and no real book assets.

- Scenarios that already behave correctly are guarded with ordinary passing tests.
- Scenarios currently broken by page-bottom footnotes/captions clearing ``_tail``
  or committing prematurely are pinned with ``@pytest.mark.xfail(strict=True)``.
"""
from __future__ import annotations

import fitz
import pytest

from folith.document_ir import PageEnvelope, PageUnderstanding, SemanticBlock
from folith.document_understanding import VisualDocumentAssembler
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

    def __init__(self, pages: list[list[SemanticBlock]]):
        self._pages = pages

    def understand_page(self, envelope):
        return PageUnderstanding(
            list(self._pages[envelope.page_index]),
            "vlm",
            {"model": "synthetic"},
        )


def _stream_first_window_and_final(pages: list[list[SemanticBlock]]):
    data = _blank_pdf(len(pages))
    stream = ScanStream(
        "synth.pdf",
        data,
        _StaticPageProvider(pages),
        workers=1,
        first_window_pages=1,
        window_pages=1,
    )
    try:
        stream.wait_for_pages(1)
        first_snap = stream.snapshot()
        stream.wait_for_pages(len(pages))
        while not stream.finished:
            stream.wait_for_pages(len(pages))
        final_snap = stream.snapshot()
        return first_snap, final_snap
    finally:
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
# Red tests (strict xfail): M1 bugs currently broken in VisualDocumentAssembler
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason="M1 (#970): page-bottom footnote clears _tail, breaking EN cross-page body and committing page 1 prematurely",
)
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


@pytest.mark.xfail(
    strict=True,
    reason="M1 (#970): footnotes on 3 consecutive pages split one 3-page paragraph into 3 fragments",
)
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


@pytest.mark.xfail(
    strict=True,
    reason="M1 (#970): footnote is not continuable across pages, so a cross-page footnote splits into two",
)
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


@pytest.mark.xfail(
    strict=True,
    reason="M1 (#970): page-bottom caption/table-source clears _tail, breaking cross-page body",
)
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


@pytest.mark.xfail(
    strict=True,
    reason="M1 (#970): Chinese cross-page body interrupted by footnote is split instead of joined without space",
)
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


@pytest.mark.xfail(
    strict=True,
    reason="M1 (#970): Arabic cross-page body interrupted by footnote is split and prematurely committed",
)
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


@pytest.mark.xfail(
    strict=True,
    reason="M1 (#970): hyphenated word break interrupted by page-bottom footnote fails to rejoin word",
)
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
