"""Small, thread-safe LLM usage ledger for translation runs.

Providers in the legacy core return plain text, so exact token usage is not
always available at this boundary.  The ledger records provider usage when a
future adapter supplies it and otherwise stores a clearly labelled character
based estimate (roughly four UTF-8 characters per token).  Estimates are for
comparing pipeline choices, never for billing.
"""
from __future__ import annotations

import math
import contextvars
import threading
import time
from typing import Any, Dict, Optional


SCHEMA_VERSION = 1
_LOCK = threading.RLock()
CURRENT_ROLE = contextvars.ContextVar("folith_llm_role", default="unknown")

#: Usage of the provider call that just finished on this thread (#878).
#: ``core.call_llm`` stores it next to the reply text; ``tracked_call`` consumes
#: it before recording, so the task ledger gets the provider's numbers instead
#: of re-estimating from characters.  A thread-local (not a contextvar) because
#: the caller and the recorder are the same worker thread.
_LAST_PROVIDER_USAGE = threading.local()


def _nonnegative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _estimate_tokens(chars: int) -> int:
    return int(math.ceil(max(0, chars) / 4.0)) if chars else 0


def estimate_tokens(chars: int) -> int:
    """Public form of the ledger's character-based token estimate.

    The same ``ceil(chars / 4)`` rule the usage ledger applies to provider
    replies.  Context budgeting uses it so a context budget and the recorded
    prompt cost are expressed in one unit.  It is an estimate for comparing
    pipeline choices, never a billing figure.
    """
    return _estimate_tokens(chars)


def estimate_text_tokens(text: Any) -> int:
    """Convenience wrapper: estimate the tokens of a text value."""
    return _estimate_tokens(len(str(text or "")))


def _field(value: Any, *names: str) -> Any:
    """Read the first present field from an SDK object or a plain dict."""
    if value is None:
        return None
    for name in names:
        read = value.get(name) if isinstance(value, dict) else getattr(value, name, None)
        if read is not None:
            return read
    return None


def normalize_provider_usage(usage: Any) -> Optional[Dict[str, Any]]:
    """Normalize OpenAI-compatible / Gemini usage into the ledger's field names.

    The trace and the task ledger must describe the same request with the same
    numbers.  Values the provider did not report stay ``None`` (unknown), never
    zero; a missing cached or reasoning field is not "0 cache hits".
    """
    if usage is None:
        return None
    prompt = _field(usage, "prompt_tokens", "prompt_token_count")
    completion = _field(usage, "completion_tokens", "candidates_token_count")
    total = _field(usage, "total_tokens", "total_token_count")
    cached = _field(usage, "cached_tokens", "prompt_cache_hit_tokens",
                    "cached_content_token_count")
    if cached is None:
        cached = _field(_field(usage, "prompt_tokens_details"), "cached_tokens")
    reasoning = _field(usage, "reasoning_tokens", "thoughts_token_count")
    if reasoning is None:
        reasoning = _field(_field(usage, "completion_tokens_details"),
                           "reasoning_tokens")
    if all(value is None for value in (prompt, completion, total, cached, reasoning)):
        return None
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": total, "cached_tokens": cached,
            "reasoning_tokens": reasoning}


def capture_provider_usage(text: str, usage: Any) -> str:
    """Remember the usage of the call that just returned, then pass ``text`` on.

    Called by ``core.call_llm`` at the provider boundary: it is one expression,
    so neither the caller's return value nor the core file's line budget grows.
    """
    _LAST_PROVIDER_USAGE.value = normalize_provider_usage(usage)
    return text


def take_provider_usage() -> Optional[Dict[str, Any]]:
    """Consume (and clear) the usage captured for the current thread."""
    value = getattr(_LAST_PROVIDER_USAGE, "value", None)
    _LAST_PROVIDER_USAGE.value = None
    return value


def clear_provider_usage() -> None:
    """Drop a capture that belongs to no current call (e.g. before a retry)."""
    _LAST_PROVIDER_USAGE.value = None


