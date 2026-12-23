"""On-demand context analysis for concept decision cards (#976 A8).

``build_concept_cards`` stays strictly read-only and makes zero model calls.
This module owns the one explicit user-triggered request: select at most four
examples per translation variant (twelve total), ask the model for variants,
clues, rationales and a split/unify recommendation, validate every clue
verbatim against the supplied examples, and return an *unsaved* suggestion for
the editor.  It never writes ``concept_decisions``, pairs, registry or any
other existing task data; only the task usage ledger records the call.
"""
from __future__ import annotations

import copy
import inspect
import json
import re
import threading
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .concept_cards import build_concept_cards

MAX_EXAMPLES_PER_VARIANT = 4
MAX_EXAMPLES_TOTAL = 12
ANALYSIS_ROLE = "concept_analysis"
SUGGESTION_LABEL = "建议，未保存"

_SPLIT_WORDS = frozenset({
    "split", "keep_variants", "keep-variants", "keep variants", "contextual",
    "contextual_variants", "contextual-variants", "different", "分译",
    "按语境分译", "保留变体", "保留多种译法",
})
_UNIFY_WORDS = frozenset({
    "unify", "unified", "prefer", "preferred", "single", "same",
    "统一", "统一译名", "统一为", "合并",
})


def _text(value: Any) -> str:
    return str(value or "").strip()


def _key(value: Any) -> str:
    return _text(value).casefold()


