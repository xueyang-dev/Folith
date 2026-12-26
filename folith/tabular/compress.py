"""Over-length tabular translation compression candidates (#1098).

Generates candidate translations ONLY (never modifies ``pairs[i]['target']``),
groups eligible over-length items into batches of 15 per worksheet with zero
automatic retries, enforces usage caps and cancellation while persisting
already-qualified drafts before re-raising stop signals, and gates every
candidate through placeholder, visible-length, and deterministic QA checks.
"""
from __future__ import annotations

import collections
import json
import logging
import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

from folith import (
    segment_locks,
    translation_candidates as _candidates,
    translation_target as _translation_target,
    usage_caps as _usage_caps,
    workflow_errors as _workflow_errors,
)
from . import (
    batching as tab_batch,
    document,
    export as tab_export,
    mapping as col_mapping,
    pipeline as tab_pipe,
    protect,
)

COMPRESS_BATCH_SIZE: int = 15

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)
_QA_PROTECTED_CATEGORIES = frozenset({"numeric_integrity", "terminology_consistency"})


def _normalize_selected_segments(selected: Optional[Iterable[int]], total_pairs: int) -> Optional[Set[int]]:
    if selected is None:
        return None
    out: Set[int] = set()
    for raw in selected:
        idx = int(raw)
        if idx < 0 or idx >= total_pairs:
            raise ValueError(f"段落下标越界：{idx}（共 {total_pairs} 段）。")
        out.add(idx)
    return out


def _pending_candidate_targets(state: Mapping[str, Any]) -> Tuple[Set[str], Set[int]]:
    uids: Set[str] = set()
    indexes: Set[int] = set()
    for rec in _candidates.pending_records(state):
        uid = str(rec.get("segment_uid") or "")
        if uid:
            uids.add(uid)
        idx = _candidates.resolve_segment_index(state, rec)
        if isinstance(idx, int):
            indexes.add(idx)
    return uids, indexes


