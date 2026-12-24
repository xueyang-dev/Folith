"""On-demand context analysis for concept decision cards (#976 A8).

Clues must match the source examples through terminology.term_spans; the
result is an unsaved suggestion and only the task usage ledger changes.
"""
from __future__ import annotations

import copy
import inspect
import json
import re
import threading
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from . import terminology
from .concept_cards import build_concept_cards
from .engine.redaction import redact_error_text

MAX_EXAMPLES_PER_VARIANT = 4
MAX_EXAMPLES_TOTAL = 12
ANALYSIS_ROLE = "concept_analysis"
SUGGESTION_LABEL = "建议，未保存"
_CAP_REASON = "已到本任务的用量上限，不再发新请求；调高上限后可继续。"
_SPLIT_WORDS = ("split", "keep_variants", "keep-variants", "keep variants",
                "contextual", "contextual_variants", "contextual-variants",
                "different", "分译", "按语境分译", "保留变体", "保留多种译法")
_UNIFY_WORDS = ("unify", "unified", "prefer", "preferred", "single", "same",
                "统一", "统一译名", "统一为", "合并")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _as_list(value: Any) -> list:
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value] if isinstance(value, str) and value.strip() else []


def _segment(value: Any) -> Optional[int]:
    try:
        return None if isinstance(value, bool) or value in (None, "") else int(value)
    except (TypeError, ValueError):
        return None


def _row(row: Mapping[str, Any], key: str, *aliases: str) -> str:
    for name in (key, *aliases):
        if text := _text(row.get(name)):
            return text
    return ""


def _options(card: Mapping[str, Any]) -> list:
    value = card.get("options")
    return [x for x in value if isinstance(x, Mapping)] if isinstance(value, (list, tuple)) else []


def _collect_option_rows(option: Mapping[str, Any], target: str) -> list[dict]:
    rows: list[dict] = []
    seen: set = set()
    for item in option.get("evidence") or []:
        if len(rows) >= MAX_EXAMPLES_PER_VARIANT:
            break
        if isinstance(item, str):
            item = {"source": item}
        if not isinstance(item, Mapping):
            continue
        raw = item.get("segment_index", item.get("index"))
        index = _segment(raw) if raw is not None else None
        if (raw is not None and index is None) or (index is not None and index < 0):
            continue
        source, target_text = _row(item, "source"), _row(item, "target")
        identity = index if index is not None else (source, target_text)
        if identity in seen:
            continue
        seen.add(identity)
        if source or target_text:
            rows.append({"segment_index": index, "source": source,
                         "target": target_text, "variant": target})
    return rows


def _round_robin(groups: Sequence[Sequence[Mapping[str, Any]]],
                 limit: int) -> list[dict]:
    selected: list[dict] = []
    longest = max((len(rows) for rows in groups), default=0)
    for position in range(longest):
        for rows in groups:
            if len(selected) >= limit:
                return selected
            if position < len(rows):
                selected.append(dict(rows[position]))
    return selected


def select_context_examples(
    card: Mapping[str, Any], pairs: Optional[Sequence[Mapping[str, Any]]] = None,
) -> list[dict]:
    """Select at most four examples per variant and twelve in total."""
    card = card if isinstance(card, Mapping) else {}
    groups = []
    for option in _options(card):
        target = _text(option.get("target"))
        if target and (rows := _collect_option_rows(option, target)):
            groups.append(rows[:MAX_EXAMPLES_PER_VARIANT])
    return _round_robin(groups, MAX_EXAMPLES_TOTAL)


def _examples(rows: Optional[Sequence[Any]]) -> list[dict]:
    return [dict(row) for row in rows or [] if isinstance(row, Mapping)]


