"""Long-document understanding and translation context compilation.

The module keeps five kinds of context separate:
document meaning, local section meaning, terminology, source neighbors, and
accepted target continuity.  It is deliberately JSON-shaped so the result can
be persisted beside a job and reused after a restart.
"""
from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from .workflow_errors import raise_if_fatal


DEFAULT_UNIT_CHARS = 12000
#: #319 plan A: understanding is a map/reduce fan-out of independent model
#: calls, so the pool defaults to 8 lanes.  ``MAX_DIGEST_WORKERS`` is a hard
#: ceiling: a misconfigured environment cannot open more simultaneous requests
#: than the shared request controller / gateway pacing is expected to absorb.
DEFAULT_DIGEST_WORKERS = 8
MAX_DIGEST_WORKERS = 8
DIGEST_WORKERS_ENV = "FOLITH_DIGEST_WORKERS"
MAX_SYNOPSIS_CHARS = 12000
# The context packet is an input budget, separate from the source batch budget.
# Keeping it bounded prevents a large synopsis/profile from silently multiplying
# prompt tokens for every translation batch.
DEFAULT_CONTEXT_BUDGET_CHARS = 7200
TARGET_CONTEXT_LEVELS = (
    "human_accepted",
    "reviewed",
    "tm_approved",
    "generated",
)


def digest_worker_count(value: Optional[int] = None, *,
                        pending: Optional[int] = None) -> int:
    """Understanding pool size: explicit value > env var > default, capped.

    The cap is deliberately a constant, not another environment knob: #319 is
    about making the conversation with the provider faster, not about letting
    a typo open an unbounded number of simultaneous requests.  Per-provider
    pacing/backoff still comes from the shared ``request_control`` controller
    (its request-interval and backoff settings), which every worker here
    acquires before its call.
    """
    raw = value
    if raw is None:
        raw = os.environ.get(DIGEST_WORKERS_ENV, "")
    try:
        workers = int(raw)
    except (TypeError, ValueError):
        workers = DEFAULT_DIGEST_WORKERS
    workers = max(1, min(workers, MAX_DIGEST_WORKERS))
    if pending is not None:
        workers = max(1, min(workers, int(pending)))
    return workers


def _inherited_job_id() -> Optional[str]:
    """The runtime job of the calling (pipeline) thread, if any.

    Pool threads start without the pipeline's thread-local job id (core binds
    it per worker); capturing it here lets a cancel request interrupt a worker
    that is still waiting at the shared request gate, not only an in-flight
    HTTP call.
    """
    try:
        import core
        return core._runtime_job_id()
    except Exception:  # pragma: no cover - direct library/test use
        return None


#: ``core._LLM_CTX`` fields a pool worker must inherit from the pipeline thread.
#: They are thread-local, so a plain ``ThreadPoolExecutor`` lane starts without
#: them; ``core.call_llm`` then resolves the reasoning level / thinking switch
#: from the lane's empty context and sends ``service_default`` (#879).
_INHERITED_LLM_ATTRS = ("base_url", "reasoning_effort", "reasoning_modes")
_UNSET_LLM_CONTEXT = object()


def _inherited_llm_context() -> Dict[str, Any]:
    """Capture the pipeline thread's LLM settings *before* submitting to a pool.

    Pool threads do not inherit thread-locals.  Capturing here (the caller is
    still on the pipeline thread) and re-applying in :func:`_worker_job_context`
    keeps parallel understanding calls on the same reasoning level / thinking
    switch as the serial path, including an explicit "service default" (the
    captured value is ``None``, not a missing key).
    """
    context: Dict[str, Any] = {"job_id": _inherited_job_id()}
    try:
        import core
        for name in _INHERITED_LLM_ATTRS:
            value = getattr(core._LLM_CTX, name, _UNSET_LLM_CONTEXT)
            if value is not _UNSET_LLM_CONTEXT:
                context[name] = value
    except Exception:  # pragma: no cover - direct library/test use
        pass
    return context


@contextmanager
def _worker_job_context(settings: Optional[Dict[str, Any]]):
    """Apply the pipeline thread's job + LLM context on a pool worker thread."""
    if not settings:
        yield
        return
    try:
        import core
    except Exception:  # pragma: no cover - defensive
        yield
        return
    job_id = settings.get("job_id")
    previous_job = getattr(core._RUNTIME_CTX, "job_id", None)
    previous_llm = {name: getattr(core._LLM_CTX, name, None)
                    for name in _INHERITED_LLM_ATTRS}
    if job_id:
        core._RUNTIME_CTX.job_id = job_id
    for name in _INHERITED_LLM_ATTRS:
        if name in settings:
            setattr(core._LLM_CTX, name, settings[name])
    try:
        yield
    finally:
        if job_id:
            core._RUNTIME_CTX.job_id = previous_job
        for name, value in previous_llm.items():
            setattr(core._LLM_CTX, name, value)


def _cancel_check() -> Optional[Callable[[], bool]]:
    try:
        import core
        return core._llm_cancel_check()
    except Exception:  # pragma: no cover - defensive
        return None


def _request_gate(provider: str, api_key: str, model: str, call_llm: Callable):
    """Shared provider request controller, or None when core is unavailable.

    Reusing ``core._llm_request_controller`` means understanding calls observe
    the same per-provider request interval and 429 cooldown as translation
    calls, instead of adding a second, uncoordinated pacing scheme.
    """
    try:
        import core
        target = getattr(call_llm, "request_target", None) or {}
        return core._llm_request_controller(
            provider, model, target.get("api_key", api_key),
            base_url=target.get("base_url") or None)
    except Exception:  # pragma: no cover - direct library/test use
        return None


def _note_rate_limited(gate, error: BaseException) -> None:
    """Push the shared cooldown on a 429; never add a retry of our own."""
    if gate is None:
        return
    try:
        import core
        if core.is_rate_limited(error):
            gate.note_rate_limited()
    except Exception:  # pragma: no cover - defensive
        pass


def _provider_failure_detail(error, fallback):
    """A controlled failure category, never the exception's raw text.

    CX-20: the ``unknown`` branch used to return the raw ``str(error)`` head,
    which a remote reply could fill with echoed credentials, document text or a
    path. It now collapses to the exception class name; classified provider
    errors still use their readable copy.
    """
    try:
        import core
        status = core.provider_error_status(error)
        if status["status"] != "unknown":
            return status["message"]
    except Exception:  # pragma: no cover - defensive import fallback
        pass
    return type(error).__name__ or "未知错误"


def _clean(value: Any, limit: int = 1200) -> str:
    text = "" if value is None else str(value).strip()
    return text[:limit].rstrip()


def _string_list(value: Any, limit: int = 12, item_limit: int = 160) -> List[str]:
    if isinstance(value, str):
        value = re.split(r"[,，;；\n]", value)
    if not isinstance(value, (list, tuple)):
        return []
    out = []
    for item in value:
        item = _clean(item, item_limit)
        if item and item not in out:
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _dedupe_strings(values: Sequence[Any], *, exclude: Optional[Sequence[str]] = None,
                    limit: int = 12) -> List[str]:
    """Keep context order while removing repeated source snippets.

    Repeated neighboring paragraphs are common after PDF extraction and can
    otherwise be sent twice (once as previous context and once as next context).
    Exact matching is intentional: semantic deduplication would risk removing
    a genuinely repeated sentence that is useful for continuity.
    """
    seen = {str(item).strip() for item in (exclude or []) if str(item).strip()}
    result: List[str] = []
    for value in values or []:
        item = str(value or "").strip()
        if not item or item in seen:
            continue
        seen.add(item)
        result.append(item)
        if len(result) >= max(0, int(limit or 0)):
            break
    return result


def _parse_object(text: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(text, str) or not text.strip():
        return None
    candidate = re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.DOTALL)
    candidate = re.sub(r"\s*```$", "", candidate, flags=re.DOTALL).strip()
    try:
        value = json.loads(candidate)
        return value if isinstance(value, dict) else None
    except (TypeError, ValueError):
        pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", candidate):
        try:
            value, _ = decoder.raw_decode(candidate[match.start():])
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _call(call_llm: Callable, provider: str, api_key: str, model: str,
          system_prompt: str, user_prompt: str,
          cancel_check: Optional[Callable[[], bool]] = None) -> Any:
    """One provider request, paced by the shared controller.

    There is intentionally **no retry loop here**: before #319 the digest and
    synopsis path made exactly one attempt per unit (the provider SDK's own
    transport retries are unchanged), and parallelising the calls must not
    multiply attempts.  A 429 only pushes the shared cooldown so the other
    workers slow down instead of stampeding.
    """
    gate = _request_gate(provider, api_key, model, call_llm)
    if gate is not None:
        gate.acquire(cancel_check)
    try:
        try:
            result = call_llm(provider, api_key, model, system_prompt,
                              user_prompt, temperature=0.1)
        except TypeError:
            # Small test/dry-run providers sometimes expose the five-argument form.
            result = call_llm(provider, api_key, model, system_prompt,
                              user_prompt)
    except Exception as exc:
        _note_rate_limited(gate, exc)
        raise
    if gate is not None:
        gate.note_success()
    return result


def _chunk_range(paragraphs: Sequence[str], start: int, end: int,
                 max_chars: int, unit_prefix: str, label: str,
                 kind: str) -> List[Dict[str, Any]]:
    units = []
    chunk_start = start
    chars = 0
    for index in range(start, end + 1):
        size = len(paragraphs[index])
        if index > chunk_start and chars + size > max_chars:
            units.append(_make_unit(paragraphs, chunk_start, index - 1,
                                    unit_prefix, len(units), label, kind))
            chunk_start, chars = index, 0
        chars += size
    if chunk_start <= end:
        units.append(_make_unit(paragraphs, chunk_start, end,
                                unit_prefix, len(units), label, kind))
    return units


def _make_unit(paragraphs: Sequence[str], start: int, end: int,
               prefix: str, number: int, label: str, kind: str) -> Dict[str, Any]:
    return {
        "unit_id": f"{prefix}-{number + 1}",
        "kind": kind,
        "label": _clean(label, 240),
        "start_segment": start,
        "end_segment": end,
        "source": "\n".join(paragraphs[start:end + 1]),
    }


