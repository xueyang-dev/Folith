"""Source blocks carried verbatim into the rebuilt deliverables (#875).

A fenced Markdown example and an EPUB ``<pre>`` epigraph are both structure the
pipeline must not translate or drop.  :mod:`folith.text_import` keeps them out
of the translatable paragraph sequence and records their literal text plus the
paragraph boundary they occupy.  This module turns that record into delivery
rows: it maps the boundary onto the task's current segment order and interleaves
the block between the translated pairs, so the DOCX/PDF/EPUB builders can emit
it in source order without touching the translation contract.

The stored shape is intentionally plain: the extraction report persists in the
job state, so a resumed or legacy task still knows what to carry.
"""
from __future__ import annotations

KINDS = ("code", "quote")
LABELS = {"code": "代码块", "quote": "引文"}

RULE = ("代码块不参与翻译，按原文原样写入译文并保留缩进与换行；"
        "文学引文进入翻译并保留分行。被源样式隐藏的块不会重现。")

_CARRYING_ASSETS = frozenset({
    "translation.docx", "bilingual.docx", "stage2_bilingual.docx",
    "translation.pdf", "translation.epub", "bilingual.epub",
})
_NON_CARRYING_REASONS = {
    "memory.tmx": "TMX 仅导出已对齐的翻译句段，不包含原样保留的代码块。",
    "bilingual.jsonl": "JSONL 仅导出翻译句段记录，不包含原样保留的代码块。",
    "terms.xlsx": "术语表仅包含词条，不包含正文代码块。",
    "terms.tbx": "TBX 术语库仅包含词条，不包含正文代码块。",
    "original_layout.docx": "原版式写回 DOCX 仅替换原文档可写回段落，无法插入重建代码块。",
    "original_layout.pdf": "原版式回填 PDF 仅覆盖原页面文本层，无法插入重建代码块。",
    "translated.xlf": "XLIFF 仅写回原文件的翻译单元，不包含额外重建代码块。",
    "translated.xliff": "XLIFF 仅写回原文件的翻译单元，不包含额外重建代码块。",
}


def _report(source) -> dict:
    if isinstance(source, dict) and "verbatim_blocks" not in source \
            and "extraction_report" in source:
        source = source.get("extraction_report") or {}
    return source if isinstance(source, dict) else {}


def blocks(source) -> list[dict]:
    """Normalize persisted verbatim blocks, dropping empty ones.

    ``source`` is a job state or its ``extraction_report``.  ``at`` is the
    number of translatable paragraphs before the block in the extraction
    sequence (the same contract as image boundaries).
    """
    normalized = []
    for item in _report(source).get("verbatim_blocks") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "")
        if not text.strip():
            continue
        kind = str(item.get("kind") or "quote")
        if kind not in KINDS:
            kind = "quote"
        try:
            at = max(0, int(item.get("at") or 0))
        except (TypeError, ValueError):
            at = 0
        normalized.append({"kind": kind, "text": text, "at": at,
                           "hidden": bool(item.get("hidden"))})
    return normalized


def uses_legacy_verbatim_quotes(source) -> bool:
    """Whether *source* was persisted before literary <pre> quotes entered translation."""
    report = _report(source)
    if report.get("pre_quote_paragraphs"):
        return False
    return any(
        item.get("kind") == "quote" and not item.get("hidden")
        for item in blocks(report)
    )


def format_disposition(
    generated_assets=None,
    skipped_assets=None,
) -> dict:
    """Classify which delivery formats carry verbatim blocks and which cannot (#875)."""
    included: list[str] = []
    omitted: list[dict] = []
    seen_omitted: set[str] = set()
    for name in generated_assets or ():
        asset = str(name or "").strip()
        if not asset:
            continue
        if asset in _CARRYING_ASSETS:
            included.append(asset)
        elif asset in _NON_CARRYING_REASONS and asset not in seen_omitted:
            seen_omitted.add(asset)
            omitted.append({"asset": asset, "reason": _NON_CARRYING_REASONS[asset]})
    for name, reason in (skipped_assets or {}).items():
        asset = str(name or "").strip()
        if not asset or asset in seen_omitted:
            continue
        if asset in _CARRYING_ASSETS or asset in _NON_CARRYING_REASONS:
            seen_omitted.add(asset)
            detail = str(reason or "格式未生成").strip()
            omitted.append({
                "asset": asset,
                "reason": f"该格式未生成（{detail}），未包含原样保留的代码块。",
            })
    return {
        "included_assets": sorted(dict.fromkeys(included)),
        "omitted_in_formats": omitted,
    }