def analysis_prompt(
    card: Mapping[str, Any],
    examples: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    pairs: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Tuple[str, str]:
    """Build the single-request (system, user) prompt for context analysis."""
    card = card if isinstance(card, Mapping) else {}
    selected = (select_context_examples(card, pairs) if examples is None
                else _examples(examples))
    system = (
        "你是术语概念的语境分析助手。只分析给定的概念词形、译名和例句，不要改写译文，不要输出编辑操作。"
        "每个译名给出最符合例句的语境线索（context_cues）、含义标签（sense_label）、理由（rationale）"
        "以及段号（evidence_segments）；线索必须逐字摘自所给例句的原文，不得改写、概括或编造。"
        "多个译名各有语境时建议 split（按语境分译），确实只有一种译法时建议 unify（统一译名）。"
        "严格返回 JSON：{\"recommendation\":\"split|unify\",\"preferred_target\":\"统一时的译名或空\","
        "\"reason\":\"总体理由\",\"variants\":[{\"target\":\"译名\",\"context_cues\":[\"逐字线索\"],"
        "\"sense_label\":\"含义\",\"rationale\":\"理由\",\"evidence_segments\":[0]}],\"rejected_alternatives\":[]}。")
    lines = ["请按语境分析下面这个概念卡的译名用法。不要保存任何内容。",
             f"概念词形：{'、'.join(str(x) for x in (card.get('members') or []))}",
             f"概念键：{'、'.join(str(x) for x in (card.get('member_keys') or []))}",
             "待分析译名与例句（每条线索必须逐字出现在对应例句的原文里）："]
    if not selected:
        lines.append("（没有可用例句）")
    grouped: Dict[str, list[Mapping[str, Any]]] = {}
    for row in selected:
        grouped.setdefault(_row(row, "variant") or "(未分组)", []).append(row)
    for target, rows in grouped.items():
        lines.append(f"译名：{target}")
        for number, row in enumerate(rows, 1):
            segment = _segment(row.get("segment_index"))
            label = f"例{number}（段 {segment}）" if segment is not None else f"例{number}"
            lines.append(f"  {label}原文：{_row(row, 'source')}；译文：{_row(row, 'target')}")
    lines.append("只返回一个 JSON 对象：recommendation 为 split 或 unify；variants 每项含 "
                 "target、context_cues、sense_label、rationale、evidence_segments；线索"
                 "必须逐字摘自上面的原文例句；preferred_target 只在 unify 时填写。")
    return system, "\n".join(lines)


def _load_payload(raw: Any) -> Any:
    if isinstance(raw, (Mapping, list)):
        return raw
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text,
                      flags=re.IGNORECASE).strip()
    if not text:
        raise ValueError("模型没有返回内容")
    try:
        return json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"模型返回不是合法 JSON：{exc}") from exc


def _recommendation(meta: Mapping[str, Any], variants: Sequence[Mapping[str, Any]],
                    preferred: str) -> str:
    text = _text(meta.get("recommendation") or meta.get("suggested_action")
                 or meta.get("suggestion") or meta.get("action")).casefold()
    if text in _SPLIT_WORDS or any(w in text for w in ("split", "分译", "keep_variant", "contextual")):
        return "split"
    if text in _UNIFY_WORDS or any(w in text for w in ("unify", "统一", "prefer", "single")):
        return "unify"
    if meta.get("keep_variants") is True:
        return "split"
    return "split" if len(variants) >= 2 else "unify" if len(variants) == 1 or preferred else ""


