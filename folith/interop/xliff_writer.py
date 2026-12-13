"""Generate XLIFF 1.2 from any task (issue #527).

Pure output: this module never rewrites job state or Folith's own files.  It
serialises through ElementTree, so text is always escaped, and it validates
everything XLIFF 1.2's schema constrains (datatype values, language tags, unit
ids, XML 1.0 characters) before returning, so a generated file either is a
standards-compliant XLIFF 1.2 document or the caller gets a ``ValueError`` that
names the offending segment in 1-based terms.

State mapping (documented table, see ``STATE_*``):

============================  ==========================  ==============================
task state                    ``<target state>``          extra
============================  ==========================  ==============================
open finding on the segment   ``needs-review-translation``
explicit sign-off + target    ``signed-off``              ``<trans-unit approved="yes">``
non-empty target              ``translated``
empty target                  ``new``
excluded from translation     ``new``                     ``translate="no"`` + ``<note>``
============================  ==========================  ==============================

Locked segments and segments with inline tags cannot be re-expressed faithfully
by this writer (locks and tag definitions live in the source bilingual file, not
in the task state), so they are refused with a specific reason instead of being
exported with the lock/tag structure silently dropped -- that is the failure
mode CX-16 found.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Mapping
from xml.etree import ElementTree as ET

from folith import segment_locks as _segment_locks
from folith.interop import tu_contract
from folith.textual import language_tag

NS = "urn:oasis:names:tc:xliff:document:1.2"
ET.register_namespace("", NS)

STATE_NEW = "new"
STATE_TRANSLATED = "translated"
STATE_SIGNED_OFF = "signed-off"
STATE_NEEDS_REVIEW = "needs-review-translation"

#: File extension -> XLIFF 1.2 ``datatype``.  Values must be either one of the
#: schema's enumerated NMTOKENs or an ``x-`` extension (``XTend``); ``docx`` on
#: its own is not a valid value and both official XSDs reject it.
_DATATYPE_BY_EXT = {
    "docx": "x-docx", "doc": "x-doc", "docm": "x-docm", "odt": "x-odt",
    "pdf": "x-pdf", "epub": "x-epub", "mobi": "x-mobi", "azw3": "x-azw3",
    "txt": "plaintext", "text": "plaintext", "md": "plaintext",
    "markdown": "plaintext", "rst": "plaintext", "srt": "x-srt",
    "html": "html", "htm": "html", "xhtml": "xhtml",
    "xml": "xml", "sgml": "sgml", "rtf": "rtf", "csv": "csv", "po": "po",
    "svg": "svg", "json": "x-json", "yaml": "x-yaml", "yml": "x-yaml",
    "tex": "x-tex", "dita": "x-dita", "idml": "x-idml", "indd": "x-indd",
}

#: Datatype values that are already enumerated by XLIFF 1.2's own schema; they
#: are emitted verbatim, never prefixed with ``x-``.
_VALID_DATATYPES = frozenset({
    "plaintext", "html", "xhtml", "xml", "sgml", "rtf", "csv", "po", "svg",
    "mif", "mimetype", "database", "document", "sourcefile", "resx", "ini",
    "messagefile", "msglib", "layout", "parameters", "warning",
})

#: Characters that are legal in an XML 1.0 ``Name`` (we only ever emit ASCII
#: ``id``s, so restricting to this set is enough to keep the document parseable).
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
#: XML ``Name`` cannot start with a digit, '.', or '-'.
_ID_BAD_START = re.compile(r"^[^A-Za-z_]")
_ID_MAX = 120


def _language(value: Any) -> str:
    """BCP-47 tag for a language, or ``und`` when the value is not a language.

    ``folith.textual.language_tag`` already normalises the product's display
    names (``日本語`` / ``简体中文`` / ``English``) and known aliases; XLIFF's
    ``target-language`` is ``xs:language``, which rejects display names.
    """
    tag = language_tag(str(value or ""))
    return tag if tag and tag != "und" else "und"


def _datatype(value: Any, original: str) -> str:
    raw = str(value or "").strip().lower().lstrip(".")
    if not raw:
        raw = Path(original).suffix.lower().lstrip(".")
    mapped = _DATATYPE_BY_EXT.get(raw)
    if mapped:
        return mapped
    if raw in _VALID_DATATYPES:
        return raw
    if raw and re.fullmatch(r"[a-z][a-z0-9_-]{0,15}", raw):
        return f"x-{raw}"
    return "plaintext"


def _safe_id(raw: Any, fallback: str) -> str:
    text = _ID_UNSAFE.sub("_", str(raw or "").strip())[:_ID_MAX]
    if not text or _ID_BAD_START.match(text):
        text = f"seg-{text}" if text else fallback
    return text


def segment_uid(pair: Mapping[str, Any], index: int) -> str:
    """Unique id base: persistent uid first, then a deterministic fallback."""
    for key in ("uid", "segment_uid", "external_id", "id"):
        value = pair.get(key)
        if value:
            return _safe_id(f"seg-{value}", f"seg-{index:06d}")
    return f"seg-{index:06d}"


def segment_state(pair: Mapping[str, Any], open_findings: Iterable[int] = (),
                  index: int | None = None) -> str:
    at = index if index is not None else pair.get("index")
    if at is not None and at in set(open_findings):
        return STATE_NEEDS_REVIEW
    # Only an explicit human-confirmed/reviewed decision counts as sign-off;
    # a bare human edit is still "translated".
    if (pair.get("human_accepted") or pair.get("accepted_by_human")
            or pair.get("review_status") == "approved") and \
            str(pair.get("target") or "").strip():
        return STATE_SIGNED_OFF
    if str(pair.get("target") or "").strip():
        return STATE_TRANSLATED
    return STATE_NEW


def _check_xml10(text: str) -> None:
    for char in text:
        code = ord(char)
        if code in (0x9, 0xA, 0xD):
            continue
        if 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or \
                0x10000 <= code <= 0x10FFFF:
            continue
        raise ValueError(f"字符 U+{code:04X} 无法在 XML 1.0 中表示")


def _locked(pair: Mapping[str, Any]) -> tuple[bool, str]:
    """Detect the real storage shape of a locked segment (CX-16 blocker 2)."""
    external = pair.get("external_segment")
    external = external if isinstance(external, Mapping) else {}
    locked = bool(pair.get("locked") or external.get("locked"))
    attribute = str(external.get("locked_attribute") or "")
    return locked, attribute


def _inline_tags(pair: Mapping[str, Any]) -> list[str]:
    """Tag ids referenced by an inline segment, real storage shape included."""
    tags: set[str] = set()
    for key in ("inline_tags", "placeholders", "tags"):
        values = pair.get(key)
        if isinstance(values, Mapping):
            values = list(values.values())
        if not isinstance(values, (list, tuple)):
            continue
        for item in values:
            if isinstance(item, Mapping):
                tag = item.get("id") or item.get("tag_id") or item.get("tagId")
                if tag is not None:
                    tags.add(str(tag))
            elif item not in (None, ""):
                tags.add(str(item))
    for side in ("source", "target"):
        for tag in tu_contract.placeholder_ids(str(pair.get(side) or "")):
            tags.add(str(tag))
    return sorted(tags)


def _excluded_units(job: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    records = job.get("excluded_segments")
    if not isinstance(records, (list, tuple)):
        return []
    return [record for record in records
            if isinstance(record, Mapping) and str(record.get("source") or "").strip()]


def _exclusion_anchor(units: list[tuple[str, Mapping[str, Any], int, bool]],
                      record: Mapping[str, Any]) -> int:
    """Insert an excluded record where the task's own anchors put it.

    The anchors are resolved against the **current** unit list, not against the
    original ``pairs``: inserting the first excluded record shifts every later
    index by one, which used to place the second excluded segment before its
    predecessor (CX-79 blocker 2).
    """
    def source_of(index: int) -> str:
        return str(units[index][1].get("source") or "")

    before = str(record.get("before_source") or "")
    after = str(record.get("after_source") or "")
    if before:
        for index in range(len(units) - 1, -1, -1):
            if source_of(index) == before:
                return index + 1
    if after:
        for index in range(len(units)):
            if source_of(index) == after:
                return index
    position = record.get("index")
    if isinstance(position, int) and not isinstance(position, bool):
        return max(0, min(int(position), len(units)))
    return len(units)


def build_xliff(job: Mapping[str, Any], *, open_findings: Iterable[int] = ()) -> str:
    """Return a complete, schema-valid XLIFF 1.2 document for *job*."""
    pairs = list(job.get("pairs") or [])
    findings = set(open_findings)
    original = str(job.get("filename") or job.get("source_filename")
                   or job.get("name") or "")
    if not original:
        source_path = str(job.get("source_path") or "")
        original = Path(source_path).name if source_path else ""
    if not original:
        raise ValueError("任务缺少源文件名，无法生成 XLIFF original")
    _check_xml10(original)
    source_language = _language(job.get("source_lang") or job.get("source_language"))
    target_language = _language(job.get("target_lang"))
    datatype = _datatype(job.get("source_type"), original)

    root = ET.Element(f"{{{NS}}}xliff", {"version": "1.2"})
    file_el = ET.SubElement(root, f"{{{NS}}}file", {
        "original": original,
        "source-language": source_language,
        "target-language": target_language,
        "datatype": datatype,
    })
    body = ET.SubElement(file_el, f"{{{NS}}}body")

    # 1) The translated/kept segments, in task order.
    rows: list[tuple[str, Mapping[str, Any], int]] = []
    seen: set[str] = set()
    counters: dict[str, int] = {}
    problems: list[str] = []
    for index, pair in enumerate(pairs):
        if not isinstance(pair, Mapping):
            continue
        locked, locked_attribute = _locked(pair)
        locked = locked or _segment_locks.imported_locked(pair)
        unlocked_original = _segment_locks.writable_after_unlock(pair)
        if locked and not unlocked_original:
            hint = f"（{locked_attribute}）" if locked_attribute else ""
            problems.append(
                f"段 {index + 1} 在原始双语文件中被锁定{hint}：生成 XLIFF 无法保留"
                "锁定语义，请先解除锁定，或使用原始 XLIFF 的「按原文件导出」")
        tag_ids = _inline_tags(pair)
        if tag_ids:
            problems.append(
                f"段 {index + 1} 含内联标签（{', '.join(tag_ids)}）：标签定义只存在于"
                "原始双语文件里，生成 XLIFF 会把它们丢掉，请使用原始 XLIFF 的"
                "「按原文件导出」")
        if problems:
            continue
        uid = segment_uid(pair, index)
        base = uid
        suffix = counters.get(base, 0)
        while uid in seen:
            suffix += 1
            uid = _safe_id(f"{base}-{suffix}", f"seg-{index:06d}-{suffix}")
        counters[base] = suffix
        seen.add(uid)
        rows.append((uid, pair, index))

    if problems:
        raise ValueError("无法生成 XLIFF 1.2：" + "；".join(problems))

    units: list[tuple[str, Mapping[str, Any] | None, int, bool]] = [
        (uid, pair, index, True) for uid, pair, index in rows]
    for record in _excluded_units(job):
        anchor = _exclusion_anchor(units, record)
        uid_base = _safe_id(f"seg-{record.get('excluded_id') or 'excluded'}",
                            "seg-excluded")
        uid = uid_base
        suffix = 1
        while uid in seen:
            suffix += 1
            uid = _safe_id(f"{uid_base}-{suffix}", f"seg-excluded-{suffix}")
        seen.add(uid)
        units.insert(anchor, (uid, record, int(record.get("index") or 0), False))

    for uid, item, index, included in units:
        assert isinstance(item, Mapping)
        pair_excluded = included and bool(
            item.get("excluded") or item.get("translate") is False)
        if pair_excluded:
            included = False
        attrs = {"id": uid}
        locked = _segment_locks.imported_locked(item)
        unlocked_original = _segment_locks.writable_after_unlock(item)
        if not included or (locked and unlocked_original):
            # An explicitly unlocked imported lock keeps its lock semantics in the
            # generated file as XLIFF 1.2's own translate="no".
            attrs["translate"] = "no"
        unit = ET.SubElement(body, f"{{{NS}}}trans-unit", attrs)
        source_text = str(item.get("source") or "")
        target_text = str(item.get("target") or "")
        _check_xml10(source_text)
        _check_xml10(target_text)
        ET.SubElement(unit, f"{{{NS}}}source").text = source_text
        target_el = ET.SubElement(unit, f"{{{NS}}}target")
        target_el.text = target_text
        if not included:
            target_el.set("state", STATE_NEW)
            reason = str(item.get("reason") or "").strip()
            note = f"excluded: {reason}" if reason else "excluded: not translated"
            _check_xml10(note)
            ET.SubElement(unit, f"{{{NS}}}note").text = note
            continue
        state = segment_state(item, findings, index)
        target_el.set("state", state)
        # XLIFF 1.2 puts the approval on the trans-unit; the strict schema
        # rejects approved= on target (CX-16 blocker 1).
        if state == STATE_SIGNED_OFF:
            unit.set("approved", "yes")
    return ET.tostring(root, encoding="unicode", xml_declaration=False) \
        .replace("<xliff", '<?xml version="1.0" encoding="UTF-8"?>\n<xliff', 1)


def export_task(job_id: str, destination: str, *, output_dir: Any = None) -> dict:
    """Write a generated XLIFF 1.2 file for *task* to *destination*.

    Path safety mirrors ``core.export_xliff_task``: never inside the task data
    directory and never a hard link to an internal source, so a generated export
    cannot overwrite Folith's own files.
    """
    import os
    import tempfile
    import core
    from folith.storage.atomic_file import replace_file

    job_id = str(job_id or "")
    if not job_id or Path(job_id).name != job_id or job_id in {".", ".."}:
        raise ValueError("任务标识无效。")
    output = Path(destination).expanduser()
    if not str(output):
        raise ValueError("导出目标为空。")
    root = Path(output_dir if output_dir is not None else core.OUTPUT_DIR).resolve()
    resolved = output.resolve()
    if resolved == root or root in resolved.parents:
        raise ValueError("不能导出到 Folith 内部任务目录。")
    if output.exists():
        for item in (root.iterdir() if root.is_dir() else ()):
            original = item / "source.bin"
            if original.is_file() and os.path.samefile(output, original):
                raise ValueError("导出目标指向内部原始文件。")
    state = core.load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    if not state.get("pairs"):
        raise ValueError("任务还没有段落，无法导出 XLIFF 1.2。")
    # Unresolved review findings must survive into the exported file as
    # ``needs-review-translation`` instead of looking translated (CX-79).
    from folith import delivery as _delivery

    open_findings = sorted({
        int(finding["segment_id"]) for finding in _delivery.unresolved_findings(state)
        if isinstance(finding.get("segment_id"), int)
        and not isinstance(finding.get("segment_id"), bool)})
    xml = build_xliff(state, open_findings=open_findings)
    payload = xml.encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp",
                                         dir=str(output.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(Path(temporary), output)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return {"path": str(output), "bytes": len(payload),
            "units": len(state.get("pairs") or [])
            + len(state.get("excluded_segments") or []),
            "modified_locked_count": _segment_locks.modified_original_locked_count(
                state.get("pairs") or [])}
