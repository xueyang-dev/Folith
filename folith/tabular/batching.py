"""Tabular batching, pre-TM pair prefill, prompt hints, TM context, and alignment checks (#1098).

Designed as a thin, testable runtime companion to ``core.translate_paragraphs_stage``
so ``core.py`` stays within its strict line budget.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from . import pipeline as tab_pipe
from . import protect
from .document import DocumentUnit

TABULAR_DEFAULT_BATCH_SIZE = 30
TABULAR_DEFAULT_MAX_CHARS = 2000
TABULAR_HINT_MAX_CHARS = 200


def _clip_hint(text: str, limit: int = TABULAR_HINT_MAX_CHARS) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit]


def build_tabular_semantic_units(units: Sequence[DocumentUnit]) -> List[Dict[str, Any]]:
    """Group consecutive units by worksheet (XLSX) or file so batches never cross sheets."""
    if not units:
        return []
    groups: List[Dict[str, Any]] = []
    cur_key: Optional[str] = None
    cur_start = 0
    for idx, unit in enumerate(units):
        key = str((unit.meta or {}).get("sheet") or "__file__")
        if cur_key is None:
            cur_key = key
            cur_start = idx
        elif key != cur_key:
            groups.append({
                "unit_id": f"tabular:{cur_key}:{cur_start}",
                "group": cur_key,
                "start_segment": cur_start,
                "end_segment": idx - 1,
            })
            cur_key = key
            cur_start = idx
    if cur_key is not None:
        groups.append({
            "unit_id": f"tabular:{cur_key}:{cur_start}",
            "group": cur_key,
            "start_segment": cur_start,
            "end_segment": len(units) - 1,
        })
    return groups


def detect_batch_misalignment(
    sources: Sequence[str],
    targets: Sequence[str],
    fmt: str,
) -> List[Dict[str, Any]]:
    """Detect batch misalignment ONLY when an item's protected tokens uniquely match another source."""
    if len(sources) < 2 or len(sources) != len(targets):
        return []

    source_has_tokens = [bool(protect.extract(src, fmt)) for src in sources]
    hits: List[Dict[str, Any]] = []

    for pos, (src, tgt) in enumerate(zip(sources, targets)):
        if not str(tgt or "").strip():
            continue
        if protect.compare(src, tgt, fmt)["ok"]:
            continue
        if not protect.extract(tgt, fmt):
            continue
        matched_others: List[int] = []
        for other_pos, other_src in enumerate(sources):
            if other_pos == pos or not source_has_tokens[other_pos]:
                continue
            if protect.compare(other_src, tgt, fmt)["ok"]:
                matched_others.append(other_pos)
        if len(matched_others) == 1:
            hits.append({
                "batch_pos": pos,
                "matched_pos": matched_others[0],
                "source": src,
                "target": tgt,
            })
    return hits


def _misalignment_finding(local_idx: int, hit: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "segment_index": local_idx,
        "severity": "blocking",
        "type": "check",
        "category": "alignment",
        "summary": "表格批次疑似译文串位",
        "source_span": str(hit.get("source") or ""),
        "target_span": str(hit.get("target") or ""),
        "explanation": (
            f"该条目中的变量/标签与本条原文不符，但唯一匹配同批第 {int(hit.get('matched_pos', 0)) + 1} 条原文，"
            "重试一次后仍未对齐。"
        ),
        "recommendation": "请核对本批相邻单元格译文是否错位，并修正变量与译文对应关系。",
        "confidence": None,
        "detector": "Tabular Alignment QA",
        "diagnostic_version": 1,
        "reason": "tabular_batch_misaligned",
    }


