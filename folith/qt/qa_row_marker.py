"""Row-level QA warning marker for the workbench translation table (#780).

The marker follows the review queue's definition of "needs attention":

* only **unresolved** findings (`resolved` truthy counts as handled);
* only severities that ask for action (``actionable`` / ``blocking``);
  informational findings are advisory and never raise the marker;
* one entry per segment index (count kept for the tooltip/description).

The model owns rendering; this module owns the projection so both update paths
(incremental ``apply_projection`` and the full ``WorkbenchView.apply``) compute
the same answer.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from . import i18n

#: Severities that require action.  Kept as a frozenset so the caller can show
#: it in diagnostics without importing review internals.
QA_MARKER_SEVERITIES = frozenset({"actionable", "blocking"})

#: The visual glyph.  Always paired with words in the tooltip/accessible
#: description: colour and glyph are never the only carriers.
QA_MARKER_GLYPH = "⚠"


def segment_qa_counts(findings: Iterable[Any] | None) -> dict[int, int]:
    """Map segment index -> unresolved actionable/blocking finding count."""
    counts: dict[int, int] = {}
    for finding in findings or ():
        if not isinstance(finding, Mapping):
            continue
        if finding.get("resolved"):
            continue
        if str(finding.get("severity") or "") not in QA_MARKER_SEVERITIES:
            continue
        index = finding.get("segment_index")
        if isinstance(index, bool) or not isinstance(index, int):
            continue
        counts[index] = counts.get(index, 0) + 1
    return counts


def marker_text(count: int) -> str:
    return QA_MARKER_GLYPH if int(count or 0) > 0 else ""


def description(count: int) -> str:
    """Short words for the row header/tooltip; never colour-only."""
    return i18n.tr("有 QA 告警（{v0} 项）", v0=int(count or 0))
