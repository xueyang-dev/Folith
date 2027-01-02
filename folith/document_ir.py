"""DocumentIR v1: provider-neutral semantics and independently owned source identity.

All persisted values are JSON mappings. Coordinates are top-left normalized in
unrotated PDF page space; renderers alone convert them to pixels/PDF points.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
import math
import re
from typing import Any, Protocol

BLOCK_TYPES = frozenset('title heading paragraph list_item table figure caption footnote header footer equation code page_number unknown'.split())
GROUNDING_QUALITIES = frozenset('exact strong approximate page_only unresolved'.split())
GROUNDING_METHODS = frozenset('native_pdf local_text_layer spatial_ocr layout_detector region_alignment vlm_bbox page_only'.split())


def normalized_bbox(values, width=1.0, height=1.0):
    """Reject unknown/invalid geometry instead of clamping it into a fake box."""
    if values is None:
        return None
    try:
        x0, y0, x1, y1 = map(float, values)
        width, height = float(width), float(height)
        if width <= 0 or height <= 0:
            return None
        box = [x0 / width, y0 / height, x1 / width, y1 / height]
        if not all(math.isfinite(x) and 0 <= x <= 1 for x in box):
            return None
        if box[0] >= box[2] or box[1] >= box[3]:
            return None
        return box
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class SourceSpan:
    page_id: str
    block_id: str | None = None
    char_start: int | None = None
    char_end: int | None = None
    bbox: list[float] | None = None
    region_id: str | None = None
    grounding_method: str = 'page_only'
    grounding_quality: str = 'page_only'

    def __post_init__(self):
        if self.grounding_method not in GROUNDING_METHODS or self.grounding_quality not in GROUNDING_QUALITIES:
            raise ValueError('Invalid source grounding')
        if self.bbox is not None and normalized_bbox(self.bbox) is None:
            raise ValueError('Invalid normalized source bbox')
        if self.bbox is not None and self.grounding_quality in {'page_only', 'unresolved'}:
            raise ValueError('Page-only/unresolved grounding cannot claim a region')
        if self.bbox is None and self.grounding_quality in {'exact', 'strong', 'approximate'}:
            raise ValueError('Region grounding requires real geometry')


@dataclass(frozen=True)
class PageEnvelope:
    document_id: str
    page_id: str
    page_index: int
    width: float
    height: float
    rotation: int = 0
    display_page_number: str | None = None
    source_artifact: str = 'source.bin'
    image_width: int | None = None
    image_height: int | None = None
    # No image hash: this path does not use one to avoid an expensive operation.
    image: bytes = field(default=b'', repr=False)

    def to_page(self):
        return {key: value for key, value in asdict(self).items()
                if key not in {'image', 'image_width', 'image_height', 'document_id'}}


@dataclass
class SemanticBlock:
    type: str
    text: str
    region_ids: list[str] = field(default_factory=list)
    language: str | None = None
    direction: str | None = None
    parent_id: str | None = None
    relations: list[dict] = field(default_factory=list)
    cells: list[dict] = field(default_factory=list)
    # 翻页续段（视觉模型看缩进与满行给出；None = 没给，交给文字规则判断）。
    continues_previous: bool | None = None
    continues_next: bool | None = None
    # 回复损坏、表格内容无法恢复时的占位标记；旧缓存没有这个字段，默认正常。
    unread_reason: str | None = None


@dataclass
class PageUnderstanding:
    blocks: list[SemanticBlock]
    provider: str
    diagnostics: dict[str, Any] = field(default_factory=dict)


class DocumentUnderstandingProvider(Protocol):
    def understand_page(self, page: PageEnvelope) -> PageUnderstanding: ...


def new_document(document_id, filename):
    return {'version': 1, 'metadata': {'document_id': document_id, 'filename': filename},
            'pages': [], 'blocks': [], 'assets': [], 'references': [],
            'provenance': {}, 'translation_block_ids': []}


def _aligned_slice(matches, start, end):
    """Find the source range supported by matching characters in a target slice."""
    first = last = None
    for source_at, target_at, length in matches:
        lo, hi = max(start, target_at), min(end, target_at + length)
        if lo < hi:
            if first is None:
                first = source_at + lo - target_at
            last = source_at + hi - target_at
        if target_at >= end:
            break
    return (first, last) if first is not None else None


def _project_cleaned_spans(source_blocks, blocks, paragraph, segments):
    # Cleanup keeps input items in reading order. Align only those items in
    # the recorded lineage, so duplicate text elsewhere cannot take an anchor.
    source_parts = []
    anchors = []
    cursor = 0
    for block in source_blocks:
        text = block['text']
        source_parts.append(text)
        for span in (block.get('source_anchor') or {}).get('source_spans') or []:
            anchor = blocks.get(span.get('block_id')) or {}
            anchor_text = anchor.get('text') or ''
            if anchor_text == text:
                raw_matches = [(0, 0, len(text))]
            elif anchor_text:
                raw_matches = SequenceMatcher(
                    None, anchor_text, text, autojunk=False).get_matching_blocks()
            else:
                raw_matches = None
            anchors.append((span, cursor, cursor + len(text), raw_matches))
        cursor += len(text) + 1

    cleaned = re.sub(r'\s+', ' ', paragraph).strip()
    matches = SequenceMatcher(
        None, ' '.join(source_parts), cleaned, autojunk=False).get_matching_blocks()
    result = []
    cursor = 0
    for segment in segments:
        text = re.sub(r'\s+', ' ', segment).strip()
        start = cleaned.find(text, cursor)
        if start >= 0:
            cursor = start + len(text)
        bounds = _aligned_slice(matches, start, cursor) if start >= 0 else None
        found = []
        for span, block_start, block_end, raw_matches in anchors:
            if bounds:
                lo, hi = max(bounds[0], block_start), min(bounds[1], block_end)
                if lo >= hi:
                    continue
                raw_slice = (_aligned_slice(raw_matches, lo - block_start, hi - block_start)
                             if raw_matches else None)
                if raw_matches and not raw_slice:
                    continue
                item = dict(span)
                if raw_slice:
                    item['char_start'], item['char_end'] = raw_slice
                found.append(item)
            elif len(source_blocks) == 1:
                # The lineage still proves the containing region when the
                # edit leaves no character evidence for a narrower range.
                found.append(dict(span))
        result.append(found)
    return result


def _project_source_spans(source_spans, blocks, paragraph, segments, separators=None):
    """Map raw block source spans onto segment slices of an untouched paragraph.

    Native PDF DocumentIR stores marks on raw layout blocks (``p15-b2``) while
    the paragraph block itself is synthetic (``paragraph-42``).  Aligning the
    referenced raw block texts against ``paragraph`` gives every segment exact
    ``(char_start, char_end)`` bounds in its owning raw block, including across
    page/block merges and hyphen repairs.
    """
    raw_entries = []
    source_parts = []
    cursor = 0
    for span in source_spans:
        anchor = blocks.get(span.get('block_id')) or {}
        anchor_text = anchor.get('text') or ''
        if not anchor_text:
            raw_entries.append((span, None, None))
            continue
        if source_parts:
            cursor += 1  # single-space separator between joined raw blocks
        source_parts.append(anchor_text)
        raw_entries.append((span, cursor, cursor + len(anchor_text)))
        cursor += len(anchor_text)

    if not source_parts:
        return [[dict(span) for span in source_spans] for _ in segments]

    # Compute each segment's [start, end) inside ``paragraph``.
    seg_bounds = []
    if (isinstance(separators, list) and len(separators) == len(segments) - 1
            and all(isinstance(sep, str) for sep in separators)
            and ''.join(s + (separators[i] if i < len(separators) else '')
                        for i, s in enumerate(segments)) == paragraph):
        pos = 0
        for i, seg in enumerate(segments):
            seg_bounds.append((pos, pos + len(seg)))
            pos += len(seg) + (len(separators[i]) if i < len(separators) else 0)
    else:
        pos = 0
        for seg in segments:
            offset = paragraph.find(seg, pos)
            if offset >= 0:
                seg_bounds.append((offset, offset + len(seg)))
                pos = offset + len(seg)
            else:
                seg_bounds.append(None)

    joined = ' '.join(source_parts)
    if joined == paragraph:
        matches = [(0, 0, len(paragraph))]
    else:
        matches = SequenceMatcher(
            None, joined, paragraph, autojunk=False).get_matching_blocks()

    result = []
    for seg_bound in seg_bounds:
        if seg_bound is None:
            result.append([dict(span) for span in source_spans])
            continue
        bounds = _aligned_slice(matches, seg_bound[0], seg_bound[1])
        if not bounds:
            result.append([dict(span) for span in source_spans]
                          if len(source_spans) == 1 else [])
            continue
        found = []
        for span, block_start, block_end in raw_entries:
            if block_start is None:
                found.append(dict(span))
                continue
            lo, hi = max(bounds[0], block_start), min(bounds[1], block_end)
            if lo >= hi:
                continue
            item = dict(span)
            item['char_start'] = lo - block_start
            item['char_end'] = hi - block_start
            found.append(item)
        result.append(found)
    return result


def segment_spans(document, paragraphs, segments, metadata, *, output_input_indices=None):
    """Project original block spans through cleanup lineage and sentence splits."""
    ids = document.get('translation_block_ids') or []
    blocks = {b['block_id']: b for b in document.get('blocks') or []}
    result = [[] for _ in segments]
    for row in metadata.get('paragraph_ranges') or []:
        pi, start, end = row['paragraph_index'], row['start'], row['end']
        if pi >= len(paragraphs):
            continue
        lineage = output_input_indices[pi] if output_input_indices is not None else (pi,)
        source_blocks = [blocks[ids[index]] for index in lineage
                         if 0 <= index < len(ids) and ids[index] in blocks]
        if not source_blocks:
            continue
        paragraph = paragraphs[pi]
        block = source_blocks[0]
        if len(source_blocks) != 1 or paragraph != block.get('text'):
            if output_input_indices is not None:
                result[start:end] = _project_cleaned_spans(
                    source_blocks, blocks, paragraph, segments[start:end])
            continue

        # Exact-text fast path for untouched paragraphs.
        source_spans = (block.get('source_anchor') or {}).get('source_spans') or []
        owns_self = any(span.get('block_id') == block['block_id'] for span in source_spans)
        if not owns_self and any(span.get('block_id') in blocks for span in source_spans):
            result[start:end] = _project_source_spans(
                source_spans, blocks, paragraph, segments[start:end],
                separators=row.get('separators'))
            continue

        cursor = 0
        for si in range(start, end):
            result[si] = [dict(span) for span in source_spans]
            offset = paragraph.find(segments[si], cursor)
            if offset >= 0:
                cursor = offset + len(segments[si])
                for span in result[si]:
                    if span.get('block_id') == block['block_id']:
                        span['char_start'], span['char_end'] = offset, cursor
    return result


def segment_marks(document, spans_by_segment, segments=None):
    """Project block-level footnote marks onto segments — exactly once each.

    Use character ranges in the original block when available. Older
    spans may carry only block identity, in which case use segment lengths
    in reading order. Marks on unreferenced blocks stay unassigned.
    """
    blocks = {b.get('block_id'): b for b in document.get('blocks') or []}
    result = [[] for _ in spans_by_segment or []]
    if not segments:
        for index, spans in enumerate(spans_by_segment or []):
            found = []
            seen = set()
            for span in spans or []:
                block_id = span.get('block_id')
                if not block_id or block_id in seen:
                    continue
                seen.add(block_id)
                for mark in (blocks.get(block_id) or {}).get('marks') or []:
                    item = dict(mark)
                    item['block_id'] = block_id
                    found.append(item)
            result[index] = found
        return result

    by_block = {}
    ranges_by_block = {}
    for index, spans in enumerate(spans_by_segment or []):
        for span in spans or []:
            block_id = span.get('block_id')
            if block_id:
                indexes = by_block.setdefault(block_id, [])
                if not indexes or indexes[-1] != index:
                    indexes.append(index)
                start, end = span.get('char_start'), span.get('char_end')
                if isinstance(start, int) and isinstance(end, int):
                    ranges_by_block.setdefault(block_id, []).append((index, start, end))

    for block_id, indexes in by_block.items():
        marks = (blocks.get(block_id) or {}).get('marks') or []
        if not marks:
            continue
        ranges = ranges_by_block.get(block_id) or []
        if not ranges:
            cursor = 0
            for index in indexes:
                length = len(segments[index] or '') if index < len(segments) else 0
                ranges.append((index, cursor, cursor + length))
                cursor += length
        for mark in marks:
            offset = mark.get('text_offset')
            chosen = indexes[0]
            if isinstance(offset, int):
                # A marker is placed after its preceding character. This
                # assigns a sentence-final marker to that sentence even if
                # the following sentence begins immediately (e.g. in CJK).
                for index, start, end in ranges:
                    if offset <= start:
                        break
                    chosen = index
                    if offset <= end:
                        break
            item = dict(mark)
            item['block_id'] = block_id
            result[chosen].append(item)
    return result


def attach_pair_spans(state):
    """Pairs own anchors once translations exist, including through human edits."""
    spans = state.get('segment_source_spans') or []
    marks = state.get('segment_source_marks') or []
    for index, pair in enumerate(state.get('pairs') or []):
        if 'source_spans' not in pair and index < len(spans):
            pair['source_spans'] = [dict(s) for s in spans[index]]
        if 'marks' not in pair and index < len(marks) and marks[index]:
            pair['marks'] = [dict(m) for m in marks[index]]
