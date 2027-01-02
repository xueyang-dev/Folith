"""Chief-editor Book Bible approval surface (#944 / OC-332).

The panel and its two entries (CAT workbench and Editorial Studio) are
read-only projections of persisted ``book_bible_approval`` state.
Writes only go through the typed approval operations (#1142): this module
never edits task state, never saves and adds no persisted field.  The feature
is default-off: when the task's existing approval switch is not enabled the
surface creates no visible approval controls and the panel refuses to open.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from folith import book_bible_approval_state as _approval_state
from folith.application import operations as _operations
from folith.storage import job_repository as _job_repository

from . import i18n, icons, style as style_module, theme as theme_module

__all__ = [
    "APPROVAL_LABEL",
    "DEFAULT_ACTOR",
    "BookBibleApprovalPanel",
    "ApprovalBanner",
    "StudioApprovalButton",
    "ApprovalUIController",
    "approval_projection",
    "approval_view",
    "attach_workbench",
    "feature_enabled",
]

APPROVAL_LABEL = "待总编审批"
PENDING_STATUSES = frozenset({"pending_approval", "proposed"})
DEFAULT_ACTOR = "chief_editor"
_PENDING_PROPOSAL_STATUSES = frozenset({"pending_approval", "proposed"})


def _kind_label(kind: str) -> str:
    """Translated short type tag shown on each approval card."""
    if kind == "entity":
        return i18n.tr("实体")
    if kind == "work_title":
        return i18n.tr("书名")
    if kind == "term":
        return i18n.tr("术语")
    if kind == "concept":
        return i18n.tr("概念")
    if kind == "address_rule":
        return i18n.tr("称谓")
    if kind == "relation":
        return i18n.tr("关系")
    return i18n.tr(kind) if kind else i18n.tr("提议")


def _conflict_type_label(entry_type: str) -> str:
    if entry_type == "glossary":
        return i18n.tr("术语表")
    if entry_type == "entity":
        return i18n.tr("实体")
    if entry_type == "term":
        return i18n.tr("术语")
    return entry_type


def feature_enabled(state: Any) -> bool:
    """The existing default-off approval switch for one task state."""
    try:
        return bool(_approval_state.approval_feature_enabled(state))
    except Exception:  # noqa: BLE001 - UI must simply stay hidden on bad state
        return False


def _clean(value: Any, limit: int = 0) -> str:
    if value is None:
        return ""
    text = " ".join(str(value).strip().split())
    if limit and len(text) > limit:
        text = text[:limit].rstrip()
    return text


def _display_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, (int, float, bool)):
        return str(value)
    try:
        import json

        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except Exception:  # noqa: BLE001
        return _clean(value)


def _segment_lookup(state: Mapping[str, Any]) -> tuple[dict[str, int], list[str]]:
    uid_to_index: dict[str, int] = {}
    texts: list[str] = []
    pairs = state.get("pairs") if isinstance(state, Mapping) else None
    if isinstance(pairs, (list, tuple)):
        for index, pair in enumerate(pairs):
            if not isinstance(pair, Mapping):
                texts.append("")
                continue
            uid = _clean(pair.get("segment_uid") or pair.get("uid")
                         or pair.get("segment_id"))
            if uid and uid not in uid_to_index:
                uid_to_index[uid] = index
            texts.append(str(pair.get("source") or ""))
    paras = state.get("paras") if isinstance(state, Mapping) else None
    if isinstance(paras, (list, tuple)) and len(paras) > len(texts):
        texts.extend(str(item or "") for item in paras[len(texts):])
    return uid_to_index, texts


def _evidence_index(evidence: Mapping[str, Any], uid_to_index: Mapping[str, int],
                    texts: Sequence[str]) -> int | None:
    raw = evidence.get("source_segment")
    if isinstance(raw, bool):
        raw = None
    if isinstance(raw, str) and raw.strip().isdigit():
        raw = int(raw.strip())
    if isinstance(raw, int) and raw >= 0:
        return raw
    uid = _clean(evidence.get("segment_uid") or evidence.get("uid")
                 or evidence.get("segment_id"))
    if uid:
        if uid in uid_to_index:
            return uid_to_index[uid]
        if uid.isdigit():
            return int(uid)
    quote = _clean(evidence.get("quote") or evidence.get("text"))
    if quote:
        for index, text in enumerate(texts):
            if quote and quote in text:
                return index
    return None


def _project_evidence(evidence: Any, uid_to_index: Mapping[str, int],
                      texts: Sequence[str]) -> list[dict[str, Any]]:
    if isinstance(evidence, Mapping):
        raw_items: Sequence[Any] = (evidence,)
    elif isinstance(evidence, (list, tuple)):
        raw_items = evidence
    else:
        raw_items = ()
    rows: list[dict[str, Any]] = []
    for item in raw_items:
        if isinstance(item, Mapping):
            uid = _clean(item.get("segment_uid") or item.get("uid")
                         or item.get("segment_id"))
            quote = _clean(item.get("quote") or item.get("text"))
            index = _evidence_index(item, uid_to_index, texts)
            start = item.get("start") if isinstance(item.get("start"), int) else None
            end = item.get("end") if isinstance(item.get("end"), int) else None
        else:
            uid = _clean(item)
            quote = ""
            index = None
            start = end = None
        rows.append({
            "segment_uid": uid,
            "quote": quote,
            "start": start,
            "end": end,
            "segment_index": index,
            "segment_label": (i18n.tr("第 {v0} 段", v0=index + 1)
                              if isinstance(index, int) else (uid or "—")),
        })
    return rows


_BOOK_SCOPE_TOKENS = frozenset({
    "", "all", "book", "default", "document", "global", "全书", "全书默认",
    "全局", "默认",
})


def _format_scope_label(scope: Any) -> str:
    """Human-readable applicability scope.

    ``chapter:N`` values are 1-based (``document_profile`` chapters and
    ``_chapter_for_segment``'s ``position + 1`` fallback).  ``segment:N`` /
    ``paragraph:N`` values are raw 0-based segment indexes (``_exceptions``
    builds ``segment:{segment_id}`` from the raw pair index; the concept
    dialog maps its 1-based label back to ``segment:{index}``).
    """
    if isinstance(scope, Mapping):
        if scope.get("level") == "book" or scope.get("book"):
            return i18n.tr("全书")
        chapter = scope.get("chapter")
        if chapter is not None:
            return i18n.tr("第 {v0} 章", v0=chapter)
        chapter_start = scope.get("chapter_start", scope.get("from_chapter"))
        chapter_end = scope.get("chapter_end", scope.get("through_chapter"))
        if chapter_start is not None and chapter_end is not None:
            return i18n.tr("第 {v0}–{v1} 章", v0=chapter_start,
                           v1=chapter_end)
        if chapter_start is not None:
            return i18n.tr("第 {v0} 章起", v0=chapter_start)
        paragraph = scope.get("paragraph", scope.get("segment"))
        if paragraph is not None and isinstance(paragraph, int):
            return i18n.tr("第 {v0} 段", v0=paragraph + 1)
        text = _display_value(scope)
    else:
        text = _display_value(scope)
    lower = text.casefold()
    if lower in _BOOK_SCOPE_TOKENS:
        return i18n.tr("全书")
    match = re.fullmatch(
        r"(?:chapters?|chs?|章)\s*[:=]\s*(\d+)\s*[-–—~]\s*(\d+)", lower)
    if match:
        return i18n.tr("第 {v0}–{v1} 章", v0=int(match.group(1)),
                       v1=int(match.group(2)))
    match = re.fullmatch(
        r"(?:chapters?|chs?|章)\s*[:=]\s*(\d+)\s*(?:\+|起)", lower)
    if match:
        return i18n.tr("第 {v0} 章起", v0=int(match.group(1)))
    match = re.fullmatch(r"from_chapter\s*[:=]\s*(\d+)", lower)
    if match:
        return i18n.tr("第 {v0} 章起", v0=int(match.group(1)))
    match = re.fullmatch(
        r"(?:chapters?|chs?|章)\s*[:=]\s*(\d+)", lower)
    if match:
        return i18n.tr("第 {v0} 章", v0=int(match.group(1)))
    match = re.fullmatch(
        r"(?:paragraphs?|segments?|segs?|paras?|段)\s*[:=]\s*(\d+)"
        r"\s*[-–—~]\s*(\d+)", lower)
    if match:
        return i18n.tr("第 {v0}–{v1} 段", v0=int(match.group(1)) + 1,
                       v1=int(match.group(2)) + 1)
    match = re.fullmatch(
        r"(?:paragraphs?|segments?|segs?|paras?|段)\s*[:=]\s*(\d+)", lower)
    if match:
        return i18n.tr("第 {v0} 段", v0=int(match.group(1)) + 1)
    return text


def _format_exceptions(value: Any) -> list[str]:
    if isinstance(value, Mapping):
        items: Sequence[Any] = (value,)
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        items = ()
    lines: list[str] = []
    for item in items:
        if isinstance(item, Mapping):
            scope = None
            for key in ("scope", "range", "position"):
                if item.get(key) is not None:
                    scope = item.get(key)
                    break
            target = ""
            for key in ("rendering", "target", "preferred", "form",
                        "translation", "target_form", "address_form"):
                text = _display_value(item.get(key))
                if text:
                    target = text
                    break
            scope_text = _format_scope_label(scope) if scope is not None else ""
            if scope_text and target:
                lines.append(i18n.tr("{v0}用「{v1}」", v0=scope_text,
                                     v1=target))
            elif scope_text:
                lines.append(scope_text)
            elif target:
                lines.append(i18n.tr("用「{v0}」", v0=target))
            else:
                parts = []
                for key in ("speaker", "addressee", "usage", "relation",
                            "note", "reason"):
                    text = _display_value(item.get(key))
                    if text:
                        parts.append(text)
                if not parts:
                    for key, raw in item.items():
                        text = _display_value(raw)
                        if text:
                            parts.append(f"{key}: {text}")
                if parts:
                    lines.append(" · ".join(parts))
        else:
            text = _display_value(item)
            if text:
                lines.append(text)
    return lines


def _condition_text(speaker: str, addressee: str, scope_label: str,
                    exceptions: Sequence[str]) -> str:
    exc_text = "；".join(exceptions)
    if speaker or addressee:
        left, right = speaker or "—", addressee or "—"
        if exceptions:
            return i18n.tr("{v0}称呼{v1}时 · {v2} · 例外：{v3}",
                           v0=left, v1=right, v2=scope_label, v3=exc_text)
        return i18n.tr("{v0}称呼{v1}时 · {v2}",
                       v0=left, v1=right, v2=scope_label)
    if exceptions:
        return i18n.tr("{v0} · 例外：{v1}", v0=scope_label, v1=exc_text)
    return scope_label


def _parties_text(proposal: Mapping[str, Any]) -> str:
    speaker = _display_value(proposal.get("speaker"))
    addressee = _display_value(proposal.get("addressee"))
    source = _display_value(proposal.get("source"))
    target = _display_value(proposal.get("target"))
    if speaker or addressee:
        left = speaker or "—"
        right = addressee or "—"
        text = f"{left} → {right}"
        if source or target:
            text += f"（{source or '—'} → {target or '—'}）"
        return text
    return f"{source or '—'} → {target or '—'}"


def _empty_projection() -> dict[str, Any]:
    return {
        "visible": False,
        "pending": False,
        "label": APPROVAL_LABEL,
        "order_id": "",
        "version": None,
        "status": "",
        "proposal_hash": "",
        "source_signature": "",
        "proposals": [],
        "count": 0,
        "needs_verification_count": 0,
        "needs_verification": 0,
        "strict_terms": {"included_entry_ids": [], "entry_count": 0,
                         "glossary_draft_hash": ""},
        "read_only": False,
        "warnings": [],
    }


def approval_projection(state: Any) -> dict[str, Any]:
    """Pure read-only projection of one task's pending chief approval.

    Default-off feature switch returns an empty hidden projection without
    reading/normalising the approval payload.  Nothing here writes state.
    """
    empty = _empty_projection()
    if not isinstance(state, Mapping) or not feature_enabled(state):
        return empty
    try:
        view = _approval_state.read_book_bible_approval(state)
    except Exception:  # noqa: BLE001 - malformed task state hides UI
        return empty
    if getattr(view, "read_only", False) or getattr(view, "passthrough", False):
        return empty
    payload = view.payload if isinstance(view.payload, Mapping) else {}
    raw_order = payload.get("work_order")
    raw_order = raw_order if isinstance(raw_order, Mapping) else {}
    order = getattr(view, "work_order", None)
    status = _clean(raw_order.get("status") or getattr(order, "status", "")).casefold()
    if status not in PENDING_STATUSES:
        return empty
    order_id = _clean(raw_order.get("order_id") or getattr(order, "order_id", ""))
    version_raw = raw_order.get("version", getattr(order, "version", None))
    try:
        version = int(version_raw) if version_raw is not None else None
    except (TypeError, ValueError):
        version = None
    # Bound proposals in work-order order; fall back to pending rows if a
    # partial/corrupt payload lost the binding.
    bound = list(getattr(order, "proposals", ()) or ())
    if not bound:
        bound = [item for item in getattr(view, "proposals", ()) or ()
                 if getattr(item, "status", "") in _PENDING_PROPOSAL_STATUSES]
    uid_to_index, texts = _segment_lookup(state)
    rows: list[dict[str, Any]] = []
    for item in bound:
        if hasattr(item, "to_dict"):
            row = item.to_dict()
        elif isinstance(item, Mapping):
            row = dict(item)
        else:
            continue
        proposal_id = _clean(row.get("proposal_id") or row.get("id"))
        kind = _clean(row.get("kind")).casefold()
        evidence = _project_evidence(row.get("evidence"), uid_to_index, texts)
        incomplete_evidence = any(
            not ev.get("segment_uid") or not ev.get("quote")
            for ev in evidence)
        needs_verification = (bool(row.get("needs_verification"))
                              or not evidence or incomplete_evidence)
        scope = _display_value(row.get("scope"))
        scope_label = _format_scope_label(row.get("scope"))
        exceptions = _format_exceptions(row.get("exceptions"))
        speaker = _display_value(row.get("speaker")) or None
        addressee = _display_value(row.get("addressee")) or None
        aliases = [str(alias) for alias in row.get("aliases") or ()
                   if str(alias or "").strip()]
        condition = _condition_text(speaker or "", addressee or "",
                                    scope_label, exceptions)
        rows.append({
            "proposal_id": proposal_id,
            "id": proposal_id,
            "kind": kind,
            "kind_label": _kind_label(kind),
            "source": _display_value(row.get("source")),
            "aliases": aliases,
            "target": _display_value(row.get("target")),
            "entity_type": _display_value(row.get("entity_type")),
            "speaker": speaker,
            "addressee": addressee,
            "relation": _display_value(row.get("relation")) or None,
            "usage": _display_value(row.get("usage")),
            "scope": scope,
            "scope_label": scope_label,
            "exceptions": exceptions,
            "condition": condition,
            "parts": _parties_text(row),
            "evidence": evidence,
            "status": _clean(row.get("status")).casefold(),
            "inferred": bool(row.get("inferred")),
            "needs_verification": needs_verification,
            "verified": bool(evidence) and not needs_verification,
        })
    strict_raw = raw_order.get("strict_terms")
    strict_raw = strict_raw if isinstance(strict_raw, Mapping) else {}
    included_ids = [str(item) for item in strict_raw.get("included_entry_ids") or ()
                    if str(item or "").strip()]
    draft = state.get("glossary_draft")
    if not isinstance(draft, (list, tuple)):
        draft = state.get("glossary")
    draft_count = len(draft) if isinstance(draft, (list, tuple)) else 0
    strict = {
        "glossary_draft_hash": _clean(strict_raw.get("glossary_draft_hash")),
        "included_entry_ids": included_ids,
        "included_proposal_ids": [str(item) for item in
                                  strict_raw.get("included_proposal_ids") or ()
                                  if str(item or "").strip()],
        "entry_count": len(included_ids) if included_ids else draft_count,
    }
    count = len(rows)
    needs_count = sum(1 for row in rows if row["needs_verification"])
    return {
        **empty,
        "visible": True,
        "pending": True,
        "order_id": order_id,
        "version": version,
        "status": status,
        "proposal_hash": _clean(raw_order.get("proposal_hash")),
        "source_signature": _clean(raw_order.get("source_signature")),
        "proposals": rows,
        "count": count,
        "needs_verification": needs_count,
        "needs_verification_count": needs_count,
        "strict_terms": strict,
        "warnings": list(getattr(view, "warnings", ()) or ()),
    }


approval_view = approval_projection


def _set_label_text(label: QLabel, text: str) -> None:
    if label.text() != text:
        label.setText(text)


def _approval_summary(count: int, needs: int) -> str:
    if needs:
        return i18n.tr(
            "开工前有 {v0} 条译法需要你确认，其中 {v1} 条证据不足",
            v0=count, v1=needs)
    return i18n.tr("开工前有 {v0} 条译法需要你确认", v0=count)


class ApprovalBanner(QFrame):
    """Slim workbench/studio strip showing the pending chief-approval entry."""

    openRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("approvalBanner")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._job_id = ""
        self._projection = _empty_projection()
        layout = QHBoxLayout(self)
        sp = theme_module.SPACE
        layout.setContentsMargins(sp["md"], sp["xs"], sp["md"], sp["xs"])
        layout.setSpacing(sp["sm"])
        self.label = QLabel("")
        self.label.setObjectName("approvalBannerLabel")
        layout.addWidget(icons.IconLabel("book-open", 16, "accent"))
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        style_module.set_text_role(self.label, "body")
        self.label.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Preferred)
        self.button = QPushButton("")
        self.button.setObjectName("approvalBannerButton")
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        style_module.set_button(self.button, "secondary", small=True)
        self.button.clicked.connect(self._emit_open)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

    @property
    def projection(self) -> dict[str, Any]:
        return self._projection

    def _emit_open(self) -> None:
        if self._job_id:
            self.openRequested.emit(self._job_id)

    def set_projection(self, job_id: str, projection: Mapping[str, Any]) -> None:
        if not isinstance(projection, Mapping) or not projection.get("visible"):
            self._job_id = ""
            self._projection = _empty_projection()
            _set_label_text(self.label, "")
            self.button.setText("")
            self.button.setToolTip("")
            self.button.setAccessibleName("")
            self.hide()
            return
        self._job_id = str(job_id or "")
        self._projection = dict(projection)
        count = int(projection.get("count") or 0)
        needs = int(projection.get("needs_verification_count") or 0)
        text = _approval_summary(count, needs)
        _set_label_text(self.label, text)
        self.button.setText(i18n.tr("查看"))
        self.button.setToolTip(text)
        self.button.setAccessibleName(text)
        self.show()


class StudioApprovalButton(QPushButton):
    """Approval entry installed into the Editorial Studio inspector actions."""

    openRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("studioApprovalButton")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        style_module.set_button(self, "secondary", small=True)
        self._job_id = ""
        self._projection = _empty_projection()
        self.clicked.connect(self._emit_open)
        self.hide()

    def _emit_open(self) -> None:
        if self._job_id:
            self.openRequested.emit(self._job_id)

    @property
    def projection(self) -> dict[str, Any]:
        return self._projection

    def set_projection(self, job_id: str, projection: Mapping[str, Any]) -> None:
        if not isinstance(projection, Mapping) or not projection.get("visible"):
            self._job_id = ""
            self._projection = _empty_projection()
            self.setText("")
            self.setToolTip("")
            self.setAccessibleName("")
            self.hide()
            return
        self._job_id = str(job_id or "")
        self._projection = dict(projection)
        count = int(projection.get("count") or 0)
        needs = int(projection.get("needs_verification_count") or 0)
        summary = _approval_summary(count, needs)
        self.setText(i18n.tr("确认译法"))
        self.setToolTip(summary)
        self.setAccessibleName(summary)
        self.show()


class BookBibleApprovalPanel(QDialog):
    """One shared non-modal approval panel for the whole pending work order."""

    jumpRequested = Signal(str, int)
    startRequested = Signal(str, str)
    decided = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("promptDialog")
        self.setWindowTitle(i18n.tr("开工前确认译法"))
        self.setModal(False)
        self.resize(720, 620)
        self._job_id = ""
        self._projection = _empty_projection()
        self._busy = False
        self._decided = False
        self._fitted_height = 0
        self._evidence_buttons: list[QPushButton] = []
        self._cards: list[QFrame] = []

        root = QVBoxLayout(self)
        sp = theme_module.SPACE
        root.setContentsMargins(sp["xl"], sp["lg"], sp["xl"], sp["lg"])
        root.setSpacing(sp["md"])
        header = QVBoxLayout()
        root.addLayout(header)
        header.setSpacing(sp["xs"])
        self.title_label = QLabel(i18n.tr("开工前确认译法"))
        self.title_label.setObjectName("approvalTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        style_module.set_text_role(self.title_label, "card-title")
        header.addWidget(self.title_label)
        self.subtitle_label = QLabel("")
        self.subtitle_label.setObjectName("approvalSubtitle")
        self.subtitle_label.setWordWrap(True)
        style_module.set_text_role(self.subtitle_label, "meta")
        header.addWidget(self.subtitle_label)
        self.strict_label = QLabel("")
        self.strict_label.setObjectName("approvalStrictTerms")
        self.strict_label.setWordWrap(True)
        style_module.set_text_role(self.strict_label, "meta")
        self.strict_label.hide()
        header.addWidget(self.strict_label)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.viewport().setObjectName("transparent")
        self.scroll.viewport().setAutoFillBackground(False)
        self.cards_host = QWidget()
        self.cards_host.setObjectName("transparent")
        content = QVBoxLayout(self.cards_host)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(sp["sm"])
        # A large order can produce one conflict per proposal. Keep the
        # report in the scroll area so the footer always stays reachable.
        self.result_label = QLabel("")
        self.result_label.setObjectName("approvalResult")
        self.result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.result_label.setWordWrap(True)
        style_module.set_text_role(self.result_label, "section")
        self.result_label.hide()
        content.addWidget(self.result_label)
        self.conflicts_label = QLabel("")
        self.conflicts_label.setObjectName("approvalConflicts")
        self.conflicts_label.setTextFormat(Qt.TextFormat.PlainText)
        self.conflicts_label.setWordWrap(True)
        style_module.set_text_role(self.conflicts_label, "meta")
        self.conflicts_label.hide()
        content.addWidget(self.conflicts_label)
        self.cards_layout = QVBoxLayout()
        content.addLayout(self.cards_layout)
        self.cards_layout.setSpacing(sp["sm"])
        self.scroll.setWidget(self.cards_host)
        root.addWidget(self.scroll, 1)

        actions = QHBoxLayout()
        root.addLayout(actions)
        actions.setSpacing(sp["sm"])
        self.close_button = QPushButton(i18n.tr("关闭"))
        style_module.set_button(self.close_button, "plain")
        self.close_button.clicked.connect(self.close)
        actions.addWidget(self.close_button)
        actions.addStretch(1)
        self.reject_button = QPushButton(i18n.tr("拒绝"))
        style_module.set_button(self.reject_button, "secondary")
        self.reject_button.clicked.connect(self._reject)
        actions.addWidget(self.reject_button)
        self.approve_button = QPushButton(i18n.tr("批准并开工"))
        style_module.set_button(self.approve_button, "primary")
        self.approve_button.clicked.connect(self._approve)
        actions.addWidget(self.approve_button)

    @property
    def job_id(self) -> str:
        return self._job_id

    @property
    def projection(self) -> dict[str, Any]:
        return self._projection

    @property
    def proposals(self) -> list[dict[str, Any]]:
        return list(self._projection.get("proposals") or [])

    @property
    def evidence_buttons(self) -> list[QPushButton]:
        return list(self._evidence_buttons)

    def _clear_cards(self) -> None:
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._cards = []
        self._evidence_buttons = []

    def set_view(self, job_id: str, projection: Mapping[str, Any]) -> None:
        self._job_id = str(job_id or "")
        self._projection = dict(projection or _empty_projection())
        self._busy = False
        self._decided = False
        self.result_label.hide()
        self.result_label.setText("")
        self.conflicts_label.hide()
        self.conflicts_label.setText("")
        self.scroll.verticalScrollBar().setValue(0)
        self._clear_cards()
        if not self._projection.get("visible"):
            self.subtitle_label.setText("")
            self.title_label.setToolTip("")
            self.strict_label.setText("")
            self.strict_label.hide()
            self.approve_button.setEnabled(False)
            self.reject_button.setEnabled(False)
            return
        count = int(self._projection.get("count") or 0)
        needs = int(self._projection.get("needs_verification_count") or 0)
        order_id = self._projection.get("order_id") or "—"
        version = self._projection.get("version")
        version_text = f"v{version}" if version is not None else "—"
        if needs:
            subtitle = i18n.tr("共 {v0} 条，其中 {v1} 条证据不足",
                               v0=count, v1=needs)
        else:
            subtitle = i18n.tr("共 {v0} 条", v0=count)
        self.subtitle_label.setText(subtitle)
        self.title_label.setToolTip(i18n.tr(
            "工单 {v0} · 版本 {v1}", v0=order_id, v1=version_text))
        strict = self._projection.get("strict_terms") or {}
        entry_count = int(strict.get("entry_count") or 0)
        if entry_count:
            self.strict_label.setText(i18n.tr(
                "同时确认 {v0} 条术语", v0=entry_count))
            self.strict_label.show()
        else:
            self.strict_label.setText("")
            self.strict_label.hide()
        for proposal in self.proposals:
            card = self._build_card(proposal)
            self.cards_layout.addWidget(card)
            self._cards.append(card)
        self.cards_layout.addStretch(1)
        self.setWindowTitle(i18n.tr("开工前确认译法"))
        self.approve_button.setEnabled(True)
        self.reject_button.setEnabled(True)
        self.approve_button.setText(i18n.tr("批准并开工"))
        self.reject_button.setText(i18n.tr("拒绝"))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if not event.spontaneous():
            self._fit_height()

    def _fit_height(self, *, grow_only: bool = False) -> None:
        """Follow the content up to 620 px; keep a height the user dragged."""
        if self._fitted_height and self.height() != self._fitted_height:
            return
        # Measure after Qt has laid out the header and footer at this width.
        body_height = self.cards_host.heightForWidth(self.scroll.width())
        if not self.isVisible() or body_height <= 0:
            return
        height = min(620, self.height() - self.scroll.height() + body_height)
        if not grow_only or height > self.height():
            self.resize(self.width(), height)
        self._fitted_height = self.height()

    def _build_card(self, proposal: Mapping[str, Any]) -> QFrame:
        card = QFrame(self.cards_host)
        card.setObjectName("approvalProposalCard")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        box = QVBoxLayout(card)
        sp = theme_module.SPACE
        box.setContentsMargins(sp["md"], sp["md"], sp["md"], sp["md"])
        box.setSpacing(sp["xs"])
        line = QHBoxLayout()
        box.addLayout(line)
        line.setSpacing(sp["xs"])
        source = str(proposal.get("source") or "—")
        target = str(proposal.get("target") or "—")
        title = QLabel(f"{source} → {target}")
        title.setObjectName("approvalProposalTitle")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        style_module.set_text_role(title, "name")
        line.addWidget(title, 1)
        kind_label = str(proposal.get("kind_label") or "")
        if kind_label:
            kind_chip = style_module.Chip(kind_label, tone="muted")
            kind_chip.setObjectName("approvalKindTag")
            line.addWidget(kind_chip, 0, Qt.AlignmentFlag.AlignTop)
        if proposal.get("needs_verification"):
            verify_chip = style_module.Chip(i18n.tr("待核实"), tone="warn")
            verify_chip.setObjectName("approvalVerifyTag")
            line.addWidget(verify_chip, 0, Qt.AlignmentFlag.AlignTop)
        condition = str(proposal.get("condition") or "")
        if condition:
            box.addWidget(self._wrapped(condition, role="meta"))
        aliases = proposal.get("aliases") or []
        if aliases:
            box.addWidget(self._wrapped(
                i18n.tr("也作：{v0}", v0="、".join(str(a) for a in aliases)),
                role="meta"))
        evidence = proposal.get("evidence") or []
        if not evidence:
            box.addWidget(self._wrapped(i18n.tr("（无引文）"), role="meta"))
        for item in evidence:
            quote = str(item.get("quote") or "").strip() or i18n.tr("（无引文）")
            label = str(item.get("segment_label") or "—")
            quote_block = QFrame(card)
            quote_block.setObjectName("approvalQuoteBlock")
            quote_block.setAttribute(
                Qt.WidgetAttribute.WA_StyledBackground, True)
            quote_layout = QHBoxLayout(quote_block)
            quote_layout.setContentsMargins(sp["sm"], sp["xs"],
                                            sp["xs"], sp["xs"])
            quote_layout.setSpacing(sp["sm"])
            quote_label = QLabel(quote)
            quote_label.setObjectName("approvalQuoteText")
            quote_label.setWordWrap(True)
            quote_label.setTextFormat(Qt.TextFormat.PlainText)
            quote_label.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            style_module.set_text_role(quote_label, "body")
            quote_layout.addWidget(quote_label, 1)
            index = item.get("segment_index")
            if isinstance(index, int):
                button = QPushButton(label)
                button.setObjectName("approvalEvidenceButton")
                button.setProperty("segment_index", index)
                button.setToolTip(i18n.tr("跳到第 {v0} 段", v0=index + 1))
                button.setAccessibleName(i18n.tr("跳到第 {v0} 段", v0=index + 1))
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                style_module.set_button(button, "plain", small=True)
                button.clicked.connect(
                    lambda _checked=False, idx=index: self._jump(idx))
                quote_layout.addWidget(button, 0, Qt.AlignmentFlag.AlignBottom)
                self._evidence_buttons.append(button)
            else:
                quote_layout.addWidget(
                    self._wrapped(label, role="meta"), 0,
                    Qt.AlignmentFlag.AlignBottom)
            box.addWidget(quote_block)
        return card

    @staticmethod
    def _wrapped(text: str, *, role: str = "") -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        if role:
            style_module.set_text_role(label, role)
        return label

    def _jump(self, index: int) -> None:
        if self._job_id:
            self.jumpRequested.emit(self._job_id, int(index))

    def _set_actions_enabled(self, enabled: bool) -> None:
        self.approve_button.setEnabled(bool(enabled))
        self.reject_button.setEnabled(bool(enabled))

    def _decision_params(self) -> dict[str, Any]:
        return {
            "order_id": str(self._projection.get("order_id") or ""),
            "expected_version": self._projection.get("version"),
            "proposal_hash": str(self._projection.get("proposal_hash") or ""),
            "source_signature": str(
                self._projection.get("source_signature") or ""),
            "actor": DEFAULT_ACTOR,
            "confirmed": True,
            "source": _operations.SOURCE_GUI,
        }

    def _approve(self) -> dict[str, Any] | None:
        if self._busy or not self._job_id or not self._projection.get("visible"):
            return None
        self._busy = True
        self._set_actions_enabled(False)
        try:
            result = _operations.approve_book_bible_approval(
                self._job_id, **self._decision_params())
        except Exception as exc:  # noqa: BLE001 - show the concrete failure
            self._busy = False
            self._show_error(i18n.tr("无法批准：{v0}", v0=str(exc)))
            self._set_actions_enabled(True)
            return None
        self._busy = False
        self._show_approved(result)
        if isinstance(result, Mapping) and (
                result.get("changed") or result.get("reason") in (
                    "already_started", "already_approved")):
            self._decided = True
            self._set_actions_enabled(False)
        else:
            self._set_actions_enabled(True)
        self.decided.emit(self._job_id, result)
        if isinstance(result, Mapping) and result.get("start_allowed"):
            claim = str(result.get("start_attempt_id") or "")
            if not claim:
                claim = "{}:{}".format(
                    result.get("order_id") or self._job_id,
                    result.get("version") if result.get("version") is not None
                    else self._projection.get("version"))
            self.startRequested.emit(self._job_id, claim)
        return result

    def approve(self) -> dict[str, Any] | None:
        """Test/automation entry for the one approve action."""
        return self._approve()

    def _reject(self) -> dict[str, Any] | None:
        if self._busy or not self._job_id or not self._projection.get("visible"):
            return None
        self._busy = True
        self._set_actions_enabled(False)
        try:
            result = _operations.reject_book_bible_approval(
                self._job_id, **self._decision_params())
        except Exception as exc:  # noqa: BLE001
            self._busy = False
            self._show_error(i18n.tr("无法拒绝：{v0}", v0=str(exc)))
            self._set_actions_enabled(True)
            return None
        self._busy = False
        self._show_rejected(result)
        if isinstance(result, Mapping) and (
                result.get("changed") or result.get("reason") in (
                    "already_rejected", "already_approved", "rejected")):
            self._decided = True
            self._set_actions_enabled(False)
        else:
            self._set_actions_enabled(True)
        self.decided.emit(self._job_id, result)
        return result

    def reject(self) -> dict[str, Any] | None:
        """Test/automation entry for the one reject action."""
        return self._reject()

    def _show_result(self, message: str) -> None:
        self.result_label.setText(message)
        self.result_label.show()
        self.scroll.verticalScrollBar().setValue(0)

    def _show_error(self, message: str) -> None:
        self._show_result(message)
        self.conflicts_label.hide()
        self._fit_height(grow_only=True)

    def _show_approved(self, result: Any) -> None:
        result = result if isinstance(result, Mapping) else {}
        reason = str(result.get("reason") or "")
        if result.get("ok") and result.get("changed"):
            text = (i18n.tr("已批准，将开始翻译一次。")
                    if result.get("start_allowed") else i18n.tr("已批准。"))
        elif reason == "already_started":
            text = i18n.tr("此工单已批准并开工过，不会重复开工。")
        elif reason == "already_approved":
            text = i18n.tr("此工单已批准，不会重复批准或开工。")
        else:
            message = str(result.get("message") or "")
            text = i18n.tr("未批准：{v0}",
                           v0=message or reason or i18n.tr("工单状态已变化"))
        self._show_result(text)
        conflicts = result.get("conflicts")
        conflicts = [row for row in conflicts if isinstance(row, Mapping)] \
            if isinstance(conflicts, (list, tuple)) else []
        if conflicts:
            lines = [i18n.tr("冲突（已有人工锁定，已跳过）：")]
            for row in conflicts:
                entry_type = str(row.get("entry_type") or row.get("type")
                                 or row.get("kind") or "")
                type_label = _conflict_type_label(entry_type)
                source = str(row.get("source") or "")
                existing = str(row.get("existing_target") or row.get("old_target")
                               or "")
                proposed = str(row.get("proposed_target") or row.get("new_target")
                               or "")
                lines.append(i18n.tr(
                    "冲突：{v0} · {v1} 保持 {v2}，未采用 {v3}",
                    v0=type_label or "—", v1=source or "—",
                    v2=existing or "—", v3=proposed or "—"))
            self.conflicts_label.setText("\n".join(lines))
        elif result.get("ok") and result.get("changed"):
            self.conflicts_label.setText(i18n.tr(
                "无冲突：没有因已有人工锁定而被跳过的提议。"))
        # A repeated approve on an already-decided order carries no conflicts
        # payload; keep the conflict report the first decision displayed.
        if self.conflicts_label.text():
            self.conflicts_label.show()
        else:
            self.conflicts_label.hide()
        self._fit_height(grow_only=True)

    def _show_rejected(self, result: Any) -> None:
        result = result if isinstance(result, Mapping) else {}
        reason = str(result.get("reason") or "")
        if result.get("ok") and result.get("changed"):
            text = i18n.tr("已拒绝，不会开始翻译。改好术语或设定后再点「继续」，会重新请你审批。")
        elif reason in ("already_rejected", "rejected"):
            text = i18n.tr("已拒绝，不会开始翻译。改好术语或设定后再点「继续」，会重新请你审批。")
        elif reason == "already_approved":
            text = i18n.tr("工单已批准，不能再拒绝。")
        else:
            message = str(result.get("message") or "")
            text = i18n.tr("未拒绝：{v0}",
                           v0=message or reason or i18n.tr("工单状态已变化"))
        self._show_result(text)
        self.conflicts_label.hide()
        self.conflicts_label.setText("")
        self._fit_height(grow_only=True)


class ApprovalUIController(QObject):
    """Installs the shared approval entry into a window's two surfaces."""

    def __init__(self, window: Any) -> None:
        super().__init__(window if isinstance(window, QObject) else None)
        self.window = window
        self.workbench: QWidget | None = None
        self.banner: ApprovalBanner | None = None
        self.studio_button: StudioApprovalButton | None = None
        self.panel: BookBibleApprovalPanel | None = None
        self._workbench_projection = _empty_projection()
        self._start_claims: set[str] = set()

    # ---- installation ----------------------------------------------------
    def install_workbench(self, bench: QWidget) -> QWidget:
        self.workbench = bench
        banner = ApprovalBanner(bench)
        self.banner = banner
        banner.openRequested.connect(self.open_panel)
        bench.approval_banner = banner
        body = getattr(bench, "_body", None)
        if body is not None:
            body.insertWidget(0, banner)
        bench.runtimeRendered.connect(self._on_runtime_rendered)
        return bench

    def _on_runtime_rendered(self) -> None:
        """Refresh the approval surfaces after any workbench runtime render."""
        bench = self.workbench
        if bench is None:
            return
        try:
            alive = isValid(bench)
        except Exception:  # noqa: BLE001 - a non-Qt test double still works
            alive = True
        if not alive:
            return
        self.sync_workbench(bench, getattr(bench, "_state", {}) or {})

    def _ensure_studio_button(self, bench: QWidget) -> StudioApprovalButton | None:
        studio = getattr(bench, "studio", None)
        if studio is None:
            return None
        inspector = getattr(studio, "inspector", None)
        actions = getattr(inspector, "actions", None)
        if actions is None or actions.layout() is None:
            return None
        if self.studio_button is None:
            button = StudioApprovalButton(actions)
            button.openRequested.connect(self.open_panel)
            actions.layout().addWidget(button)
            studio.approval_button = button
            self.studio_button = button
        return self.studio_button

    # ---- read-only surface projections ----------------------------------
    def sync_workbench(self, bench: QWidget, state: Any) -> dict[str, Any]:
        job_id = str(getattr(bench, "job_id", "") or "")
        projection = approval_projection(state) if job_id else _empty_projection()
        self._workbench_projection = projection
        try:
            bench._approval_projection = projection
        except Exception:  # noqa: BLE001
            pass
        body = getattr(bench, "_body", None)
        if self.banner is not None:
            if body is not None and body.indexOf(self.banner) != 0:
                body.insertWidget(0, self.banner)
            self.banner.set_projection(job_id, projection)
        studio_button = self._ensure_studio_button(bench)
        if studio_button is not None:
            studio_button.set_projection(job_id, projection)
        return projection

    # ---- shared panel ----------------------------------------------------
    def _ensure_panel(self) -> BookBibleApprovalPanel:
        if self.panel is None:
            panel = BookBibleApprovalPanel(self.window)
            panel.jumpRequested.connect(self.jump_to_segment)
            panel.startRequested.connect(self._start_after_approval)
            panel.decided.connect(self._on_decided)
            self.panel = panel
            try:
                self.window.approval_panel = panel
            except Exception:  # noqa: BLE001
                pass
        return self.panel

    def _state_for_job(self, job_id: str) -> dict[str, Any]:
        workbench = getattr(self.window, "workbench", None)
        if (workbench is not None
                and str(getattr(workbench, "job_id", "") or "") == job_id
                and str(getattr(self.window, "_current_job_id", "") or "") == job_id):
            state = getattr(workbench, "_state", None)
            if isinstance(state, Mapping) and state:
                return dict(state)
        try:
            return dict(_job_repository.load_job_state_view(
                job_id, include_layout=False) or {})
        except Exception:  # noqa: BLE001
            return {}

    def open_panel(self, job_id: str = "", *, state: Any = None
                   ) -> BookBibleApprovalPanel | None:
        job_id = str(job_id or getattr(self.window, "_current_job_id", "") or "")
        if not job_id:
            return None
        if state is None:
            state = self._state_for_job(job_id)
        projection = approval_projection(state)
        if not projection.get("visible"):
            if self.panel is not None and self.panel.isVisible():
                self.panel.hide()
            return None
        panel = self._ensure_panel()
        panel.set_view(job_id, projection)
        panel.show()
        panel.raise_()
        panel.activateWindow()
        return panel

    def _on_decided(self, job_id: str, result: Any) -> None:
        window = self.window
        try:
            if (str(getattr(window, "_current_job_id", "") or "") == job_id
                    and getattr(window, "workbench", None) is not None):
                refresh = getattr(window, "refresh_workbench", None)
                if callable(refresh):
                    refresh(force=True)
        except Exception:  # noqa: BLE001 - refresh must not break the decision
            pass

    # ---- evidence jump / one start --------------------------------------
    def jump_to_segment(self, job_id: str, index: int) -> None:
        if not isinstance(index, int) or index < 0:
            return
        window = self.window
        if str(getattr(window, "_current_job_id", "") or "") == job_id:
            self._focus_segment(job_id, index)
            return
        opener = getattr(window, "open_job", None)
        if callable(opener):
            opener(job_id, after_open=lambda: self._focus_segment(job_id, index))

    def _focus_segment(self, job_id: str, index: int) -> None:
        bench = getattr(self.window, "workbench", None)
        if bench is None or str(getattr(bench, "job_id", "") or "") != job_id:
            return
        stack = getattr(self.window, "stack", None)
        if stack is not None and hasattr(stack, "setCurrentWidget"):
            try:
                stack.setCurrentWidget(bench)
            except Exception:  # noqa: BLE001
                pass
        for name in ("show_segment_for_edit", "select_segment"):
            method = getattr(bench, name, None)
            if callable(method):
                try:
                    method(int(index))
                    return
                except Exception:  # noqa: BLE001
                    continue

    def _start_after_approval(self, job_id: str, attempt_id: str = "") -> None:
        key = attempt_id or str(job_id or "")
        if not job_id or key in self._start_claims:
            return
        self._start_claims.add(key)
        window = self.window
        if str(getattr(window, "_current_job_id", "") or "") == job_id:
            starter = getattr(window, "start_or_resume", None)
            if callable(starter):
                starter()
            return
        opener = getattr(window, "open_job", None)
        if not callable(opener):
            return

        def start_opened() -> None:
            if str(getattr(window, "_current_job_id", "") or "") != job_id:
                return
            starter = getattr(window, "start_or_resume", None)
            if callable(starter):
                starter()

        opener(job_id, after_open=start_opened)


def attach_workbench(window: Any, bench: QWidget) -> QWidget:
    """Install the shared approval controller on a window's WorkbenchView."""
    controller = getattr(window, "_approval_ui", None)
    if controller is None:
        controller = ApprovalUIController(window)
        window._approval_ui = controller
        window.approval_ui = controller
    controller.install_workbench(bench)
    return bench
