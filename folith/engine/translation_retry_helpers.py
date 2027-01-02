"""Helpers for #673: schema-aligned prompts, Gemini thinking_config, retry feedback,
1-by-1 fallback sibling propagation, and intra-batch TM/passthrough continuity.

Kept separate from ``core.py`` so adding structured retry/continuity behavior
reduces ``core.py`` line count instead of growing it.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from folith import translation_protocol as _translation_protocol

_GEMINI_THINKING_BUDGETS: Dict[str, int] = {
    "none": 0,
    "off": 0,
    "minimal": 512,
    "low": 1024,
    "medium": 4096,
    "high": 8192,
}


def build_repair_user_prompt(
    sources: Sequence[str],
    targets: Sequence[str],
    findings: Sequence[Dict[str, Any]],
    repair_ctx: str,
    fmt_mode: str,
) -> str:
    """Build repair_batch user prompt aligned with the active response format."""
    from folith import batch_alignment as _batch_alignment
    label = _batch_alignment.choose_item_tag_label(sources)
    numbered = "\n".join(
        f"【{label} {i + 1}】\n原文：{s}\n译文：{t}"
        for i, (s, t) in enumerate(zip(sources, targets))
    )
    issues = "\n".join(f"- {label} {f['segment_index'] + 1}: [{f['severity']}] {f['reason']}"
                       for f in findings)
    output_desc = (
        "符合响应 JSON Schema 的 JSON 对象"
        if fmt_mode == "json_schema"
        else "与条目数相同的 JSON 字符串数组"
    )
    return (
        f"{repair_ctx}以下译文未通过检查，请仅修正有问题的条目，其余条目保持原样，"
        f"不要输出【{label} N】标签或额外序号，返回{output_desc}：\n\n{numbered}\n\n问题清单：\n{issues}"
    )


def format_mode_for_response(response_format: Optional[Dict[str, Any]]) -> str:
    """Return ``'json_schema'`` when native JSON-object schema is active, else ``'array'``."""
    if isinstance(response_format, dict) and response_format.get("type") == "json_schema":
        return "json_schema"
    return "array"


def apply_gemini_thinking_config(
    config_kwargs: Dict[str, Any],
    genai_types: Any,
    *,
    reasoning_effort: Optional[str] = None,
    reasoning_mode: Optional[str] = None,
) -> None:
    """Attach Gemini ``ThinkingConfig`` when reasoning_effort/mode is configured."""
    effort = str(reasoning_effort or "").strip().lower()
    mode = str(reasoning_mode or "").strip().lower()
    budget: Optional[int] = None
    if mode in {"off", "none", "disabled"}:
        budget = 0
    elif effort in _GEMINI_THINKING_BUDGETS:
        budget = _GEMINI_THINKING_BUDGETS[effort]
    elif mode in {"on", "enabled", "think", "reasoning"}:
        budget = _GEMINI_THINKING_BUDGETS["medium"]
    if budget is None:
        return
    thinking_cls = getattr(genai_types, "ThinkingConfig", None)
    if thinking_cls is None:
        return
    try:
        config_kwargs["thinking_config"] = thinking_cls(thinking_budget=budget)
    except TypeError:
        return


def retry_user_prompt(
    base_prompt: str,
    last_err: Optional[Exception],
    expected: int,
    *,
    response_format: Optional[Dict[str, Any]] = None,
) -> str:
    """Append concise, sanitized protocol-error feedback on parse-failure retries.

    Only ``TranslationProtocolError`` triggers format feedback; rate-limit and
    transport errors resend ``base_prompt`` unchanged.  Raw provider output is
    never echoed back into the retry prompt.
    """
    if not isinstance(last_err, _translation_protocol.TranslationProtocolError):
        return base_prompt
    code = str(getattr(last_err, "code", "") or "protocol_error")
    mode = format_mode_for_response(response_format)
    if mode == "json_schema":
        shape = (
            f'合法 JSON 对象 {{"translations": [{{"index": 0, "text": "..."}}...]}}，'
            f'其中 translations 数组长度必须恰好为 {expected}'
        )
    else:
        shape = f"长度恰好为 {expected} 的合法 JSON 字符串数组"
    extra_hint = {
        "batch_misalignment": (
            "上次返回存在跨段错位、合并或重复。请严格逐条对应原文翻译，"
            "不要合并相邻条目、不要跳过条目、不要复制其他条目内容。"
        ),
        "prompt_ordinal_echo": (
            "上次返回将提示序号写入了译文。请勿输出【条目 N】等标签或额外序号（如 1.、2.），"
            "仅保留原文本身自带的编号和数字。"
        ),
        "control_tag_leak": (
            "上次返回把控制标签写入了译文。请勿输出【条目 N】等控制标签，只输出纯译文。"
        ),
        "abnormal_expansion": (
            "上次返回将纯数字或极短源段扩写成了无关正文。纯页码/编号应仅保留原数值，"
            "极短片段请只按本段原文忠实翻译，不要复制前文或邻段。"
        ),
    }.get(code, "")
    detail = f"{extra_hint}" if extra_hint else ""
    return (
        f"{base_prompt}\n\n"
        f"【格式纠正提示】上一次返回未通过校验（错误类型：{code}）。{detail}"
        f"请不要输出任何解释或多余字段，严格返回{shape}。"
    )


def _target_context_entry(
    segment_index: int,
    source: str,
    target: str,
    *,
    level: str = "generated",
) -> Dict[str, Any]:
    return {
        "segment_index": segment_index,
        "level": level,
        "source": source,
        "target": target,
    }


def _existing_target_indexes(items: Sequence[Any]) -> set[int]:
    indexes: set[int] = set()
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("segment_index"), int):
            indexes.add(item["segment_index"])
    return indexes


def bridge_intrabatch_context(
    ctx_prev: Sequence[str],
    previous_target: Sequence[Dict[str, Any]],
    batch_pairs: Sequence[Optional[Dict[str, Any]]],
    to_translate: Sequence[Tuple[int, str]],
    *,
    offset: int = 0,
    max_added: int = 3,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Preserve resolved intra-batch TM/passthrough segments as bridged neighbor context.

    When TM hits or passthrough lines sit before or between ``to_translate``
    segments inside the same batch, splicing them out of ``texts`` makes
    non-adjacent sentences appear adjacent.  Appending up to ``max_added``
    resolved entries (excluding quarantined empty rows) in the exact dict schema
    expected by ``folith.context.render_context_packet`` keeps discourse
    continuity intact without changing normal all-LLM batches.
    """
    prev_src = list(ctx_prev or [])
    prev_tgt = [dict(item) if isinstance(item, dict) else item for item in (previous_target or [])]
    if not to_translate or not batch_pairs:
        return prev_src, prev_tgt
    last_translate_idx = max(idx for idx, _ in to_translate)
    resolved_prefix: List[Tuple[int, str, str, str]] = []
    for idx in range(last_translate_idx):
        pair = batch_pairs[idx] if idx < len(batch_pairs) else None
        if not isinstance(pair, dict):
            continue
        prov = str(pair.get("target_provenance") or "")
        if prov == "source_review_required":
            continue
        src = str(pair.get("source") or "").strip()
        tgt = str(pair.get("target") or "").strip()
        if src and tgt:
            resolved_prefix.append((offset + idx, src, tgt, prov or "tm_approved"))
    if not resolved_prefix:
        return prev_src, prev_tgt
    seen_indexes = _existing_target_indexes(prev_tgt)
    for seg_idx, src, tgt, level in resolved_prefix[-max_added:]:
        if src not in prev_src:
            prev_src.append(src)
        if seg_idx not in seen_indexes:
            prev_tgt.append(_target_context_entry(seg_idx, src, tgt, level=level))
            seen_indexes.add(seg_idx)
    return prev_src, prev_tgt


