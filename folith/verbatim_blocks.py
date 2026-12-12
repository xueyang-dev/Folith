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

RULE = ("代码块与文学引文不参与翻译，按原文原样写入译文；缩进与换行逐字符保留，"
        "因此它们不会成为翻译单元、也不占用审校配额。被源样式隐藏的块不会重现。")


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


def summary(source) -> dict:
    """The delivery-manifest description of what was kept verbatim."""
    records = blocks(source)
    preserved = [item for item in records if not item["hidden"]]
    hidden = [item for item in records if item["hidden"]]
    counts = {kind: sum(1 for item in preserved if item["kind"] == kind)
              for kind in KINDS}
    return {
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
