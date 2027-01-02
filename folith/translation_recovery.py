"""Bounded recovery for batch responses that failed or came back incomplete."""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from . import batch_alignment as _batch_alignment
from . import privacy_mode as _privacy_mode
from . import workflow_errors as _workflow_errors
from .engine import translation_retry_helpers as _retry_helpers


def recover_failed_batch(
    batch_error: RuntimeError, *, bi: int, offset: int, job_id: str,
    texts: Sequence[str], to_translate: Sequence[Tuple[int, str]],
    batch: Sequence[str], batch_pairs: List[Dict[str, Any]], context_packet: Any,
    ctx_prev: Sequence[str], ctx_next: Sequence[str], glossary_text: str,
    style_rules: str, target_lang: str, translator_config: Mapping[str, Any],
    translator_call: Callable, prompt_cost: List[Any], result_cache: Any,
    legacy_policy: bool, enforce_alignment: bool, state: Dict[str, Any], commit_lock: Any,
    save_failure: Callable[[], None], append_event: Callable[[Dict[str, Any]], None],
    on_caption: Optional[Callable],
) -> List[str]:
    """Record a failed batch response, then retry only what it damaged.

    Called from the ``except`` block of the batch request, so a bare ``raise``
    re-raises the provider error unchanged.
    """
    import core

    _workflow_errors.raise_if_fatal(batch_error, job_id)
    if "任务已请求取消" in str(batch_error):
        raise
    err_code = str(getattr(batch_error, "error_code", "") or "")
    bad_positions = list(getattr(batch_error, "affected_indexes", ()) or ())
    localized_err = bool(getattr(batch_error, "localized", False))
    prev_items = getattr(batch_error, "parsed_items", None)
    global_affected = [
        offset + to_translate[pos][0]
        for pos in bad_positions
        if isinstance(pos, int) and 0 <= pos < len(to_translate)
    ]
    failure = {
        "batch": bi, "offset": offset, "segment_count": len(texts),
        "reason": str(batch_error)[:500], "recovered": False,
    }
    if err_code:
        failure["error_code"] = err_code
    if global_affected:
        failure["affected_indexes"] = global_affected
    with commit_lock:
        state.setdefault("translation_failures", []).append(failure)
    append_event({
        "batch": bi, "offset": offset,
        "phase": "translation_protocol_failed",
        "reason": str(batch_error)[:240],
        **({"error_code": err_code} if err_code else {}),
    })
    if len(texts) == 1:
        if err_code in _batch_alignment.ALIGNMENT_ERROR_CODES and prev_items and len(prev_items) == 1:
            # Keep bounded unrecovered alignment failure visible for blocking QA.
            failure["recovery_mode"] = "retained_with_blocking_finding"
            targets = list(prev_items)
        else:
            with commit_lock:
                save_failure()
            raise
    elif localized_err and prev_items and len(prev_items) == len(texts) and bad_positions:
        # Scoped recovery: keep unaffected items untouched and
        # retry only the affected entries one-by-one (bounded).
        failure["recovery_mode"] = "scoped_single_retry"
        if on_caption:
            on_caption(f"批次 {bi + 1} 局部条目异常，仅重译受影响条目...")
        targets = list(prev_items)
        all_ok = True
        for pos in bad_positions:
            if not (0 <= pos < len(to_translate)):
                continue
            if core._runtime_cancel_requested(job_id):
                raise RuntimeError("任务已请求取消")
            local_i, single_src = to_translate[pos]
            s_prev = [
                str(batch[p]) for p in range(max(0, local_i - 2), local_i)
            ] or list(ctx_prev)
            s_next = [
                str(batch[p]) for p in range(local_i + 1, min(len(batch), local_i + 3))
            ] or list(ctx_next)
            try:
                retried_one = core.translate_batch(
                    [single_src], s_prev, s_next, glossary_text, style_rules,
                    target_lang, translator_config["provider"],
                    translator_config["api_key"], translator_config["model"],
                    context_packet=None, call_llm_fn=translator_call,
                    prompt_stats=prompt_cost,
                    result_cache=result_cache, legacy_policy=legacy_policy,
                    enforce_alignment=enforce_alignment, max_attempts=2)[0]
                if str(retried_one or "").strip():
                    targets[pos] = retried_one
            except RuntimeError as single_error:
                _workflow_errors.raise_if_fatal(single_error, job_id)
                if "任务已请求取消" in str(single_error):
                    raise
                single_code = str(getattr(single_error, "error_code", "") or "")
                single_prev = getattr(single_error, "parsed_items", None)
                if single_code in _batch_alignment.ALIGNMENT_ERROR_CODES and single_prev and len(single_prev) == 1:
                    targets[pos] = single_prev[0]
                    all_ok = False
                else:
                    failure["reason"] = str(single_error)[:500]
                    with commit_lock:
                        save_failure()
                    raise
        failure["recovered"] = all_ok
    else:
        failure["recovery_mode"] = "one_by_one"
        if on_caption:
            on_caption(f"批次 {bi + 1} 翻译返回格式或对齐异常，降级为逐段翻译...")
        try:
            partial_ok = [True]

            def _single_recover(src, pkt, p_src, n_src):
                try:
                    return core.translate_batch(
                        [src], p_src, n_src, glossary_text, style_rules, target_lang,
                        translator_config["provider"], translator_config["api_key"],
                        translator_config["model"], context_packet=pkt,
                        call_llm_fn=translator_call, prompt_stats=prompt_cost,
                        result_cache=result_cache, legacy_policy=legacy_policy,
                        enforce_alignment=enforce_alignment, max_attempts=2)[0]
                except RuntimeError as s_err:
                    _workflow_errors.raise_if_fatal(s_err, job_id)
                    if "任务已请求取消" in str(s_err):
                        raise
                    s_code = str(getattr(s_err, "error_code", "") or "")
                    s_prev = getattr(s_err, "parsed_items", None)
                    if s_code in _batch_alignment.ALIGNMENT_ERROR_CODES and s_prev and len(s_prev) == 1:
                        partial_ok[0] = False
                        return s_prev[0]
                    raise

            targets = _retry_helpers.translate_one_by_one_fallback(
                to_translate, batch, batch_pairs, context_packet, ctx_prev, ctx_next,
                offset=offset,
                translate_single_fn=_single_recover,
                cancel_check=lambda: core._runtime_cancel_requested(job_id))
        except Exception as single_error:
            failure["reason"] = str(single_error)[:500]
            with commit_lock:
                save_failure()
            raise
        failure["recovered"] = partial_ok[0]
    return targets