def translate_one_by_one_fallback(
    to_translate: Sequence[Tuple[int, str]],
    batch: Sequence[str],
    batch_pairs: Sequence[Optional[Dict[str, Any]]],
    context_packet: Optional[Dict[str, Any]],
    ctx_prev: Sequence[str],
    ctx_next: Sequence[str],
    *,
    translate_single_fn: Callable[[str, Optional[Dict[str, Any]], List[str], List[str]], str],
    cancel_check: Callable[[], bool],
    offset: int = 0,
    max_context_items: int = 4,
) -> List[str]:
    """Run 1-by-1 fallback while propagating freshly translated sibling segments."""
    base_packet = dict(context_packet) if isinstance(context_packet, dict) else None
    rolling_prev_src = list(
        (base_packet or {}).get("previous_source_context") or ctx_prev or []
    )
    rolling_prev_tgt = [
        dict(item) if isinstance(item, dict) else item
        for item in ((base_packet or {}).get("previous_accepted_target_context") or [])
    ]
    resolved_by_local: Dict[int, Tuple[str, str, str]] = {}
    for idx, pair in enumerate(batch_pairs or ()):
        if (
            isinstance(pair, dict)
            and pair.get("target_provenance") != "source_review_required"
            and str(pair.get("source") or "").strip()
            and str(pair.get("target") or "").strip()
        ):
            prov = str(pair.get("target_provenance") or "tm_approved")
            resolved_by_local[idx] = (str(pair["source"]), str(pair["target"]), prov)

    from folith import epub_emphasis as _epub_emphasis

    batch_marker_ids = sorted({
        mid
        for _local_idx, src in to_translate
        for mid in _epub_emphasis.extract_marker_ids(src)
    })
    targets: List[str] = []
    for local_idx, src in to_translate:
        if cancel_check():
            raise RuntimeError("任务已请求取消")
        # Include any earlier resolved TM/passthrough or freshly translated siblings.
        local_prev_src = list(rolling_prev_src)
        local_prev_tgt = list(rolling_prev_tgt)
        seen_indexes = _existing_target_indexes(local_prev_tgt)
        for prev_i in range(local_idx):
            entry = resolved_by_local.get(prev_i)
            if entry is not None:
                p_src, p_tgt, p_level = entry
                if p_src not in local_prev_src:
                    local_prev_src.append(p_src)
                seg_idx = offset + prev_i
                if seg_idx not in seen_indexes:
                    local_prev_tgt.append(
                        _target_context_entry(seg_idx, p_src, p_tgt, level=p_level)
                    )
                    seen_indexes.add(seg_idx)
        local_prev_src = local_prev_src[-max_context_items:]
        local_prev_tgt = local_prev_tgt[-max_context_items:]

        local_next_src = [
            str(batch[nxt]).replace("\n", " ")
            for nxt in range(local_idx + 1, min(len(batch), local_idx + 3))
        ]
        if not local_next_src:
            local_next_src = list(
                (base_packet or {}).get("next_source_context") or ctx_next or []
            )

        single_packet = (
            dict(
                base_packet,
                current_batch=[src],
                previous_source_context=local_prev_src,
                previous_accepted_target_context=local_prev_tgt,
                next_source_context=local_next_src,
            )
            if base_packet is not None
            else None
        )
        translated = translate_single_fn(src, single_packet, local_prev_src, local_next_src)
        targets.append(translated)
        if str(translated or "").strip():
            ctx_src = (
                str(batch[local_idx])
                if 0 <= local_idx < len(batch) and not _epub_emphasis.has_emphasis_markers(batch[local_idx])
                else _epub_emphasis.strip_injected_markers(src, batch_marker_ids)
            )
            ctx_tgt = (
                _epub_emphasis.strip_injected_markers(str(translated), batch_marker_ids, source=ctx_src)
                if batch_marker_ids
                else str(translated)
            )
            resolved_by_local[local_idx] = (ctx_src, ctx_tgt, "generated")
    return targets
