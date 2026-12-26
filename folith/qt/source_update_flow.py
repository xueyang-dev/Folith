"""Source-update alignment flow, kept out of the growing Qt adapter facade.

:func:`prepare_source_update` reads a new revision and produces the plan the
window previews; every state read and write still goes through the adapter and
``core``.  Living in its own module keeps ``folith/qt/adapter.py`` within the
line-budget ratchet without changing behaviour.
"""
from __future__ import annotations


def prepare_source_update(job_id: str, path: str) -> dict:
    """Read and align a new revision without changing the task."""
    import hashlib
    from pathlib import Path
    from folith.source_update import create_source_update_plan

    import core
    from .adapter import AdapterError, load_state

    state = load_state(job_id)
    from folith.tabular.pipeline import is_tabular_state
    if is_tabular_state(state):
        raise AdapterError("表格/键值任务不支持原文更新。")
    if core.load_translation_drafts(job_id):
        raise AdapterError("任务有未提交的草稿，请先保存或放弃所有草稿。")
    if not state.get("p2_done") or not state.get("pairs"):
        raise AdapterError("请先完成当前任务的翻译，再更新源文。")
    new_path = Path(path)
    old_suffix = Path(str(state.get("filename") or "")).suffix.lower()
    if old_suffix not in {".txt", ".md", ".docx", ".epub", ".pdf"} or new_path.suffix.lower() != old_suffix:
        raise AdapterError("请选择与当前任务相同格式的 TXT、Markdown、DOCX、EPUB 或 PDF 文件。")
    data = new_path.read_bytes()
    previous_source = core.load_source(job_id)
    if not previous_source:
        raise AdapterError("当前任务缺少源文件，无法创建安全快照。")
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(new_path.name, data)
    if report.get("status") == "failed" or not paragraphs:
        raise AdapterError(str(report.get("error") or "新源文件没有可翻译内容。"))
    segments, segmentation = core.segment_source_paragraphs(paragraphs, state=state)
    anchors = []
    non_body_units = {"total": 0, "by_kind": {}}
    if old_suffix == ".docx":
        from folith.docx_roundtrip import extract_roundtrip_units
        units, _ = extract_roundtrip_units(data)
        body_units = [
            unit for unit in units
            if str((unit.source_anchor or {}).get("part") or "") == "word/document.xml"
            and str((unit.source_anchor or {}).get("kind") or "") == "paragraph"
        ]
        if [unit.source_plain.strip() for unit in body_units] != [
                str(segment or "").strip() for segment in segments]:
            raise AdapterError(
                "此 DOCX 的正文段落与任务分段无法对齐。源稿更新目前只支持按段切分的 DOCX；"
                "请重新导入并按段切分后再更新。")
        anchors = [unit.source_anchor for unit in body_units]
        by_kind: dict[str, int] = {}
        for unit in units:
            if unit in body_units:
                continue
            kind = str((unit.source_anchor or {}).get("kind") or "other")
            by_kind[kind] = by_kind.get(kind, 0) + 1
        non_body_units = {"total": sum(by_kind.values()), "by_kind": by_kind}
    try:
        plan = create_source_update_plan(
            state, segments, anchors_v2=anchors or None, job_id=job_id)
    except ValueError as exc:
        raise AdapterError(str(exc)) from exc
    return {"job_id": job_id, "filename": new_path.name, "bytes": data, "plan": plan,
            "context": {"sha256": hashlib.sha256(data).hexdigest(),
                        "previous_sha256": hashlib.sha256(previous_source).hexdigest(),
                        "paragraphs": list(paragraphs), "segments": list(segments),
                        "segmentation": segmentation, "report": report, "anchors": anchors,
                        "non_body_units": non_body_units}}