def _section_sort_key(section: Dict[str, Any]) -> Tuple[int, int]:
    """Sort malformed profile ranges after valid ranges without raising."""
    try:
        start = int(section.get("start_segment"))
        end = int(section.get("end_segment"))
    except (TypeError, ValueError):
        return (10**12, 10**12)
    return start, end


def build_semantic_units(
    paragraphs: Sequence[str],
    document_profile: Optional[Dict[str, Any]] = None,
    max_chars: int = DEFAULT_UNIT_CHARS,
) -> List[Dict[str, Any]]:
    """Build section/cluster units from deterministic paragraph ranges.

    Profile ranges are preferred.  Gaps and documents without reliable section
    boundaries become contiguous semantic clusters, so every source paragraph
    belongs to exactly one unit.
    """
    paragraphs = [str(p or "") for p in paragraphs]
    if not paragraphs:
        return []
    max_chars = max(200, int(max_chars or DEFAULT_UNIT_CHARS))
    ranges: List[Tuple[int, int, str, str, str]] = []
    used = set()
    sections = sorted(
        (s for s in (document_profile or {}).get("sections") or []
         if isinstance(s, dict)),
        key=_section_sort_key,
    )
    for section in sections:
        try:
            start = max(0, int(section.get("start_segment")))
            end = min(len(paragraphs) - 1, int(section.get("end_segment")))
        except (TypeError, ValueError):
            continue
        if start > end or any(i in used for i in range(start, end + 1)):
            continue
        used.update(range(start, end + 1))
        sid = _clean(section.get("section_id"), 120) or f"section-{start + 1}"
        label = _clean(section.get("topic"), 240) or sid
        ranges.append((start, end, f"section-{sid}", label, "section"))

    # Fill uncovered ranges with clusters.  This also handles sparse LLM
    # section output without silently dropping source text.
    gap_start = None
    for index in range(len(paragraphs) + 1):
        covered = index < len(paragraphs) and index in used
        if index < len(paragraphs) and not covered and gap_start is None:
            gap_start = index
        if gap_start is not None and (index == len(paragraphs) or covered):
            ranges.append((gap_start, index - 1, "cluster", "", "semantic_cluster"))
            gap_start = None
    ranges.sort(key=lambda item: item[0])

    units: List[Dict[str, Any]] = []
    for start, end, prefix, label, kind in ranges:
        chunks = _chunk_range(paragraphs, start, end, max_chars, prefix, label, kind)
        for chunk in chunks:
            chunk["unit_id"] = f"unit-{len(units) + 1:04d}"
            chunk["source_range_id"] = prefix
            units.append(chunk)
    return units


def _digest_system_prompt() -> str:
    return (
        "你是长文翻译的文档理解器。只依据给出的语义单元原文，输出一个合法 JSON 对象。"
        "不要补写原文没有的事实；不确定的字段留空数组或空字符串。"
        "字段：summary（单元主旨）、key_entities（人物/地点/机构/作品）、"
        "key_terms（重要概念）、open_threads（需要后文确认的指代或叙事线索）、"
        "translation_notes（对语气、指代、术语连续性的翻译提示）。"
    )


def _normalize_digest(unit: Dict[str, Any], raw: Optional[Dict[str, Any]],
                     status: str = "model") -> Dict[str, Any]:
    raw = raw or {}
    return {
        "unit_id": unit["unit_id"],
        "kind": unit["kind"],
        "label": unit.get("label", ""),
        "start_segment": unit["start_segment"],
        "end_segment": unit["end_segment"],
        "summary": _clean(raw.get("summary") or raw.get("digest"), 1600),
        "key_entities": _string_list(raw.get("key_entities") or raw.get("entities")),
        "key_terms": _string_list(raw.get("key_terms") or raw.get("terms")),
        "open_threads": _string_list(raw.get("open_threads") or raw.get("threads")),
        "translation_notes": _string_list(raw.get("translation_notes") or raw.get("notes")),
        "status": status,
    }


def _fallback_digest(unit: Dict[str, Any]) -> Dict[str, Any]:
    source = unit.get("source", "")
    first = re.split(r"(?<=[.!?。！？])\s+", source.strip(), maxsplit=1)[0]
    digest = _normalize_digest(unit, {"summary": first or source[:600]},
                               status="deterministic_fallback")
    digest["warning"] = "模型未返回结构化语义摘要；仅使用单元首句作为临时上下文。"
    return digest


