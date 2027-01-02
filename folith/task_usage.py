"""Pure projection of the task's ``llm_usage`` ledger for the overview (#878).

The overview used to read only ``total_tokens`` and an all-or-nothing
``estimated`` flag.  That could not answer the question the trial asked: *did the
provider report these tokens, and how much of the number is a character guess?*
This module keeps that classification in one pure function so the Qt adapter
stays a thin call, the panel has stable field names, and the cost report and the
ledger can be compared without parsing display text.

Provider-reported fields (prompt/completion/cached/reasoning) are trusted as-is;
a missing optional field is "not reported", never zero.  A call is exact only
when the provider reported prompt and completion tokens; anything else adds to
``estimated_total_tokens`` and keeps ``estimated=True`` for mixed tasks.
"""
from __future__ import annotations

from typing import Any, Dict

#: 用量账本里的角色 → 界面标签（目录键）。
USAGE_ROLE_LABELS = {
    "translation": "翻译",
    "vision": "视觉（读页）",
    "review": "审校",
    "auxiliary": "辅助（画像、理解、标注）",
    "targeted_final_review": "定向终审",
    "annotation": "自动标注",
    "concept_analysis": "概念分析",
}
#: Safe label for unknown/legacy internal role ids shown in usage details.
USAGE_ROLE_FALLBACK = "其他阶段"


def role_label(role: Any) -> str:
    """Translated catalog key for a usage role, with a generic fallback."""
    return USAGE_ROLE_LABELS.get(str(role or ""), USAGE_ROLE_FALLBACK)


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def review_view(review_stats: Dict[str, Any]) -> Dict[str, Any]:
    """Project review batch/segment counts and trigger reasons for displays."""
    review_stats = review_stats if isinstance(review_stats, dict) else {}
    reviewed = _as_int(review_stats.get("batches_reviewed"))
    skipped = _as_int(review_stats.get("batches_skipped_low_risk"))
    reviewed_segments = _as_int(review_stats.get("reviewed_segments"))
    raw_counts = review_stats.get("review_trigger_counts")
    counts: Dict[str, int] = {}
    if isinstance(raw_counts, dict):
        for reason, count in raw_counts.items():
            key = str(reason or "").strip()
            value = _as_int(count)
            if key and value:
                counts[key] = value
    return {
        "available": bool(reviewed or skipped or reviewed_segments or counts),
        "batches_reviewed": reviewed,
        "batches_skipped_low_risk": skipped,
        "reviewed_segments": reviewed_segments,
        "review_trigger_counts": counts,
    }


def usage_view(ledger: Dict[str, Any]) -> Dict[str, Any]:
    """Build the overview's usage dict from ``state["llm_usage"]``."""
    ledger = ledger if isinstance(ledger, dict) else {}
    calls = _as_int(ledger.get("calls"))
    exact_calls = _as_int(ledger.get("exact_token_calls"))
    roles = []
    for key, slot in (ledger.get("by_role") or {}).items():
        if isinstance(slot, dict) and _as_int(slot.get("calls")):
            roles.append({"role": str(key), "label": role_label(key),
                          "calls": _as_int(slot.get("calls")),
                          "failures": _as_int(slot.get("failures")),
                          "tokens": _as_int(slot.get("total_tokens"))})
    roles.sort(key=lambda item: list(USAGE_ROLE_LABELS).index(item["role"])
               if item["role"] in USAGE_ROLE_LABELS else 99)
    models = []
    for key, slot in (ledger.get("by_provider_model") or {}).items():
        if isinstance(slot, dict) and _as_int(slot.get("calls")):
            provider, _, model = str(key).partition("::")
            models.append({"label": " · ".join(part for part in (provider, model)
                                                if part and part != "unknown") or str(key),
                           "calls": _as_int(slot.get("calls")),
                           "tokens": _as_int(slot.get("total_tokens"))})
    models.sort(key=lambda item: -item["tokens"])
    cached_tokens = _as_int(ledger.get("cached_tokens"))
    reasoning_tokens = _as_int(ledger.get("reasoning_tokens"))
    cached_calls = _as_int(ledger.get("cached_token_calls"))
    reasoning_calls = _as_int(ledger.get("reasoning_token_calls"))
    return {
        "available": calls > 0,
        "calls": calls,
        "failures": _as_int(ledger.get("failures")),
        "seconds": round(float(ledger.get("latency_seconds") or 0.0), 1),
        "total_tokens": _as_int(ledger.get("total_tokens")),
        "prompt_tokens": _as_int(ledger.get("prompt_tokens")),
        "completion_tokens": _as_int(ledger.get("completion_tokens")),
        # 缓存/推理是提供方可选回报的字段：只统计明确回报过的调用。
        "cached_tokens": cached_tokens,
        "cached_available": bool(cached_calls or cached_tokens),
        "reasoning_tokens": reasoning_tokens,
        "reasoning_available": bool(reasoning_calls or reasoning_tokens),
        "exact_calls": exact_calls,
        "estimated_calls": max(0, calls - exact_calls),
        "estimated_tokens": _as_int(ledger.get("estimated_total_tokens")),
        # 全部调用都有提供方回报的 token 才算"精确"；只要有一次是估算就整体标为估算。
        "exact": calls > 0 and exact_calls == calls,
        "estimated": calls > 0 and exact_calls < calls,
        "roles": roles,
        "models": models,
    }