def empty_usage() -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "calls": 0,
        "failures": 0,
        "latency_seconds": 0.0,
        "prompt_chars": 0,
        "completion_chars": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 0,
        "estimated_prompt_tokens": 0,
        "estimated_completion_tokens": 0,
        "estimated_total_tokens": 0,
        "exact_token_calls": 0,
        "cached_token_calls": 0,
        "reasoning_token_calls": 0,
        "by_role": {},
        "by_provider_model": {},
    }


def _usage_value(usage: Any, name: str) -> Optional[int]:
    if usage is None:
        return None
    value = getattr(usage, name, None)
    if value is None and isinstance(usage, dict):
        value = usage.get(name)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _slot(ledger: Dict[str, Any], group: str, key: str) -> Dict[str, Any]:
    defaults = {
        "calls": 0, "failures": 0, "latency_seconds": 0.0,
        "prompt_chars": 0, "completion_chars": 0,
        "prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0,
        "reasoning_tokens": 0, "total_tokens": 0, "estimated_total_tokens": 0,
        "cached_token_calls": 0, "reasoning_token_calls": 0,
    }
    slots = ledger.setdefault(group, {})
    slot = slots.setdefault(key, dict(defaults))
    # A ledger saved before #231 has no cached_tokens key; fill defaults in
    # rather than KeyError on an old, partially-known state.
    for name, value in defaults.items():
        slot.setdefault(name, value)
    return slot


def record_call(
    ledger: Dict[str, Any],
    *,
    role: str,
    provider: str,
    model: str,
    system_prompt: Any,
    user_prompt: Any,
    completion: Any = "",
    usage: Any = None,
    latency_seconds: float = 0.0,
    success: bool = True,
) -> Optional[int]:
    """Merge one call into a shared ledger without exposing prompt contents."""
    if not isinstance(ledger, dict):
        return None
    prompt_chars = len(str(system_prompt or "")) + len(str(user_prompt or ""))
    completion_chars = len(str(completion or ""))
    prompt_tokens = _usage_value(usage, "prompt_tokens")
    completion_tokens = _usage_value(usage, "completion_tokens")
    total_tokens = _usage_value(usage, "total_tokens")
    cached_tokens = _usage_value(usage, "cached_tokens")
    reasoning_tokens = _usage_value(usage, "reasoning_tokens")
    cached_reported = cached_tokens is not None
    reasoning_reported = reasoning_tokens is not None
    # Prompt + completion are the provider's core report; total is derivable
    # when only those two arrived (same rule the request trace uses).
    exact = prompt_tokens is not None and completion_tokens is not None
    if exact and total_tokens is None:
        total_tokens = _nonnegative_int(prompt_tokens) + _nonnegative_int(completion_tokens)
    prompt_tokens = (_nonnegative_int(prompt_tokens)
                     if prompt_tokens is not None else _estimate_tokens(prompt_chars))
    completion_tokens = (_nonnegative_int(completion_tokens)
                         if completion_tokens is not None
                         else _estimate_tokens(completion_chars))
    total_tokens = (_nonnegative_int(total_tokens)
                    if total_tokens is not None
                    else prompt_tokens + completion_tokens)
    # Cached input and reasoning output are subsets/companions the provider may
    # omit independently; unknown stays 0 tokens but is counted as unreported.
    cached_tokens = _nonnegative_int(cached_tokens) if cached_tokens is not None else 0
    reasoning_tokens = (_nonnegative_int(reasoning_tokens)
                        if reasoning_tokens is not None else 0)
    role_key = str(role or "unknown")
    provider_model_key = f"{provider or 'unknown'}::{model or 'unknown'}"
    with _LOCK:
        ledger.setdefault("schema_version", SCHEMA_VERSION)
        ledger["calls"] = _nonnegative_int(ledger.get("calls")) + 1
        if not success:
            ledger["failures"] = _nonnegative_int(ledger.get("failures")) + 1
        latency = max(0.0, float(latency_seconds or 0.0))
        ledger["latency_seconds"] = round(float(ledger.get("latency_seconds") or 0.0) + latency, 6)
        for name, value in (("prompt_chars", prompt_chars), ("completion_chars", completion_chars),
                            ("prompt_tokens", prompt_tokens), ("completion_tokens", completion_tokens),
                            ("cached_tokens", cached_tokens), ("reasoning_tokens", reasoning_tokens),
                            ("total_tokens", total_tokens)):
            ledger[name] = _nonnegative_int(ledger.get(name)) + _nonnegative_int(value)
        if exact:
            ledger["exact_token_calls"] = _nonnegative_int(ledger.get("exact_token_calls")) + 1
        else:
            ledger["estimated_prompt_tokens"] = _nonnegative_int(
                ledger.get("estimated_prompt_tokens")) + prompt_tokens
            ledger["estimated_completion_tokens"] = _nonnegative_int(
                ledger.get("estimated_completion_tokens")) + completion_tokens
            ledger["estimated_total_tokens"] = _nonnegative_int(
                ledger.get("estimated_total_tokens")) + total_tokens
        if cached_reported:
            ledger["cached_token_calls"] = _nonnegative_int(
                ledger.get("cached_token_calls")) + 1
        if reasoning_reported:
            ledger["reasoning_token_calls"] = _nonnegative_int(
                ledger.get("reasoning_token_calls")) + 1
        for group, key in (("by_role", role_key), ("by_provider_model", provider_model_key)):
            slot = _slot(ledger, group, key)
            slot["calls"] += 1
            slot["failures"] += 0 if success else 1
            slot["latency_seconds"] = round(slot["latency_seconds"] + latency, 6)
            slot["prompt_chars"] += prompt_chars
            slot["completion_chars"] += completion_chars
            slot["prompt_tokens"] += prompt_tokens
            slot["completion_tokens"] += completion_tokens
            slot["cached_tokens"] += cached_tokens
            slot["reasoning_tokens"] += reasoning_tokens
            slot["total_tokens"] += total_tokens
            slot["estimated_total_tokens"] += total_tokens if not exact else 0
            slot["cached_token_calls"] += 1 if cached_reported else 0
            slot["reasoning_token_calls"] += 1 if reasoning_reported else 0
    _add_daily(total_tokens, 0 if exact else total_tokens)
    return total_tokens