def generate_section_digests(
    units: Sequence[Dict[str, Any]],
    provider: str,
    api_key: str,
    model: str,
    target_lang: str = "",
    call_llm: Optional[Callable] = None,
    max_workers: Optional[int] = None,
    existing_digests: Optional[Sequence[Dict[str, Any]]] = None,
    on_progress: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Generate independent unit digests; results retain source order.

    ``max_workers`` defaults to :data:`DEFAULT_DIGEST_WORKERS` and is capped at
    :data:`MAX_DIGEST_WORKERS`; the env var ``FOLITH_DIGEST_WORKERS``
    overrides the default (never an explicit argument).  Results are collected
    by source index, so parallel completion order never changes the output.
    """
    if not units:
        return [], ["语义摘要跳过：没有可用语义单元"]
    if call_llm is None:
        import core
        call_llm = core.call_llm
    system_prompt = _digest_system_prompt()

    llm_context = _inherited_llm_context()

    def work(unit: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
        user_prompt = (
            f"目标语言：{target_lang}\n"
            f"语义单元：{unit['unit_id']}（段落 {unit['start_segment']}-"
            f"{unit['end_segment']}）\n原文：\n{unit['source']}"
        )
        with _worker_job_context(llm_context):
            try:
                # 用途标注（#167）：摘要跑在各自的池线程上，必须在 worker 内设置，
                # 线程本地的用途才会覆盖到这里的模型调用。
                import core
                with core.llm_call_purpose(
                        f"全文语义理解（{unit['unit_id']}）"):
                    raw = _parse_object(_call(
                        call_llm, provider, api_key, model,
                        system_prompt, user_prompt, _cancel_check()))
                if raw is None:
                    return _fallback_digest(unit), f"{unit['unit_id']}：返回不是结构化 JSON"
                return _normalize_digest(unit, raw), None
            except Exception as exc:  # provider failures must not corrupt the job
                raise_if_fatal(exc)
                if "任务已请求取消" in str(exc) or "请求取消" in str(exc):
                    raise RuntimeError("任务已请求取消") from exc
                detail = _provider_failure_detail(
                    exc, str(exc)[:160] or "模型请求失败")
                return _fallback_digest(unit), f"{unit['unit_id']}：语义摘要失败（{detail}）"

    existing_by_id = {
        str(item.get("unit_id")): dict(item)
        for item in existing_digests or []
        if isinstance(item, dict) and item.get("unit_id")
    }
    results: List[Optional[Dict[str, Any]]] = []
    for unit in units:
        saved = existing_by_id.get(str(unit["unit_id"]))
        if saved and saved.get("status") != "deterministic_fallback" \
                and saved.get("start_segment") == unit.get("start_segment") \
                and saved.get("end_segment") == unit.get("end_segment") \
                and saved.get("source") in (None, unit.get("source")):
            results.append(saved)
        else:
            results.append(None)
    warnings: List[str] = []
    pending = [(index, unit) for index, unit in enumerate(units)
               if results[index] is None]
    if pending:
        workers = digest_worker_count(max_workers, pending=len(pending))
        with ThreadPoolExecutor(max_workers=workers,
                                thread_name_prefix="ft-digest") as pool:
            futures = {pool.submit(work, unit): index for index, unit in pending}
            for future in as_completed(futures):
                index = futures[future]
                try:
                    digest, warning = future.result()
                except Exception as exc:  # defensive around custom executors/providers
                    raise_if_fatal(exc)
                    if "任务已请求取消" in str(exc) or "请求取消" in str(exc):
                        raise RuntimeError("任务已请求取消") from exc
                    digest = _fallback_digest(units[index])
                    detail = _provider_failure_detail(
                        exc, str(exc)[:160] or "模型请求失败")
                    warning = f"{units[index]['unit_id']}：语义摘要失败（{detail}）"
                results[index] = digest
                if warning:
                    warnings.append(warning)
                if on_progress is not None:
                    on_progress([item for item in results if item is not None])
    return [item for item in results if item is not None], warnings


def _synopsis_system_prompt() -> str:
    return (
        "你是长文翻译的全书理解器。根据多个语义单元摘要，输出一个合法 JSON 对象。"
        "只综合摘要中已有的信息，不臆造情节或事实。字段：summary（全书概要）、"
        "document_arc（论证/叙事发展）、themes（主题）、entities（跨单元实体）、"
        "terms（全书关键概念）、translation_notes（全书翻译连续性提示）。"
    )


def _normalize_synopsis(raw: Dict[str, Any], status: str = "model") -> Dict[str, Any]:
    return {
        "summary": _clean(raw.get("summary") or raw.get("synopsis"), 2400),
        "document_arc": _clean(raw.get("document_arc") or raw.get("arc"), 1600),
        "themes": _string_list(raw.get("themes")),
        "entities": _string_list(raw.get("entities")),
        "terms": _string_list(raw.get("terms") or raw.get("key_terms")),
        "translation_notes": _string_list(raw.get("translation_notes") or raw.get("notes")),
        "status": status,
    }


def _digest_text(digest: Dict[str, Any]) -> str:
    return (
        f"[{digest.get('unit_id', '')} · 段 {digest.get('start_segment', '')}-"
        f"{digest.get('end_segment', '')}]\n"
        f"主旨：{digest.get('summary', '')}\n"
        f"实体：{'、'.join(digest.get('key_entities') or [])}\n"
        f"概念：{'、'.join(digest.get('key_terms') or [])}\n"
        f"提示：{'、'.join(digest.get('translation_notes') or [])}"
    )


def _synopsis_text(synopsis: Dict[str, Any], index: int) -> str:
    return (
        f"[中间概要 {index + 1}]\n概要：{synopsis.get('summary', '')}\n"
        f"发展：{synopsis.get('document_arc', '')}\n"
        f"主题：{'、'.join(synopsis.get('themes') or [])}\n"
        f"实体：{'、'.join(synopsis.get('entities') or [])}\n"
        f"概念：{'、'.join(synopsis.get('terms') or [])}\n"
        f"翻译提示：{'、'.join(synopsis.get('translation_notes') or [])}"
    )


def _text_chunks(items: Sequence[str], max_chars: int) -> List[str]:
    chunks: List[str] = []
    current: List[str] = []
    chars = 0
    for item in items:
        item = str(item or "")
        if len(item) > max_chars:
            if current:
                chunks.append("\n\n".join(current))
                current, chars = [], 0
            chunks.extend(item[index:index + max_chars]
                          for index in range(0, len(item), max_chars))
            continue
        if current and chars + len(item) > max_chars:
            chunks.append("\n\n".join(current))
            current, chars = [], 0
        current.append(item)
        chars += len(item)
    if current:
        chunks.append("\n\n".join(current))
    return chunks


MAX_SYNOPSIS_LAYERS = 32


def _reduce_synopsis(
    items: Sequence[str],
    provider: str,
    api_key: str,
    model: str,
    target_lang: str,
    call_llm: Callable,
    max_chars: int,
    max_workers: Optional[int] = None,
) -> Dict[str, Any]:
    """Map each level in parallel, then reduce levels in dependency order.

    Chunks *within* a level are independent, so they run concurrently; level
    N+1 consumes level N's results and therefore waits for the whole level.
    Results are written back by chunk index and the next level's inputs are
    built in that same order, so the synopsis (and every prompt sent to the
    provider) is identical to the pre-#319 serial loop -- concurrency changes
    only *when* calls happen, never *what* is called or merged.

    The reduce is **bounded**: the pre-#319 recursion made a non-converging
    merge visible as ``RecursionError``; this loop raises an explicit
    ``RuntimeError`` once a capped chunk limit no longer shrinks the level, or
    after ``MAX_SYNOPSIS_LAYERS`` levels.  A pathological provider cannot turn
    the understanding stage into a hot infinite loop.
    """
    chunk_limit = min(MAX_SYNOPSIS_CHARS, max(1000, int(max_chars or 12000)))
    llm_context = _inherited_llm_context()
    current = list(items)
    layers = 0
    previous_chunks: Optional[int] = None
    while True:
        chunks = _text_chunks(current, chunk_limit)
        if not chunks:
            return {"summary": "", "status": "unavailable"}
        layers += 1
        if previous_chunks is not None \
                and len(chunks) >= previous_chunks \
                and chunk_limit >= MAX_SYNOPSIS_CHARS:
            raise RuntimeError(
                f"全文概要合并未收敛：第 {layers} 层仍有 {len(chunks)} 个块"
                f"（上一层 {previous_chunks} 个，chunk_limit={chunk_limit}）")
        if layers > MAX_SYNOPSIS_LAYERS:
            raise RuntimeError(
                f"全文概要合并超过 {MAX_SYNOPSIS_LAYERS} 层仍未收敛"
                f"（当前 {len(chunks)} 个块）")
        previous_chunks = len(chunks)
        reduced = _reduce_synopsis_chunks(
            chunks, provider, api_key, model, target_lang, call_llm,
            max_workers, llm_context)
        if len(reduced) == 1:
            return reduced[0]
        current = [_synopsis_text(item, index)
                   for index, item in enumerate(reduced)]
        chunk_limit = min(MAX_SYNOPSIS_CHARS, chunk_limit * 2)


def _reduce_synopsis_chunks(
    chunks: Sequence[str],
    provider: str,
    api_key: str,
    model: str,
    target_lang: str,
    call_llm: Callable,
    max_workers: Optional[int],
    llm_context: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """One map level: call every chunk, return normalized results in order.

    Fail-fast: once a chunk fails, no further chunk is started (pending tasks
    are cancelled) and the first failing chunk -- lowest index, matching the
    serial loop -- is raised after the level drains.  The serial path made
    exactly one provider call before failing on the first chunk; parallelising
    the level must not turn one 429 into eight wasted requests.  Chunks that
    were already in flight cannot be interrupted (the provider call itself is
    cancel-aware), so at most ``workers`` calls can be observed.
    """
    results: List[Optional[Dict[str, Any]]] = [None] * len(chunks)
    errors: List[Optional[BaseException]] = [None] * len(chunks)
    abort = threading.Event()

    def work(index: int, chunk: str) -> None:
        if abort.is_set():
            return
        with _worker_job_context(llm_context):
            try:
                raw = _parse_object(_call(
                    call_llm, provider, api_key, model, _synopsis_system_prompt(),
                    f"目标语言：{target_lang}\n语义摘要块：\n{chunk}",
                    _cancel_check()))
            except Exception as exc:  # noqa: BLE001 - reported after the level drains
                abort.set()
                raise_if_fatal(exc)
                if "任务已请求取消" in str(exc) or "请求取消" in str(exc):
                    raise RuntimeError("任务已请求取消") from exc
                errors[index] = exc
                return
            if raw is None:
                abort.set()
                errors[index] = ValueError("模型未返回结构化 JSON")
                return
            results[index] = _normalize_synopsis(raw)

    if len(chunks) == 1:
        work(0, chunks[0])
    else:
        workers = digest_worker_count(max_workers, pending=len(chunks))
        pool = ThreadPoolExecutor(max_workers=workers,
                                  thread_name_prefix="ft-synopsis")
        futures: List[Any] = []
        try:
            futures = [pool.submit(work, index, chunk)
                       for index, chunk in enumerate(chunks)]
            for future in as_completed(futures):
                future.result()
                if abort.is_set():
                    break
        except BaseException:
            abort.set()
            raise
        finally:
            if abort.is_set():
                for future in futures:
                    future.cancel()
                # Do not wait for tasks that were never started; in-flight
                # provider calls are already cancel-aware on their own thread.
                pool.shutdown(wait=False, cancel_futures=True)
            else:
                pool.shutdown(wait=True)
    for error in errors:
        if error is not None:
            raise error
    return [item for item in results if item is not None]


def generate_document_synopsis(
    digests: Sequence[Dict[str, Any]],
    provider: str,
    api_key: str,
    model: str,
    target_lang: str = "",
    call_llm: Optional[Callable] = None,
    max_chunk_chars: int = 12000,
    max_workers: Optional[int] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """Map unit digests into a hierarchical document-level synopsis.

    ``max_workers`` bounds each reduce level's parallel calls (same cap as the
    digest pool; see :func:`digest_worker_count`).  Levels stay sequential.
    """
    if not digests:
        return {"summary": "", "status": "unavailable"}, ["全文概要跳过：没有语义摘要"]
    if call_llm is None:
        import core
        call_llm = core.call_llm
    try:
        return _reduce_synopsis(
            [_digest_text(digest) for digest in digests],
            provider, api_key, model, target_lang, call_llm, max_chunk_chars,
            max_workers), []
    except Exception as exc:
        raise_if_fatal(exc)
        if "任务已请求取消" in str(exc) or "请求取消" in str(exc):
            raise RuntimeError("任务已请求取消") from exc
        detail = _provider_failure_detail(
            exc, str(exc)[:160] or "模型请求失败")
        warning = f"全文概要失败（{detail}）"
    else:
        warning = "全文概要失败：模型未返回结构化 JSON"

    fallback = _normalize_synopsis({
        "summary": "；".join(d.get("summary", "") for d in digests if d.get("summary"))[:2400],
        "translation_notes": [
            note for d in digests
            for note in filter_unit_translation_notes(d.get("translation_notes"))
        ],
    }, status="deterministic_fallback")
    fallback["warning"] = warning
    return fallback, [warning]


def build_document_understanding(
    paragraphs: Sequence[str],
    document_profile: Optional[Dict[str, Any]],
    provider: str,
    api_key: str,
    model: str,
    target_lang: str = "",
    call_llm: Optional[Callable] = None,
    max_chars: int = DEFAULT_UNIT_CHARS,
    max_workers: Optional[int] = None,
    checkpoint_dir: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any], List[str]]:
    """Build understanding artifacts with durable per-unit digest checkpoints."""
    units = build_semantic_units(paragraphs, document_profile, max_chars=max_chars)

    stored_digests: List[Dict[str, Any]] = []
    stored_synopsis: Optional[Dict[str, Any]] = None
    stored_complete = False
    if checkpoint_dir:
        root = Path(checkpoint_dir)
        try:
            saved_units = json.loads((root / "semantic_units.json").read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            saved_units = None
        if saved_units != units:
            saved_units = None
        try:
            candidate_digests = json.loads(
                (root / "section_digests.json").read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            candidate_digests = []
        if saved_units is not None and isinstance(candidate_digests, list):
            stored_digests = candidate_digests
        try:
            candidate_synopsis = json.loads(
                (root / "document_synopsis.json").read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            candidate_synopsis = None
        if isinstance(candidate_synopsis, dict):
            stored_synopsis = candidate_synopsis
        digest_by_id = {
            str(item.get("unit_id")): item for item in stored_digests
            if isinstance(item, dict) and item.get("unit_id")
        }
        stored_complete = len(digest_by_id) == len(units) and all(
            unit["unit_id"] in digest_by_id
            and unit.get("start_segment") == digest_by_id[unit["unit_id"]].get("start_segment")
            and unit.get("end_segment") == digest_by_id[unit["unit_id"]].get("end_segment")
            for unit in units
        )
        if not stored_complete:
            stored_synopsis = None
        write_understanding_artifacts(
            root, units, stored_digests,
            stored_synopsis if stored_synopsis and stored_synopsis.get("status") != "pending"
            and stored_complete else {"summary": "", "status": "pending"})

    def checkpoint(digests: List[Dict[str, Any]]) -> None:
        if checkpoint_dir:
            write_understanding_artifacts(
                Path(checkpoint_dir), units, digests,
                {"summary": "", "status": "pending"})

    digests, warnings = generate_section_digests(
        units, provider, api_key, model, target_lang, call_llm,
        max_workers=max_workers, existing_digests=stored_digests,
        on_progress=checkpoint if checkpoint_dir else None)
    if (stored_synopsis and stored_synopsis.get("status") not in {
            "pending", "deterministic_fallback"}
            and all(digest.get("status") != "deterministic_fallback"
                    for digest in digests)
            and len(digests) == len(units) and stored_complete):
        synopsis, synopsis_warnings = stored_synopsis, []
    else:
        synopsis, synopsis_warnings = generate_document_synopsis(
            digests, provider, api_key, model, target_lang, call_llm,
            max_workers=max_workers)
    if checkpoint_dir:
        write_understanding_artifacts(Path(checkpoint_dir), units, digests, synopsis)
    return units, digests, synopsis, warnings + synopsis_warnings


def write_understanding_artifacts(
    job_root: Path,
    units: Sequence[Dict[str, Any]],
    digests: Sequence[Dict[str, Any]],
    synopsis: Dict[str, Any],
) -> None:
    """Persist the named understanding artifacts without touching state.json."""
    job_root.mkdir(parents=True, exist_ok=True)
    for name, value in (
        ("semantic_units.json", list(units)),
        ("section_digests.json", list(digests)),
        ("document_synopsis.json", synopsis),
    ):
        tmp = job_root / f"{name}.tmp"
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(job_root / name)


def digest_for_segment(digests: Sequence[Dict[str, Any]], segment_index: int) -> Optional[Dict[str, Any]]:
    for digest in digests or []:
        if not isinstance(digest, dict):
            continue
        try:
            index = int(segment_index)
            start = int(digest.get("start_segment"))
            end = int(digest.get("end_segment"))
        except (TypeError, ValueError):
            continue
        if start <= index <= end:
            return digest
    return None


def target_context_level(pair: Dict[str, Any]) -> str:
    """Return the strongest provenance available for target continuity."""
    if pair.get("human_accepted") or pair.get("accepted_by_human"):
        return "human_accepted"
    provenance = str(pair.get("target_provenance") or "")
    if provenance in ("human_accepted", "human"):
        return "human_accepted"
    # A human rewrite is human-level continuity even though it is not an
    # acceptance.  Without this the edited segment fell through to "generated"
    # and the reviewer's ``previous_target_context`` -- which keeps only
    # human_accepted / reviewed / tm_approved -- silently dropped the text the
    # human had just written (#672 point 2).
    if pair.get("human_edited") or provenance == "human_edit":
        return "human_accepted"
    if pair.get("reviewed") and (pair.get("from_tm") or provenance == "tm_approved"):
        return "tm_approved"
    if pair.get("reviewed") or provenance == "reviewed":
        return "reviewed"
    return "generated"


_LEVEL_INDEX = {level: index for index, level in enumerate(TARGET_CONTEXT_LEVELS)}


def select_target_context(
    pairs: Sequence[Dict[str, Any]],
    before_index: int,
    limit: int = 2,
) -> List[Dict[str, Any]]:
    """Select recent target context with explicit provenance priority.

    与"先建完整候选列表、再按 `TARGET_CONTEXT_LEVELS` 遍历"的朴素写法输出逐字
    等价（`tests/context_target_selection_equivalence_test.py` 用原实现副本做
    随机差分守住），但**从不物化前缀**：Performance Phase 5 的 setup 审计里，
    `list(pairs)[:before_index]` + 每个历史段落一个 dict 在 20k 段文档上占了
    100s setup 窗口中的 31s（`previous_target_selection` 的第二个调用点）。

    做法：反向扫描，每个 provenance 层只保留最新 `limit` 条，`_clean` 只对最终
    入选的少数几条执行。**提前退出是有条件的**——见下方注释，只有最高优先层可以
    提前退出；其余层必须扫到 index 0，否则结果可能被更早的同层段落改写。
    """
    limit = max(0, limit)
    if limit == 0:
        return []
    try:
        available = len(pairs)
    except TypeError:
        pairs = list(pairs)
        available = len(pairs)
    before = max(0, min(before_index, available))
    newest: List[List[Any]] = [[] for _ in TARGET_CONTEXT_LEVELS]
    for index in range(before - 1, -1, -1):
        pair = pairs[index]
        target = pair.get("accepted_target") or pair.get("target")
        if not target:
            continue
        level = target_context_level(pair)
        slot = _LEVEL_INDEX.get(level)
        if slot is None:
            continue
        bucket = newest[slot]
        if len(bucket) >= limit:
            continue
        bucket.append((index, level))
        # 提前退出只对最高优先层成立。`selected` 是按层拼接"该层最新 limit 条"后
        # 再取 [:limit]，所以低位层一旦被用到就贡献**它全部的**候选——若更早的位置
        # 还有同层段落，结果会变，而"没有更早的同层段落"只有扫到 index 0 才能证明。
        # 最高优先层是唯一例外：它凑满 limit 条后，更旧的本层段落永远进不了
        # `selected[:limit]`。
        if slot == 0 and len(bucket) >= limit:
            break
    picked: List[Any] = []
    remaining = limit
    for bucket in newest:
        if remaining <= 0:
            break
        take = bucket[:remaining]
        remaining -= len(take)
        picked.extend(take)
    picked.sort(key=lambda item: item[0])
    return [{
        "segment_index": index,
        "source": _clean(pairs[index].get("source"), 800),
        "target": _clean(pairs[index].get("accepted_target")
                         or pairs[index].get("target"), 1200),
        "level": level,
    } for index, level in picked]


class ProvenanceLedger:
    """Incremental form of :func:`select_target_context` for the commit path.

    ``select_target_context`` walks *backwards* from ``before_index`` and keeps
    the newest ``limit`` segments per provenance level.  Across a document that
    is ``Theta(offset)`` per batch, ``Theta(n^2)`` overall -- and it cannot
    early-exit, because only the top level may stop the walk.

    This class performs the *same* rule in the forward direction: every pair the
    backward walk would have visited is classified exactly once, in increasing
    index order, and each level keeps its newest ``limit`` entries.  Selecting
    then costs the same constant work the backward walk did on the first
    ``limit * len(TARGET_CONTEXT_LEVELS)`` hits.  The output is byte-identical
    to ``select_target_context`` -- ``tests/provenance_ledger_equivalence_test.py``
    pins that with a randomised differential test, including the level-priority
    truncation the caller's filtered view depends on.

    Contract (this is what makes the shortcut sound):

    * pairs are only ever **appended** to the list the ledger is bound to, and a
      pair's provenance is final by the time it is appended.  ``translate_stage``
      satisfies both: ``pairs.extend(batch_pairs)`` happens after every review /
      repair / TM decision that rewrites those dicts.
    * a caller that does mutate an already-scanned pair (a human edit while the
      run is live) must call :meth:`note_mutation`.  Tracked entries are
      re-verified on every select as a second line of defence, and a rebuild
      costs one ``O(offset)`` pass -- never a wrong answer.

    **Threading.**  ``translate_stage`` creates one ledger per stage and the
    review payload -- which calls :meth:`select` -- runs in a
    ``ThreadPoolExecutor`` worker, so every method that touches ``_buckets`` or
    ``_frontier`` takes ``self._lock``.  Without it two workers extending to
    different offsets interleave ``_extend`` (one rebuilds while the other
    appends) and a batch can be handed a previous-target window from a
    different place in the document -- CX-57 measured a 1,500-segment lag and
    out-of-range/duplicate segment ids on ``translation_concurrency=4``.
    ``select`` is serialised end to end, so the returned window and the buckets
    it came from cannot be split by another thread.
    """

    __slots__ = ("_pairs", "_capacity", "_buckets", "_frontier", "_stale",
                 "last_scanned", "_lock")

    def __init__(self, pairs: Sequence[Dict[str, Any]], *, capacity: int = 8):
        self._pairs = pairs
        self._capacity = max(1, int(capacity))
        self._buckets: List[List[Tuple[int, str]]] = [
            [] for _ in TARGET_CONTEXT_LEVELS]
        self._frontier = 0
        self._stale = False
        #: Items visited by the most recent :meth:`select` on this ledger.
        #: Read only for a profiling counter; under concurrency it is the most
        #: recent call from *any* worker, not necessarily this one's.
        self.last_scanned = 0
        self._lock = threading.Lock()

    # -- maintenance -----------------------------------------------------
    @property
    def frontier(self) -> int:
        return self._frontier

    def note_mutation(self, index: Optional[int] = None) -> None:
        """Declare that already-scanned provenance may have changed."""
        with self._lock:
            if index is None:
                self._stale = True
                return
            if isinstance(index, bool) or not isinstance(index, int):
                self._stale = True
                return
            if index < self._frontier:
                self._stale = True

    def _rebuild(self) -> None:
        self._buckets = [[] for _ in TARGET_CONTEXT_LEVELS]
        self._frontier = 0
        self._stale = False

    def _extend(self, upto: int) -> int:
        scanned = 0
        try:
            for index in range(self._frontier, upto):
                pair = self._pairs[index]
                scanned += 1
                target = pair.get("accepted_target") or pair.get("target")
                if not target:
                    continue
                level = target_context_level(pair)
                slot = _LEVEL_INDEX.get(level)
                if slot is None:
                    continue
                bucket = self._buckets[slot]
                bucket.append((index, level))
                if len(bucket) > self._capacity:
                    del bucket[0]
        except BaseException:
            # Never leave the ledger claiming more frontier than it verified.
            self._rebuild()
            raise
        self._frontier = upto
        return scanned

    def _tracked_entries_are_current(self) -> bool:
        """Cheap re-verification of what the next answer will be built from.

        A pair only ever enters a bucket when it is scanned, and pairs are only
        appended, so a bucket can go stale in exactly two ways: a tracked pair's
        provenance changes, or its target is emptied.  Both are checked here in
        ``O(capacity * levels)``.
        """
        for bucket in self._buckets:
            for index, level in bucket:
                if index >= self._frontier:
                    return False
                pair = self._pairs[index]
                if target_context_level(pair) != level:
                    return False
                if not (pair.get("accepted_target") or pair.get("target")):
                    return False
        return True

    # -- selection -------------------------------------------------------
    def select(self, before_index: int, limit: int = 2) -> Optional[List[Dict[str, Any]]]:
        """``select_target_context(pairs, before_index, limit)``, incrementally.

        Returns ``None`` when this ledger cannot answer for the requested shape
        (``limit`` above its tracked capacity, or a non-indexable pair list); the
        caller then falls back to the reference implementation.

        Serialised with ``self._lock``: the buckets, the frontier, the
        re-verification and the rendered window are one atomic step, so a worker
        can never read a half-extended state.
        """
        with self._lock:
            return self._select_locked(before_index, limit)

    def _select_locked(self, before_index: int,
                       limit: int) -> Optional[List[Dict[str, Any]]]:
        limit = max(0, int(limit or 0))
        if limit == 0:
            self.last_scanned = 0
            return []
        if limit > self._capacity:
            self.last_scanned = 0
            return None
        try:
            available = len(self._pairs)
        except TypeError:
            self.last_scanned = 0
            return None
        before = max(0, min(int(before_index or 0), available))
        scanned = 0
        if self._stale or before < self._frontier:
            self._rebuild()
        if before > self._frontier:
            scanned += self._extend(before)
        elif not self._tracked_entries_are_current():
            self._rebuild()
            scanned += self._extend(before)
        self.last_scanned = scanned
        picked: List[Tuple[int, str]] = []
        remaining = limit
        for bucket in self._buckets:
            if remaining <= 0:
                break
            # Buckets are ascending by index; the backward walk's were
            # descending, and *which* items are taken depends on that.
            take = list(reversed(bucket))[:remaining]
            remaining -= len(take)
            picked.extend(take)
        picked.sort(key=lambda item: item[0])
        return [{
            "segment_index": index,
            "source": _clean(self._pairs[index].get("source"), 800),
            "target": _clean(self._pairs[index].get("accepted_target")
                             or self._pairs[index].get("target"), 1200),
            "level": level,
        } for index, level in picked]


def recent_target_context(
    pairs: Sequence[Dict[str, Any]],
    before_index: int,
    count: int = 2,
    exclude_indexes: Optional[Sequence[int]] = None,
) -> List[Dict[str, Any]]:
    """返回 `before_index` 之前最近 `count` 个有译文的段落，按 segment 升序。

    **与 `select_target_context(pairs, before_index, limit=max(count, before_index))`
    过滤掉 `exclude_indexes` 后取末 `count` 个逐字等价**——因为该调用点总是传入
    `limit >= before_index >= 候选数`，层级优先循环不可能截断，结果就是"全部候选按
    segment 升序"再取尾部。

    差异只在代价：原式要 `list(pairs)[:before_index]` 并为每个历史段落构造字典
    （每批 O(offset)，整篇 O(n²)：20k 段实测 1.12 亿次元素访问、占 setup 65%）。
    本函数**从后往前扫并在取满 `count` 后立刻停止**，典型 O(count)，最坏仍为 O(offset)。
    语义等价性由 `tests/context_target_selection_equivalence_test.py` 逐例差分守住。

    注意：本函数**不**实现 `select_target_context` 的层级优先截断语义。只有当
    `count >= 候选数`（即 `limit` 不参与截断）时两者才等价；需要层级优先的调用点
    必须继续用 `select_target_context`。
    """
    wanted = max(0, int(count or 0))
    if wanted == 0:
        return []
    try:
        available = len(pairs)
    except TypeError:
        pairs = list(pairs)
        available = len(pairs)
    before = max(0, min(int(before_index or 0), available))
    excluded = exclude_indexes or ()
    selected: List[Dict[str, Any]] = []
    for index in range(before - 1, -1, -1):
        if index in excluded:
            continue
        pair = pairs[index]
        target = pair.get("accepted_target") or pair.get("target")
        if not target:
            continue
        selected.append({
            "segment_index": index,
            "source": _clean(pair.get("source"), 800),
            "target": _clean(target, 1200),
            "level": target_context_level(pair),
        })
        if len(selected) >= wanted:
            break
    selected.reverse()
    return selected


def compile_context_packet(
    document_profile: Optional[Dict[str, Any]],
    document_synopsis: Optional[Dict[str, Any]],
    section_digest: Optional[Dict[str, Any]],
    glossary_text: str,
    previous_source: Sequence[str],
    previous_target: Sequence[Dict[str, Any]],
    next_source: Sequence[str],
    current_batch: Sequence[str],
    style_rules: str = "",
    entity_hints: Optional[Sequence[Dict[str, Any]]] = None,
    context_budget_chars: int = DEFAULT_CONTEXT_BUDGET_CHARS,
    instruction: str = "",
    glossary_entries: Optional[Sequence[Mapping[str, Any]]] = None,
    tm: Optional[Mapping[str, Any]] = None,
    tm_index: Any = None,
    tm_segment_indexes: Optional[Sequence[int]] = None,
    target_lang: str = "",
    pipeline_config: Optional[Mapping[str, Any]] = None,
    document_entities: Optional[Sequence[Mapping[str, Any]]] = None,
    character_relations: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compile a stable-order packet for generation/review prompts.

    The packet keeps the source batch authoritative and treats all surrounding
    material as bounded context.  Exact duplicate source snippets are removed
    at the boundary so callers can safely provide overlapping windows.

    ``instruction`` is the user's per-run retranslation request ("更书面一些").
    It is rendered as its own section right before the batch, so it reaches the
    model *and* the request fingerprint (the cache key hashes the rendered
    prompt); empty means "no instruction" and renders nothing.
    """
    current = [str(item or "").strip() for item in current_batch or []]
    current = [item for item in current if item]
    raw_previous_source_count = len(previous_source or [])
    raw_next_source_count = len(next_source or [])
    raw_previous_targets = list(previous_target or [])
    previous_target: List[Dict[str, Any]] = []
    seen_target = set()
    for raw in raw_previous_targets:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        key = (item.get("segment_index"), item.get("source"), item.get("target"))
        if key in seen_target:
            continue
        seen_target.add(key)
        previous_target.append(item)
        if len(previous_target) >= 8:
            break
    # A paragraph that is about to be sent again as the "原文" of its accepted
    # translation must not also be sent as a bare previous-source bullet: same
    # text twice in one prompt, and the second copy carries strictly more
    # information (it is attached to the accepted target).
    accepted_sources = [item.get("source") for item in previous_target
                        if str(item.get("source") or "").strip()]
    previous_source = _dedupe_strings(
        previous_source, exclude=[*current, *accepted_sources], limit=8)
    next_source = _dedupe_strings(
        next_source, exclude=[*current, *previous_source, *accepted_sources],
        limit=8)
    try:
        budget = max(1200, int(context_budget_chars or DEFAULT_CONTEXT_BUDGET_CHARS))
    except (TypeError, ValueError):
        budget = DEFAULT_CONTEXT_BUDGET_CHARS
    packet = {
        "document_profile": document_profile or {},
        "document_synopsis": document_synopsis or {},
        "section_digest": section_digest or {},
        "locked_glossary": glossary_text or "",
        "style_rules": style_rules or "",
        "previous_source_context": previous_source,
        "previous_accepted_target_context": previous_target,
        "next_source_context": next_source,
        "current_batch": current,
        "entity_hints": [dict(item) for item in entity_hints or []],
        "document_entities": [dict(item) for item in document_entities or []
                              if isinstance(item, Mapping)],
        "character_relations": [dict(item) for item in character_relations or []
                                if isinstance(item, Mapping)],
        "context_budget_chars": budget,
        "context_dedupe_removed_count": max(
            0, raw_previous_source_count - len(previous_source)
        ) + max(0, raw_next_source_count - len(next_source)),
    }
    if tm:
        from . import tm_prompt as _tm_prompt
        references = _tm_prompt.references_for_batch(
            current, tm, target_lang,
            index=tm_index,
            segment_indexes=tm_segment_indexes,
            glossary_entries=glossary_entries or (),
            pipeline_config=pipeline_config,
        )
        if references:
            packet["tm_reference_context"] = references
    # Only present when there is one: the packet's key set is a compatibility
    # surface (`folith.dynamic_context` must stay shape-compatible), and a batch
    # translation never carries a per-run instruction.
    cleaned_instruction = _clean(instruction, 800)
    if cleaned_instruction:
        packet["instruction"] = cleaned_instruction
    return packet