class TabularBatchRuntime:
    """Per-run runtime view over recomputed :class:`DocumentUnit` records."""

    def __init__(
        self,
        *,
        fmt: str,
        units: Sequence[DocumentUnit],
        retranslate_existing: bool = False,
    ) -> None:
        self.fmt = str(fmt or "")
        self.units: List[DocumentUnit] = list(units)
        self.retranslate_existing = bool(retranslate_existing)
        self.semantic_units = build_tabular_semantic_units(self.units)
        self._lock = threading.Lock()
        self._misalignment_by_batch: Dict[int, List[Dict[str, Any]]] = {}

    def unit_at(self, global_idx: int) -> Optional[DocumentUnit]:
        if 0 <= global_idx < len(self.units):
            return self.units[global_idx]
        return None

    def make_batches(
        self,
        paras: Sequence[str],
        batch_size: Optional[int],
        max_chars: Optional[int],
        make_batches_fn: Callable[..., List[List[str]]],
    ) -> List[List[str]]:
        eff_size = int(batch_size) if batch_size else TABULAR_DEFAULT_BATCH_SIZE
        eff_chars = int(max_chars) if max_chars else TABULAR_DEFAULT_MAX_CHARS
        return make_batches_fn(
            paras,
            batch_size=eff_size,
            max_chars=eff_chars,
            semantic_units=self.semantic_units or None,
        )

    def prefill_pair(
        self,
        local_idx: int,
        global_idx: int,
        para: str,
        batch_pairs: List[Optional[Dict[str, Any]]],
        blocked_local_indexes: Set[int],
    ) -> bool:
        """Populate locked or imported_existing pairs BEFORE TM lookup; never pre-fill whole state."""
        unit = self.unit_at(global_idx)
        if unit is None:
            return False
        ext = {"external_id": unit.unit_id}
        if unit.locked:
            batch_pairs[local_idx] = {
                "source": para,
                "target": "",
                "initial_target": "",
                "readonly": True,
                "readonly_reason": unit.lock_reason or "locked",
                "target_provenance": "tabular_locked",
                "reviewed": False,
                "review_status": "not_reviewed",
                "from_tm": False,
                "external_segment": ext,
            }
            blocked_local_indexes.add(local_idx)
            return True
        if bool(unit.target.strip()) and not self.retranslate_existing:
            batch_pairs[local_idx] = {
                "source": para,
                "target": unit.target,
                "initial_target": unit.target,
                "target_provenance": "imported_existing",
                "reviewed": False,
                "review_status": "not_reviewed",
                "from_tm": False,
                "external_segment": ext,
            }
            blocked_local_indexes.add(local_idx)
            return True
        return False

    def tm_context(self, global_idx: int) -> Tuple[Optional[str], Optional[str]]:
        """Use the unit's own context and comment instead of adjacent rows for TM scoping."""
        unit = self.unit_at(global_idx)
        if unit is None:
            return None, None
        ctx = unit.context.strip() or None
        cmt = unit.comment.strip() or None
        return ctx, cmt

    def attach_prompt_hints(
        self,
        context_packet: Dict[str, Any],
        to_translate: Sequence[Tuple[int, str]],
        offset: int,
    ) -> None:
        """Attach compact per-item comment/context/max_length hints (<=200 chars each, omitted if empty)."""
        hints: List[Dict[str, Any]] = []
        for pos, (local_idx, _src) in enumerate(to_translate, start=1):
            unit = self.unit_at(offset + local_idx)
            if unit is None:
                continue
            parts: List[str] = []
            ctx = _clip_hint(unit.context)
            cmt = _clip_hint(unit.comment)
            if ctx:
                parts.append(f"上下文={ctx}")
            if cmt:
                parts.append(f"注释={cmt}")
            if unit.max_length is not None:
                parts.append(f"上限={unit.max_length}字")
            if parts:
                hints.append({
                    "index": pos,
                    "unit_id": unit.unit_id,
                    "line": f"[{pos}] " + " | ".join(parts),
                })
        if hints:
            context_packet["tabular_hints"] = hints

    def check_misalignment(
        self,
        bi: int,
        to_translate: Sequence[Tuple[int, str]],
        targets: List[str],
        offset: int,
        retry_fn: Callable[[], List[str]],
    ) -> List[str]:
        """Run misalignment check; retry at most once; leave blocking finding if still misaligned."""
        sources = [src for _local_idx, src in to_translate]
        hits = detect_batch_misalignment(sources, targets, self.fmt)
        if not hits:
            with self._lock:
                self._misalignment_by_batch.pop(bi, None)
            return targets

        final_targets = list(targets)
        try:
            retried = retry_fn()
            if isinstance(retried, list) and len(retried) == len(sources):
                final_targets = retried
        except Exception as exc:  # noqa: BLE001
            from folith import usage_caps as _usage_caps  # noqa: PLC0415
            from folith import workflow_errors as _workflow_errors  # noqa: PLC0415

            if (
                isinstance(exc, _workflow_errors.WorkflowStopped)
                or _usage_caps.is_cap_stop(exc)
                or "任务已请求取消" in str(exc)
            ):
                raise
            _workflow_errors.raise_if_fatal(exc)

        still_bad = detect_batch_misalignment(sources, final_targets, self.fmt)
        findings = [
            _misalignment_finding(to_translate[hit["batch_pos"]][0], hit)
            for hit in still_bad
        ]
        with self._lock:
            if findings:
                self._misalignment_by_batch[bi] = findings
            else:
                self._misalignment_by_batch.pop(bi, None)
        return final_targets

    def finalize_batch(
        self,
        bi: int,
        offset: int,
        batch: Sequence[str],
        batch_pairs: Sequence[Optional[Dict[str, Any]]],
        findings: List[Dict[str, Any]],
        review_context: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Stamp external_id and verbatim source on every pair; append misalignment findings."""
        in_batch: Dict[int, Dict[str, Any]] = {}
        for local_idx, pair in enumerate(batch_pairs):
            if not isinstance(pair, dict):
                continue
            unit = self.unit_at(offset + local_idx)
            if unit is not None:
                ext = pair.get("external_segment")
                if not isinstance(ext, dict):
                    ext = {}
                    pair["external_segment"] = ext
                ext["external_id"] = unit.unit_id
            if local_idx < len(batch):
                pair["source"] = batch[local_idx]
            in_batch[offset + local_idx] = pair
        if isinstance(review_context, dict) and in_batch:
            review_context["_in_batch_pairs"] = in_batch
        findings.extend(self.misalignment_findings(bi))
        findings.extend(self.tabular_qa_findings(offset, batch_pairs))

    def tabular_qa_findings(
        self,
        offset: int,
        batch_pairs: Sequence[Optional[Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """Run per-batch placeholder (blocking) and max_length (actionable) checks."""
        from . import export as _tab_export
        from . import mapping as col_mapping

        out: List[Dict[str, Any]] = []
        for local_idx, pair in enumerate(batch_pairs):
            if not isinstance(pair, dict) or pair.get("readonly") or pair.get("excluded"):
                continue
            tgt = str(pair.get("target") or "")
            if not tgt.strip():
                continue
            unit = self.unit_at(offset + local_idx)
            if unit is None:
                continue
            cmp_res = protect.compare(unit.source, tgt, self.fmt)
            if not cmp_res["ok"]:
                out.append(
                    _tab_export._broken_placeholder_finding(
                        local_idx, unit.unit_id, unit.source, tgt, cmp_res
                    )
                )
            if unit.max_length is not None:
                len_issues = col_mapping.length_issues(
                    [{"entry_id": unit.unit_id, "target": tgt}],
                    {unit.unit_id: unit.max_length},
                    fmt=self.fmt,
                )
                if len_issues:
                    out.append(
                        _tab_export._over_length_finding(
                            local_idx, unit.unit_id, unit.source, tgt, len_issues[0]
                        )
                    )
        return out

    def misalignment_findings(self, bi: int) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._misalignment_by_batch.get(bi, ())]


def prepare_runtime(
    state: Mapping[str, Any],
    job_id: str,
    load_source_fn: Callable[[str], Optional[bytes]],
) -> Optional[TabularBatchRuntime]:
    """Build a :class:`TabularBatchRuntime` for tabular jobs, or ``None`` for non-tabular jobs."""
    if not isinstance(state, Mapping) or not isinstance(state.get("tabular"), Mapping):
        return None
    tab = state["tabular"]
    raw = load_source_fn(job_id)
    if raw is None:
        raise ValueError("表格任务缺少源文件，无法重建单元格元数据。")
    tab_pipe.verify_tabular_alignment(state, file_bytes=raw, require_pairs_complete=False)
    recomputed = tab_pipe.recompute_units(state, raw)
    return TabularBatchRuntime(
        fmt=recomputed["format"],
        units=recomputed["units"],
        retranslate_existing=bool(tab.get("retranslate_existing", False)),
    )


def tm_context(
    rt: Optional[TabularBatchRuntime],
    paras: Sequence[str],
    idx: int,
) -> Tuple[Optional[str], Optional[str]]:
    """Return TM lookup/store context pair (unit context/comment for tabular; neighbors otherwise)."""
    if rt is not None:
        return rt.tm_context(idx)
    prev_src = paras[idx - 1].replace("\n", " ") if idx > 0 else None
    next_src = paras[idx + 1].replace("\n", " ") if idx + 1 < len(paras) else None
    return prev_src, next_src


def attach_prompt_hints(
    rt: Optional[TabularBatchRuntime],
    context_packet: Dict[str, Any],
    to_translate: Sequence[Tuple[int, str]],
    offset: int,
) -> None:
    if rt is not None:
        rt.attach_prompt_hints(context_packet, to_translate, offset)


def check_misalignment(
    rt: Optional[TabularBatchRuntime],
    bi: int,
    to_translate: Sequence[Tuple[int, str]],
    targets: List[str],
    offset: int,
    *,
    retry_fn: Optional[Callable[[], List[str]]] = None,
    translate_fn: Optional[Callable[..., List[str]]] = None,
    translate_args: Tuple[Any, ...] = (),
    translate_kwargs: Optional[Mapping[str, Any]] = None,
) -> List[str]:
    if rt is None:
        return targets
    if retry_fn is None and translate_fn is not None:
        kw = dict(translate_kwargs or {})
        cfg = kw.pop("translator_config", None)
        if isinstance(cfg, Mapping):
            args = (
                *translate_args,
                cfg["provider"],
                cfg["api_key"],
                cfg["model"],
            )
        else:
            args = translate_args
        kw["result_cache"] = None
        retry_fn = lambda: translate_fn(*args, **kw)  # noqa: E731
    if retry_fn is None:
        return targets
    return rt.check_misalignment(bi, to_translate, targets, offset, retry_fn)


def finalize_batch(
    rt: Optional[TabularBatchRuntime],
    bi: int,
    offset: int,
    batch: Sequence[str],
    batch_pairs: Sequence[Optional[Dict[str, Any]]],
    findings: List[Dict[str, Any]],
    review_context: Optional[Dict[str, Any]] = None,
) -> None:
    if rt is not None:
        rt.finalize_batch(bi, offset, batch, batch_pairs, findings, review_context=review_context)


def misalignment_findings(
    rt: Optional[TabularBatchRuntime],
    bi: int,
    offset: Optional[int] = None,
    batch_pairs: Optional[Sequence[Optional[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    if rt is None:
        return []
    out = rt.misalignment_findings(bi)
    if offset is not None and batch_pairs is not None:
        out.extend(rt.tabular_qa_findings(offset, batch_pairs))
    return out


__all__ = [
    "TABULAR_DEFAULT_BATCH_SIZE",
    "TABULAR_DEFAULT_MAX_CHARS",
    "TABULAR_HINT_MAX_CHARS",
    "TabularBatchRuntime",
    "attach_prompt_hints",
    "build_tabular_semantic_units",
    "check_misalignment",
    "detect_batch_misalignment",
    "finalize_batch",
    "misalignment_findings",
    "prepare_runtime",
    "tm_context",
]