def plan_overlong_compression(
    state: Mapping[str, Any],
    source_bytes: bytes,
    *,
    selected_segments: Optional[Iterable[int]] = None,
    batch_size: int = COMPRESS_BATCH_SIZE,
) -> Dict[str, Any]:
    """Identify over-length tabular units, skip protected ones, and plan 15-item batches."""
    if not tab_pipe.is_tabular_state(state):
        raise ValueError("超长压缩仅适用于表格/键值任务。")
    if not source_bytes:
        raise ValueError("缺少原始表格文件，无法读取单元格长度上限。")

    recomputed = tab_pipe.recompute_units(state, source_bytes)
    fmt = str(recomputed["format"] or "")
    is_bilingual = bool(recomputed["bilingual"])
    unit_by_id: Dict[str, document.DocumentUnit] = recomputed["unit_by_id"]
    pairs = list(state.get("pairs") or [])
    selected_set = _normalize_selected_segments(selected_segments, len(pairs))
    explicit_selection = selected_set is not None
    pending_uids, pending_indexes = _pending_candidate_targets(state)

    over_length_total = 0
    eligible_items: List[Dict[str, Any]] = []
    skipped_items: List[Dict[str, Any]] = []
    skipped_by_reason: Dict[str, int] = {}

    def _skip(idx: int, uid: str, reason: str) -> None:
        skipped_by_reason[reason] = skipped_by_reason.get(reason, 0) + 1
        skipped_items.append({"segment_index": idx, "unit_id": uid, "reason": reason})

    for idx, pair in enumerate(pairs):
        if selected_set is not None and idx not in selected_set:
            continue
        if not isinstance(pair, Mapping):
            continue
        ext = pair.get("external_segment")
        uid = str(ext.get("external_id") or "") if isinstance(ext, Mapping) else ""
        if not uid:
            unit_ids = (state.get("tabular") or {}).get("unit_ids") or []
            uid = str(unit_ids[idx]) if idx < len(unit_ids) else f"#{idx + 1}"
        unit = unit_by_id.get(uid)
        if unit is None or unit.max_length is None:
            continue

        tgt = str(pair.get("target") or "")
        if not tgt.strip():
            continue
        cur_len = col_mapping.visible_length(tgt, fmt=fmt)
        if cur_len <= unit.max_length:
            continue

        over_length_total += 1

        # Protection & skip checks (never touch locked/readonly/human-protected/pending)
        if pair.get("readonly") or pair.get("excluded"):
            _skip(idx, uid, "readonly")
            continue
        if (
            unit.locked
            or tab_pipe.is_tabular_locked_pair(pair)
            or bool(pair.get("locked"))
            or segment_locks.is_locked(pair)
        ):
            _skip(idx, uid, "locked")
            continue
        if _candidates.locked_protection(pair):
            _skip(idx, uid, "human_protected")
            continue
        seg_uid = str(pair.get(_candidates.SEGMENT_UID_FIELD) or "")
        if idx in pending_indexes or (seg_uid and seg_uid in pending_uids):
            _skip(idx, uid, "existing_pending_candidate")
            continue
        if not explicit_selection and tab_export.is_untouched_imported_existing(
            pair, unit=unit, retranslate_existing=False
        ):
            _skip(idx, uid, "imported_existing")
            continue

        sheet = str((unit.meta or {}).get("sheet") or "__file__")
        eligible_items.append({
            "segment_index": idx,
            "segment_uid": seg_uid,
            "unit_id": uid,
            "sheet": sheet,
            "source": unit.source,
            "current_target": tgt,
            "current_length": cur_len,
            "max_length": int(unit.max_length),
            "context": tab_batch._clip_hint(unit.context),
            "comment": tab_batch._clip_hint(unit.comment),
            "baseline": _candidates.pair_signature(pair),
            "unit": unit,
        })

    # Group consecutive items by sheet so batches never cross worksheets; chunk by batch_size (15)
    eff_batch_size = max(1, int(batch_size or COMPRESS_BATCH_SIZE))
    batches: List[List[Dict[str, Any]]] = []
    cur_sheet: Optional[str] = None
    cur_batch: List[Dict[str, Any]] = []
    for item in eligible_items:
        if cur_batch and (item["sheet"] != cur_sheet or len(cur_batch) >= eff_batch_size):
            batches.append(cur_batch)
            cur_batch = []
        cur_sheet = item["sheet"]
        cur_batch.append(item)
    if cur_batch:
        batches.append(cur_batch)

    return {
        "format": fmt,
        "bilingual": is_bilingual,
        "over_length_total": over_length_total,
        "eligible_count": len(eligible_items),
        "eligible_items": eligible_items,
        "batches": batches,
        "estimated_calls": len(batches),
        "skipped_count": len(skipped_items),
        "skipped_by_reason": dict(sorted(skipped_by_reason.items())),
        "skipped_items": skipped_items,
    }


def _build_compression_prompts(
    batch_items: Sequence[Mapping[str, Any]],
    *,
    target_lang: str,
    fmt: str,
) -> Tuple[str, str]:
    system_prompt = (
        f"你是本地化译文精简助手（目标语言：{target_lang}，格式：{fmt}）。\n"
        "任务：在不改变原意的前提下，压缩每条超长译文，使去掉占位符/标签后的可见长度不超过该条目的 max_length 上限。\n"
        "严格要求：\n"
        "1. 不得删掉否定词（如“不”“无”“未”“禁止”“not”“never”等）、数字、变量/占位符/内联标签和专有名词。\n"
        "2. 必须保留所有已锁定术语的首选译名，不得替换或删改。\n"
        "3. 宁可返回原译文，也不要改变意思。\n"
        "4. 只输出严格 JSON 对象，格式为 "
        '{"items": [{"id": "<条目id>", "target": "<压缩后译文>"}]}，不要输出任何额外说明或 Markdown 以外的内容。'
    )
    payload_items = []
    for item in batch_items:
        entry: Dict[str, Any] = {
            "id": item["unit_id"],
            "source": item["source"],
            "current_target": item["current_target"],
            "current_length": item["current_length"],
            "max_length": item["max_length"],
        }
        if item.get("context"):
            entry["context"] = item["context"]
        if item.get("comment"):
            entry["comment"] = item["comment"]
        payload_items.append(entry)
    user_prompt = json.dumps({"items": payload_items}, ensure_ascii=False, indent=2)
    return system_prompt, user_prompt


