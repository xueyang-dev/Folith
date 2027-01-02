"""Desktop concept decisions over the existing registry and candidate contracts.

No new task truth: decisions use concept_cards; text changes use candidates.
The desktop holds the exact preview, not a permission to recompute new edits.
"""
from __future__ import annotations

from folith import concept_cards as cc, concept_revision as cr
from folith import translation_candidates as candidates
from folith.entity_registry import EntityRegistry
from folith.engine._link import core
from folith.engine.locks import _serialized_job_mutation


def _state(job_id, *, writing=False):
    if writing and core._job_execution_alive(job_id):
        raise ValueError("任务仍在执行，请等待后台处理结束")
    state = core.load_job_state(job_id)
    if state is None:
        raise ValueError("找不到任务")
    return state


def _cards(state):
    return cc.build_concept_cards(state.get("entity_registry") or [],
                                  state.get("pairs") or [],
                                  state.get("concept_decisions"))


def view(job_id):
    return {"cards": _cards(_state(job_id))}


def _card(state, expected):
    card = next((c for c in _cards(state)
                 if c["card_id"] == expected.get("card_id")), None)
    if card != expected:
        raise ValueError("概念或译文已变化，请重新打开概念决策。")
    return card


def _validate_contextual_variants(card, variants):
    targets = {cc._casefold(item.get("target")) for item in variants}
    if len(targets) < 2:
        raise ValueError("按语境分译至少需要两个不同的译名。")
    forms = {cc._casefold(form) for form in card.get("members") or []}
    forms.update(cc._casefold(key) for key in card.get("member_keys") or [])
    affected = set(card.get("affected_segments") or [])
    cue_owner = {}
    for variant in variants:
        target_key = cc._casefold(variant.get("target"))
        cues = variant.get("context_cues") or []
        if not cues:
            raise ValueError("每个译名至少需要一条非空的语境线索。")
        for cue in cues:
            cue_key = cc._casefold(cue)
            if cue_key in forms:
                raise ValueError("语境线索不能等于概念词形。")
            owner = cue_owner.setdefault(cue_key, target_key)
            if owner != target_key:
                raise ValueError("同一条语境线索不能重复用于两个译名。")
        if any(segment not in affected
               for segment in variant.get("evidence_segments") or []):
            raise ValueError("证据段不属于当前概念。")


def _unlock_entity_locks(registry, keys, expected_target):
    from folith import entity_registry as _entity_registry
    wanted = {cc._casefold(key) for key in keys or [] if str(key or "").strip()}
    expected = cc._casefold(expected_target)
    for record in registry.records:
        if str(record.get("status") or "").casefold() != "locked":
            continue
        forms = {cc._casefold(record.get("source_form"))}
        forms.update(cc._casefold(alias)
                     for alias in record.get("aliases") or [])
        if not (wanted & forms):
            continue
        legacy = not record.get("lock_source")
        source = str(record.get("lock_source") or "")
        if not source:
            note = str(record.get("notes") or record.get("note") or "")
            source = "concept_decision" if note.startswith("concept decision:") else ""
        if (cc._casefold(record.get("preferred_target")) != expected
                or source != "concept_decision"):
            raise ValueError(
                f"实体「{record.get('source_form')}」另有锁定译名"
                f"「{record.get('preferred_target')}」，请先处理该锁定后再改为分译。")
        kept, removed = [], False
        for item in record.get("observations") or []:
            if isinstance(item, dict) and item.get("provenance") == "human_locked":
                # Every lock a concept decision added goes, including earlier
                # targets; unknown origin is kept as a manual lock.
                if item.get("source") == "concept_decision":
                    continue
                # Tasks saved before locks had a source: drop the current match,
                # and downgrade remaining sourceless locks to reviewed so earlier
                # legacy concept decisions stay recorded without reviving as locks.
                if legacy and not item.get("source"):
                    if not removed and cc._casefold(item.get("target")) == expected:
                        removed = True
                        continue
                    kept.append({**item, "provenance": "reviewed"})
                    continue
            kept.append(item)
        record["observations"] = kept
        record["status"] = "reviewed"
        record["provenance"] = "reviewed"
        record.pop("lock_source", None)
        for key in ("notes", "note"):
            if str(record.get(key) or "").startswith("concept decision:"):
                record[key] = ""
        _entity_registry._refresh_preferred(record)
        if str(record.get("status") or "").casefold() == "locked":
            record["lock_source"] = "manual"