def summary(source, *, generated_assets=None, skipped_assets=None) -> dict:
    """The delivery-manifest description of what was kept verbatim."""
    records = blocks(source)
    preserved = [item for item in records if not item["hidden"]]
    hidden = [item for item in records if item["hidden"]]
    counts = {kind: sum(1 for item in preserved if item["kind"] == kind)
              for kind in KINDS}
    result = {
        "count": len(preserved),
        "hidden_count": len(hidden),
        "kinds": {kind: count for kind, count in counts.items() if count},
        "labels": {kind: LABELS[kind] for kind in KINDS},
        "rule": RULE,
        "records": [{"kind": item["kind"], "label": LABELS[item["kind"]],
                     "at": item["at"], "text": item["text"],
                     "hidden": item["hidden"]}
                    for item in records],
    }
    if generated_assets is not None or skipped_assets is not None:
        disp = format_disposition(generated_assets, skipped_assets)
        result["format_disposition"] = disp
        result["omitted_in_formats"] = disp["omitted_in_formats"]
    return result


def _segment_index(state: dict, at: int, total: int) -> int:
    """Map an extraction-paragraph boundary onto the current segment order.

    Cleanup may merge/split paragraphs and segmentation splits sentences, so
    the boundary is resolved through ``source_cleanup.output_input_indices``
    (cleaned paragraph -> raw paragraphs) and the persisted paragraph ranges.
    Missing metadata falls back to the identity mapping, which is exactly what
    a paragraph-mode task without cleanup has.
    """
    state = state if isinstance(state, dict) else {}
    ranges = (state.get("segmentation") or {}).get("paragraph_ranges") or []
    origins = (state.get("source_cleanup") or {}).get("output_input_indices")

    def start_of(position: int) -> int:
        if position >= len(ranges):
            return total
        value = ranges[position].get("start") if isinstance(ranges[position], dict) else None
        return value if isinstance(value, int) and not isinstance(value, bool) else total

    if not ranges:
        return min(at, total)
    if origins:
        for position, refs in enumerate(origins):
            if any(isinstance(ref, int) and not isinstance(ref, bool) and ref >= at
                   for ref in refs or ()):
                return max(0, min(start_of(position), total))
        return total
    return max(0, min(start_of(at), total))


def _row(block: dict) -> dict:
    return {
        "source": block["text"],
        "target": block["text"],
        "verbatim": True,
        "verbatim_kind": block["kind"],
        "target_provenance": "verbatim_source",
        "review_status": "verbatim",
    }


def delivery_pairs(state: dict) -> list[dict]:
    """The translated pairs with the verbatim blocks interleaved in order.

    Returns a new list; the task's own pairs are never modified, so the
    translation contract, review counts and delivery invariants keep seeing
    only real segments.
    """
    pairs = list((state or {}).get("pairs") or [])
    items = blocks(state)
    if not pairs or not items:
        return pairs
    markers = [
        (_segment_index(state, block["at"], len(pairs)), index)
        for index, block in enumerate(items)
        if not block.get("hidden")
    ]
    if not markers:
        return pairs
    markers.sort(key=lambda item: (item[0], item[1]))
    result: list[dict] = []
    position = 0
    for target, block_index in markers:
        while position < target and position < len(pairs):
            result.append(pairs[position])
            position += 1
        result.append(_row(items[block_index]))
    while position < len(pairs):
        result.append(pairs[position])
        position += 1
    return result


def shift_annotations(annotations, pairs) -> dict:
    """Re-key segment-indexed annotations to their row in ``pairs``.

    Interleaved verbatim rows shift every later pair; without this the review
    highlights would land on the wrong paragraph (or on the code block).
    """
    if not annotations or not any((pair or {}).get("verbatim") for pair in pairs or ()):
        return annotations
    mapping: dict[int, int] = {}
    segment = 0
    for display, pair in enumerate(pairs):
        if (pair or {}).get("verbatim"):
            continue
        mapping[segment] = display
        segment += 1
    shifted = {}
    for key, value in (annotations or {}).items():
        try:
            index = int(key)
        except (TypeError, ValueError):
            continue
        if index in mapping:
            shifted[mapping[index]] = value
    return shifted


def text_nodes(paragraph_count: int, source) -> list[dict]:
    """EPUB nodes for a rebuilt text-only publication, blocks in place."""
    by_boundary: dict[int, list[dict]] = {}
    for block in blocks(source):
        if block.get("hidden"):
            continue
        by_boundary.setdefault(min(block["at"], paragraph_count), []).append(block)
    nodes: list[dict] = []
    for index in range(paragraph_count + 1):
        for block in by_boundary.get(index, ()):
            nodes.append({"kind": "verbatim", "text": block["text"],
                          "verbatim_kind": block["kind"]})
        if index < paragraph_count:
            nodes.append({"kind": "text", "ref": index, "role": "body"})
    return nodes