def _parse_compression_response(
    raw_text: Any,
    batch_items: Sequence[Mapping[str, Any]],
) -> Dict[str, str]:
    text = str(raw_text or "").strip()
    if not text:
        return {}
    m = _FENCE_RE.match(text)
    if m:
        text = m.group(1).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        # Try extracting first JSON object/array span
        start_obj = text.find("{")
        end_obj = text.rfind("}")
        if 0 <= start_obj < end_obj:
            try:
                parsed = json.loads(text[start_obj : end_obj + 1])
            except json.JSONDecodeError:
                return {}
        else:
            return {}

    wanted_ids = {str(item["unit_id"]) for item in batch_items}
    out: Dict[str, str] = {}
    if isinstance(parsed, Mapping):
        items = parsed.get("items")
        if isinstance(items, list):
            for row in items:
                if isinstance(row, Mapping):
                    uid = str(row.get("id") or row.get("unit_id") or "")
                    if uid in wanted_ids and isinstance(row.get("target"), str):
                        out[uid] = row["target"]
            return out
        for k, v in parsed.items():
            sk = str(k)
            if sk in wanted_ids and isinstance(v, str):
                out[sk] = v
        return out
    if isinstance(parsed, list):
        for row in parsed:
            if isinstance(row, Mapping):
                uid = str(row.get("id") or row.get("unit_id") or "")
                if uid in wanted_ids and isinstance(row.get("target"), str):
                    out[uid] = row["target"]
    return out


def _disqualifying_qa_counter(findings: Sequence[Mapping[str, Any]]) -> collections.Counter:
    """Count blocking findings plus numeric-integrity and locked-term regressions."""
    counter: collections.Counter = collections.Counter()
    for f in findings or ():
        if not isinstance(f, Mapping):
            continue
        sev = str(f.get("severity") or "").strip().lower()
        cat = str(f.get("category") or "").strip().lower()
        if sev == "blocking" or cat in _QA_PROTECTED_CATEGORIES:
            sig = (
                cat,
                str(f.get("kind") or ""),
                str(f.get("summary") or ""),
                str(f.get("reason") or ""),
            )
            counter[sig] += 1
    return counter


def _validate_compressed_candidate(
    item: Mapping[str, Any],
    raw_candidate: Optional[str],
    *,
    fmt: str,
    is_bilingual: bool,
    target_lang: str,
    glossary: Sequence[Mapping[str, Any]],
    state: Mapping[str, Any],
    check_batch_fn: Callable[..., List[Dict[str, Any]]],
) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    """Run placeholder, visible-length, target-invariant, and deterministic QA checks."""
    if raw_candidate is None or not str(raw_candidate).strip():
        return None, "empty", None

    unit: document.DocumentUnit = item["unit"]
    candidate = document._restore_whitespace_and_newlines(
        unit.source,
        str(raw_candidate),
        unit.target if is_bilingual else "",
    )
    if candidate == item["current_target"]:
        return None, "unchanged", None

    inv = _translation_target.validate_translation_target(
        unit.source,
        candidate,
        allow_json=False,
        allow_empty=False,
    )
    if not inv.get("ok"):
        return None, "invalid_target_wrapper", None

    cmp_res = protect.compare(unit.source, candidate, fmt)
    if not cmp_res.get("ok"):
        return None, "broken_placeholders", None

    after_len = col_mapping.visible_length(candidate, fmt=fmt)
    if after_len > int(item["max_length"]):
        return None, "still_over_length", {
            "before_length": int(item["current_length"]),
            "after_length": int(after_len),
            "max_length": int(item["max_length"]),
        }

    # Existing deterministic QA check: discard if candidate introduces ANY new blocking,
    # numeric-integrity, or locked-terminology finding compared to current_target.
    doc_profile = state.get("document_profile")
    old_findings = check_batch_fn(
        [unit.source],
        [item["current_target"]],
        glossary,
        target_lang,
        state=state,
        document_profile=doc_profile,
    )
    new_findings = check_batch_fn(
        [unit.source],
        [candidate],
        glossary,
        target_lang,
        state=state,
        document_profile=doc_profile,
    )
    old_bad = _disqualifying_qa_counter(old_findings)
    new_bad = _disqualifying_qa_counter(new_findings)
    added = new_bad - old_bad
    if added or sum(new_bad.values()) > sum(old_bad.values()):
        return None, "deterministic_qa_regression", {
            "added_findings": [sig[2] or sig[0] for sig in added],
        }

    checks = {
        "placeholder_ok": True,
        "length_ok": True,
        "deterministic_qa_ok": True,
        "before_length": int(item["current_length"]),
        "after_length": int(after_len),
        "max_length": int(item["max_length"]),
        "unit_id": str(item["unit_id"]),
    }
    return candidate, None, checks