def build_tm_prompt_index(tm: Mapping[str, Any], target_lang: str,
                          pipeline_config: Optional[Mapping[str, Any]] = None) -> Any:
    """Build the fuzzy-TM candidate index once per run for #677."""
    from . import tm_prompt as _tm_prompt
    return _tm_prompt.build_index(tm, target_lang, pipeline_config)


def _compact_profile(profile: Dict[str, Any]) -> str:
    """Render high-value profile fields without repeating raw JSON noise."""
    if not isinstance(profile, dict) or not profile:
        return "{}"
    fields = (
        ("domain", "领域"), ("subdomain", "细分领域"), ("genre", "文类"),
        ("audience", "读者"), ("register", "语域"),
        ("style_constraints", "风格约束"),
    )
    lines = [
        f"{label}：{_clean(profile.get(key), 260)}"
        for key, label in fields
        if _clean(profile.get(key), 260)
    ]
    sections = profile.get("sections") or []
    labels = [
        _clean(item.get("topic") or item.get("section_id"), 100)
        for item in sections if isinstance(item, dict)
    ]
    labels = [item for item in labels if item]
    if labels:
        lines.append("章节：" + "；".join(labels[:12]))
    return "\n".join(lines)[:1800] or "{}"


# Prompt-cost categories.  Every rendered context section belongs to exactly one
# bucket so a run can report *where* input tokens go instead of only a total.
# The mapping is deliberately coarse: it exists to steer optimization, not to
# bill anyone.
WHOLE_BOOK_ENTITY_TITLE = "【全书实体与术语（原文；译名以术语表与人工锁定为准）】"
CHARACTER_RELATIONS_TITLE = "【人物关系依据（仅据原文明确表述；未写明的不推断）】"