def _extract_deliverable_text(asset_name: str, payload: bytes) -> str:
    import io
    import zipfile
    from xml.etree import ElementTree as ET

    if asset_name.endswith(".docx"):
        from docx import Document

        doc = Document(io.BytesIO(payload))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    parts.append(cell.text)
        return "\n".join(parts)
    if asset_name.endswith(".epub"):
        parts = []
        with zipfile.ZipFile(io.BytesIO(payload)) as book:
            for name in sorted(book.namelist()):
                if name.endswith(".xhtml") and "chapter-" in name:
                    root = ET.fromstring(book.read(name))
                    parts.append("".join(root.itertext()))
        return "\n".join(parts)
    if asset_name.endswith(".pdf"):
        import pymupdf as fitz

        with fitz.open(stream=payload, filetype="pdf") as pdf:
            return "\n".join(page.get_text() for page in pdf)
    return ""


def _block_present(block_text: str, delivered_text: str, *, strict: bool) -> bool:
    if block_text in delivered_text:
        return True
    if strict:
        return False
    lines = [line.strip() for line in block_text.splitlines() if line.strip()]
    if not lines:
        return True
    cursor = 0
    for line in lines:
        pos = delivered_text.find(line, cursor)
        if pos < 0:
            return False
        cursor = pos + len(line)
    return True


def verify_delivery_blocks(
    filename: str,
    source_bytes: bytes,
    bundle: dict[str, bytes],
    *,
    state: dict | None = None,
    skipped_assets: dict[str, str] | None = None,
) -> dict:
    """Verify delivered artifacts against original source blocks to catch whole-block omissions (#875)."""
    from .text_import import extract_text_source

    lower = str(filename or "").lower()
    if not lower.endswith((".md", ".markdown", ".epub")) or not source_bytes:
        return {
            "ok": True,
            "status": "not_applicable",
            "checked_assets": [],
            "expected_verbatim_count": 0,
            "expected_quote_count": 0,
            "omission_count": 0,
            "omissions": [],
            "omitted_in_formats": [],
        }

    legacy_quotes = uses_legacy_verbatim_quotes(state)
    _paras, _unsupported, facts = extract_text_source(
        filename, source_bytes, translate_pre_quotes=not legacy_quotes)
    expected_verbatim = [b for b in blocks(facts) if not b.get("hidden")]
    expected_quotes = list(facts.get("pre_quote_paragraphs") or [])
    disp = format_disposition(list(bundle.keys()), skipped_assets)
    checked_assets: list[str] = []
    omissions: list[dict] = []

    quote_targets: list[tuple[int, str]] = []
    if state and expected_quotes:
        pairs = list(state.get("pairs") or [])
        for q_idx in expected_quotes:
            matched_targets = [
                str(p.get("target") or "").strip()
                for p in pairs
                if q_idx in (p.get("epub_source_paragraphs") or ())
                and str(p.get("target") or "").strip()
            ]
            if not matched_targets and 0 <= q_idx < len(pairs):
                t = str(pairs[q_idx].get("target") or "").strip()
                if t:
                    matched_targets = [t]
            if matched_targets:
                quote_targets.append((q_idx, "\n".join(matched_targets)))

    for asset_name in sorted(bundle):
        if asset_name not in _CARRYING_ASSETS:
            continue
        payload = bundle.get(asset_name)
        if not payload:
            continue
        checked_assets.append(asset_name)
        delivered_text = _extract_deliverable_text(asset_name, payload)
        strict_code = not asset_name.endswith(".pdf")
        for idx, block in enumerate(expected_verbatim):
            if not _block_present(block["text"], delivered_text, strict=strict_code):
                omissions.append({
                    "asset": asset_name,
                    "block_index": idx,
                    "kind": block["kind"],
                    "at": block["at"],
                    "reason": "verbatim_block_omitted",
                    "excerpt": block["text"][:120],
                })
        for q_idx, q_target in quote_targets:
            if not _block_present(q_target, delivered_text, strict=False):
                omissions.append({
                    "asset": asset_name,
                    "paragraph_index": q_idx,
                    "kind": "quote",
                    "reason": "literary_quote_omitted",
                    "excerpt": q_target[:120],
                })

    return {
        "ok": not omissions,
        "status": "passed" if not omissions else "failed",
        "checked_assets": checked_assets,
        "expected_verbatim_count": len(expected_verbatim),
        "expected_quote_count": len(expected_quotes),
        "omission_count": len(omissions),
        "omissions": omissions,
        "omitted_in_formats": disp["omitted_in_formats"],
    }