def compress_overlong_segments(
    job_id: str,
    *,
    selected_segments: Optional[Iterable[int]] = None,
    dry_run: bool = False,
    provider: str = "",
    api_key: str = "",
    model: str = "",
    actor: str = "cli",
    source: str = "cli",
    call_llm_fn: Optional[Callable[..., Any]] = None,
    batch_size: int = COMPRESS_BATCH_SIZE,
) -> Dict[str, Any]:
    """Generate (or dry-run plan) compression candidates for over-length tabular segments.

    NEVER modifies ``pairs[i]['target']``. Saves all qualified drafts from completed
    batches before re-raising any usage-cap or cancellation stop signal.
    """
    import core  # noqa: PLC0415
    from folith.application import operations as _operations  # noqa: PLC0415

    state = core.load_job_state(job_id)
    if not isinstance(state, dict):
        raise ValueError(f"找不到任务：{job_id}")
    source_bytes = core.load_source(job_id)
    if not source_bytes:
        raise ValueError(f"任务 {job_id} 缺少原始表格文件。")

    plan = plan_overlong_compression(
        state,
        source_bytes,
        selected_segments=selected_segments,
        batch_size=batch_size,
    )
    base_summary: Dict[str, Any] = {
        "job_id": job_id,
        "format": plan["format"],
        "dry_run": bool(dry_run),
        "over_length_total": plan["over_length_total"],
        "eligible_count": plan["eligible_count"],
        "estimated_calls": plan["estimated_calls"],
        "skipped_count": plan["skipped_count"],
        "skipped_by_reason": dict(plan["skipped_by_reason"]),
        "skipped_items": list(plan["skipped_items"]),
    }

    if dry_run or plan["eligible_count"] == 0:
        return {
            **base_summary,
            "llm_calls": 0,
            "created": [],
            "created_count": 0,
            "rejected_items": [],
            "rejected_by_reason": {},
            "still_over_length_count": 0,
            "still_over_length_items": [],
            "still_over_length_unit_ids": [],
        }

    target_lang = str(state.get("target_lang") or "简体中文")
    glossary = core.normalize_glossary(state.get("glossary") or [])
    fmt = plan["format"]
    is_bilingual = bool(plan["bilingual"])

    drafts: List[Dict[str, Any]] = []
    rejected_items: List[Dict[str, Any]] = []
    rejected_by_reason: Dict[str, int] = {}
    still_over_length_items: List[Dict[str, Any]] = []
    llm_calls = 0
    stopped: Optional[BaseException] = None

    def _record_reject(
        item: Mapping[str, Any],
        reason: str,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> None:
        rejected_by_reason[reason] = rejected_by_reason.get(reason, 0) + 1
        rec: Dict[str, Any] = {
            "segment_index": int(item["segment_index"]),
            "unit_id": str(item["unit_id"]),
            "reason": reason,
        }
        if extra:
            rec.update(extra)
        rejected_items.append(rec)
        if reason == "still_over_length":
            still_over_length_items.append(rec)

    def _run_batches(invoke_fn: Callable[..., Any]) -> None:
        nonlocal llm_calls, stopped
        for batch in plan["batches"]:
            if core._runtime_cancel_requested(job_id):
                stopped = _workflow_errors.WorkflowStopped(
                    "任务已请求取消，已停止超长译文压缩。", reason="cancelled"
                )
                break
            try:
                _workflow_errors.check(job_id)
            except Exception as exc:  # noqa: BLE001
                stopped = exc
                break

            sys_prompt, user_prompt = _build_compression_prompts(
                batch, target_lang=target_lang, fmt=fmt
            )
            try:
                raw_reply = invoke_fn(provider, api_key, model, sys_prompt, user_prompt)
            except Exception as exc:  # noqa: BLE001
                if _workflow_errors.fatal_reason(exc):
                    stopped = exc
                    break
                for item in batch:
                    _record_reject(item, "llm_error", {"detail": str(exc)[:160]})
                continue

            parsed_map = _parse_compression_response(raw_reply, batch)
            if not parsed_map:
                for item in batch:
                    _record_reject(item, "parse_error")
                continue

            for item in batch:
                uid = str(item["unit_id"])
                raw_cand = parsed_map.get(uid)
                if raw_cand is None:
                    _record_reject(item, "missing_in_response")
                    continue
                accepted_text, rej_reason, info = _validate_compressed_candidate(
                    item,
                    raw_cand,
                    fmt=fmt,
                    is_bilingual=is_bilingual,
                    target_lang=target_lang,
                    glossary=glossary,
                    state=state,
                    check_batch_fn=core.check_translation_batch,
                )
                if rej_reason is not None or accepted_text is None:
                    _record_reject(item, rej_reason or "rejected", info)
                    continue
                drafts.append({
                    "segment_index": int(item["segment_index"]),
                    "segment_uid": str(item["segment_uid"]),
                    "source": item["source"],
                    "baseline": dict(item["baseline"]),
                    "candidate_target": accepted_text,
                    "checks": info,
                    "origin": _candidates.ORIGIN_LENGTH_COMPRESS,
                    "instruction": f"max_length={item['max_length']}",
                    "rationale": (
                        f"超长译文压缩：{info['before_length']} -> "
                        f"{info['after_length']}（上限 {info['max_length']}）"
                    ),
                    "provider": provider,
                    "model": model,
                    "usage": {"unknown": True},
                })

    created_views: List[Dict[str, Any]] = []

    def _commit_drafts() -> None:
        if not drafts:
            return
        committed = _operations.submit_candidates(
            job_id,
            drafts,
            actor=actor,
            source=source,
            operation="compress_overlong",
            origin=_candidates.ORIGIN_LENGTH_COMPRESS,
        )
        for view in committed.get("created") or []:
            if str(view.get("status") or "") == _candidates.STATUS_PENDING:
                created_views.append(view)
            else:
                rejected_by_reason["stale_on_commit"] = rejected_by_reason.get("stale_on_commit", 0) + 1
                rejected_items.append({
                    "segment_index": view.get("segment_index"),
                    "unit_id": str(((view.get("checks") or {}).get("unit_id")) or ""),
                    "reason": "stale_on_commit",
                })
        for rej in committed.get("rejected") or []:
            r_code = str(rej.get("reason") or "commit_rejected")
            rejected_by_reason[r_code] = rejected_by_reason.get(r_code, 0) + 1
            rejected_items.append({
                "segment_index": rej.get("segment_index"),
                "unit_id": "",
                "reason": r_code,
            })

    orig_exc: Optional[BaseException] = None
    try:
        if call_llm_fn is not None:
            def _counted_custom_call(*args: Any, **kwargs: Any) -> Any:
                nonlocal llm_calls
                llm_calls += 1
                return call_llm_fn(*args, **kwargs)

            wrapped_call = _usage_caps.capped(_counted_custom_call, job_id)
            _run_batches(wrapped_call)
        else:
            with _usage_caps.direct_calls(job_id, "translation") as capped_call:
                def _counted_direct_call(*args: Any, **kwargs: Any) -> Any:
                    nonlocal llm_calls
                    try:
                        reply = capped_call(*args, **kwargs)
                    except BaseException as exc:
                        if not _usage_caps.is_cap_stop(exc):
                            llm_calls += 1
                        raise
                    llm_calls += 1
                    return reply

                _run_batches(_counted_direct_call)
    except BaseException as exc:
        orig_exc = exc
        raise
    finally:
        if drafts:
            if orig_exc is not None or stopped is not None:
                try:
                    _commit_drafts()
                except Exception:  # noqa: BLE001 - never mask original interrupt/stop/error
                    logger.warning(
                        "Failed to flush compression drafts during abort for %s",
                        job_id,
                        exc_info=True,
                    )
            else:
                _commit_drafts()

    if stopped is not None:
        _workflow_errors.raise_if_fatal(stopped, job_id)

    return {
        **base_summary,
        "llm_calls": llm_calls,
        "created": created_views,
        "created_count": len(created_views),
        "rejected_items": rejected_items,
        "rejected_by_reason": dict(sorted(rejected_by_reason.items())),
        "still_over_length_count": len(still_over_length_items),
        "still_over_length_items": still_over_length_items,
        "still_over_length_unit_ids": [str(item["unit_id"]) for item in still_over_length_items],
    }


__all__ = [
    "COMPRESS_BATCH_SIZE",
    "compress_overlong_segments",
    "plan_overlong_compression",
]
