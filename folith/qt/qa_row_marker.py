"""Row-level QA warning for the workbench translation table (#780).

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


def segment_qa_notes(findings: Iterable[Any] | None) -> dict[int, tuple[str, str]]:
    """Map segment index -> (summary, severity) of its most severe open finding.

    Only the words differ from :func:`segment_qa_counts`: the same findings
    count.  A finding without a summary keeps an empty string, so the caller
    falls back to :func:`description`.
    """
    notes: dict[int, tuple[str, str]] = {}
    for finding in findings or ():
        if not isinstance(finding, Mapping) or finding.get("resolved"):
            continue
        severity = str(finding.get("severity") or "")
        index = finding.get("segment_index")
        if (severity not in QA_MARKER_SEVERITIES or isinstance(index, bool)
                or not isinstance(index, int)):
            continue
        current = notes.get(index)
        if current is None or (severity == "blocking" and current[1] != "blocking"):
            # tr_dynamic only translates exact catalog entries; text written by
            # the model is shown as it is.
            summary = i18n.tr_dynamic(str(finding.get("summary") or finding.get("reason") or ""))
            notes[index] = (" ".join(summary.split()), severity)
    return notes


def description(count: int) -> str:
    """Short words for the row header/tooltip; never colour-only."""
    return i18n.tr("有 QA 告警（{v0} 项）", v0=int(count or 0))