#: Numeric fields folded by :func:`merge_ledger`.
_LEDGER_SCALARS = (
    "calls", "failures", "prompt_chars", "completion_chars", "prompt_tokens",
    "completion_tokens", "cached_tokens", "reasoning_tokens", "total_tokens",
    "estimated_prompt_tokens", "estimated_completion_tokens",
    "estimated_total_tokens", "exact_token_calls", "cached_token_calls",
    "reasoning_token_calls",
)
_SLOT_SCALARS = (
    "calls", "failures", "prompt_chars", "completion_chars", "prompt_tokens",
    "completion_tokens", "cached_tokens", "reasoning_tokens", "total_tokens",
    "estimated_total_tokens", "cached_token_calls", "reasoning_token_calls",
)


def merge_ledger(target: Dict[str, Any], source: Dict[str, Any]) -> None:
    """Fold a worker's usage accumulator into the task ledger on the owner thread.

    Page-reading threads must not mutate the task's ``state`` directly (the
    streaming design keeps state single-threaded).  They accumulate into their
    own ledger instead; the main thread calls this to fold it in.  ``source`` is
    reset, so calling it after every window never double-counts.
    """
    if not isinstance(target, dict) or not isinstance(source, dict):
        return
    with _LOCK:
        target.setdefault("schema_version", SCHEMA_VERSION)
        for name in _LEDGER_SCALARS:
            target[name] = _nonnegative_int(target.get(name)) + _nonnegative_int(source.get(name))
        target["latency_seconds"] = round(
            float(target.get("latency_seconds") or 0.0)
            + float(source.get("latency_seconds") or 0.0), 6)
        for group in ("by_role", "by_provider_model"):
            for key, slot in (source.get(group) or {}).items():
                if not isinstance(slot, dict):
                    continue
                dest = _slot(target, group, str(key))
                for name in _SLOT_SCALARS:
                    dest[name] = _nonnegative_int(dest.get(name)) + _nonnegative_int(slot.get(name))
                dest["latency_seconds"] = round(
                    float(dest.get("latency_seconds") or 0.0)
                    + float(slot.get("latency_seconds") or 0.0), 6)
        for name in _LEDGER_SCALARS:
            source[name] = 0
        source["latency_seconds"] = 0.0
        source["by_role"] = {}
        source["by_provider_model"] = {}