PROMPT_COST_CATEGORIES = {
    "【文档画像】": "document_context",
    "【全文概要】": "document_context",
    "【全文翻译提示】": "document_context",
    "【当前语义单元摘要】": "document_context",
    "【当前单元翻译提示】": "document_context",
    "【模糊翻译记忆参考（仅参考，不可照抄；按当前原文调整）】": "tm_context",
    "【翻译记忆旧译参考（原文相同语境不同，仅参考，不可照抄；请按当前上下文改写）】": "tm_context",
    "【当前单元叙事线索】": "document_context",
    "【文体与翻译规则】": "style",
    "【锁定术语与范围规则（项目人工锁定优先）】": "glossary",
    "【专名/实体连续性提示（仅作建议；人工实体选择优先）】": "entities",
    WHOLE_BOOK_ENTITY_TITLE: "entities",
    CHARACTER_RELATIONS_TITLE: "document_context",
    "【前文原文上下文】": "neighbor_context",
    "【前文已接受译文连续性】": "neighbor_context",
    "【后文原文上下文】": "neighbor_context",
    # dynamic_v2-only sections.  A `fixed` packet never carries these keys, so
    # they never appear in a production prompt or its cost report.
    "【翻译记忆参考（近似匹配，仅供一致译法参考）】": "tm",
    "【远距离相关段落（历史上下文，仅供一致性参考）】": "distant_context",
    "【项目知识反馈（人工确认优先）】": "project_knowledge",
}
#: 局部连续性段落的最低预算（#673）。贪心前缀截断原来先丢它们：文档级静态段
#: （画像/文体/摘要/概要）最多能吃掉 ~11.5k 字符，之后才是专名提示、前后邻句和
#: 前文译文——长书里最该保住的恰好最先被砍。这些下限在渲染时先预留出来。
GLOSSARY_TITLE = "【锁定术语与范围规则（项目人工锁定优先）】"
#: 用户这次重译的要求（定点重译专属）。它是**保底段**，不参与贪心截断。
INSTRUCTION_TITLE = "【本次重译要求（用户指定，优先于风格规则）】"

