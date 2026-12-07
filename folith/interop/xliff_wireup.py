"""Runtime wiring between ``xliff_roundtrip`` (slice 1 of #144) and task IO.

Kept separate from ``core.py`` so adding round-trip import/export/verification
for ``.xlf`` / ``.xliff`` files reduces ``core.py`` line count instead of
growing it. Calls back into ``core`` via late-bound lookup so existing test
monkeypatches on ``core.OUTPUT_DIR``, ``core._atomic_file``, ``core.os`` and
the task store continue to apply cleanly.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from folith import interop
from folith.interop import mqxliff as _mq
from folith.interop import sdlxliff as _sdl
from folith.interop import xliff_roundtrip as _rt

_ROUNDTRIP_HINT_MARKERS = (
    b"<seg-source",
    b"<bpt",
    b"<ept",
    b"<bx",
    b"<ex",
    b"<g ",
    b"<g>",
)


def _use_roundtrip_import(
    dialect: str,
    payload: bytes,
    pairs: List[Dict[str, Any]],
    *,
    document: Any,
    roundtrip: Optional[bool],
) -> bool:
    if roundtrip is False:
        return False
    if dialect not in {"xliff12", "sdlxliff", "mqxliff"}:
        return False
    if dialect == "sdlxliff":
        if not _sdl.document_declares_sdl_xmlns(document):
            return False
        if (
            any(pair.get("readonly_reason") == "partial_subsegment_lock" for pair in pairs)
            and not _sdl.document_has_seg_source(document)
        ):
            return False
        try:
            manifest = _rt.inspect_xliff_package(payload)
        except _rt.XliffRoundtripError as exc:
            raise ValueError(str(exc)) from exc
        return manifest.get("dialect") == "sdlxliff"
    if dialect == "mqxliff":
        if not _mq.document_declares_mq_xmlns(document):
            return False
        try:
            manifest = _rt.inspect_xliff_package(payload)
        except _rt.XliffRoundtripError as exc:
            raise ValueError(str(exc)) from exc
        return manifest.get("dialect") == "mqxliff"
    if roundtrip is True:
        return True
    if any(pair.get("readonly_reason") == "partial_subsegment_lock" for pair in pairs):
        return False
    return any(marker in payload for marker in _ROUNDTRIP_HINT_MARKERS)


def _doc_file_keys(document: Any) -> Dict[int, str]:
    counts: Dict[str, int] = {}
    keys: Dict[int, str] = {}
    for ordinal, item in enumerate(document.files, start=1):
        original = str(getattr(item, "original", "") or "").strip()
        if original:
            counts[original] = counts.get(original, 0) + 1
            keys[item.index] = (
                original if counts[original] == 1 else f"{original}#{counts[original]}"
            )
        else:
            keys[item.index] = f"f{ordinal}"
    return keys


def _matching_doc_unit(
    document: Any,
    anchor: Dict[str, Any],
    file_keys: Optional[Dict[int, str]] = None,
) -> Any:
    unit_id = str(anchor.get("unit_id") or "")
    file_key = str(anchor.get("file_key") or "")
    keys = file_keys if file_keys is not None else _doc_file_keys(document)
    for candidate in document.units:
        if candidate.unit_id == unit_id and (
            not file_key or keys.get(candidate.file_index, "") == file_key
        ):
            return candidate
    return None


def _roundtrip_pairs(
    payload: bytes,
    document: Any,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    units, manifest = _rt.extract_xliff_units(payload)
    file_keys = _doc_file_keys(document)
    pairs: List[Dict[str, Any]] = []
    source_hash = manifest["source_hash"]
    for unit in units:
        if not unit.source_plain.strip():
            continue
        anchor = unit.source_anchor
        unit_id = str(anchor.get("unit_id") or "")
        doc_unit = _matching_doc_unit(document, anchor, file_keys)
        doc_locked = bool(doc_unit is not None and getattr(doc_unit, "locked", False))
        locked = bool(unit.locked or doc_locked)
        comment_locked = bool(unit.target_anchors)
        readonly = locked or comment_locked
        pair: Dict[str, Any] = {
            "source": unit.source,
            "target": unit.target,
            "xliff_instance_id": unit.instance_id,
            "xliff_source_hash": source_hash,
            "external_segment": {
                "external_id": unit.instance_id,
                "file_key": str(anchor.get("file_key") or ""),
                "unit_id": unit_id,
                "seg": anchor.get("seg"),
                "kind": str(anchor.get("kind") or "trans-unit"),
            },
            "reviewed": bool(unit.reviewed),
            "readonly": readonly,
        }
        if locked:
            pair["readonly_reason"] = "locked"
        elif comment_locked:
            pair["readonly_reason"] = "comment_or_pi_in_target"
        pairs.append(pair)
    return pairs, manifest


def import_xliff_task(
    filename: str,
    file_bytes: bytes,
    *,
    project_id: Optional[str] = None,
    target_lang: Optional[str] = None,
    roundtrip: Optional[bool] = None,
) -> Dict[str, Any]:
    """Import XLIFF bytes into a task, using ``xliff_roundtrip`` for ``.xlf``/``.xliff``."""
    import core as _c

    name = Path(str(filename or "")).name
    if not name or not isinstance(file_bytes, (bytes, bytearray)) or not file_bytes:
        raise ValueError("XLIFF 文件名或内容为空。")
    payload = bytes(file_bytes)
    dialect, document, projection, ledger, pairs = _c._xliff_parse_projection(name, payload)
    source_lang, target_lang = _c._xliff_languages(document, target_lang)
    resolved_project, _ = _c.task_project_id_for_new_job(project_id)
    job_id = _c.resolve_task_id(
        payload, project_id=resolved_project, target_lang=target_lang,
        source_lang=source_lang,
    )
    digest = hashlib.sha256(payload).hexdigest()
    report = projection.report.to_json()
    excluded = list(projection.excluded)
    xliff_meta: Dict[str, Any] = {
        "version": 1,
        "dialect": dialect,
        "source_sha256": digest,
        "report": report,
        "excluded": excluded,
        "ledger": ledger.to_json(),
    }

    if _use_roundtrip_import(dialect, payload, pairs, document=document, roundtrip=roundtrip):
        try:
            pairs, manifest = _roundtrip_pairs(payload, document)
        except _rt.XliffRoundtripError as exc:
            raise ValueError(str(exc)) from exc
        if dialect == "sdlxliff" and manifest.get("dialect") != "sdlxliff":
            raise ValueError("sdlxliff 仅支持原字节导出，不支持译文写回。")
        if dialect == "mqxliff" and manifest.get("dialect") != "mqxliff":
            raise ValueError("mqxliff 仅支持原字节导出，不支持译文写回。")
        xliff_meta["roundtrip"] = True
        xliff_meta["engine"] = "xliff_roundtrip"
        xliff_meta["contract"] = _rt.CONTRACT_VERSION
        xliff_meta["source_hash"] = manifest["source_hash"]

    with _c.job_state_mutation_lock(job_id):
        existing = _c.load_job_state(job_id)
        if existing is not None:
            metadata = existing.get("xliff") or {}
            if metadata.get("source_sha256") != digest or metadata.get("dialect") != dialect:
                raise ValueError("已有任务与此 XLIFF 文件或方言不一致，无法安全复用。")
            raw = _c.load_source(job_id)
            if raw is None or hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("任务内原始 XLIFF 文件缺失或已损坏。")
            return {
                "job_id": job_id,
                "filename": existing.get("filename", name),
                "dialect": dialect,
                "roundtrip": bool(metadata.get("roundtrip")),
                "report": metadata.get("report", {}),
                "excluded": metadata.get("excluded", []),
                "created": False,
            }
        destination = _c.job_dir(job_id)
        if destination.exists():
            raise FileExistsError(f"任务目录已存在但状态不可读取：{destination}")
        state = _c.new_job_state(name)
        state.update(
            project_id=resolved_project,
            source_lang=source_lang,
            target_lang=target_lang,
            pairs=pairs,
            paras=[pair["source"] for pair in pairs],
            p1_done=True,
            snapshot_revision=1,
            xliff=xliff_meta,
        )
        _c.assign_missing_segment_uids(state, job_id=job_id)
        # Stage as a sibling on the same filesystem: readers cannot see state.json
        # without source.bin. No existing task is ever removed on failure.
        _c.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".folith-xliff-", dir=_c.OUTPUT_DIR.parent))
        try:
            (staging / "source.bin").write_bytes(payload)
            (staging / "state.json").write_bytes(_c._job_repo.encode_state_bytes(state))
            _c.os.rename(staging, destination)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    return {
        "job_id": job_id,
        "filename": name,
        "dialect": dialect,
        "roundtrip": bool(xliff_meta.get("roundtrip")),
        "report": report,
        "excluded": excluded,
        "created": True,
    }


def _attr_namespace_in_scope(
    by_path: Dict[Tuple[int, ...], Any],
    element_path: Tuple[int, ...],
    attr_qname: str,
) -> str:
    if ":" not in attr_qname:
        return ""
    prefix = attr_qname.split(":", 1)[0]
    xmlns_key = f"xmlns:{prefix}"
    for length in range(len(element_path), -1, -1):
        ancestor = by_path.get(element_path[:length])
        if ancestor is None:
            continue
        for attr in getattr(ancestor, "attrs", ()) or ():
            if attr.qname == xmlns_key:
                return str(attr.value or "")
    return ""


def _refuse_unmapped_stale_status(
    document: Any,
    changed_ids: List[str],
    *,
    allow_mapped: bool = True,
    allow_mq_status: bool = False,
) -> None:
    """Refuse round-trip export only for unmapped stale status attributes.

    Only unnamespaced ``approved`` directly on ``<trans-unit>`` and unnamespaced
    ``state`` directly on ``<target>`` are mapped/revoked by
    :func:`xliff_roundtrip.write_roundtrip_xliff`; all other status attributes
    (including namespaced variants like ``ext:state`` / ``ext:approved``, inline
    ``<g state=...>``, ancestors, ``status``, and ``state-qualifier``) are refused.
    """
    wanted = set(changed_ids)
    if not wanted:
        return
    by_path = {element.path: element for element in document.xml.elements}
    status_attrs = {"approved", "state", "status", "state-qualifier"}
    for unit in document.units:
        ids = {unit.external_id, *(segment.external_id for segment in unit.subsegments)}
        affected = wanted & ids
        if not affected:
            continue
        unit_path = unit.source.element.path[:-1]
        candidates = [
            by_path[unit_path[:length]]
            for length in range(1, len(unit_path) + 1)
            if unit_path[:length] in by_path
        ]
        target_path = None
        if unit.target is not None:
            target_path = unit.target.element.path
            pending = [unit.target.element]
            while pending:
                element = pending.pop()
                candidates.append(element)
                pending.extend(element.children)
        tu_elem = by_path.get(unit_path)
        for element in candidates:
            for attr in element.attrs:
                if attr.local_name not in status_attrs:
                    continue
                if (
                    allow_mapped
                    and tu_elem is not None
                    and element is tu_elem
                    and attr.qname == "approved"
                    and not getattr(attr, "namespace", "")
                ):
                    continue
                if (
                    allow_mapped
                    and unit.target is not None
                    and element.path == target_path
                    and attr.qname == "state"
                    and not getattr(attr, "namespace", "")
                ):
                    continue
                if (
                    allow_mq_status
                    and tu_elem is not None
                    and element is tu_elem
                    and attr.local_name == "status"
                    and _attr_namespace_in_scope(by_path, element.path, attr.qname) == _mq.MQ_NS
                ):
                    continue
                raise ValueError(
                    f"单元 {sorted(affected)[0]} 的 <{element.qname}> 含状态属性 "
                    f"{attr.qname}={attr.value!r}；修改译文后状态会过期，"
                    "当前不支持安全更新该状态，请原样导出或先在来源工具处理。"
                )


def _export_roundtrip(
    payload: bytes,
    document: Any,
    state: Dict[str, Any],
) -> Tuple[bytes, int, Dict[str, Any], Dict[str, Any]]:
    pairs = state.get("pairs")
    expected_pairs, manifest = _roundtrip_pairs(payload, document)
    if (state.get("xliff") or {}).get("dialect") == "sdlxliff" and (
        manifest.get("dialect") != "sdlxliff" or not _sdl.document_declares_sdl_xmlns(document)
    ):
        raise ValueError("sdlxliff 仅支持原字节导出，不支持译文写回。")
    if (state.get("xliff") or {}).get("dialect") == "mqxliff" and (
        manifest.get("dialect") != "mqxliff" or not _mq.document_declares_mq_xmlns(document)
    ):
        raise ValueError("mqxliff 仅支持原字节导出，不支持译文写回。")
    if not isinstance(pairs, list) or len(pairs) != len(expected_pairs):
        raise ValueError("段落数量已变，无法安全映射 XLIFF 单元。")
    file_keys = _doc_file_keys(document)
    changed_doc_ids: List[str] = []
    for pair, original in zip(pairs, expected_pairs):
        if (
            not isinstance(pair, dict)
            or pair.get("xliff_instance_id") != original.get("xliff_instance_id")
            or pair.get("source") != original.get("source")
        ):
            raise ValueError("段落身份、源文或锁定信息已变，无法安全导出。")
        if original.get("readonly") and pair.get("target") != original.get("target"):
            raise ValueError(
                f"锁定段 {original['xliff_instance_id']} 的译文已变，不能写回。"
            )
        if str(pair.get("target") or "") != str(original.get("target") or ""):
            doc_unit = _matching_doc_unit(
                document, original.get("external_segment") or {}, file_keys,
            )
            if doc_unit is not None:
                changed_doc_ids.append(doc_unit.external_id)
    _refuse_unmapped_stale_status(
        document,
        changed_doc_ids,
        allow_mapped=manifest.get("dialect") not in {"sdlxliff", "mqxliff"},
        allow_mq_status=manifest.get("dialect") == "mqxliff",
    )
    try:
        output_bytes, report = _rt.write_roundtrip_xliff(payload, state)
    except _rt.XliffRoundtripError as exc:
        raise ValueError(str(exc)) from exc
    verification = _rt.verify_roundtrip_xliff(payload, output_bytes, report=report)
    if not verification["ok"]:
        raise ValueError(
            f"XLIFF 导出保全校验失败：{verification['unexpected'][:1]}"
        )
    return output_bytes, int(report.get("modified_units") or 0), report, verification


def export_xliff_task(
    job_id: str,
    destination: str | os.PathLike[str],
    *,
    write_targets: bool = False,
) -> Dict[str, Any]:
    """Atomically export original bytes or verified XLIFF target changes."""
    import core as _c

    job_id = str(job_id or "")
    if not job_id or Path(job_id).name != job_id or job_id in {".", ".."}:
        raise ValueError("任务标识无效。")
    output = Path(destination).expanduser()
    resolved = output.resolve()
    root = _c.OUTPUT_DIR.resolve()
    if resolved == root or root in resolved.parents:
        raise ValueError("不能导出到 Folith 内部任务目录。")
    # A hard link to an internal source must not become an overwrite path.
    if output.exists():
        for item in _c.OUTPUT_DIR.iterdir() if _c.OUTPUT_DIR.is_dir() else ():
            original = item / "source.bin"
            if original.is_file() and os.path.samefile(output, original):
                raise ValueError("导出目标指向内部原始文件。")
    verification: Optional[Dict[str, Any]] = None
    roundtrip_report: Optional[Dict[str, Any]] = None
    with _c.job_state_mutation_lock(job_id):
        state = _c.load_job_state(job_id)
        if state is None:
            raise ValueError(f"找不到任务 {job_id}")
        meta = state.get("xliff")
        if not isinstance(meta, dict) or meta.get("version") != 1:
            raise ValueError("任务不是可导出的 XLIFF 任务。")
        payload = _c.load_source(job_id)
        if payload is None or hashlib.sha256(payload).hexdigest() != meta.get("source_sha256"):
            raise ValueError("任务内原始 XLIFF 文件缺失或已损坏。")
        dialect, document, _, _, original_pairs = _c._xliff_parse_projection(
            state.get("filename", ""), payload)
        if dialect != meta.get("dialect"):
            raise ValueError("任务方言与原始文件不一致。")
        changed = 0
        result = payload
        if write_targets:
            if dialect == "sdlxliff":
                if not meta.get("roundtrip") or not _sdl.document_declares_sdl_xmlns(document):
                    raise ValueError(f"{dialect} 仅支持原字节导出，不支持译文写回。")
                result, changed, roundtrip_report, verification = _export_roundtrip(
                    payload, document, state,
                )
            elif dialect == "mqxliff":
                if not meta.get("roundtrip") or not _mq.document_declares_mq_xmlns(document):
                    raise ValueError(f"{dialect} 仅支持原字节导出，不支持译文写回。")
                result, changed, roundtrip_report, verification = _export_roundtrip(
                    payload, document, state,
                )
            elif dialect != "xliff12":
                raise ValueError(f"{dialect} 仅支持原字节导出，不支持译文写回。")
            elif meta.get("roundtrip"):
                result, changed, roundtrip_report, verification = _export_roundtrip(
                    payload, document, state,
                )
            else:
                pairs = state.get("pairs")
                if not isinstance(pairs, list) or len(pairs) != len(original_pairs):
                    raise ValueError("段落数量已变，无法安全映射 XLIFF 单元。")
                for pair, original in zip(pairs, original_pairs):
                    if (
                        not isinstance(pair, dict)
                        or pair.get("external_segment") != original.get("external_segment")
                        or pair.get("source") != original.get("source")
                    ):
                        raise ValueError("段落身份、源文或锁定信息已变，无法安全导出。")
                    if original.get("readonly") and pair.get("target") != original.get("target"):
                        raise ValueError(
                            f"锁定段 {original['external_segment']['external_id']} 的译文已变，不能写回。"
                        )
                plan = interop.plan_export(document, pairs)
                plan.raise_for_refusals()
                _c._xliff_refuse_stale_status(document, plan.changed_ids)
                result = interop.apply_plan(document, plan)
                kernel_check = interop.verify_export(document, result)
                if not kernel_check["ok"]:
                    raise ValueError(
                        f"XLIFF 导出保全校验失败：{kernel_check['first_difference'] or kernel_check['unexplained']}"
                    )
                verification = _rt.verify_roundtrip_xliff(payload, result)
                if not verification["ok"]:
                    raise ValueError(
                        f"XLIFF 导出保全校验失败：{verification['unexpected'][:1]}"
                    )
                changed = len(plan.changed_ids)
    # A same-directory temporary file plus replace leaves an existing destination
    # untouched if planning, writing or replacement fails.
    fd, temporary = tempfile.mkstemp(prefix=".folith-xliff-", suffix=".tmp", dir=output.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(result)
            stream.flush()
            os.fsync(stream.fileno())
        _c._atomic_file.replace_file(Path(temporary), output)
    finally:
        Path(temporary).unlink(missing_ok=True)
    response: Dict[str, Any] = {
        "path": str(output),
        "dialect": dialect,
        "changed_count": changed,
    }
    if verification is not None:
        response["verification"] = verification
    if roundtrip_report is not None:
        response["report"] = roundtrip_report
    return response