def _collect_option_rows(option: Mapping[str, Any], target: str,
                         pair_rows: Sequence[Mapping[str, Any]],
                         max_per_variant: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    seen: set[int] = set()

    def add(segment_index: Any, row: Mapping[str, Any]) -> None:
        if len(rows) >= max_per_variant:
            return
        try:
            index = int(segment_index)
        except (TypeError, ValueError):
            return
        if isinstance(segment_index, bool) or index < 0 or index in seen:
            return
        source = _text(row.get("source"))
        target_text = _text(row.get("target"))
        if index < len(pair_rows):
            pair = pair_rows[index]
            source = _text(pair.get("source")) or source
            target_text = _text(pair.get("target")) or target_text
        if not source and not target_text:
            return
        seen.add(index)
        rows.append({
            "segment_index": index,
            "index": index,
            "source": source,
            "target": target_text,
            "variant": target,
            "target_variant": target,
        })

    evidence_items = (option.get("evidence")
                      if isinstance(option.get("evidence"), (list, tuple))
                      else option.get("examples") or [])
    for position, evidence in enumerate(evidence_items or []):
        if isinstance(evidence, Mapping):
            fallback = position
            segment = evidence.get(
                "segment_index",
                evidence.get("index", evidence.get("segment", fallback)))
            add(segment, evidence)
        elif isinstance(evidence, str) and evidence.strip():
            add(position, {"source": evidence, "target": ""})
    if len(rows) < max_per_variant:
        for index in option.get("segment_indexes") or []:
            if len(rows) >= max_per_variant:
                break
            if isinstance(index, int) and not isinstance(index, bool) \
                    and 0 <= index < len(pair_rows):
                add(index, pair_rows[index])
    if not rows and pair_rows:
        for index, pair in enumerate(pair_rows):
            if len(rows) >= max_per_variant:
                break
            if target in _text(pair.get("target")):
                add(index, pair)
    return rows


def _card_options(card: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    for key in ("options", "variants", "translations"):
        value = card.get(key)
        if isinstance(value, (list, tuple)):
            return [item for item in value if isinstance(item, Mapping)]
    return []


def _example_rows(card: Mapping[str, Any],
                  pairs: Optional[Sequence[Mapping[str, Any]]],
                  max_per_variant: int, max_total: int) -> List[Dict[str, Any]]:
    pair_rows: List[Mapping[str, Any]] = []
    if isinstance(pairs, Sequence) and not isinstance(pairs, (str, bytes)):
        pair_rows = [row for row in pairs if isinstance(row, Mapping)]
    options = _card_options(card)
    per_option: List[Tuple[str, List[Dict[str, Any]]]] = []
    for option in options:
        target = _text(option.get("target"))
        if not target:
            continue
        rows = _collect_option_rows(option, target, pair_rows,
                                    max_per_variant)
        if rows:
            per_option.append((target, rows))

    # Round-robin across variants so the twelve-example budget still covers
    # every variant when there are more than three of them.
    selected: List[Dict[str, Any]] = []
    cursors = [0] * len(per_option)
    while len(selected) < max_total:
        progressed = False
        for position, (target, rows) in enumerate(per_option):
            if len(selected) >= max_total:
                break
            if cursors[position] >= len(rows):
                continue
            taken = dict(rows[cursors[position]])
            cursors[position] += 1
            selected.append(taken)
            progressed = True
        if not progressed:
            break
    return selected


def select_context_examples(
    card: Mapping[str, Any],
    pairs: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    max_per_variant: int = MAX_EXAMPLES_PER_VARIANT,
    max_total: int = MAX_EXAMPLES_TOTAL,
) -> List[Dict[str, Any]]:
    """Select at most four examples per variant and twelve in total."""
    card = card if isinstance(card, Mapping) else {}
    per_variant = max(0, int(max_per_variant))
    total = max(0, int(max_total))
    if not per_variant or not total:
        return []
    return _example_rows(card, pairs, per_variant, total)


select_examples = select_context_examples


def _example_source_text(example: Mapping[str, Any]) -> str:
    for key in ("source", "source_text", "original", "text", "sentence",
                "example"):
        value = _text(example.get(key))
        if value:
            return value
    return ""


def _example_target_text(example: Mapping[str, Any]) -> str:
    for key in ("target", "target_text", "translation", "translated"):
        value = _text(example.get(key))
        if value:
            return value
    return ""


def _example_contains(example: Mapping[str, Any], cue: str) -> bool:
    if not cue:
        return False
    for value in (_example_source_text(example),
                  _example_target_text(example)):
        if value and cue in value:
            return True
    return False


def _variant_key(example: Mapping[str, Any]) -> str:
    for key in ("variant", "target_variant", "translation_variant"):
        value = _text(example.get(key))
        if value:
            return value
    return ""


def _examples_for_target(examples: Sequence[Mapping[str, Any]],
                         target: str) -> List[Mapping[str, Any]]:
    key = _key(target)
    grouped = [row for row in examples if _variant_key(row)]
    if grouped:
        return [row for row in grouped if _key(_variant_key(row)) == key]
    # Ungrouped caller-provided examples: associate by the variant appearing
    # in the example's target text, otherwise fall back to every example.
    matched = [row for row in examples
               if target and target in _example_target_text(row)]
    return matched or list(examples)


def _known_targets(card: Optional[Mapping[str, Any]],
                   examples: Sequence[Mapping[str, Any]],
                   known_targets: Optional[Sequence[Any]]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for value in known_targets or ():
        display = _text(value)
        if display:
            mapping.setdefault(display.casefold(), display)
    if isinstance(card, Mapping):
        for option in _card_options(card):
            display = _text(option.get("target"))
            if display:
                mapping.setdefault(display.casefold(), display)
    for example in examples:
        display = _variant_key(example)
        if display:
            mapping.setdefault(display.casefold(), display)
    return mapping


def _prompt_system() -> str:
    return (
        "你是术语概念的语境分析助手。只分析给定的概念词形、译名和例句，"
        "不要改写译文，不要输出编辑操作。每个译名给出最符合例句的语境线索"
        "（context_cues）、含义标签（sense_label）、理由（rationale）以及"
        "这些例句的段号（evidence_segments）；线索必须逐字摘自所给例句，"
        "不得改写、概括或编造，无法确认的线索不要输出。最后给出建议："
        "多个译名各有语境时建议 split（按语境分译），确实只有一种译法时"
        "建议 unify（统一译名）。严格返回 JSON："
        "{\"recommendation\":\"split|unify\",\"preferred_target\":\"统一时的译名或空\","
        "\"reason\":\"总体理由\",\"variants\":[{\"target\":\"译名\","
        "\"context_cues\":[\"逐字线索\"],\"sense_label\":\"含义\","
        "\"rationale\":\"理由\",\"evidence_segments\":[0]}],"
        "\"rejected_alternatives\":[]}。"
    )


def analysis_prompt(
    card: Mapping[str, Any],
    examples: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    pairs: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Tuple[str, str]:
    """Build the single-request (system, user) prompt for context analysis."""
    card = card if isinstance(card, Mapping) else {}
    if examples is None:
        selected = select_context_examples(card, pairs)
    else:
        selected = [dict(row) for row in examples if isinstance(row, Mapping)]
        options = _card_options(card)
        if options and not any(_variant_key(row) for row in selected):
            # Caller passed raw pair rows; enrich them with variants when
            # possible so the prompt still groups examples clearly.
            enriched: List[Dict[str, Any]] = []
            for row in selected:
                matched = ""
                target_text = _example_target_text(row)
                for option in options:
                    option_target = _text(option.get("target"))
                    if option_target and option_target in target_text:
                        matched = option_target
                        break
                enriched.append({**row, "variant": matched or _variant_key(row),
                                 "target_variant": matched or _variant_key(row)})
            selected = enriched
        # Enforce the same 4/variant, 12-total budget even when callers hand
        # in an unselected example list.
        grouped_for_cap: Dict[str, List[Dict[str, Any]]] = {}
        for row in selected:
            grouped_for_cap.setdefault(_variant_key(row), []).append(dict(row))
        capped: List[Dict[str, Any]] = []
        cursors_cap = {key: 0 for key in grouped_for_cap}
        while len(capped) < MAX_EXAMPLES_TOTAL:
            progressed = False
            for key, rows in grouped_for_cap.items():
                if len(capped) >= MAX_EXAMPLES_TOTAL:
                    break
                if cursors_cap[key] >= len(rows) or cursors_cap[key] >= MAX_EXAMPLES_PER_VARIANT:
                    continue
                capped.append(dict(rows[cursors_cap[key]]))
                cursors_cap[key] += 1
                progressed = True
            if not progressed:
                break
        selected = capped
    lines = [
        "请按语境分析下面这个概念卡的译名用法。不要保存任何内容。",
        f"概念词形：{'、'.join(str(x) for x in (card.get('members') or []))}",
        f"概念键：{'、'.join(str(x) for x in (card.get('member_keys') or []))}",
        "待分析译名与例句（每条线索必须逐字出现在对应例句里）：",
    ]
    if not selected:
        lines.append("（没有可用例句）")
    grouped: Dict[str, List[Mapping[str, Any]]] = {}
    for row in selected:
        variant = _variant_key(row) or "(未分组)"
        grouped.setdefault(variant, []).append(row)
    for target, rows in grouped.items():
        lines.append(f"译名：{target}")
        for number, row in enumerate(rows, 1):
            lines.append(
                f"  例{number}（段 {row.get('segment_index', row.get('index', ''))}）"
                f"原文：{_example_source_text(row)}")
            lines.append(f"  译文：{_example_target_text(row)}")
    lines.append(
        "只返回一个 JSON 对象：recommendation 为 split 或 unify；"
        "variants 每项含 target、context_cues、sense_label、rationale、"
        "evidence_segments；线索必须逐字摘自上面的例句；"
        "preferred_target 只在 unify 时填写。")
    return _prompt_system(), "\n".join(lines)


build_analysis_prompt = analysis_prompt


def _strip_fence(text: str) -> str:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw,
                     flags=re.IGNORECASE).strip()
    return raw


def _load_payload(raw: Any) -> Any:
    if isinstance(raw, (Mapping, list)):
        return raw
    text = _strip_fence(str(raw or ""))
    if not text:
        raise ValueError("模型没有返回内容")
    try:
        return json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"模型返回不是合法 JSON：{exc}") from exc


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        return [value] if value.strip() else []
    return []


def _normalize_segments(value: Any, allowed: Sequence[int]) -> List[int]:
    allowed_set = {int(item) for item in allowed}
    result: List[int] = []
    for item in _as_list(value):
        if isinstance(item, bool):
            continue
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number in allowed_set and number not in result:
            result.append(number)
    return result


def _normalize_recommendation(meta: Mapping[str, Any],
                              variants: Sequence[Mapping[str, Any]]) -> str:
    raw = None
    for key in ("recommendation", "suggested_action", "suggestion", "action",
                "decision"):
        value = meta.get(key)
        if isinstance(value, Mapping):
            value = (value.get("recommendation") or value.get("action")
                     or value.get("type") or value.get("value"))
        if value is not None and str(value).strip():
            raw = str(value).strip()
            break
    if raw is not None:
        lowered = raw.casefold()
        if lowered in _SPLIT_WORDS or any(word in lowered for word in ("split", "分译", "keep_variant", "contextual")):
            return "split"
        if lowered in _UNIFY_WORDS or any(word in lowered for word in ("unify", "统一", "prefer", "single")):
            return "unify"
    if meta.get("keep_variants") is True:
        return "split"
    if _text(meta.get("preferred_target") or meta.get("preferred")
             or meta.get("unified_target")):
        return "unify"
    if len(variants) >= 2:
        return "split"
    if len(variants) == 1:
        return "unify"
    return ""


def parse_analysis_response(
    raw: Any,
    examples: Optional[Sequence[Mapping[str, Any]]] = None,
    card: Optional[Mapping[str, Any]] = None,
    *,
    known_targets: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """Parse one model reply, dropping non-verbatim clues and unknown targets."""
    if isinstance(examples, Mapping) and card is None:
        card = examples
        examples = None
    elif isinstance(examples, Mapping) and isinstance(card, (list, tuple)):
        examples, card = card, examples
    if examples is None and isinstance(card, Mapping):
        examples = select_context_examples(card)
    examples = [
        dict(row) if isinstance(row, Mapping)
        else {"source": str(row or ""), "target": ""}
        for row in (examples or [])
        if isinstance(row, Mapping) or isinstance(row, str)
    ]
    targets = _known_targets(card, examples, known_targets)
    sent_targets = {_key(_variant_key(row)) for row in examples
                    if _variant_key(row)}

    def failed(message: str) -> Dict[str, Any]:
        return _result(ok=False, error=message, card=card, examples=examples,
                       variants=[], recommendation="", preferred_target="",
                       reason="", rejected=[])

    try:
        payload = _load_payload(raw)
    except ValueError as exc:
        return failed(str(exc))
    if isinstance(payload, list):
        meta: Mapping[str, Any] = {}
        items: Optional[List[Any]] = payload
    elif isinstance(payload, Mapping):
        meta = payload
        items = None
        for key in ("variants", "translations", "targets", "options", "items",
                    "results", "suggestions"):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
        if items is None:
            mapped = [
                {"target": target, **value}
                for target, value in payload.items()
                if isinstance(value, Mapping)
                and any(k in value for k in ("context_cues", "cues", "clues",
                                             "rationale", "reason"))
            ]
            if mapped:
                items = mapped
            elif not any(key in payload for key in (
                    "recommendation", "suggested_action", "suggestion", "action",
                    "decision", "variants", "translations")):
                return failed("模型返回格式无效：缺少 variants/recommendation")
            else:
                items = []
    else:
        return failed("模型返回格式无效：需要 JSON 对象或数组")

    variants: List[Dict[str, Any]] = []
    by_target: Dict[str, Dict[str, Any]] = {}
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        raw_target = _text(item.get("target") or item.get("translation")
                           or item.get("name") or item.get("译名"))
        if not raw_target:
            continue
        if targets:
            canonical = targets.get(raw_target.casefold())
            if canonical is None:
                continue
            target = canonical
        else:
            target = raw_target
        target_key = target.casefold()
        if sent_targets and target_key not in sent_targets:
            continue
        target_examples = _examples_for_target(examples, target)
        raw_cues: List[Any] = []
        for key in ("context_cues", "cues", "clues", "context"):
            if key in item:
                raw_cues = _as_list(item.get(key))
                break
        cues: List[str] = []
        considered_cues = 0
        for raw_cue in raw_cues:
            if not isinstance(raw_cue, str):
                continue
            cue = raw_cue.strip()
            if not cue:
                continue
            considered_cues += 1
            if cue in cues:
                continue
            if any(_example_contains(example, cue)
                   for example in target_examples):
                cues.append(cue)
        # Like parse_analysis_response, a suggestion whose supplied evidence
        # is entirely fabricated is discarded rather than presented as fact.
        if considered_cues and not cues:
            continue
        allowed_segments = sorted({
            int(row.get("segment_index", row.get("index")))
            for row in target_examples
            if isinstance(row.get("segment_index", row.get("index")), int)
            and not isinstance(row.get("segment_index", row.get("index")), bool)
        })
        raw_segments = None
        for key in ("evidence_segments", "segments", "segment_indexes"):
            if key in item:
                raw_segments = item.get(key)
                break
        evidence = (_normalize_segments(raw_segments, allowed_segments)
                    if raw_segments is not None
                    else list(allowed_segments))
        sense_label = _text(item.get("sense_label") or item.get("sense")
                            or item.get("meaning") or item.get("含义"))
        rationale = _text(item.get("rationale") or item.get("reason")
                          or item.get("explanation") or item.get("理由"))
        if target_key in by_target:
            existing = by_target[target_key]
            for cue in cues:
                if cue not in existing["context_cues"]:
                    existing["context_cues"].append(cue)
            if rationale and not existing["rationale"]:
                existing["rationale"] = rationale
            if sense_label and not existing["sense_label"]:
                existing["sense_label"] = sense_label
            for segment in evidence:
                if segment not in existing["evidence_segments"]:
                    existing["evidence_segments"].append(segment)
            existing["evidence_segments"] = sorted(
                existing["evidence_segments"])
            continue
        entry = {
            "target": target,
            "context_cues": cues,
            "sense_label": sense_label,
            "rationale": rationale,
            "evidence_segments": evidence,
        }
        by_target[target_key] = entry
        variants.append(entry)

    preferred_raw = _text(meta.get("preferred_target") or meta.get("preferred")
                          or meta.get("unified_target")
                          or meta.get("recommended_target"))
    preferred = ""
    if preferred_raw:
        preferred = targets.get(preferred_raw.casefold(), preferred_raw) \
            if targets else preferred_raw
    recommendation = _normalize_recommendation(meta, variants)
    if recommendation == "unify" and not preferred and variants:
        preferred = variants[0]["target"]
    if recommendation == "split":
        preferred = ""
    reason = _text(meta.get("reason") or meta.get("rationale")
                   or meta.get("summary") or meta.get("explanation"))
    rejected: List[Dict[str, str]] = []
    raw_rejected = meta.get("rejected_alternatives") or meta.get("rejected")
    if isinstance(raw_rejected, (list, tuple)):
        for item in raw_rejected:
            if not isinstance(item, Mapping):
                continue
            target = _text(item.get("target") or item.get("translation"))
            if not target:
                continue
            rejected.append({
                "target": target,
                "reason": _text(item.get("reason") or item.get("rationale")),
            })
    return _result(
        ok=True, error="", card=card, examples=examples, variants=variants,
        recommendation=recommendation, preferred_target=preferred,
        reason=reason, rejected=rejected)


def _usage_summary(ledger: Mapping[str, Any]) -> Dict[str, Any]:
    ledger = ledger if isinstance(ledger, Mapping) else {}
    return {
        "calls": int(ledger.get("calls") or 0),
        "failures": int(ledger.get("failures") or 0),
        "prompt_tokens": int(ledger.get("prompt_tokens") or 0),
        "completion_tokens": int(ledger.get("completion_tokens") or 0),
        "total_tokens": int(ledger.get("total_tokens") or 0),
        "latency_seconds": float(ledger.get("latency_seconds") or 0.0),
    }


def _result(
    *, ok: bool, error: str, card: Optional[Mapping[str, Any]],
    examples: Sequence[Mapping[str, Any]], variants: Sequence[Mapping[str, Any]],
    recommendation: str, preferred_target: str, reason: str,
    rejected: Sequence[Mapping[str, Any]], calls: int = 0,
    usage: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    canonical_variants = [dict(item) for item in variants]
    canonical_rejected = [dict(item) for item in rejected]
    recommendation_value = str(recommendation or "")
    preferred = str(preferred_target or "")
    editor = {
        "variants": canonical_variants,
        "recommendation": recommendation_value,
        "preferred_target": preferred,
        "saved": False,
        "label": SUGGESTION_LABEL,
    }
    return {
        "ok": bool(ok),
        "error": str(error or ""),
        "card_id": _text((card or {}).get("card_id")) if isinstance(card, Mapping) else "",
        "saved": False,
        "suggestion_only": True,
        "is_suggestion": True,
        "unsaved": True,
        "applied": False,
        "dry_run": True,
        "status": "suggestion" if ok else "error",
        "label": SUGGESTION_LABEL,
        "status_label": SUGGESTION_LABEL,
        "recommendation": recommendation_value,
        "suggestion": recommendation_value,
        "suggested_action": recommendation_value,
        "keep_variants": recommendation_value == "split",
        "preferred_target": preferred,
        "variants": canonical_variants,
        "translations": canonical_variants,
        "contextual_variants": canonical_variants,
        "action": recommendation_value,
        "rejected_alternatives": canonical_rejected,
        "reason": str(reason or ""),
        "examples": [dict(row) for row in examples],
        "calls": int(calls),
        "usage": dict(usage or _usage_summary({})),
        "editor": editor,
    }


def _default_call_llm() -> Callable[..., Any]:
    import core  # noqa: PLC0415 - lazy: importing this module never calls a model
    return core.call_llm


def _call_kwargs(call_fn: Callable[..., Any], base_url: str) -> Dict[str, Any]:
    try:
        parameters = inspect.signature(call_fn).parameters
    except (TypeError, ValueError):
        parameters = None
    if parameters is None:
        kwargs: Dict[str, Any] = {"temperature": 0.1}
        if base_url:
            kwargs["base_url"] = base_url
        return kwargs
    has_var_kw = any(item.kind == inspect.Parameter.VAR_KEYWORD
                     for item in parameters.values())
    kwargs = {}
    if has_var_kw or "temperature" in parameters:
        kwargs["temperature"] = 0.1
    if base_url and (has_var_kw or "base_url" in parameters):
        kwargs["base_url"] = base_url
    return kwargs


def _invoke_once(
    call_fn: Callable[..., Any], *, provider: str, api_key: str, model: str,
    system: str, prompt: str, base_url: str, role: str,
    ledger: Dict[str, Any], timeout: Optional[float],
) -> Tuple[Any, str]:
    from folith import usage  # noqa: PLC0415

    kwargs = _call_kwargs(call_fn, base_url)
    if timeout is None:
        tracked = usage.tracked_call(call_fn, ledger, role=role)
        try:
            raw = tracked(provider, api_key, model, system, prompt, **kwargs)
        except Exception as exc:  # noqa: BLE001 - returned as a safe error state
            return None, str(exc) or type(exc).__name__
        return raw, ""

    outcome: Dict[str, Any] = {}
    worker_ledger = usage.empty_usage()

    def worker() -> None:
        tracked = usage.tracked_call(call_fn, worker_ledger, role=role)
        try:
            outcome["raw"] = tracked(provider, api_key, model, system, prompt,
                                     **kwargs)
        except BaseException as exc:  # noqa: BLE001 - propagated via outcome
            outcome["error"] = exc

    thread = threading.Thread(target=worker, daemon=True,
                              name="folith-concept-analysis")
    thread.start()
    thread.join(max(0.0, float(timeout)))
    if thread.is_alive():
        usage.record_call(
            ledger, role=role, provider=provider, model=model,
            system_prompt=system, user_prompt=prompt, completion="",
            latency_seconds=max(0.0, float(timeout)), success=False)
        return None, "分析超时"
    usage.merge_ledger(ledger, worker_ledger)
    if "error" in outcome:
        exc = outcome["error"]
        return None, str(exc) or type(exc).__name__
    return outcome.get("raw"), ""


def _parse_timeout(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def analyze_card_context(
    card: Mapping[str, Any],
    pairs: Optional[Sequence[Mapping[str, Any]]] = None,
    *extra_args: Any,
    call_llm: Optional[Callable[..., Any]] = None,
    provider: str = "",
    api_key: str = "",
    model: str = "",
    base_url: str = "",
    timeout: Optional[float] = None,
    role: str = ANALYSIS_ROLE,
    ledger: Optional[Dict[str, Any]] = None,
    usage_ledger: Optional[Dict[str, Any]] = None,
    examples: Optional[Sequence[Mapping[str, Any]]] = None,
    **extra_kwargs: Any,
) -> Dict[str, Any]:
    """Run one analysis request for a card without touching task state."""
    from folith import usage  # noqa: PLC0415

    if callable(pairs) and call_llm is None:
        call_llm, pairs = pairs, None
    if extra_args and call_llm is None and callable(extra_args[0]):
        call_llm = extra_args[0]
    if call_llm is None:
        for key in ("call", "call_fn", "llm_call", "fake_call", "invoke"):
            if callable(extra_kwargs.get(key)):
                call_llm = extra_kwargs[key]
                break
    card = card if isinstance(card, Mapping) else {}
    selected = ([dict(row) for row in examples if isinstance(row, Mapping)]
                if examples is not None else select_context_examples(card, pairs))
    if not selected:
        return _result(ok=False, error="没有可分析的例句", card=card,
                       examples=[], variants=[], recommendation="",
                       preferred_target="", reason="", rejected=[], calls=0)
    if not call_llm:
        call_llm = _default_call_llm()
    target_ledger = usage_ledger if isinstance(usage_ledger, dict) else ledger
    if not isinstance(target_ledger, dict):
        target_ledger = usage.empty_usage()
    system, prompt = analysis_prompt(card, selected, pairs=pairs)
    raw, error = _invoke_once(
        call_llm, provider=str(provider or ""), api_key=str(api_key or ""),
        model=str(model or ""), system=system, prompt=prompt,
        base_url=str(base_url or ""), role=str(role or ANALYSIS_ROLE),
        ledger=target_ledger, timeout=_parse_timeout(timeout))
    snapshot = _usage_summary(target_ledger)
    if error:
        return _result(ok=False, error=error, card=card, examples=selected,
                       variants=[], recommendation="", preferred_target="",
                       reason="", rejected=[], calls=1, usage=snapshot)
    parsed = parse_analysis_response(raw, selected, card=card)
    parsed["examples"] = [dict(row) for row in selected]
    parsed["calls"] = 1
    parsed["usage"] = snapshot
    return parsed


analyze_card = analyze_card_context


def _config_connection(
    config: Any, *, provider: Optional[str] = None, api_key: Optional[str] = None,
    model: Optional[str] = None, base_url: Optional[str] = None,
) -> Tuple[str, str, str, str, str]:
    values: Dict[str, Any] = {}
    if isinstance(config, Mapping):
        values = dict(config)
    elif config is not None:
        for key in ("provider", "api_key", "model", "base_url",
                    "translator_base_url"):
            try:
                values[key] = getattr(config, key, "")
            except Exception:  # noqa: BLE001
                values[key] = ""
    problem = ""
    if isinstance(config, Mapping):
        problem = _text(config.get("connection_problem"))
    elif config is not None:
        check = getattr(config, "connection_problem", None)
        if callable(check):
            try:
                problem = str(check() or "")
            except Exception as exc:  # noqa: BLE001
                problem = str(exc) or type(exc).__name__
        elif isinstance(check, str):
            problem = check.strip()
    if provider is None:
        provider = _text(values.get("provider"))
    if api_key is None:
        api_key = _text(values.get("api_key"))
    if model is None:
        model = _text(values.get("model"))
    if base_url is None:
        base = values.get("base_url") or values.get("translator_base_url") or ""
        if callable(base):
            try:
                base = base()
            except Exception:  # noqa: BLE001
                base = ""
        base_url = _text(base)
    return _text(provider), _text(api_key), _text(model), _text(base_url), problem


def _persist_usage(target: Any, delta: Mapping[str, Any]) -> bool:
    if not isinstance(delta, Mapping) or not int(delta.get("calls") or 0):
        return False
    from folith import usage  # noqa: PLC0415
    payload = copy.deepcopy(dict(delta))
    if isinstance(target, dict):
        destinations = [target]
    else:
        import core  # noqa: PLC0415
        state = core.load_job_state(str(target))
        if state is None:
            return False
        destinations = [state]
    for state in destinations:
        ledger = state.setdefault("llm_usage", usage.empty_usage())
        usage.merge_ledger(ledger, copy.deepcopy(payload))
    if not isinstance(target, dict):
        import core  # noqa: PLC0415

        def merge(latest: Dict[str, Any]) -> None:
            ledger = latest.setdefault("llm_usage", usage.empty_usage())
            usage.merge_ledger(ledger, copy.deepcopy(payload))

        core.mutate_job_state(str(target), merge)
    return True


def _analyze_task_context(
    job_id_or_state: Any, card: Mapping[str, Any], config: Any = None, *,
    call_llm: Optional[Callable[..., Any]] = None,
    provider: Optional[str] = None, api_key: Optional[str] = None,
    model: Optional[str] = None, base_url: Optional[str] = None,
    timeout: Optional[float] = None, role: str = ANALYSIS_ROLE,
    persist_usage: bool = True, **kwargs: Any,
) -> Dict[str, Any]:
    from folith import usage  # noqa: PLC0415

    if call_llm is None:
        for key in ("call", "call_fn", "llm_call", "fake_call", "invoke"):
            if callable(kwargs.get(key)):
                call_llm = kwargs[key]
                break
    card = card if isinstance(card, Mapping) else {}
    if isinstance(job_id_or_state, Mapping):
        state = job_id_or_state
    else:
        import core  # noqa: PLC0415
        state = core.load_job_state(str(job_id_or_state))
        if state is None:
            return _result(ok=False, error="找不到任务", card=card, examples=[],
                           variants=[], recommendation="", preferred_target="",
                           reason="", rejected=[], calls=0)
    provider_text, key_text, model_text, base_text, problem = _config_connection(
        config, provider=provider, api_key=api_key, model=model,
        base_url=base_url)
    if problem:
        return _result(ok=False, error=problem, card=card, examples=[],
                       variants=[], recommendation="", preferred_target="",
                       reason="", rejected=[], calls=0)
    selected = select_context_examples(card, state.get("pairs") or [])
    if not selected:
        return _result(ok=False, error="没有可分析的例句", card=card,
                       examples=[], variants=[], recommendation="",
                       preferred_target="", reason="", rejected=[], calls=0)
    ledger = usage.empty_usage()
    result = analyze_card_context(
        card, state.get("pairs") or [], call_llm=call_llm, provider=provider_text,
        api_key=key_text, model=model_text, base_url=base_text,
        timeout=timeout, role=role, ledger=ledger, examples=selected)
    if persist_usage:
        try:
            persisted = _persist_usage(job_id_or_state, ledger)
        except Exception:  # noqa: BLE001 - usage bookkeeping must not corrupt data
            persisted = False
        result["usage_persisted"] = bool(persisted)
    else:
        result["usage_persisted"] = False
    if not isinstance(job_id_or_state, Mapping):
        result["job_id"] = str(job_id_or_state)
    return result


def analyze_concept_context(*args: Any, **kwargs: Any) -> Dict[str, Any]:
    """Analyze one concept card context; alias-friendly dispatch.

    Called as ``analyze_concept_context(job_id, card, config)`` (persists only
    the usage ledger) or as ``analyze_concept_context(card, pairs, call_llm=...)``
    when a caller supplies a pure fake call.  The returned suggestion is always
    marked ``saved=False`` / ``"建议，未保存"`` and never writes concept data.
    """
    if not args:
        if "job_id" in kwargs:
            job_id = kwargs.pop("job_id")
            card = kwargs.pop("card", {})
            config = kwargs.pop("config", None)
            return _analyze_task_context(job_id, card, config, **kwargs)
        if "state" in kwargs:
            state = kwargs.pop("state")
            card = kwargs.pop("card", {})
            config = kwargs.pop("config", None)
            return _analyze_task_context(state, card, config, **kwargs)
        if "card" in kwargs:
            card = kwargs.pop("card")
            pairs = kwargs.pop("pairs", None)
            return analyze_card_context(card, pairs, **kwargs)
        return _result(ok=False, error="缺少概念卡", card=None, examples=[],
                       variants=[], recommendation="", preferred_target="",
                       reason="", rejected=[], calls=0)
    first = args[0]
    if isinstance(first, Mapping) and not any(
            key in first for key in ("pairs", "filename", "p2_done", "paras")):
        card = first
        pairs = args[1] if len(args) > 1 and isinstance(
            args[1], (list, tuple)) else kwargs.pop("pairs", None)
        if len(args) > 1 and callable(args[1]) and "call_llm" not in kwargs:
            kwargs["call_llm"] = args[1]
        return analyze_card_context(card, pairs, **kwargs)
    job_id = first
    card = args[1] if len(args) > 1 else kwargs.pop("card", {})
    config = args[2] if len(args) > 2 else kwargs.pop("config", None)
    return _analyze_task_context(job_id, card, config, **kwargs)


# Common aliases used by UI/tests for the same explicit, unsaved operation.
analyze = analyze_concept_context
analyze_context = analyze_concept_context
analyze_concept = analyze_concept_context
analyze_card_context_for_job = analyze_concept_context
request_analysis = analyze_concept_context
context_analysis = analyze_concept_context
suggest_contextual_variants = analyze_concept_context
build_prompt = analysis_prompt
parse_response = parse_analysis_response
parse_concept_analysis_response = parse_analysis_response

__all__ = [
    "ANALYSIS_ROLE",
    "MAX_EXAMPLES_PER_VARIANT",
    "MAX_EXAMPLES_TOTAL",
    "SUGGESTION_LABEL",
    "analysis_prompt",
    "analyze",
    "analyze_card",
    "analyze_card_context",
    "analyze_concept",
    "analyze_concept_context",
    "analyze_context",
    "build_analysis_prompt",
    "build_concept_cards",
    "build_prompt",
    "context_analysis",
    "parse_analysis_response",
    "parse_concept_analysis_response",
    "parse_response",
    "request_analysis",
    "select_context_examples",
    "select_examples",
    "suggest_contextual_variants",
]
