"""Read model and background actions for the concept decision dialog (#976).

The dialog itself only renders Qt widgets.  Everything that reads a task, checks
segments or writes a decision happens here (or in :mod:`workspace`) so it can run
on the window's worker runner without blocking the interface thread.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence

import core
from folith import concept_analysis
from folith import concept_cards as cc
from folith import contextual_terms
from folith import segment_locks, terminology
from folith import translation_candidates as candidates

__all__ = [
    "dialog_view", "card_detail", "analyze_card", "save_decision", "preview_revision",
    "apply_revision", "split_concept",
]


def _text(value: Any) -> str:
    return str(value or "").strip()


def _state(job_id: Any) -> dict:
    state = core.load_job_state(job_id)
    if state is None:
        raise ValueError("找不到任务")
    return state


def _running(job_id: Any) -> bool:
    try:
        return bool(core._job_execution_alive(job_id))
    except Exception:  # noqa: BLE001 - a read-only status must not hide the dialog
        return False


def _delivered(job_id: Any, state: Mapping[str, Any]) -> bool:
    if str(state.get("delivery_status") or "") in ("approved", "final"):
        return True
    try:
        return bool(core.list_delivery_snapshots(job_id))
    except Exception:  # noqa: BLE001
        return False


def _blocked_reason(pair: Mapping[str, Any]) -> str:
    if pair.get("readonly") or segment_locks.is_locked(pair):
        return "locked"
    if candidates.locked_protection(pair):
        return "human"
    return ""


def _contextual_row(check: Mapping[str, Any], target: str) -> tuple[str, str, str]:
    """Return ``(status, label, reason_code)`` for one contextual check."""
    status = str(check.get("status") or "")
    label = str(check.get("label") or "")
    if not target.strip():
        return contextual_terms.STATUS_UNCLEAR, contextual_terms.STATUS_LABELS[
            contextual_terms.STATUS_UNCLEAR], "empty_target"
    if status == contextual_terms.STATUS_CONFLICTS:
        return status, label, ("unregistered" if check.get("unregistered")
                               else "other_target")
    if status == contextual_terms.STATUS_UNCLEAR:
        match = check.get("match") or {}
        return status, label, ("multiple_cues"
                               if match.get("status") == "multiple" else "no_cues")
    return status, label, ""


def _unified_row(target: str, preferred: str,
                 registered: Sequence[str]) -> Dict[str, Any]:
    if not target.strip():
        status = contextual_terms.STATUS_UNCLEAR
        return {"status": status, "label": contextual_terms.STATUS_LABELS[status],
                "reason_code": "empty_target", "variant": preferred,
                "matched_targets": [], "unregistered": False, "cues": []}
    hits = contextual_terms._registered_target_hits(list(registered), target)
    other = [hit for hit in hits if hit.casefold() != preferred.casefold()]
    if other:
        return {"status": contextual_terms.STATUS_CONFLICTS,
                "label": contextual_terms.STATUS_LABELS[
                    contextual_terms.STATUS_CONFLICTS],
                "reason_code": "other_target", "variant": preferred,
                "matched_targets": other, "unregistered": False, "cues": []}
    if hits:
        return {"status": contextual_terms.STATUS_CONFORMS,
                "label": contextual_terms.STATUS_LABELS[
                    contextual_terms.STATUS_CONFORMS],
                "reason_code": "", "variant": preferred,
                "matched_targets": hits, "unregistered": False, "cues": []}
    return {"status": contextual_terms.STATUS_CONFLICTS,
            "label": contextual_terms.STATUS_LABELS[
                contextual_terms.STATUS_CONFLICTS],
            "reason_code": "unregistered", "variant": preferred,
            "matched_targets": [], "unregistered": True, "cues": []}


def _card_detail(state: Mapping[str, Any], card: Mapping[str, Any]) -> Dict[str, Any]:
    decision = card.get("decision") or {}
    variants = decision.get("contextual_variants")
    contextual = isinstance(variants, (list, tuple)) and bool(variants)
    preferred = _text(decision.get("preferred_target"))
    unified = bool(preferred) and not decision.get("keep_variants") and not contextual
    kind = ("contextual" if contextual else "unified" if unified
            else "keep" if decision.get("keep_variants") else "none")
    members = [_text(form) for form in card.get("members") or [] if _text(form)]
    options = card.get("options") or []
    option_targets = [_text(o.get("target")) for o in options if _text(o.get("target"))]
    registered = list(dict.fromkeys([
        *option_targets, preferred,
        *([_text(v.get("target")) for v in (variants or []) if _text(v.get("target"))]
          if contextual else []),
    ])) if preferred or contextual else list(dict.fromkeys(option_targets))
    resolver = terminology._concept_input(state.get("concept_decisions"))
    entry = {
        "id": _text(card.get("card_id")) or "dialog",
        "source": members[0] if members else "",
        "source_aliases": members[1:],
    }
    profile = state.get("document_profile")
    pairs = state.get("pairs") or []
    rows: List[Dict[str, Any]] = []
    decided = contextual or unified
    for index, pair in enumerate(pairs):
        if not isinstance(pair, Mapping) or pair.get("excluded"):
            continue
        source = str(pair.get("source") or "")
        if not any(term_matches(form, source) for form in members if form):
            continue
        target = str(pair.get("target") or "")
        segment_decision = decision
        if resolver is not None:
            section_id = _text(pair.get("section_id")) or terminology._section_id_for_segment(
                profile, None, index)
            resolved = resolver.for_entry(entry, segment_id=index,
                                          section_id=section_id)
            if resolved is not None:
                segment_decision = resolved
        check: Dict[str, Any]
        if contextual:
            raw = contextual_terms.check_segment(
                segment_decision, source, target, segment_id=index)
            status, label, reason_code = _contextual_row(raw, target)
            check = {
                "status": status, "label": label, "reason_code": reason_code,
                "variant": _text(raw.get("variant")),
                "matched_targets": list(raw.get("matched_targets") or []),
                "unregistered": bool(raw.get("unregistered")),
                "cues": list(raw.get("cues") or []),
            }
        elif unified:
            check = _unified_row(target, preferred, registered)
        else:
            check = {"status": "", "label": "", "reason_code": "", "variant": "",
                     "matched_targets": [], "unregistered": False, "cues": []}
        blocked = _blocked_reason(pair)
        selectable = bool(
            decided and check["status"] == contextual_terms.STATUS_CONFLICTS
            and not check["unregistered"] and not blocked and target.strip())
        rows.append({
            "segment_index": index,
            "source": source,
            "target": target,
            "status": check["status"],
            "status_label": check["label"],
            "reason_code": check["reason_code"],
            "variant": check["variant"],
            "matched_targets": check["matched_targets"],
            "unregistered": check["unregistered"],
            "cues": check["cues"],
            "blocked_reason": blocked if decided else "",
            "selectable": selectable,
            "protected": list(candidates.protection_of(pair)),
        })
    counts = {status: 0 for status in (
        contextual_terms.STATUS_CONFORMS, contextual_terms.STATUS_CONFLICTS,
        contextual_terms.STATUS_UNCLEAR)}
    for row in rows:
        if row["status"] in counts:
            counts[row["status"]] += 1
    option_indexes = {
        int(index) for option in options
        for index in (option.get("segment_indexes") or [])
        if isinstance(index, int) and not isinstance(index, bool)
    }
    segment_count = len(rows) if rows else len(option_indexes)
    return {
        "card_id": _text(card.get("card_id")),
        "kind": kind,
        "contextual": contextual,
        "unified": unified,
        "examples": rows,
        "summary": {
            "segment_count": segment_count,
            "variant_count": len(options) or len(registered),
            "counts": counts,
        },
        "analysis_examples": len(concept_analysis.select_context_examples(card)),
    }


def _detail_for_card(state: Mapping[str, Any], cards: Sequence[Mapping[str, Any]],
                     card_id: Any) -> tuple[str, Dict[str, Any] | None]:
    if not cards:
        return "", None
    wanted = _text(card_id)
    index = next((i for i, card in enumerate(cards)
                  if wanted and _text(card.get("card_id")) == wanted), 0)
    card = cards[index]
    return _text(card.get("card_id")), _card_detail(state, card)


def _view_from_cards(job_id: Any, state: Mapping[str, Any],
                     cards: Sequence[Mapping[str, Any]],
                     detail_card_id: Any = None) -> Dict[str, Any]:
    cards = list(cards or [])
    chosen_id, detail = _detail_for_card(state, cards, detail_card_id)
    details: List[Dict[str, Any] | None] = [None] * len(cards)
    if detail is not None:
        index = next((i for i, card in enumerate(cards)
                      if _text(card.get("card_id")) == chosen_id), 0)
        details[index] = detail
    return {
        "cards": cards,
        "details": details,
        "detail_card_id": chosen_id,
        "state_revision": int(state.get("snapshot_revision") or 0),
        "running": _running(job_id),
        "delivered": _delivered(job_id, state),
    }


def dialog_view(job_id: Any, detail_card_id: Any = None) -> Dict[str, Any]:
    """Read the cards and only the requested card's per-segment detail."""
    state = _state(job_id)
    cards = cc.build_concept_cards(
        state.get("entity_registry") or [], state.get("pairs") or [],
        state.get("concept_decisions"))
    return _view_from_cards(job_id, state, cards, detail_card_id)