#: 本批权威段：人工锁定的术语是「必须按这个译名生成」的硬输入，任何预算下都要
#: 给它们留出位置。段序调整后它排在静态段之后，富上下文时曾被整段丢光
#: （CX-97 阻断 1）。
MANDATORY_BUDGET_TITLES = (GLOSSARY_TITLE,)

#: 术语正文的总上限（`_clean(..., 2200)` 同值）。锁定的条目在这段上限内必须整块
#: 发给模型：少一条，模型就只能猜那一条的译名。
GLOSSARY_CHARS_LIMIT = 2200

#: 术语段要预留的完整开销：标题 + 换行 + 上限正文 + 段间分隔符。
#: 只加 4 个字符是不够的——标题本身就有 22 个字符，正文正好 2,200 时会被二次裁剪
#: 到 2,180（CX-106）。
GLOSSARY_BLOCK_RESERVE = len(GLOSSARY_TITLE) + 1 + GLOSSARY_CHARS_LIMIT + 2

CONTINUITY_BUDGET_FLOORS = {
    "【专名/实体连续性提示（仅作建议；人工实体选择优先）】": 320,
    "【前文原文上下文】": 200,
    "【前文已接受译文连续性】": 520,
    "【后文原文上下文】": 200,
}

#: 新增的两段精简上下文：单元叙事线索 / 全文翻译提示（都来自已落盘的摘要）。
OPEN_THREADS_LIMIT = 4
OPEN_THREADS_MAX_CHARS = 480
TRANSLATION_NOTES_LIMIT = 5
TRANSLATION_NOTES_MAX_CHARS = 400

CURRENT_BATCH_TITLE = "【待翻译段落（按序号返回等长数组）】"
GROUPED_BATCH_NOTE = ("同一【第 N 段】内的句子属于原文同一个自然段：请通读整段、按段连贯地翻译，"
                      "但仍按【条目】顺序逐句返回等长数组，每个结果只放对应条目的译文，勿把【条目】标签写入译文。")


_NAME_RETENTION_NOTE_PATTERNS = (
    # Chinese notes: keeping/not translating person names in the original
    # language, or dictating that names stay English/Chinese/source text.
    re.compile(
        r"(?:人名|姓名|人物名|人物姓名|专名).{0,16}"
        r"(?:保留|保持|维持).{0,12}(?:原文|英文|中文|原样|不译|原语言)"
        r"|(?:人名|姓名|人物名|人物姓名|专名).{0,12}"
        r"(?:原样保留|照原文|保留原样|直接照搬)"
        r"|(?:保留|保持|维持).{0,12}(?:人名|姓名|人物名|人物姓名|专名)"
        r".{0,12}(?:原文|英文|中文|原样|不译)"
        r"|(?:人名|姓名|人物名|人物姓名|专名).{0,12}"
        r"(?:不翻译|不译|勿译|不要翻译|别翻译|不用翻译)"
        r"|(?:不翻译|不要翻译|勿译|别翻译|不用翻译).{0,8}"
        r"(?:人名|姓名|人物名|人物姓名|专名)",
        re.IGNORECASE,
    ),
    # English notes telling the translator to leave names untranslated or in
    # the original/English form.
    re.compile(
        r"\b(?:keep|retain|leave|preserve)\b.{0,24}"
        r"\b(?:names?|personal names|proper names|characters'? names)\b"
        r".{0,24}\b(?:english|original|source|untranslated|as[ -]is)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:names?|personal names|proper names|characters'? names)\b"
        r".{0,24}\b(?:kept|retained|left|remain|stay)\b"
        r".{0,24}\b(?:english|original|source|untranslated|as[ -]is)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:do not|don't|never)\s+translate\s+"
        r"(?:names?|personal names|proper names|characters'? names)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:names?|personal names|proper names|characters'? names)\b"
        r".{0,16}\b(?:should|must|are to|be)\s+(?:be\s+)?"
        r"(?:kept|retained|left)\b.{0,20}\b(?:untranslated|original|english)\b",
        re.IGNORECASE,
    ),
)


def is_name_retention_note(note: Any) -> bool:
    """True when a unit-level note dictates whether person names stay original.

    Such directives belong to the book-wide policy (style rules + locked
    glossary), not to one semantic unit: a single chapter saying "keep names
    in English" made 35/36 names stay English in the real #795 book.  We drop
    these from per-unit prompt notes without touching the persisted digest.
    """
    text = re.sub(r"\s+", " ", str(note or "")).strip()
    if not text:
        return False
    return any(pattern.search(text) for pattern in _NAME_RETENTION_NOTE_PATTERNS)


def filter_unit_translation_notes(notes: Any) -> List[str]:
    """Return non-empty unit translation notes without name-retention rules."""
    if isinstance(notes, str):
        notes = [notes]
    if not isinstance(notes, (list, tuple)):
        return []
    out: List[str] = []
    for raw in notes:
        text = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not text or is_name_retention_note(text):
            continue
        out.append(text)
    return out


def _render_document_entities(items: Any, *, limit: int = 30,
                              max_chars: int = 1200) -> str:
    if not isinstance(items, (list, tuple)):
        return ""
    lines: List[str] = []
    used = 0
    for raw in items:
        if not isinstance(raw, Mapping):
            continue
        source = _clean(raw.get("source"), 100)
        if not source:
            continue
        line = f"- {source}"
        aliases = [
            _clean(alias, 60) for alias in (raw.get("aliases")
                                            or raw.get("source_aliases") or [])
            if _clean(alias, 60) and _clean(alias, 60).casefold() != source.casefold()
        ]
        aliases = list(dict.fromkeys(aliases))
        if aliases:
            line += f"（别名：{'、'.join(aliases[:4])}）"
        try:
            count = int(raw.get("occurrence_count")
                        or raw.get("occurrences") or 0)
        except (TypeError, ValueError):
            count = 0
        if count and count > 0:
            line += f"（出现 {count} 段）"
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
        if len(lines) >= max(1, int(limit)):
            break
    return "\n".join(lines)


def _render_character_relations(items: Any, *, limit: int = 16,
                                max_chars: int = 1200) -> str:
    if not isinstance(items, (list, tuple)):
        return ""
    lines: List[str] = []
    used = 0
    for raw in items:
        if not isinstance(raw, Mapping):
            continue
        subject = _clean(raw.get("subject"), 80)
        obj = _clean(raw.get("object"), 80)
        relation = _clean(raw.get("relation"), 40)
        if not subject or not obj or not relation:
            continue
        try:
            segment = int(raw.get("segment"))
        except (TypeError, ValueError):
            segment = -1
        quote = _clean(raw.get("quote"), 120)
        line = f"- {subject}：{obj} 的{relation}"
        if segment >= 0:
            line += f"（依据：段 {segment}"
            if quote:
                line += f"「{quote}」"
            line += "）"
        elif quote:
            line += f"（依据：「{quote}」）"
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
        if len(lines) >= max(1, int(limit)):
            break
    return "\n".join(lines)


def _section_digest_summary_body(digest: Mapping[str, Any]) -> str:
    parts: List[str] = []
    summary = _clean(digest.get("summary"), 1600)
    if summary:
        parts.append(summary)
    entities = [
        _clean(item, 80) for item in digest.get("key_entities") or []
        if _clean(item, 80)
    ]
    if entities:
        parts.append("关键实体：" + "、".join(list(dict.fromkeys(entities))[:12]))
    terms = [
        _clean(item, 80) for item in digest.get("key_terms") or []
        if _clean(item, 80)
    ]
    if terms:
        parts.append("关键术语：" + "、".join(list(dict.fromkeys(terms))[:12]))
    return "\n".join(parts)


def _section_digest_notes(digest: Mapping[str, Any]) -> List[str]:
    return filter_unit_translation_notes(digest.get("translation_notes"))


def prompt_item(index, source, *, label=None):
    """Separate the prompt control identifier from source text on every item."""
    from . import batch_alignment as _batch_alignment
    tag = label or _batch_alignment.ITEM_TAG_LABEL
    return _batch_alignment.format_prompt_item(index, source, label=tag)


def _render_grouped_batch(current: Sequence[str], paragraphs: Sequence[Any], *,
                          label=None) -> str:
    """按自然段分组显示待译句子；控制标签与原文分离，返回格式不变。"""
    from . import batch_alignment as _batch_alignment
    tag = label or _batch_alignment.choose_item_tag_label(current)
    lines = [CURRENT_BATCH_TITLE, GROUPED_BATCH_NOTE]
    if tag != _batch_alignment.ITEM_TAG_LABEL:
        lines.append(f"（控制标签【{tag} N】仅用于对齐，勿写入译文。）")
    previous = object()
    group = 0
    for index, (source, paragraph) in enumerate(zip(current, paragraphs)):
        if paragraph != previous:
            group += 1
            lines.append(f"【第 {group} 段】")
            previous = paragraph
        lines.append(prompt_item(index, source, label=tag))
    return "\n".join(lines)