def parse_analysis_response(
    raw: Any,
    examples: Optional[Sequence[Mapping[str, Any]]] = None,
    card: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Parse one reply, dropping non-source, unregistered and invented fields."""
    if examples is None and isinstance(card, Mapping):
        examples = select_context_examples(card)
    examples = _examples(examples)
    targets = {_text(o.get("target")).casefold(): _text(o.get("target"))
               for o in _options(card) if _text(o.get("target"))}
    targets.update({_row(r, "variant").casefold(): _row(r, "variant")
                    for r in examples if _row(r, "variant")})

    def canonical(value: Any) -> str:
        display = _text(value)
        found = targets.get(display.casefold()) if display else None
        return found if found is not None else ("" if targets else display)

    def failed(message: str) -> Dict[str, Any]:
        return _result(ok=False, error=message, card=card, examples=examples)

    try:
        payload = _load_payload(raw)
    except ValueError as exc:
        return failed(redact_error_text(str(exc)))
    if not (isinstance(payload, Mapping) and isinstance(payload.get("variants"), list)):
        return failed("模型返回格式无效：缺少 variants 数组")
    meta, items = payload, payload["variants"]
    variants: list[dict] = []
    for item in items:
        if not isinstance(item, Mapping) or not (target := canonical(item.get("target"))):
            continue
        key = target.casefold()
        sample = [row for row in examples if _row(row, "variant")
                  and _row(row, "variant").casefold() == key] \
            or [row for row in examples if target in _row(row, "target")] or examples
        raw_cues = _as_list(item.get("context_cues", item.get("clues")))
        cues = list(dict.fromkeys(
            cue for raw_cue in raw_cues
            if isinstance(raw_cue, str) and (cue := raw_cue.strip())
            and any(terminology.term_spans(cue, _row(row, "source")) for row in sample)))
        if any(isinstance(raw_cue, str) and raw_cue.strip() for raw_cue in raw_cues) and not cues:
            continue
        allowed = sorted({_segment(r.get("segment_index")) for r in sample}
                         - {None})
        raw_segments = item.get("evidence_segments")
        evidence = allowed if raw_segments is None else sorted(
            {_segment(x) for x in _as_list(raw_segments)} & set(allowed))
        variants.append({"target": target, "context_cues": cues,
                         "sense_label": _text(item.get("sense_label")),
                         "rationale": _text(item.get("rationale") or item.get("reason")),
                         "evidence_segments": evidence})
    if not variants:
        return failed("没有可用建议")
    preferred_raw = _text(meta.get("preferred_target") or meta.get("preferred"))
    recommendation = _recommendation(meta, variants, preferred_raw)
    preferred = canonical(preferred_raw) if preferred_raw else ""
    if recommendation == "split":
        preferred = ""
    elif recommendation == "unify" and not preferred_raw and len(variants) == 1:
        preferred = variants[0]["target"]
    return _result(ok=True, error="", card=card, examples=examples, variants=variants,
                   recommendation=recommendation, preferred_target=preferred,
                   reason=_text(meta.get("reason") or meta.get("rationale")))


def _usage_summary(ledger: Mapping[str, Any]) -> Dict[str, Any]:
    ledger = ledger if isinstance(ledger, Mapping) else {}
    return {**{key: int(ledger.get(key) or 0) for key in
               ("calls", "failures", "prompt_tokens", "completion_tokens", "total_tokens")},
            "latency_seconds": float(ledger.get("latency_seconds") or 0.0)}


def _result(*, ok: bool, error: str, card: Optional[Mapping[str, Any]],
            examples: Sequence[Mapping[str, Any]] = (),
            variants: Sequence[Mapping[str, Any]] = (),
            recommendation: str = "", preferred_target: str = "",
            reason: str = "", calls: int = 0,
            usage: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    result = {
        "ok": bool(ok), "error": str(error or ""),
        "card_id": _text((card or {}).get("card_id")) if isinstance(card, Mapping) else "",
        "saved": False, "label": SUGGESTION_LABEL,
        "recommendation": str(recommendation or ""),
        "preferred_target": str(preferred_target or ""),
        "variants": [dict(item) for item in variants],
        "rejected_alternatives": [],
        "reason": str(reason or ""),
        "examples": [dict(row) for row in examples],
        "calls": int(calls), "usage": dict(usage or _usage_summary({})),
    }
    return result


def _invoke(fn, args: tuple, kwargs: dict,
            delay: Optional[float]) -> tuple[Any, str, bool]:
    if delay is None:
        try:
            return fn(*args, **kwargs), "", False
        except Exception as exc:  # noqa: BLE001
            return None, str(exc) or type(exc).__name__, False
    outcome: list = []

    def worker() -> None:
        try:
            outcome.append((fn(*args, **kwargs), "", False))
        except BaseException as exc:  # noqa: BLE001
            outcome.append((None, str(exc) or type(exc).__name__, False))

    thread = threading.Thread(target=worker, daemon=True, name="folith-concept-analysis")
    thread.start()
    thread.join(max(0.0, float(delay)))
    return (None, "分析超时", True) if thread.is_alive() else (
        outcome[0] if outcome else (None, "", False))


def _call_kwargs(fn, base_url: str) -> Dict[str, Any]:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    extra = any(item.kind == inspect.Parameter.VAR_KEYWORD for item in params.values())
    kwargs = {"temperature": 0.1} if extra or "temperature" in params else {}
    if base_url and (extra or "base_url" in params):
        kwargs["base_url"] = base_url
    return kwargs


def _connection(config: Any) -> tuple[str, str, str, str, str]:
    def read(name: str) -> str:
        if config is None:
            return ""
        value = config.get(name) if isinstance(config, Mapping) else getattr(config, name, "")
        if callable(value):
            try:
                value = value()
            except Exception as exc:  # noqa: BLE001
                value = str(exc) or type(exc).__name__
        return str(value or "").strip()
    base = read("base_url") or read("translator_base_url")
    return read("provider"), read("api_key"), read("model"), base, read("connection_problem")


def _local_cap_error(state: Any) -> str:
    if not isinstance(state, Mapping) or not isinstance(state.get("usage_caps"), Mapping):
        return ""
    caps, ledger = state["usage_caps"], state.get("llm_usage") or {}
    max_calls, max_tokens = int(caps.get("max_calls") or 0), int(caps.get("max_tokens") or 0)
    reached = ((max_calls > 0 and int(ledger.get("calls") or 0) >= max_calls)
               or (max_tokens > 0 and int(ledger.get("total_tokens") or 0) >= max_tokens))
    return _CAP_REASON if reached else ""


def _persist_usage(task: Any, ledger: Mapping[str, Any]) -> bool:
    from folith import usage  # noqa: PLC0415
    if not isinstance(ledger, Mapping) or not int(ledger.get("calls") or 0):
        return False
    payload = copy.deepcopy(dict(ledger))
    if isinstance(task, Mapping):
        usage.merge_ledger(task.setdefault("llm_usage", usage.empty_usage()), payload)
        return True
    try:
        import core  # noqa: PLC0415
        core.mutate_job_state(str(task), lambda latest: usage.merge_ledger(
            latest.setdefault("llm_usage", usage.empty_usage()), copy.deepcopy(payload)))
        return True
    except Exception:  # noqa: BLE001
        return False


def _task_ledger(task: Any) -> Mapping[str, Any]:
    state = task if isinstance(task, Mapping) else (
        __import__("core").load_job_state(str(task)) or {})
    ledger = state.get("llm_usage")
    return ledger if isinstance(ledger, Mapping) else {}


def analyze_concept_context(
    job_id: Any,
    card: Mapping[str, Any],
    config: Any = None,
    *,
    call_llm: Optional[callable] = None,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Analyze one concept card for a task without writing concept data."""
    from folith import usage  # noqa: PLC0415
    card = card if isinstance(card, Mapping) else {}
    is_state = isinstance(job_id, Mapping)
    if is_state:
        state = job_id
    else:
        import core  # noqa: PLC0415
        state = core.load_job_state(str(job_id))
        if state is None:
            return _result(ok=False, error="找不到任务", card=card)
    provider, api_key, model, base_url, problem = _connection(config)
    secrets = (api_key,) if api_key else ()
    if problem:
        return _result(ok=False, error=redact_error_text(problem, known_secrets=secrets),
                       card=card)
    pairs = state.get("pairs") if isinstance(state.get("pairs"), list) else []
    selected = select_context_examples(card, pairs)
    if not selected:
        return _result(ok=False, error="没有可分析的例句", card=card)
    caps = None
    if not is_state and call_llm is None:
        try:
            from folith import usage_caps as caps  # noqa: PLC0415
        except ImportError:
            pass
    if caps is None and (error := _local_cap_error(state)):
        return _result(ok=False, error=error, card=card, examples=selected)
    system, prompt = analysis_prompt(card, selected, pairs=pairs)
    delay = None
    if timeout is not None:
        try:
            delay = float(timeout) or None
        except (TypeError, ValueError):
            pass
    args = (provider, api_key, model, system, prompt)
    ledger = usage.empty_usage()
    if caps is not None:
        before = _usage_summary(_task_ledger(job_id))
        with caps.direct_calls(str(job_id), ANALYSIS_ROLE) as capped:
            raw, error, timed = _invoke(capped, args, _call_kwargs(capped, base_url), delay)
        snapshot = _usage_summary({})
        if not timed:
            after = _usage_summary(_task_ledger(job_id))
            snapshot = {key: max(0, after[key] - before[key]) for key in before}
            snapshot["latency_seconds"] = round(max(
                0.0, after["latency_seconds"] - before["latency_seconds"]), 6)
        persisted = bool(snapshot["calls"])
    else:
        fn = call_llm or (lambda *a, **k: __import__("core").call_llm(*a, **k))
        work = ledger if delay is None else usage.empty_usage()
        raw, error, timed = _invoke(
            usage.tracked_call(fn, work, role=ANALYSIS_ROLE), args,
            _call_kwargs(fn, base_url), delay)
        if not timed and work is not ledger:
            usage.merge_ledger(ledger, work)
        snapshot, persisted = _usage_summary(ledger), False
    if timed:
        usage.record_call(ledger, role=ANALYSIS_ROLE, provider=provider, model=model,
                          system_prompt=system, user_prompt=prompt, completion="",
                          latency_seconds=delay or 0.0, success=False)
        snapshot, error = _usage_summary(ledger), "分析超时"
        persisted = _persist_usage(job_id, ledger)
    elif caps is None:
        persisted = _persist_usage(job_id, ledger)
    calls = snapshot.get("calls", 0)
    if error:
        result = _result(ok=False, error=redact_error_text(error, known_secrets=secrets),
                         card=card, examples=selected, calls=calls, usage=snapshot)
        result["usage_persisted"] = bool(persisted)
        return result
    result = parse_analysis_response(raw, selected, card=card)
    result.update({"examples": [dict(row) for row in selected], "calls": int(calls),
                   "usage": snapshot, "usage_persisted": bool(persisted)})
    if result.get("error"):
        result["error"] = redact_error_text(result["error"], known_secrets=secrets)
    return result


__all__ = ["ANALYSIS_ROLE", "MAX_EXAMPLES_PER_VARIANT", "MAX_EXAMPLES_TOTAL",
           "SUGGESTION_LABEL", "analysis_prompt", "analyze_concept_context",
           "build_concept_cards", "parse_analysis_response",
           "select_context_examples"]