def _card_unchanged(state: Mapping[str, Any], card: Mapping[str, Any],
                    wanted: str) -> None:
    if _text(card.get("card_id")) != wanted:
        raise ValueError("概念或译文已变化，请重新打开概念决策。")
    current_decision = cc.decision_for_keys(
        state.get("concept_decisions") or {}, card.get("member_keys") or [])
    if (current_decision or None) != (card.get("decision") or None):
        raise ValueError("概念或译文已变化，请重新打开概念决策。")


def card_detail(job_id: Any, card_id: Any, card: Mapping[str, Any] | None = None,
                state_revision: Any = None) -> Dict[str, Any]:
    """Compute one card's detail from the dialog's card (no card rebuild).

    Cheap staleness checks: the view's ``snapshot_revision`` must still match
    the task state, and the card id/decision must still match the current
    decision for its member keys.  A mismatch asks the dialog to reopen.
    """
    state = _state(job_id)
    wanted = _text(card_id)
    if state_revision is not None:
        try:
            expected_revision = int(state_revision)
        except (TypeError, ValueError):
            expected_revision = -1
        if expected_revision != int(state.get("snapshot_revision") or 0):
            raise ValueError("概念或译文已变化，请重新打开概念决策。")
    if card is None:
        cards = cc.build_concept_cards(
            state.get("entity_registry") or [], state.get("pairs") or [],
            state.get("concept_decisions"))
        card = next((item for item in cards
                     if _text(item.get("card_id")) == wanted), None)
        if card is None:
            raise ValueError("概念或译文已变化，请重新打开概念决策。")
    else:
        _card_unchanged(state, card, wanted)
    return _card_detail(state, card)