def retry_empty_targets(
    targets: List[str], *, to_translate: Sequence[Tuple[int, str]],
    ctx_prev: Sequence[str], ctx_next: Sequence[str], glossary_text: str,
    style_rules: str, target_lang: str, translator_config: Mapping[str, Any],
    translator_call: Callable, prompt_cost: List[Any], legacy_policy: bool,
    enforce_alignment: bool,
) -> Set[int]:
    """Retry blank items once in place; return batch indexes still blank."""
    import core

    exhausted: Set[int] = set()
    empty_positions = [
        position for position, target in enumerate(targets)
        if not str(target or "").strip()]
    if empty_positions:
        # A model can occasionally return an empty string for a
        # short heading inside an otherwise valid batch.  Retry
        # those segments once, then leave any still-empty target
        # in place for the blocking finding/review gate instead of
        # silently treating the paragraph as translated.
        retry_sources = [
            to_translate[position][1] for position in empty_positions]
        retry_targets = None
        try:
            retry_targets = core.translate_batch(
                retry_sources, ctx_prev, ctx_next, glossary_text,
                style_rules, target_lang,
                translator_config["provider"],
                translator_config["api_key"],
                translator_config["model"],
                context_packet=None,
                call_llm_fn=translator_call,
                prompt_stats=prompt_cost,
                legacy_policy=legacy_policy,
                enforce_alignment=enforce_alignment,
                max_attempts=2)
        except Exception as retry_error:
            if _privacy_mode.is_privacy_blocked_error(retry_error) \
                    or "任务已请求取消" in str(retry_error):
                raise
            retry_targets = None
        if retry_targets and len(retry_targets) == len(empty_positions):
            for position, retried in zip(empty_positions, retry_targets):
                if str(retried or "").strip():
                    targets[position] = retried
        for position in empty_positions:
            if not str(targets[position] or "").strip():
                exhausted.add(
                    to_translate[position][0])
    return exhausted