#: 按天累计的用量（侧栏连接浮窗里的「今天 N tokens」）。只在桌面端设了路径后才写；
#: 只存日期与两个数字，不存任何提示词内容。
_DAILY_LOG: Dict[str, Any] = {"path": None}
_DAILY_KEEP = 31


def set_daily_log(path: Any) -> None:
    """Point the per-day tally at a JSON file (``None`` turns it off)."""
    _DAILY_LOG["path"] = path


def _read_daily(path: Any) -> Dict[str, Any]:
    import json
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _add_daily(total_tokens: int, estimated_tokens: int) -> None:
    path = _DAILY_LOG.get("path")
    if not path:
        return
    import json
    import os
    day = time.strftime("%Y-%m-%d")
    with _LOCK:
        data = _read_daily(path)
        slot = data.get(day) if isinstance(data.get(day), dict) else {}
        slot = {"total_tokens": _nonnegative_int(slot.get("total_tokens")) + total_tokens,
                "estimated_tokens": _nonnegative_int(slot.get("estimated_tokens")) + estimated_tokens}
        data[day] = slot
        for old in sorted(data)[:-_DAILY_KEEP]:
            data.pop(old, None)
        temporary = f"{path}.tmp"
        try:
            with open(temporary, "w", encoding="utf-8") as stream:
                json.dump(data, stream)
            os.replace(temporary, path)
        except OSError:
            pass  # 用量统计不能影响翻译本身


def today_usage() -> Dict[str, int]:
    """今天累计的 ``total_tokens`` 与其中估算的 ``estimated_tokens``。"""
    path = _DAILY_LOG.get("path")
    slot = _read_daily(path).get(time.strftime("%Y-%m-%d")) if path else None
    slot = slot if isinstance(slot, dict) else {}
    return {"total_tokens": _nonnegative_int(slot.get("total_tokens")),
            "estimated_tokens": _nonnegative_int(slot.get("estimated_tokens"))}


def capped(call_fn):
    """:func:`folith.usage_caps.capped` for a stage of an already started run."""
    from folith import usage_caps
    return usage_caps.capped(call_fn, aligned=True)


def tracked_call(call_fn, ledger: Dict[str, Any], *, role: str):
    """Wrap a provider function while preserving its legacy call signature."""
    from folith import usage_caps

    def invoke(provider, api_key, model, system_prompt, user_prompt, **kwargs):
        job_id = usage_caps.current_job_id()
        reserved = usage_caps.reserve(
            job_id, prompt_chars=len(str(system_prompt or "")) + len(str(user_prompt or "")))
        started = time.perf_counter()
        result = ""
        role_token = CURRENT_ROLE.set(role)
        clear_provider_usage()
        with usage_caps.reservation(job_id, reserved) as held:
            try:
                result = call_fn(provider, api_key, model, system_prompt, user_prompt, **kwargs)
                tokens = record_call(ledger, role=role, provider=provider, model=model,
                                     system_prompt=system_prompt, user_prompt=user_prompt,
                                     completion=result, usage=take_provider_usage(),
                                     latency_seconds=time.perf_counter() - started,
                                     success=True)
                usage_caps.settle(job_id, reserved, tokens)
                held.mark_settled()
                return result
            except Exception:
                take_provider_usage()  # a failed call has no reply usage to fold in
                held.refund_if_unsent()
                record_call(ledger, role=role, provider=provider, model=model,
                            system_prompt=system_prompt, user_prompt=user_prompt,
                            completion=result, latency_seconds=time.perf_counter() - started,
                            success=False)
                raise
            except BaseException:
                held.refund_if_unsent()
                raise
            finally:
                CURRENT_ROLE.reset(role_token)
    return invoke