def analyze_card(job_id: Any, card: Mapping[str, Any], config: Any = None) -> Dict[str, Any]:
    """One on-demand context analysis request; never writes decision or text."""
    return concept_analysis.analyze_concept_context(job_id, card, config)


def save_decision(job_id: Any, card: Mapping[str, Any], fields: Mapping[str, Any]) -> Dict[str, Any]:
    from folith.application import workspace as _workspace
    result = _workspace.save_concept_decision(job_id, dict(card), dict(fields))
    cards = list((result or {}).get("cards") or [])
    state = _state(job_id)
    return _view_from_cards(job_id, state, cards,
                            _text((card or {}).get("card_id")))


def preview_revision(job_id: Any, card: Mapping[str, Any]) -> Dict[str, Any]:
    from folith.application import workspace as _workspace
    return _workspace.preview_concept_revision(job_id, dict(card))


def apply_revision(job_id: Any, preview: Mapping[str, Any], selected: List[int]) -> Dict[str, Any]:
    from folith.application import workspace as _workspace
    result = _workspace.apply_concept_revision(job_id, dict(preview), list(selected))
    card_id = _text(((preview or {}).get("card") or {}).get("card_id"))
    cards = list(((result or {}).get("view") or {}).get("cards") or [])
    state = _state(job_id)
    return {**result, "view": _view_from_cards(job_id, state, cards, card_id)}


def split_concept(job_id: Any, card: Mapping[str, Any], form_a: str, form_b: str) -> Dict[str, Any]:
    from folith.application import workspace as _workspace
    result = _workspace.split_concept(job_id, dict(card), form_a, form_b)
    cards = list((result or {}).get("cards") or [])
    state = _state(job_id)
    return _view_from_cards(job_id, state, cards,
                            _text((card or {}).get("card_id")))


def term_matches(form: str, source: str) -> bool:
    return bool(terminology.term_matches(form, source))