def _render_bullets(items: Any, *, limit: int, max_chars: int) -> str:
    """Render a short bullet list of already-persisted strings.

    Used for the two high-value continuity fields the digest/synopsis already
    carry but never reached the prompt (#673): ``section_digest["open_threads"]``
    and ``document_synopsis["translation_notes"]``.  Bounded by both item count
    and characters so it can never become the section that eats the budget.
    """
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, (list, tuple)):
        return ""
    lines: List[str] = []
    used = 0
    for raw in items:
        text = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not text:
            continue
        line = f"- {text}"
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
        if len(lines) >= max(1, int(limit)):
            break
    return "\n".join(lines)


def _render_entity_hints(hints: Sequence[Dict[str, Any]]) -> str:
    """Render advisory entity continuity hints in the compactest useful form.

    The section header already states that these are suggestions and that human
    decisions win, so repeating a constant provenance/precedence string on every
    line is pure prompt noise.  Only the fields that differ per entity and can
    change the translation survive: the pair itself, its type, aliases and an
    optional identity note.
    """
    lines = []
    for item in hints:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source_form") or "").strip()
        target = str(item.get("preferred_target") or "").strip()
        if not source and not target:
            continue
        line = f"- {source} -> {target}"
        entity_type = str(item.get("entity_type") or "").strip()
        if entity_type:
            line += f"（{entity_type}）"
        aliases = [str(alias).strip() for alias in item.get("aliases") or []
                   if str(alias).strip()]
        if aliases:
            line += f"；别名：{'、'.join(aliases)}"
        note = str(item.get("note") or "").strip()
        if note:
            line += f"；说明：{note}"
        lines.append(line)
    return "\n".join(lines)


_GLOSSARY_LINE_ID_RE = re.compile(r"（ID:[^）]*）$")


def _clip_glossary_lines(value: Any, limit: int) -> str:
    """按整行截断术语块，避免把锁定译名或 ``（ID: ...）`` 从中间切断。"""
    text = str(value or "").strip()
    if not text or len(text) <= limit:
        return text
    kept: List[str] = []
    used = 0
    for line in text.splitlines():
        cost = len(line) + (1 if kept else 0)
        if used + cost > limit:
            # 只差编号放不下时，保住译名本身，去掉行尾编号。
            bare = _GLOSSARY_LINE_ID_RE.sub("", line)
            if bare != line and used + len(bare) + (1 if kept else 0) <= limit:
                kept.append(bare)
            break
        kept.append(line)
        used += cost
    # 末尾若是孤立小节标题（没有紧随其后的条目），一并移除。
    while kept and kept[-1].startswith("【") and kept[-1].endswith("："):
        kept.pop()
    if kept:
        return "\n".join(kept)
    return _clean(text, limit)


def _style_rules_body(value: Any) -> str:
    """风格规则沿用原来的上限；学到的文风自己有上限，另外计算，不挤掉前面的规则。"""
    from .learned_style.prompt import split
    rules, learned = split(value)
    return "\n".join(part for part in (_clean(rules, 1600), learned) if part)


