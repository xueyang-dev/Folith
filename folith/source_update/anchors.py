"""Capture stable source anchors when a task first imports a DOCX.

The source-update planner already accepts ``state["segment_source_anchors"]``;
until this module existed nothing ever wrote it at import time.  Without it a
repeated paragraph has no identity beyond its position, which is exactly what a
source update moves.
"""
from __future__ import annotations

from typing import Any, Optional, Sequence


def capture_docx_segment_anchors(
    filename: str,
    data: bytes,
    segments: Sequence[str],
) -> Optional[list[dict[str, Any]]]:
    """Return one body-paragraph anchor per segment, or None when not 1:1.

    Only paragraph-mode DOCX tasks are captured.  A sentence-segmented task has
    several segments per paragraph; repeating the paragraph anchor would make
    every sentence look like the same unit, so the caller keeps no anchors and
    the update planner refuses ambiguous duplicates instead of guessing.
    """
    if not str(filename or "").lower().endswith(".docx"):
        return None
    from folith.docx_roundtrip import extract_roundtrip_units

    units, _manifest = extract_roundtrip_units(data)
    body_units = [
        unit for unit in units
        if str((unit.source_anchor or {}).get("part") or "") == "word/document.xml"
        and str((unit.source_anchor or {}).get("kind") or "") == "paragraph"
    ]
    if len(body_units) != len(segments):
        return None
    if [unit.source_plain.strip() for unit in body_units] != [
            str(segment or "").strip() for segment in segments]:
        return None
    return [dict(unit.source_anchor) for unit in body_units]