@_serialized_job_mutation
def save_decision(job_id, expected, fields):
    state = _state(job_id, writing=True)
    card = _card(state, expected)
    preferred = str(fields.get("preferred_target") or "").strip()
    keep = bool(fields.get("keep_variants"))
    has_contextual = "contextual_variants" in fields
    contextual = (cc._normalize_contextual_variants(
        fields.get("contextual_variants")) if has_contextual else None)
    if has_contextual and fields.get("contextual_variants"):
        raw_variants = fields.get("contextual_variants")
        if not isinstance(raw_variants, (list, tuple)) \
                or len(raw_variants) != len(contextual):
            raise ValueError("语境分译提交的条数与规范化后条数不一致，未保存。")
        _validate_contextual_variants(card, contextual)
        keep = True
    if not keep and (not preferred or len(preferred) > 300):
        raise ValueError("首选译名不能为空，且不能超过 300 个字符。")
    exceptions = fields.get("exceptions") or []
    for exception in exceptions:
        scope = str(exception.get("scope") or "")
        # Existing section exceptions are carried through unchanged; the UI
        # creates segment exceptions using the engine's zero-based indexes.
        if scope.startswith("segment:"):
            index = int(scope.removeprefix("segment:"))
            if index not in card["affected_segments"]:
                raise ValueError("例外段落不属于当前概念。")
        elif exception not in (card.get("decision") or {}).get("exceptions", []):
            raise ValueError("请选择当前概念中的段落作为例外。")
        if not str(exception.get("target") or "").strip() or len(exception["target"]) > 300:
            raise ValueError("例外译名不能为空，且不能超过 300 个字符。")
    if len({e["scope"] for e in exceptions}) != len(exceptions):
        raise ValueError("同一段落只能有一个例外译名。")
    decisions = cc.normalize_concept_decisions(state.get("concept_decisions"))
    old_decision = cc.decision_for_keys(decisions, card.get("member_keys") or [])
    registry = EntityRegistry(state.get("entity_registry") or [])
    optional = {
        key: fields[key] for key in (
            "contextual_variants", "rejected_alternatives", "related_terms",
            "scope_note", "evidence_anchors", "status") if key in fields
    }
    cc.record_concept_decision(decisions, card=card, registry=registry,
                               preferred_target=preferred, keep_variants=keep,
                               exceptions=exceptions,
                               note=fields.get("note") or "", **optional)
    new_decision = cc.decision_for_keys(
        decisions, card.get("member_keys") or []) or {}
    was_unified = bool(old_decision and old_decision.get("preferred_target")
                       and not old_decision.get("keep_variants"))
    new_split = bool(new_decision.get("keep_variants")
                     or new_decision.get("contextual_variants"))
    if was_unified and new_split:
        _unlock_entity_locks(registry, card.get("member_keys") or [],
                             old_decision.get("preferred_target") or "")
    state["concept_decisions"] = decisions
    state["entity_registry"] = registry.to_list()
    # A decision is not a text adoption or a review approval.
    from folith.engine.glossary_ops import (_refresh_entity_consistency,
                                            _refresh_segment_term_conflicts)
    _refresh_entity_consistency(state, actor="user")
    # A saved decision changes what counts as a terminology violation: clear
    # stale "multiple translations" findings and re-check contextual variants.
    _refresh_segment_term_conflicts(state)
    core._invalidate_final_delivery_state(state)
    core.save_job_state(job_id, state)
    return {"cards": _cards(state)}


@_serialized_job_mutation
def split(job_id, expected, form_a, form_b):
    state = _state(job_id, writing=True)
    card = _card(state, expected)
    if form_a == form_b or not {form_a, form_b} <= set(card["members"]):
        raise ValueError("请选择两个不同的原文形式。")
    decisions = cc.normalize_concept_decisions(state.get("concept_decisions"))
    registry = EntityRegistry(state.get("entity_registry") or [])
    registry.split_variants(form_a, form_b)
    cc.split_concept_card(decisions, form_a, form_b, registry=registry)
    state["concept_decisions"] = decisions
    state["entity_registry"] = registry.to_list()
    from folith.engine.glossary_ops import (_refresh_entity_consistency,
                                            _refresh_segment_term_conflicts)
    _refresh_entity_consistency(state, actor="user")
    _refresh_segment_term_conflicts(state)
    core._invalidate_final_delivery_state(state)
    core.save_job_state(job_id, state)
    return {"cards": _cards(state)}


def _preview(state, card):
    from folith import consistency as _consistency
    preview = cr.preview_concept_revision(
        card, state.get("entity_registry") or [], state.get("pairs") or [],
        state.get("concept_decisions"),
        known_forms=_consistency.collect_known_forms(state),
        document_profile=state.get("document_profile"))
    # Include pair identity/protection/review baselines, not only visible text.
    baselines = [{"index": r["segment_index"],
                  "pair": candidates.pair_signature(state["pairs"][r["segment_index"]])}
                 for r in preview["rows"]]
    protected = [{**r, "source": state["pairs"][r["segment_index"]].get("source", ""),
                  "before": state["pairs"][r["segment_index"]].get("target", "")}
                 for r in preview["protected"]]
    return {"card": card, "preview": preview, "baselines": baselines,
            "protected": protected}


def preview(job_id, expected):
    state = _state(job_id)
    return _preview(state, _card(state, expected))


@_serialized_job_mutation
def apply(job_id, expected_preview, selected):
    state = _state(job_id, writing=True)
    card = _card(state, expected_preview["card"])
    current = _preview(state, card)
    if current != expected_preview:
        raise ValueError("译文已变化，请重新查看修改预览")
    indexes = {r["segment_index"] for r in current["preview"]["rows"]}
    selected = set(selected)
    if not selected or not selected <= indexes:
        raise ValueError("请选择预览中的可修改段落。")
    # The outer task lock spans preview comparison, staging and adoption.
    staged = core.stage_concept_revision(job_id, card,
                                        exclusions=sorted(indexes - selected))
    ids = [r["candidate_id"] for r in staged["created"]]
    result = core.adopt_translation_candidates(job_id, ids, allow_protected=False)
    return {**{k: result[k] for k in ("changed", "results", "skipped")},
            "view": {"cards": _cards(result["state"])}}