def _render_context_packet(packet: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """Render a packet and return prompt text plus bounded-context diagnostics."""
    profile = _compact_profile(packet.get("document_profile") or {})
    synopsis = packet.get("document_synopsis") or {}
    digest = packet.get("section_digest") or {}
    # Order matters twice over (#673):
    #
    # 1. **Prefix caching (#657).**  Document-level sections are identical for
    #    every batch of a book, section-level ones are identical inside a
    #    section, and only then come the per-batch sections.  The old order put
    #    the per-batch glossary before the document synopsis, so every batch
    #    invalidated the cached prefix at the third section.
    # 2. **Budget.**  Local continuity (entity hints, neighbour source, accepted
    #    previous translations) is what a translator actually needs, so it moves
    #    after the static block and gets a reserved floor (see
    #    :data:`CONTINUITY_BUDGET_FLOORS`); greedy prefix truncation can no
    #    longer spend the whole prompt on summaries first.
    sections = [
        # -- document-level (identical across the whole book) ----------------
        ("【文档画像】", profile),
        ("【文体与翻译规则】", _style_rules_body(packet.get("style_rules"))),
        # One whole-document narrative and one local narrative.  The synopsis
        # also carries `document_arc`, which is a second whole-document
        # narrative produced from the same section digests; measured 8-gram
        # containment against `summary` is >60%, so shipping both bought a
        # restatement for the price of a full section.  `document_arc` stays in
        # the persisted synopsis for review/UI; it is simply not repeated in
        # every batch prompt.
        ("【全文概要】", _clean(synopsis.get("summary"), 2400)),
        # Persisted since the synopsis was introduced, never rendered (#673).
        ("【全文翻译提示】", _render_bullets(
            synopsis.get("translation_notes"),
            limit=TRANSLATION_NOTES_LIMIT,
            max_chars=TRANSLATION_NOTES_MAX_CHARS)),
        (WHOLE_BOOK_ENTITY_TITLE, _render_document_entities(
            packet.get("document_entities"))),
        (CHARACTER_RELATIONS_TITLE, _render_character_relations(
            packet.get("character_relations"))),
        # -- section-level (identical inside one section) --------------------
        ("【当前语义单元摘要】", _section_digest_summary_body(digest)),
        ("【当前单元翻译提示】", "、".join(_section_digest_notes(digest))),
        # Persisted by the understanding pass, never rendered (#673).
        ("【当前单元叙事线索】", _render_bullets(
            digest.get("open_threads"),
            limit=OPEN_THREADS_LIMIT,
            max_chars=OPEN_THREADS_MAX_CHARS)),
        # -- per-batch (dynamic) --------------------------------------------
        # Locked terminology is authoritative, so it leads the dynamic block.
        (GLOSSARY_TITLE, _clip_glossary_lines(packet.get("locked_glossary"),
                                              GLOSSARY_CHARS_LIMIT)),
        ("【专名/实体连续性提示（仅作建议；人工实体选择优先）】",
         _render_entity_hints(packet.get("entity_hints") or [])),
        ("【前文原文上下文】", "\n".join(
            f"- {item}" for item in packet.get("previous_source_context") or [])),
        ("【前文已接受译文连续性】", "\n".join(
            f"- 段 {item.get('segment_index', '?')} [{item.get('level', 'generated')}] "
            f"原文：{item.get('source', '')}\n  译文：{item.get('target', '')}"
            for item in packet.get("previous_accepted_target_context") or [])),
        ("【后文原文上下文】", "\n".join(
            f"- {item}" for item in packet.get("next_source_context") or [])),
    ]
    # dynamic_v2-only sections.  Appended after the fixed sections and before
    # the current batch so the source batch stays last and authoritative.  When
    # these keys are absent (every `fixed` packet) the rendered output is
    # byte-identical to the pre-dynamic renderer.
    dynamic_sections = []
    tm_conflict_items = packet.get("tm_conflict_reference_context") or []
    if tm_conflict_items:
        dynamic_sections.append((
            "【翻译记忆旧译参考（原文相同语境不同，仅参考，不可照抄；请按当前上下文改写）】",
            "\n".join(
                f"- 段 {item.get('segment_index', '?')} 原文：{item.get('source', '')}"
                f"\n  参考译文（旧语境，仅供改写）：{item.get('target', '')}"
                for item in tm_conflict_items if isinstance(item, dict))))
    tm_reference_items = packet.get("tm_reference_context") or []
    if tm_reference_items:
        dynamic_sections.append((
            "【模糊翻译记忆参考（仅参考，不可照抄；按当前原文调整）】",
            "\n".join(
                f"- 段 {item.get('segment_index', '?')}（相似度 {int(item.get('score') or 0)}%）"
                f"原文：{item.get('source', '')}"
                f"\n  参考译文：{item.get('target', '')}"
                for item in tm_reference_items if isinstance(item, dict))))
    tm_items = packet.get("tm_context") or []
    if tm_items:
        dynamic_sections.append((
            "【翻译记忆参考（近似匹配，仅供一致译法参考）】",
            "\n".join(
                f"- 相似度 {float(item.get('similarity') or 0):.2f}｜原文：{item.get('source', '')}"
                f"\n  参考译文：{item.get('target', '')}"
                for item in tm_items if isinstance(item, dict))))
    distant_items = packet.get("distant_context") or []
    if distant_items:
        dynamic_sections.append((
            "【远距离相关段落（历史上下文，仅供一致性参考）】",
            "\n".join(
                f"- {item.get('source', '')}"
                for item in distant_items if isinstance(item, dict))))
    knowledge_items = [str(item).strip() for item in packet.get("project_knowledge") or []
                       if str(item).strip()]
    if knowledge_items:
        dynamic_sections.append((
            "【项目知识反馈（人工确认优先）】",
            "\n".join(f"- {item}" for item in knowledge_items)))
    tabular_hints = [
        str(item.get("line") or "").strip()
        for item in packet.get("tabular_hints") or []
        if isinstance(item, dict) and str(item.get("line") or "").strip()
    ]
    if tabular_hints:
        dynamic_sections.append((
            "【单元格注释、上下文与长度限制】",
            "\n".join(tabular_hints)))
    sections.extend(dynamic_sections)
    # 用户这次重译的要求：**先于贪心截断预留**，渲染后固定放在所有上下文之后、
    # 待译段落之前（CX-63 711-B1：放在队尾参与贪心截断时，富上下文长书会把
    # 它整段丢掉，而且丢掉之后请求指纹与「没有要求」逐字节相同，会命中旧缓存）。
    instruction = _clean(packet.get("instruction"), 800)
    instruction_block = (f"{INSTRUCTION_TITLE}\n{instruction}"
                         if instruction else "")
    try:
        budget = max(1200, int(packet.get("context_budget_chars") or
                               DEFAULT_CONTEXT_BUDGET_CHARS))
    except (TypeError, ValueError):
        budget = DEFAULT_CONTEXT_BUDGET_CHARS
    # The instruction (retranslation only) is a hard floor, not a tail section:
    # it is never truncated away, so the rest of the context only gets what the
    # budget leaves (CX-63 711-B1).  The reserve includes the block's separator
    # so the final `prefix_text[:budget]` guard can never clip the instruction
    # instead of the context.
    instruction_reserve = (len(instruction_block) + 4) if instruction_block else 0
    context_budget = max(0, budget - instruction_reserve)
    prepared: List[tuple] = []
    for title, body in sections:
        body = str(body or "").strip()
        if not body:
            continue
        prepared.append((title, body))
    # Reserve the documented floors for local continuity before anything is
    # rendered: the document/section-level sections may only spend what is left
    # after them, so a rich profile + big glossary + long synopsis can no longer
    # push entity hints and the neighbour/accepted context out of the prompt
    # (#673).  A floor is capped by the section's natural size, so a short
    # section never reserves budget it cannot use.
    # Two classes of reserved budget, in this order of authority:
    #   * mandatory sections (the batch's human-locked glossary) are the hard
    #     input "render these names exactly"; they are reserved first and only
    #     shrunk when the budget cannot hold them at all (CX-97 blocker 1);
    #   * local-continuity sections (entity hints, neighbour source, accepted
    #     previous targets) get their documented floor.
    mandatory: Dict[int, int] = {}
    continuity: Dict[int, int] = {}
    for index, (title, body) in enumerate(prepared):
        if title in MANDATORY_BUDGET_TITLES:
            # Reserve the *whole* glossary allowance, not the glossary we happen
            # to have: every selected term has to reach the model (CX-102 — a
            # 1,200-char slice dropped locked terms 16–24), and a constant
            # reservation keeps the bytes before it identical across batches of
            # one section (#657), which a size-dependent reservation breaks.
            mandatory[index] = GLOSSARY_BLOCK_RESERVE
        elif CONTINUITY_BUDGET_FLOORS.get(title):
            # The documented floor, not `min(natural, floor)`: a reservation that
            # changes with this batch's neighbour length would move the static
            # sections' clipping point and break the shared prefix (#657).
            continuity[index] = CONTINUITY_BUDGET_FLOORS[title] + 4
    mandatory_total = sum(mandatory.values())
    if mandatory_total > context_budget and mandatory_total:
        scale = context_budget / mandatory_total
        mandatory = {key: max(0, int(value * scale)) for key, value in mandatory.items()}
        mandatory_total = sum(mandatory.values())
    continuity_total = sum(continuity.values())
    room_for_continuity = max(0, context_budget - mandatory_total)
    if continuity_total > room_for_continuity and continuity_total:
        scale = room_for_continuity / continuity_total
        continuity = {key: max(0, int(value * scale)) for key, value in continuity.items()}
        continuity_total = sum(continuity.values())
    reserved: Dict[int, int] = {**continuity, **mandatory}
    reserved_total = mandatory_total + continuity_total

    # Everything from the first protected section onwards is reserved up front,
    # as a *constant*: a reservation that shrinks when this batch happens to have
    # fewer neighbours would move the static sections' clipping point, and the
    # bytes before the glossary are exactly what one section's batches share
    # (#657).  `tail_reserve` is therefore the documented budget of the whole
    # dynamic tail, not the tail this packet happens to have.
    tail_reserve = GLOSSARY_BLOCK_RESERVE + sum(
        floor + 4 for floor in CONTINUITY_BUDGET_FLOORS.values())
    first_protected = min(reserved) if reserved else len(prepared)
    static_budget = max(0, context_budget - tail_reserve)

    rendered_sections: List[str] = []
    used = 0
    truncated = False
    section_chars: Dict[str, int] = {}
    for index, (title, body) in enumerate(prepared):
        if index < first_protected:
            # Static/section-level block: fixed budget line, independent of what
            # this batch's dynamic tail contains.
            allowance = static_budget - used - 2
            if allowance <= len(title) + 2:
                truncated = True
                continue
            rendered = f"{title}\n{body}"
            if len(rendered) + 2 > allowance:
                keep = allowance - len(title) - 1 - 1 - 2
                clipped_body = body[:max(0, keep)].rstrip() if keep > 0 else ""
                if not clipped_body:
                    truncated = True
                    continue
                rendered = f"{title}\n{clipped_body}…"
                truncated = True
            rendered_sections.append(rendered)
            section_chars[title] = len(rendered)
            used += len(rendered) + 2
            continue
        later_floors = sum(value for key, value in reserved.items() if key > index)
        # `used` already counts each rendered section's separator, so the joined
        # prefix is `used - 2` chars; `- 2` here is this section's separator.
        allowance = context_budget - used - later_floors - 2
        own_floor = reserved.get(index, 0)
        if own_floor:
            # A protected section always gets at least its reserved floor, even
            # when earlier sections used the slack their own separators left.
            allowance = max(allowance, own_floor)
        # …but never more than what is actually left: overspending here is what
        # made the final guard trim the tail (the instruction) instead of the
        # context (CX-97 blocker 2).
        allowance = min(allowance, context_budget - used)
        full = f"{title}\n{body}"
        if len(full) + 2 <= allowance:
            rendered = full
        else:
            # title + "\n" + body + "…" + separator must fit in `allowance`.
            keep = allowance - len(title) - 1 - 1 - 2
            if keep <= 0:
                truncated = True
                continue
            clipped_body = body[:keep].rstrip()
            if not clipped_body:
                truncated = True
                continue
            rendered = f"{title}\n{clipped_body}…"
            truncated = True
        rendered_sections.append(rendered)
        section_chars[title] = len(rendered)
        used += len(rendered) + 2

    context_text = "\n\n".join(rendered_sections)
    if instruction_block:
        # The instruction is never the section that gets cut: the context above
        # was rendered against `context_budget = budget - len(block) - 4`, and
        # this trim is only the last-resort backstop.
        room = budget - len(instruction_block) - (2 if context_text else 0)
        if len(context_text) > max(0, room):
            context_text = context_text[:max(0, room)].rstrip()
            truncated = True
        section_chars[INSTRUCTION_TITLE] = len(instruction_block)
        prefix_text = (f"{context_text}\n\n{instruction_block}" if context_text
                       else instruction_block)
    else:
        prefix_text = context_text
        if len(prefix_text) > budget:
            prefix_text = prefix_text[:budget]
            truncated = True
    current = packet.get("current_batch") or []
    paragraphs = packet.get("current_paragraphs")
    from . import batch_alignment as _batch_alignment
    item_label = _batch_alignment.choose_item_tag_label(current)
    if paragraphs and len(paragraphs) == len(current) and len(current) > 1:
        current_section = _render_grouped_batch(current, paragraphs, label=item_label)
    else:
        header = CURRENT_BATCH_TITLE
        if item_label != _batch_alignment.ITEM_TAG_LABEL:
            header += f"\n（控制标签【{item_label} N】仅用于对齐，勿写入译文。）"
        current_section = header + "\n" + "\n".join(
            prompt_item(index, source, label=item_label) for index, source in enumerate(current))
    rendered = "\n\n".join([prefix_text, current_section]) if prefix_text \
        else current_section
    # Coarse prompt-cost buckets.  Character counts, not tokens: the caller
    # converts with the same estimator the usage ledger already uses.
    category_chars: Dict[str, int] = {}
    for title, count in section_chars.items():
        category = PROMPT_COST_CATEGORIES.get(title, "other")
        category_chars[category] = category_chars.get(category, 0) + count
    category_chars["source"] = len(current_section)
    return rendered, {
        "context_budget_chars": budget,
        "context_prefix_chars": len(prefix_text),
        "context_truncated": truncated,
        "context_continuity_reserved": reserved_total,
        "dedupe_removed_count": int(packet.get("context_dedupe_removed_count") or 0),
        "section_chars": section_chars,
        "category_chars": category_chars,
        "source_chars": len(current_section),
    }


def render_context_packet(packet: Dict[str, Any]) -> str:
    """Render the packet with a stable prefix and current batch at the end."""
    return _render_context_packet(packet)[0]


def render_context_packet_with_stats(
        packet: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """Render a packet together with the per-category prompt-cost split.

    Callers that account for prompt tokens use this instead of rendering twice.
    """
    return _render_context_packet(packet)


def context_metadata(packet: Dict[str, Any], *,
                     rendered_len: Optional[int] = None,
                     render_stats: Optional[Dict[str, Any]] = None,
                     ) -> Dict[str, Any]:
    """Small audit record; do not persist full prompt text in job state.

    ``rendered_len``/``render_stats`` let a caller that already rendered this
    exact packet (the translation path renders it once to build the prompt) skip
    the second render the commit path used to repeat (#656).  The record is
    byte-identical either way: the values come from the same pure renderer.
    """
    if rendered_len is None or render_stats is None:
        rendered, render_stats = _render_context_packet(packet)
        rendered_len = len(rendered)
    metadata = {
        "section_id": (packet.get("section_digest") or {}).get("unit_id"),
        "previous_source_count": len(packet.get("previous_source_context") or []),
        "previous_target_segments": [
            item.get("segment_index") for item in packet.get("previous_accepted_target_context") or []
        ],
        "previous_target_levels": [
            item.get("level") for item in packet.get("previous_accepted_target_context") or []
        ],
        "next_source_count": len(packet.get("next_source_context") or []),
        "current_batch_count": len(packet.get("current_batch") or []),
        "prompt_chars": int(rendered_len),
        "context_prefix_chars": render_stats["context_prefix_chars"],
        "context_budget_chars": render_stats["context_budget_chars"],
        "context_truncated": render_stats["context_truncated"],
        "dedupe_removed_count": render_stats["dedupe_removed_count"],
        "current_batch_chars": sum(len(item) for item in packet.get("current_batch") or []),
        "entity_hint_count": len(packet.get("entity_hints") or []),
    }
    # Experimental-selector keys are attached ONLY to a dynamic_v2 packet.  A
    # production `fixed` packet never carries `context_mode`, so its audit record
    # is unchanged and stays byte-comparable with the accepted baseline.
    # See docs/dynamic-context-v2-adr.md.
    if packet.get("context_mode") == "dynamic_v2":
        metadata["context_mode"] = "dynamic_v2"
        metadata["dynamic_context"] = packet.get("dynamic_diagnostics") or {}
    return metadata
