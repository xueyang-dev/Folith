"""Asset import previews and atomic apply for glossary, TM and style (#1062).

Previewing must not write a single byte: no project record, TM file, import
report, backup or temporary file inside the data directory.  The preview and
apply functions reuse the same parsers/decisions (``parse_termbase*``, the
extracted ``classify_tmx_unit``, ``plan_term_merge``,
``language_compatibility`` and ``project_style.import_file``) so the preview
and the real import cannot drift into two rule sets.

Applying is transactional: glossary entries are classified and saved once
inside the project mutation lock (all-or-nothing, preserving forbidden/alias
fields and never auto-locking missing statuses); TMX entries are re-compared
and appended inside a project transaction lock with duplicate re-imports
succeeding as ``added 0``; style imports keep existing content unless the
caller explicitly asks to replace it, in which case the old guide is backed up
before the atomic save.

Every preview returns the same classification vocabulary:

* ``added``      -- valid entries that would be written;
* ``conflicts``  -- entries that collide with existing locked content and must
                    not be overwritten;
* ``skipped``    -- valid entries already present (same target), duplicates or
                    intentionally ignored content;
* ``rejected``   -- malformed/ineligible units or lines, with source location.

Each list item carries its source position only in the ``location`` object
(``path`` + 1-based ``line`` and, for tabular formats, ``row``).  ``ok`` means
the file could be parsed; ``has_issues`` is true when there are conflicts or
rejected entries.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence
from xml.etree.ElementTree import TreeBuilder as _TreeBuilder

from folith import models as _models
from folith import project as _project
from folith import project_style as _style
from folith.engine import glossary_checks as _glossary
from folith.engine import migration_report as _migration

MAX_TERMBASE_BYTES = 20 * 1024 * 1024
MAX_STYLE_BYTES = 20 * 1024 * 1024
ASSET_KINDS = {
    ".xlsx": "glossary", ".csv": "glossary", ".tbx": "glossary",
    ".tmx": "tm",
    ".md": "style", ".markdown": "style", ".txt": "style", ".docx": "style",
}


def _core():
    import core
    return core


def _text(value: Any) -> str:
    return str(value or "").strip()


def _location(path: Path, line: int = 1, *, row: int | None = None,
              column: int | None = None, extra: Mapping[str, Any] | None = None) -> dict:
    loc = {
        "path": str(path),
        "name": path.name,
        "line": max(1, int(line or 1)),
        "row": int(row if row is not None else max(1, int(line or 1))),
    }
    if column is not None:
        loc["column"] = int(column)
    if extra:
        loc.update(extra)
    return loc


def _detail(kind: str, *, path: Path, line: int = 1, row: int | None = None,
            column: int | None = None, reason: str = "", message: str = "",
            **extra: Any) -> dict:
    loc = _location(path, line, row=row, column=column)
    payload = {
        "kind": kind,
        "reason": str(reason or kind),
        "message": str(message or ""),
        "location": loc,
    }
    payload.update(extra)
    return payload


def _base_result(path: Path, data: bytes, kind: str, fmt: str, *,
                 project_id: str | None, target_lang: str) -> dict:
    return {
        "ok": True,
        "kind": kind,
        "asset": kind,
        "format": fmt,
        "path": str(path),
        "name": path.name,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "project_id": str(project_id or ""),
        "target_lang": str(target_lang or "").strip(),
        "warnings": [],
        "error": "",
    }


def _finish(result: dict, *, added: Sequence[dict], conflicts: Sequence[dict],
            skipped: Sequence[dict], rejected: Sequence[dict],
            warnings: Sequence[Any] = (), ok: bool = True) -> dict:
    # Preserve the stable four-bucket shape and guarantee total == sum(bins).
    total = len(added) + len(conflicts) + len(skipped) + len(rejected)
    counts = {
        "total": total,
        "added": len(added),
        "conflicts": len(conflicts),
        "skipped": len(skipped),
        "rejected": len(rejected),
    }
    issues = [*conflicts, *rejected]
    result.update({
        "ok": bool(ok),
        "has_issues": bool(issues),
        "counts": counts,
        "added": counts["added"],
        "conflicts": counts["conflicts"],
        "skipped": counts["skipped"],
        "rejected": counts["rejected"],
        "added_entries": list(added),
        "conflict_details": list(conflicts),
        "skipped_details": list(skipped),
        "rejected_details": list(rejected),
        "issues": issues,
        "warnings": list(warnings),
    })
    return result


_ALIAS_HEADERS = {
    "sourcealiases", "sourcealias", "alias", "aliases", "别名", "同义词", "同义名",
}
_DOMAIN_HEADERS = {"domain", "领域", "专业领域", "术语领域"}
_FORBIDDEN_HEADERS = {"forbidden", "禁用译名", "禁用词", "禁止译名", "禁用"}


def _norm_header_key(value: Any) -> str:
    return re.sub(r"[\s_\-]+", "", str(value or "").strip().casefold())


def _split_alias_values(value: Any) -> list[str]:
    # Aliases may legitimately contain commas, slashes or pipes (e.g.
    # "TCP/IP", "Smith, John"); only semicolons and newlines separate them.
    return [part.strip() for part in re.split(r"[;；\r\n]+", str(value or ""))
            if part.strip()]


def _split_forbidden_values(value: Any) -> list[str]:
    # Match parse_termbase's existing Forbidden column separators.
    return [part.strip() for part in re.split(r"[;；,，]", str(value or ""))
            if part.strip()]


def _enrich_glossary_entry(entry: dict, values: Mapping[str, Any] | None, *,
                           aliases: Sequence[Any] = ()) -> dict:
    """Preserve aliases/domain/extra forbidden columns the parser drops."""
    raw_values = {_norm_header_key(key): value
                  for key, value in (values or {}).items()
                  if str(key or "").strip()}
    aliases_found: list[str] = [
        alias for alias in (str(item or "").strip() for item in aliases)
        if alias
    ]
    for column, value in raw_values.items():
        if column in _ALIAS_HEADERS:
            aliases_found.extend(_split_alias_values(value))
    source = str(entry.get("source") or "").strip()
    aliases_clean = [item for item in dict.fromkeys(aliases_found)
                     if item != source]
    if aliases_clean:
        entry["source_aliases"] = aliases_clean
    for column, value in raw_values.items():
        if column in _DOMAIN_HEADERS and str(value or "").strip():
            entry["domain"] = str(value).strip()
            break
    extra_forbidden: list[str] = []
    for column, value in raw_values.items():
        if column in _FORBIDDEN_HEADERS:
            extra_forbidden.extend(_split_forbidden_values(value))
    if extra_forbidden:
        existing = [str(item) for item in entry.get("forbidden") or []]
        entry["forbidden"] = list(dict.fromkeys([*existing, *extra_forbidden]))
    return entry


def _read_bounded(file: Path, *, limit: int) -> bytes:
    # Check the size before deciding to read the file into memory.
    size = file.stat().st_size
    if size > limit:
        raise ValueError(
            f"{file.name} 超过 {limit // (1024 * 1024)} MB。")
    data = file.read_bytes()
    if len(data) > limit:
        raise ValueError(
            f"{file.name} 超过 {limit // (1024 * 1024)} MB。")
    return data


# --------------------------------------------------------------- locations / XLSX/CSV

def _csv_rows(data: bytes) -> tuple[list[str], list[dict]]:
    text = data.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text, newline=""))
    header: list[str] = []
    rows: list[dict] = []
    previous_line = 0
    for cells in reader:
        start_line = previous_line + 1
        previous_line = reader.line_num
        if not any(str(cell or "").strip() for cell in cells):
            continue
        if not header:
            header = [str(cell).strip() for cell in cells]
            continue
        padded = list(cells) + [""] * max(0, len(header) - len(cells))
        rows.append({
            "line": start_line,
            "row": start_line,
            "values": {header[i]: padded[i] if i < len(padded) else ""
                       for i in range(len(header))},
        })
    return header, rows


def _xlsx_rows(data: bytes) -> tuple[list[str], list[dict]]:
    import pandas as pd  # noqa: PLC0415 - lazy like the engine parser

    df = pd.read_excel(io.BytesIO(data), header=None)
    if df.empty:
        return [], []
    header = [str(value).strip()
              for value in list(df.iloc[0].tolist())]
    renamed = _glossary._normalize_termbase_columns(pd.DataFrame(columns=header))
    header = [str(column) for column in renamed.columns]
    rows: list[dict] = []
    for index in range(1, len(df.index)):
        values = list(df.iloc[index].tolist())
        if all(pd.isna(value) or str(value).strip() == "" for value in values):
            continue
        row_number = index + 1  # Excel 1-based row: header is row 1
        rows.append({
            "line": row_number,
            "row": row_number,
            "values": {
                header[i]: ("" if i >= len(values) or pd.isna(values[i])
                            else str(values[i]))
                for i in range(len(header))
            },
        })
    return header, rows


def _termbase_raw_rows(fmt: str, data: bytes) -> tuple[list[str], list[dict]]:
    if fmt == "csv":
        return _csv_rows(data)
    if fmt == "xlsx":
        return _xlsx_rows(data)
    return [], []


class _LineTrackingTreeBuilder(_TreeBuilder):
    """Build the tree through defusedxml while recording start-tag lines."""

    def __init__(self, local_name: str) -> None:
        super().__init__()
        self._wanted = str(local_name)
        self._parser = None
        self.lines: list[int] = []

    def start(self, tag: str, attrs: Mapping[str, str]):
        local = str(tag).rsplit("}", 1)[-1].rsplit(":", 1)[-1]
        if local == self._wanted and self._parser is not None:
            parser = getattr(self._parser, "parser", None) \
                or getattr(self._parser, "_parser", None)
            line = int(getattr(parser, "CurrentLineNumber", 0) or 0)
            self.lines.append(max(1, line))
        return super().start(tag, attrs)


def _parse_xml_with_lines(data: bytes, local_name: str):
    """Parse XML with defusedxml and return (root, matching start-tag lines)."""
    from defusedxml.ElementTree import DefusedXMLParser  # noqa: PLC0415

    builder = _LineTrackingTreeBuilder(local_name)
    parser = DefusedXMLParser(
        target=builder, forbid_dtd=False,
        forbid_entities=True, forbid_external=True)
    builder._parser = parser
    parser.feed(data)
    root = parser.close()
    return root, list(builder.lines)


def _tbx_source_aliases(term_entry: Any, source_lang: str,
                        source: str) -> list[str]:
    terms: list[str] = []
    for node in term_entry.iter():
        if _glossary._local_name(node.tag) != "langSet":
            continue
        declared = str(_glossary._xml_lang(node) or "").strip()
        if declared and declared != str(source_lang or "").strip():
            continue
        for child in node.iter():
            if _glossary._local_name(child.tag) == "term":
                text = "".join(child.itertext()).strip()
                if text:
                    terms.append(text)
        if terms:
            break
    return [text for text in dict.fromkeys(terms) if text != source]


def _tbx_entries_with_locations(data: bytes, expected: str) -> dict:
    root, lines = _parse_xml_with_lines(data, "termEntry")
    accepted: list[int] = []
    aliases: list[list[str]] = []
    metadata: list[dict] = []
    rejected: list[dict] = []
    ordinal = 0
    for term_entry in root.iter():
        if _glossary._local_name(term_entry.tag) != "termEntry":
            continue
        line = lines[ordinal] if ordinal < len(lines) else 1
        ordinal += 1
        pairs, unlabelled, _used = _glossary._tbx_language_pairs(term_entry)
        source = pairs[0][1] if pairs else ""
        target = pairs[1][1] if len(pairs) > 1 else ""
        if len(pairs) < 2:
            reason = "language_unknown" if unlabelled else "missing_pair"
            rejected.append({
                "line": line, "source": source, "target": target,
                "reason": reason,
            })
            continue
        declared_target = _text(pairs[1][0])
        if expected and declared_target:
            verdict = _migration.language_compatibility(declared_target, expected)
            if verdict == "different":
                rejected.append({
                    "line": line, "source": source, "target": target,
                    "declared_target": declared_target,
                    "reason": "language_mismatch",
                })
                continue
        accepted.append(line)
        aliases.append(_tbx_source_aliases(term_entry, pairs[0][0], source))
        metadata.append(_tbx_entry_metadata(term_entry))
    return {"accepted": accepted, "aliases": aliases,
            "metadata": metadata, "rejected": rejected}


def _tbx_entry_metadata(term_entry: Any) -> dict:
    """Read fields the C3 preview normally drops from TBX (for round-trips)."""
    extras: dict = {}
    forbidden: list[str] = []
    for node in term_entry.iter():
        name = _glossary._local_name(node.tag)
        if name == "termGrp":
            terms = [
                "".join(child.itertext()).strip()
                for child in node.iter()
                if _glossary._local_name(child.tag) == "term"
                and "".join(child.itertext()).strip()
            ]
            status = ""
            for child in node.iter():
                if _glossary._local_name(child.tag) != "termNote":
                    continue
                if str(child.get("type") or "").strip().casefold() == "termstatus":
                    status = "".join(child.itertext()).strip().casefold()
            if status in {"prohibited", "forbidden"}:
                forbidden.extend(terms)
        elif name == "termNote":
            note_type = str(node.get("type") or "").strip().casefold()
            value = "".join(node.itertext()).strip()
            if not value:
                continue
            if note_type == "folith:behavior":
                lowered = value.casefold()
                if lowered in _models.BEHAVIORS:
                    extras["behavior"] = lowered
            elif note_type == "termstatus":
                raw = value.casefold()
                if raw in _models.STATUSES:
                    extras["status"] = raw
                elif raw in {"approved", "confirmed", "已锁定", "已批准"}:
                    extras["status"] = "locked"
                elif raw in {"unapproved", "pending", "待确认", "未批准"}:
                    extras["status"] = "provisional"
        elif name == "descrip":
            kind = str(node.get("type") or "").strip()
            value = "".join(node.itertext()).strip()
            if not value:
                continue
            if kind == "subjectField":
                extras["domain"] = value
            elif kind == "folith:scope":
                extras["scope"] = value
            elif kind == "definition":
                extras["note"] = value
    if forbidden:
        extras["forbidden"] = list(dict.fromkeys(forbidden))
    return extras


def _parse_error_line(exc: Exception) -> int:
    position = getattr(exc, "position", None)
    if isinstance(position, (tuple, list)) and position:
        try:
            return int(position[0])
        except (TypeError, ValueError):
            pass
    match = re.search(r"line\s+(\d+)", str(exc), re.I)
    return int(match.group(1)) if match else 1


# --------------------------------------------------------------- glossary preview

def preview_glossary(path: str | os.PathLike[str], *, project_id: str | None = None,
                     target_lang: str = "") -> dict:
    """Preview XLSX / CSV / TBX termbase import without writing anything."""
    file = Path(path)
    suffix = file.suffix.lower()
    fmt = suffix.lstrip(".")
    expected = str(target_lang or "").strip()
    data = _read_bounded(file, limit=MAX_TERMBASE_BYTES)
    result = _base_result(file, data, "glossary", fmt,
                          project_id=project_id, target_lang=expected)
    if not data:
        rejected = [_detail(
            "rejected", path=file, line=1, reason="empty_file",
            message=f"{file.name} 是空文件。")]
        result["error"] = rejected[0]["message"]
        return _finish(result, added=[], conflicts=[], skipped=[],
                       rejected=rejected, ok=False)
    if project_id:
        project = _core().load_project(project_id)
        if project is None:
            raise ValueError(f"项目不存在：{project_id}")
    else:
        project = _project.empty_project("preview", "preview")
    parser = {".xlsx": _glossary.parse_termbase,
              ".csv": _glossary.parse_termbase_csv,
              ".tbx": _glossary.parse_termbase_tbx}.get(suffix)
    if parser is None:
        raise ValueError(f"不支持的术语库格式：{file.suffix or file.name}")

    entries: list[dict] = []
    report: dict = {}
    parse_error = ""
    parse_ok = True
    tbx_structure_ok = False
    try:
        with tempfile.TemporaryDirectory(prefix="folith-asset-preview-") as scratch:
            stream = io.BytesIO(data)
            stream.name = file.name
            parsed = parser(stream, target_lang=expected or None,
                            report=True, report_dir=scratch)
            entries = list(parsed)
            report = dict(getattr(parsed, "report", None) or {})
    except Exception as exc:  # noqa: BLE001 - malformed input is a preview result
        parse_error = str(exc)
        parse_ok = False
        attached = getattr(exc, "report", None)
        report = dict(attached) if isinstance(attached, Mapping) else {}
        entries = []
    result["warnings"] = list(report.get("warnings") or [])
    if report.get("language_pair"):
        result["language_pair"] = dict(report["language_pair"])
    if report.get("counts"):
        result["report_counts"] = dict(report["counts"])

    raw_rows: list[dict] = []
    rejected: list[dict] = []
    entry_locations: list[tuple[dict, int]] = []
    if fmt in {"csv", "xlsx"}:
        try:
            header, raw_rows = _termbase_raw_rows(fmt, data)
        except Exception:  # noqa: BLE001 - parser error already carries the message
            header, raw_rows = [], []
        source_col = _termbase_column(header, "Source")
        target_col = _termbase_column(header, "Target")
        valid_locations: list[dict] = []
        for raw in raw_rows:
            values = raw.get("values") or {}
            source = _text(values.get(source_col)) if source_col else ""
            target = _text(values.get(target_col)) if target_col else ""
            if not source_col or not target_col:
                continue
            if not source or not target:
                rejected.append(_detail(
                    "rejected", path=file, line=raw["line"], row=raw["row"],
                    reason="missing_pair",
                    message="缺少 Source 或 Target 列的值",
                    source=source, target=target))
            else:
                valid_locations.append(raw)
        for index, entry in enumerate(entries):
            loc = (valid_locations[index] if index < len(valid_locations)
                   else {"line": 1, "row": 1})
            entry_locations.append((loc, index))
        if not parse_error and len(valid_locations) > len(entries):
            # Rows pandas dropped that the raw reader saw (usually empty cells).
            for extra in valid_locations[len(entries):]:
                rejected.append(_detail(
                    "rejected", path=file, line=extra["line"],
                    row=extra["row"], reason="missing_pair",
                    message="缺少 Source 或 Target 列的值"))
    elif fmt == "tbx":
        try:
            scanned = _tbx_entries_with_locations(data, expected)
            tbx_structure_ok = True
        except Exception:  # noqa: BLE001 - XML parse error handled below
            scanned = {"accepted": [], "rejected": []}
        if tbx_structure_ok:
            # A valid TBX document with zero importable entries is a parsed
            # file with rejected entries, not a syntax failure.
            parse_ok = True
        accepted_lines = scanned.get("accepted") or []
        accepted_aliases = scanned.get("aliases") or []
        accepted_metadata = scanned.get("metadata") or []
        for index, entry in enumerate(entries):
            line = accepted_lines[index] if index < len(accepted_lines) else 1
            loc = {"line": line, "row": line}
            if index < len(accepted_aliases):
                loc["aliases"] = accepted_aliases[index]
            if index < len(accepted_metadata):
                loc["tbx_metadata"] = accepted_metadata[index]
            entry_locations.append((loc, index))
        for row in scanned.get("rejected") or []:
            rejected.append(_detail(
                "rejected", path=file, line=row.get("line", 1),
                reason=row.get("reason", "rejected"),
                message=_reason_message(row.get("reason", "")),
                source=row.get("source", ""), target=row.get("target", ""),
                declared_target=row.get("declared_target", "")))
    if parse_error and not (fmt == "tbx" and tbx_structure_ok):
        reason = "parse_error"
        parse_ok = False
        result["error"] = parse_error
        if not rejected:
            rejected.append(_detail(
                "rejected", path=file, line=_parse_error_line(
                    Exception(parse_error)),
                reason=reason, message=parse_error))

    # Normalize entries, separating empty pairs; keep original location order.
    normalized_records: list[tuple[dict, dict]] = []
    for loc, index in entry_locations:
        raw_entry = dict(entries[index])
        tbx_metadata = loc.get("tbx_metadata")
        if isinstance(tbx_metadata, Mapping):
            raw_entry.update(dict(tbx_metadata))
        _enrich_glossary_entry(
            raw_entry,
            loc.get("values") if isinstance(loc, Mapping) else None,
            aliases=loc.get("aliases") or ())
        normalized = _models.normalize_glossary_entry(raw_entry)
        source = _text(raw_entry.get("source"))
        target = _text(raw_entry.get("target"))
        if normalized is None or not source or not target:
            rejected.append(_detail(
                "rejected", path=file, line=loc["line"], row=loc["row"],
                reason="missing_pair",
                message="缺少 Source 或 Target 列的值",
                source=source, target=target))
            continue
        normalized_records.append((normalized, loc))

    # plan_term_merge only accepts locked entries.  Preview classifies every
    # valid incoming row (including rows that would be provisional on write),
    # so pass locked copies while keeping the displayed entry's real status.
    locked_copies = [{**entry, "status": "locked"}
                     for entry, _loc in normalized_records]
    plan = _project.plan_term_merge(project, locked_copies)
    conflict_map = {str(item["source"]).casefold(): item
                    for item in plan.get("conflicts") or []}
    added_map = {str(item["source"]).casefold(): item
                 for item in plan.get("added") or []}
    same_map = {str(item["source"]).casefold(): item
                for item in plan.get("same") or []}
    added: list[dict] = []
    conflicts: list[dict] = []
    skipped: list[dict] = []
    seen_sources: dict[str, tuple[str, dict]] = {}
    for entry, loc in normalized_records:
        key = entry["source"].casefold()
        prior = seen_sources.get(key)
        if prior is not None:
            prior_target, prior_loc = prior
            if entry["target"] == prior_target:
                skipped.append(_detail(
                    "skipped", path=file, line=loc["line"], row=loc["row"],
                    reason="duplicate_source",
                    message="文件内重复的 Source（译名相同）",
                    source=entry["source"], target=entry["target"],
                    entry=entry))
            else:
                conflicts.append(_detail(
                    "conflict", path=file, line=loc["line"], row=loc["row"],
                    reason="conflict",
                    message="文件内同一原文出现了不同译名",
                    source=entry["source"], incoming=entry["target"],
                    local=prior_target, entry=entry,
                    first_location=_location(
                        file, prior_loc.get("line", 1),
                        row=prior_loc.get("row"))))
            continue
        seen_sources[key] = (entry["target"], loc)
        if key in conflict_map:
            item = conflict_map[key]
            conflicts.append(_detail(
                "conflict", path=file, line=loc["line"], row=loc["row"],
                reason="conflict", message="与项目已有术语译名不同，不覆盖",
                source=item["source"], incoming=item["incoming"],
                local=item["local"], entry=entry))
        elif key in same_map:
            skipped.append(_detail(
                "skipped", path=file, line=loc["line"], row=loc["row"],
                reason="already_exists", message="与项目已有术语相同",
                source=entry["source"], target=entry["target"], entry=entry))
        elif key in added_map:
            added.append(_detail(
                "added", path=file, line=loc["line"], row=loc["row"],
                reason="new", message="新增术语",
                source=entry["source"], target=entry["target"], entry=entry))
        else:
            skipped.append(_detail(
                "skipped", path=file, line=loc["line"], row=loc["row"],
                reason="unchanged", message="无需变更",
                source=entry["source"], target=entry["target"], entry=entry))
    return _finish(result, added=added, conflicts=conflicts,
                   skipped=skipped, rejected=rejected,
                   warnings=result.get("warnings") or [], ok=parse_ok)


def _termbase_column(header: Sequence[str], canonical: str) -> str:
    aliases = {
        "Source": {"source", "原文"},
        "Target": {"target", "译文", "译名"},
    }
    wanted = aliases.get(canonical, {canonical.casefold()})
    for column in header:
        if str(column).strip().casefold() in wanted:
            return str(column).strip()
    return ""


def _reason_message(reason: str) -> str:
    return {
        "missing_pair": "缺少成对的语言/术语",
        "language_unknown": "语言未知",
        "language_mismatch": "语言与目标语言不兼容",
        "ineligible": "源文/译文不合格",
        "unsupported_inline": "含无法处理的行内内容",
        "conflict": "与现有记忆冲突",
    }.get(str(reason or ""), str(reason or "拒绝"))


# --------------------------------------------------------------- TMX preview

def preview_tm(path: str | os.PathLike[str], *, project_id: str | None = None,
               target_lang: str = "") -> dict:
    """Preview TMX import (including conflicts) without writing memory/report."""
    file = Path(path)
    expected = str(target_lang or "").strip()
    data = _read_bounded(file, limit=MAX_TERMBASE_BYTES)
    result = _base_result(file, data, "tm", "tmx",
                          project_id=project_id, target_lang=expected)
    if not data:
        rejected = [_detail(
            "rejected", path=file, line=1, reason="empty_file",
            message=f"{file.name} 是空文件。")]
        result["error"] = rejected[0]["message"]
        return _finish(result, added=[], conflicts=[], skipped=[],
                       rejected=rejected, ok=False)
    try:
        root, lines = _parse_xml_with_lines(data, "tu")
    except Exception as exc:  # noqa: BLE001 - preview reports malformed XML
        line = _parse_error_line(exc)
        message = f"无法解析 TMX 文件：{exc}"
        result["error"] = message
        rejected = [_detail(
            "rejected", path=file, line=line, reason="parse_error",
            message=message)]
        return _finish(result, added=[], conflicts=[], skipped=[],
                       rejected=rejected, ok=False)

    header = next((node for node in root
                   if _glossary._local_name(node.tag) == "header"), None)
    declared_source = _text(
        (header.get("srclang") if header is not None else "")
        or _glossary._xml_lang(header) or "")
    existing = dict(_core().load_tm(project_id or None) or {})
    seen_keys = dict(existing)
    counts = _migration.empty_counts()
    declared_targets: list[str] = []
    same_units = mismatch_units = unverified_units = undeclared_units = 0
    added: list[dict] = []
    conflicts: list[dict] = []
    skipped: list[dict] = []
    rejected: list[dict] = []
    ordinal = 0
    for tu in root.iter():
        if _glossary._local_name(tu.tag) != "tu":
            continue
        line = lines[ordinal] if ordinal < len(lines) else 1
        ordinal += 1
        counts["total"] += 1
        decision = _glossary.classify_tmx_unit(
            tu, existing_keys=seen_keys, expected_target=expected)
        counts[decision["count_key"]] += 1
        declared_targets.extend(decision.get("declared_targets") or [])
        same_units += int(decision.get("same_units") or 0)
        mismatch_units += int(decision.get("mismatch_units") or 0)
        unverified_units += int(decision.get("unverified_units") or 0)
        undeclared_units += int(decision.get("undeclared_units") or 0)
        outcome = decision["outcome"]
        if outcome == "added":
            seen_keys[decision["key"]] = decision["target"]
            added.append(_detail(
                "added", path=file, line=line, reason="new",
                message="新增翻译记忆",
                source=decision["source"], target=decision["target"],
                language=decision["language"], key=decision["key"]))
        elif outcome == "conflict":
            current = seen_keys.get(decision["key"])
            local_target = (current.get("target") if isinstance(current, Mapping)
                            else current)
            if _text(local_target) == _text(decision["target"]):
                skipped.append(_detail(
                    "skipped", path=file, line=line,
                    reason="already_exists",
                    message="记忆里已有相同译文",
                    source=decision["source"], target=decision["target"],
                    key=decision["key"]))
            else:
                conflicts.append(_detail(
                    "conflict", path=file, line=line, reason="conflict",
                    message="键已存在，不覆盖已有记忆",
                    source=decision["source"], incoming=decision["target"],
                    local=str(local_target or ""),
                    language=decision["language"], key=decision["key"]))
        elif outcome == "skipped":
            skipped.append(_detail(
                "skipped", path=file, line=line,
                reason=decision["reason"],
                message=_reason_message(decision["reason"]),
                source=decision["source"], target=decision["target"],
                key=decision["key"]))
        else:
            rejected.append(_detail(
                "rejected", path=file, line=line,
                reason=decision["reason"],
                message=_reason_message(decision["reason"]),
                source=decision["source"], target=decision["target"],
                declared_target=decision["declared_target"],
                key=decision["key"]))
    # Keep the raw migration counts for callers comparing against import_tmx.
    result["report_counts"] = dict(counts)
    result["language_pair"] = _migration.language_pair_report(
        expected_target=expected, declared_source=declared_source,
        declared_targets=declared_targets, same_units=same_units,
        mismatch_units=mismatch_units, unverified_units=unverified_units,
        undeclared_units=undeclared_units)
    result["legacy_skipped"] = (
        int(counts.get("skipped_conflict") or 0)
        + int(counts.get("skipped_unsupported_inline") or 0)
        + int(counts.get("skipped_language_mismatch") or 0))
    result["equivalent_import"] = {
        "added": int(counts.get("imported") or 0),
        "skipped": int(result["legacy_skipped"]),
    }
    return _finish(result, added=added, conflicts=conflicts,
                   skipped=skipped, rejected=rejected)


# --------------------------------------------------------------- style preview

def _markdown_line_index(raw: str) -> tuple[dict[str, int], dict[str, int]]:
    """Map canonical style fields and raw headings to their 1-based lines."""
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    field_lines: dict[str, int] = {}
    title_lines: dict[str, int] = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        title = ""
        if (index + 1 < len(lines) and line.strip()
                and re.match(r"^\s*(=+|-+)\s*$", lines[index + 1] or "")):
            title = line.strip()
        elif re.match(r"^#{1,6}\s+", line):
            title = re.sub(r"^#{1,6}\s+", "", line).strip()
        else:
            bold = re.match(r"^\s*(?:\*\*|__)(.+?)(?:\*\*|__)\s*[:：]?\s*(.*?)\s*$",
                            line)
            if bold:
                title = _style._heading_name(bold.group(1))
        if title:
            title_lines.setdefault(title.casefold(), index + 1)
            canonical = _style._field_for_heading(title)
            if canonical:
                field_lines.setdefault(canonical, index + 1)
        index += 1
    return field_lines, title_lines


def preview_style(path: str | os.PathLike[str], *, project_id: str | None = None,
                  target_lang: str = "") -> dict:
    """Preview Markdown/DOCX style-guide import without modifying the project."""
    file = Path(path)
    fmt = file.suffix.lower().lstrip(".") or "markdown"
    data = _read_bounded(file, limit=MAX_STYLE_BYTES)
    result = _base_result(file, data, "style", fmt,
                          project_id=project_id, target_lang=target_lang)
    if project_id:
        project = _core().load_project(project_id)
        if project is None:
            raise ValueError(f"项目不存在：{project_id}")
    else:
        project = _project.empty_project("preview", "preview")
    current = _style.normalize_style_guide((project or {}).get("style_guide") or {})
    if not data:
        rejected = [_detail("rejected", path=file, line=1,
                            reason="empty_document",
                            message="空文件，没有可导入的风格内容")]
        return _finish(result, added=[], conflicts=[], skipped=[],
                       rejected=rejected, ok=False)
    try:
        parsed = _style.import_file(str(file))
    except Exception as exc:  # noqa: BLE001 - malformed style import is a preview result
        message = str(exc)
        result["error"] = message
        rejected = [_detail(
            "rejected", path=file, line=_parse_error_line(exc),
            reason="parse_error", message=message)]
        return _finish(result, added=[], conflicts=[], skipped=[],
                       rejected=rejected, ok=False)

    raw = data.decode("utf-8-sig", errors="replace") if fmt in {
        "md", "markdown", "txt"} else ""
    field_lines, title_lines = _markdown_line_index(raw) if raw else ({}, {})
    guide = parsed.guide
    warnings = list(parsed.warnings)
    result["warnings"] = warnings
    result["guide"] = dict(guide)
    result["source_kind"] = parsed.source_kind
    warning_details: list[dict] = []
    rejected: list[dict] = []
    for warning in warnings:
        if warning.startswith("unrecognized_section:"):
            title = warning.split(":", 1)[1]
            line = title_lines.get(title.casefold(), 1)
            warning_details.append({
                "code": warning,
                "location": _location(file, line),
            })
            rejected.append(_detail(
                "rejected", path=file, line=line,
                reason="unrecognized_section",
                message=f"未识别的风格章节：{title}", section=title))
        elif warning == "empty_document":
            line = 1
            warning_details.append({
                "code": warning,
                "location": _location(file, line)})
            rejected.append(_detail(
                "rejected", path=file, line=line,
                reason="empty_document", message="空文件，没有可导入的风格内容"))
        else:
            line = 1
            warning_details.append({
                "code": warning,
                "location": _location(file, line)})
    added: list[dict] = []
    conflicts: list[dict] = []
    skipped: list[dict] = []
    unrecognized = any(warning.startswith("unrecognized_section:")
                       for warning in warnings)
    no_recognized = any(warning in {"no_recognized_sections", "free_notes_only"}
                        for warning in warnings)
    for field in (*_style.STYLE_GUIDE_FIELDS, "free_notes"):
        incoming = _text(guide.get(field))
        if not incoming:
            continue
        if field == "free_notes" and (
                (unrecognized and "free_notes" not in field_lines)
                or (no_recognized and "free_notes" not in field_lines)):
            # Content kept only as a fallback (preamble / unknown sections)
            # is not a recognised style field; it is reported via warnings /
            # rejected sections instead of being counted as an added field.
            continue
        line = field_lines.get(field, 1)
        existing = _text(current.get(field))
        if not existing:
            added.append(_detail(
                "added", path=file, line=line, reason="new",
                message=f"新增风格字段：{field}", field=field,
                value=incoming))
        elif existing == incoming:
            skipped.append(_detail(
                "skipped", path=file, line=line, reason="already_exists",
                message=f"风格字段相同：{field}", field=field,
                value=incoming))
        else:
            conflicts.append(_detail(
                "conflict", path=file, line=line, reason="conflict",
                message=f"项目已有不同风格内容，不覆盖：{field}",
                field=field, local=existing, incoming=incoming))
    existing_words = {str(word).casefold()
                      for word in (current.get("banned_words") or [])}
    line = field_lines.get("banned_words", 1)
    for word in guide.get("banned_words") or []:
        key = str(word).casefold()
        if key in existing_words:
            skipped.append(_detail(
                "skipped", path=file, line=line, reason="already_exists",
                message="禁用词已存在", field="banned_words", word=word))
        else:
            existing_words.add(key)
            added.append(_detail(
                "added", path=file, line=line, reason="new",
                message="新增禁用词", field="banned_words", word=word,
                value=word))
    if not added and not conflicts and not skipped and not rejected:
        rejected.append(_detail(
            "rejected", path=file, line=1,
            reason="no_recognized_sections",
            message="未识别到可导入的风格章节",
            warnings=warnings))
    result["warning_details"] = warning_details
    return _finish(result, added=added, conflicts=conflicts,
                   skipped=skipped, rejected=rejected, warnings=warnings)


# --------------------------------------------------------------- public entry points

def preview_import(path: str | os.PathLike[str], *,
                   project_id: str | None = None,
                   target_lang: str = "",
                   kind: str = "") -> dict:
    """Preview a glossary / TM / style asset import without writing a byte."""
    file = Path(path)
    expected_kind = str(kind or "").strip().lower()
    asset = ASSET_KINDS.get(file.suffix.lower())
    if expected_kind:
        alias = {"style_guide": "style", "tmx": "tm",
                 "termbase": "glossary"}.get(expected_kind, expected_kind)
        if alias not in {"glossary", "tm", "style"}:
            raise ValueError(f"未知的导入类型：{kind}")
        if asset is not None and alias != asset:
            raise ValueError(
                f"文件格式 {file.suffix} 与指定类型 {kind} 不匹配")
        asset = alias
    if asset is None:
        raise ValueError(
            f"不支持的导入格式：{file.suffix or file.name}（支持 XLSX / CSV / "
            "TBX / TMX / Markdown / DOCX）")
    if not file.is_file():
        raise FileNotFoundError(f"找不到文件：{file}")
    if asset == "glossary":
        return preview_glossary(file, project_id=project_id,
                                target_lang=target_lang)
    if asset == "tm":
        return preview_tm(file, project_id=project_id, target_lang=target_lang)
    return preview_style(file, project_id=project_id, target_lang=target_lang)


# --------------------------------------------------------------- apply (C3)

def _pin_data_dir(data_dir: Any) -> Path:
    if data_dir is not None:
        from folith.application.inspection import pin_data_dir  # noqa: PLC0415

        return pin_data_dir(Path(data_dir))
    return Path(_core().OUTPUT_DIR)


def _decorate(result: Mapping[str, Any], *, dry_run: bool, applied: bool,
              changed: bool, written: int = 0, **extra: Any) -> dict:
    payload = dict(result)
    payload.update({
        "dry_run": bool(dry_run),
        "applied": bool(applied),
        "changed": bool(changed),
        "written": int(written),
    })
    payload.update(extra)
    return payload


def _project_or_error(project_id: Any, *, for_terms: bool = False) -> dict:
    raw = str(project_id or "").strip()
    if not raw:
        raise ValueError("必须指定项目 ID")
    core = _core()
    project = core.load_project(raw)
    if project is None:
        raise ValueError(f"项目不存在：{raw}")
    if for_terms and project.get("is_system"):
        raise ValueError(f"「{project.get('name') or '未分类'}」不保存术语；请先把任务移入一个项目")
    return project


def _write_style_backup(project_id: str, guide: Mapping[str, Any]) -> Path:
    core = _core()
    directory = _project.project_dir(core.OUTPUT_DIR, project_id)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    name = f"style_guide.backup.{stamp}.{uuid.uuid4().hex[:8]}.json"
    path = directory / name
    tmp = directory / f".{name}.tmp"
    try:
        tmp.write_text(json.dumps(dict(guide), ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def apply_glossary(path: str | os.PathLike[str], *, project_id: str | None = None,
                   target_lang: str = "", apply: bool = False,
                   data_dir: Any = None) -> dict:
    """Preview (default) or atomically import a glossary into one project."""
    _pin_data_dir(data_dir)
    file = Path(path)
    if not apply:
        result = preview_glossary(file, project_id=project_id,
                                  target_lang=target_lang)
        return _decorate(result, dry_run=True, applied=False, changed=False)
    if not str(project_id or "").strip():
        raise ValueError("术语库需要导入到具体项目：请用 --project 指定项目")
    core = _core()
    pid = str(project_id)
    project = _project_or_error(pid, for_terms=True)
    # Validate existence before taking the lock (still re-read inside the lock).
    del project
    with core.project_mutation_lock(pid):
        current_project = _project_or_error(pid, for_terms=True)
        result = preview_glossary(file, project_id=pid,
                                  target_lang=target_lang)
        if not result.get("ok", True):
            return _decorate(result, dry_run=False, applied=False,
                             changed=False, written=0)
        added_details = [item for item in (result.get("added_entries") or [])
                         if isinstance(item, Mapping)]
        existing = list(current_project.get("glossary") or [])
        used = {str(entry.get("source") or "").strip().casefold()
                for entry in existing if isinstance(entry, Mapping)}
        new_entries: list[dict] = []
        for detail in added_details:
            raw = detail.get("entry")
            if not isinstance(raw, Mapping):
                continue
            normalized = _models.normalize_glossary_entry(dict(raw))
            if normalized is None:
                continue
            key = str(normalized.get("source") or "").strip().casefold()
            if not key or key in used:
                continue
            used.add(key)
            new_entries.append(normalized)
        updated = dict(current_project)
        stamp = {"how": _project.ORIGIN_IMPORT, "job_id": "",
                 "job_name": file.name, "at": _project._now_iso()}
        if new_entries:
            updated["glossary"] = _models.normalize_glossary(
                [*existing, *new_entries])
            origins = dict(updated.get("term_origins") or {})
            for entry in new_entries:
                origins[str(entry["source"]).casefold()] = dict(stamp)
            updated["term_origins"] = origins
            _project._append_glossary_version(updated, actor="import",
                                              source_job_id="")
        recorded_conflicts = 0
        for detail in result.get("conflict_details") or []:
            if not isinstance(detail, Mapping):
                continue
            source = str(detail.get("source") or "").strip()
            local = str(detail.get("local") or "").strip()
            incoming = str(detail.get("incoming") or "").strip()
            if not source or not local or not incoming:
                continue
            if _project.record_conflict(
                    updated, kind="glossary", source=source, local=local,
                    incoming=incoming, imported_from=file.name):
                recorded_conflicts += 1
        changed = bool(new_entries) or recorded_conflicts > 0
        if changed:
            core.save_project(updated)
        return _decorate(
            result, dry_run=False, applied=True, changed=changed,
            written=len(new_entries), recorded_conflicts=recorded_conflicts,
            store={"kind": "glossary", "written": len(new_entries),
                   "skipped": int(result.get("skipped") or 0),
                   "target": f"project:{pid}"})


def _apply_tm_outcome(result: dict, file: Path, details: list[Mapping[str, Any]],
                      outcome: Mapping[str, Any]) -> dict:
    """Fold the locked append-only outcome into the preview report shape."""
    outcome_by_key = {
        str(item.get("key") or ""): item
        for item in outcome.get("entries") or []
        if isinstance(item, Mapping)
    }
    added: list[dict] = []
    conflicts = list(result.get("conflict_details") or [])
    skipped = list(result.get("skipped_details") or [])
    rejected = list(result.get("rejected_details") or [])
    for detail in details:
        key = str(detail.get("key") or "")
        info = outcome_by_key.get(key) or {}
        action = str(info.get("action") or "written")
        if action == "written":
            added.append(detail)
            continue
        location = detail.get("location") if isinstance(detail.get("location"), Mapping) else {}
        line = int(location.get("line") or 1)
        source = str(detail.get("source") or info.get("source") or "")
        incoming = str(info.get("incoming") or detail.get("target") or "")
        if action == "conflict":
            conflicts.append(_detail(
                "conflict", path=file, line=line, reason="conflict",
                message="键已存在，不覆盖已有记忆",
                source=source, incoming=incoming,
                local=str(info.get("local") or ""),
                language=detail.get("language"), key=key))
        else:
            skipped.append(_detail(
                "skipped", path=file, line=line, reason="already_exists",
                message="记忆里已有相同译文",
                source=source, target=incoming, key=key))
    counts = {
        "total": len(added) + len(conflicts) + len(skipped) + len(rejected),
        "added": len(added),
        "conflicts": len(conflicts),
        "skipped": len(skipped),
        "rejected": len(rejected),
    }
    issues = [*conflicts, *rejected]
    updated = dict(result)
    updated.update({
        "has_issues": bool(issues),
        "counts": counts,
        "added": counts["added"],
        "conflicts": counts["conflicts"],
        "skipped": counts["skipped"],
        "rejected": counts["rejected"],
        "added_entries": added,
        "conflict_details": conflicts,
        "skipped_details": skipped,
        "rejected_details": rejected,
        "issues": issues,
    })
    preempted = sum(1 for item in details
                    if str((outcome_by_key.get(str(item.get("key") or "")) or {})
                           .get("action") or "written") != "written")
    if preempted:
        raw = updated.get("report_counts")
        if isinstance(raw, Mapping):
            raw = dict(raw)
            moved = min(preempted, int(raw.get("imported") or 0))
            raw["imported"] = int(raw.get("imported") or 0) - moved
            raw["skipped_conflict"] = int(raw.get("skipped_conflict") or 0) + moved
            updated["report_counts"] = raw
        equivalent = updated.get("equivalent_import")
        if isinstance(equivalent, Mapping):
            equivalent = dict(equivalent)
            equivalent["added"] = max(0, int(equivalent.get("added") or 0) - preempted)
            equivalent["skipped"] = int(equivalent.get("skipped") or 0) + preempted
            updated["equivalent_import"] = equivalent
        updated["legacy_skipped"] = int(updated.get("legacy_skipped") or 0) + preempted
    return updated


def apply_tm(path: str | os.PathLike[str], *, project_id: str | None = None,
             target_lang: str = "", apply: bool = False,
             data_dir: Any = None) -> dict:
    """Preview (default) or append-only import of a TMX translation memory."""
    _pin_data_dir(data_dir)
    file = Path(path)
    if not apply:
        result = preview_tm(file, project_id=project_id, target_lang=target_lang)
        return _decorate(result, dry_run=True, applied=False, changed=False)
    from folith.engine import tm_persistence  # noqa: PLC0415

    core = _core()
    lock_project = str(project_id or "").strip() or core.SYSTEM_PROJECT_ID
    with core.project_mutation_lock(lock_project):
        result = preview_tm(file, project_id=project_id,
                            target_lang=target_lang)
        if not result.get("ok", True):
            return _decorate(result, dry_run=False, applied=False,
                             changed=False, written=0)
        added_details = [item for item in (result.get("added_entries") or [])
                         if isinstance(item, Mapping)]
        if not added_details:
            return _decorate(
                result, dry_run=False, applied=True, changed=False, written=0,
                store={"kind": "tm", "written": 0,
                       "skipped": int(result.get("skipped") or 0),
                       "target": (f"project:{project_id}" if project_id
                                  else "project:system")})
        candidates: list[tuple[str, dict]] = []
        kept_details: list[Mapping[str, Any]] = []
        for detail in added_details:
            key = str(detail.get("key") or "")
            source = detail.get("source")
            target = detail.get("target")
            language = detail.get("language")
            if not key or not source or not target or not language:
                continue
            record = core.tm_record(str(target), str(language))
            record["source"] = "tmx_import"
            candidates.append((key, record))
            kept_details.append(detail)
        if not candidates:
            return _decorate(result, dry_run=False, applied=True,
                             changed=False, written=0)
        outcome = tm_persistence.save_tm_add_only(candidates, project_id)
        updated_result = _apply_tm_outcome(
            result, file, kept_details, outcome)
        written = int(outcome.get("written") or 0)
        counts = updated_result.get("counts") or {}
        return _decorate(
            updated_result, dry_run=False, applied=True, changed=written > 0,
            written=written,
            store={"kind": "tm", "written": written,
                   "skipped": int(counts.get("skipped") or 0),
                   "target": (f"project:{project_id}" if project_id
                              else "project:system")})

def _style_additive_merge(current: Mapping[str, Any],
                          added_details: Sequence[Mapping[str, Any]],
                          incoming: Mapping[str, Any]) -> tuple[dict, int]:
    merged = _style.normalize_style_guide(dict(current))
    words = list(merged.get("banned_words") or [])
    known_words = {str(word).casefold() for word in words}
    written = 0
    for detail in added_details:
        field = str(detail.get("field") or "")
        if field == "banned_words":
            word = str(detail.get("word") or detail.get("value") or "").strip()
            if word and word.casefold() not in known_words:
                words.append(word)
                known_words.add(word.casefold())
                written += 1
            continue
        if field not in (*_style.STYLE_GUIDE_FIELDS, "free_notes"):
            continue
        value = str(detail.get("value")
                    if detail.get("value") is not None
                    else incoming.get(field) or "").strip()
        if value and not str(merged.get(field) or "").strip():
            merged[field] = value
            written += 1
    merged["banned_words"] = words
    return merged, written


def apply_style(path: str | os.PathLike[str], *, project_id: str | None = None,
                target_lang: str = "", apply: bool = False,
                replace: bool = False, data_dir: Any = None) -> dict:
    """Preview (default) or merge/replace a project style guide."""
    _pin_data_dir(data_dir)
    file = Path(path)
    if not apply:
        result = preview_style(file, project_id=project_id,
                               target_lang=target_lang)
        return _decorate(result, dry_run=True, applied=False, changed=False,
                         replace_requested=bool(replace),
                         backup_path=None, replaced=False)
    if not str(project_id or "").strip():
        raise ValueError("风格指南需要导入到具体项目：请用 --project 指定项目")
    core = _core()
    pid = str(project_id)
    _project_or_error(pid)
    with core.project_mutation_lock(pid):
        current_project = _project_or_error(pid)
        result = preview_style(file, project_id=pid, target_lang=target_lang)
        if not result.get("ok", True):
            return _decorate(
                result, dry_run=False, applied=False, changed=False, written=0,
                replaced=False, replace_requested=bool(replace),
                backup_path=None,
                store={"kind": "style", "written": 0,
                       "skipped": int(result.get("skipped") or 0),
                       "target": f"project:{pid}"})
        current_guide = _style.normalize_style_guide(
            current_project.get("style_guide") or {})
        incoming_guide = _style.normalize_style_guide(
            result.get("guide") or {})
        updated = dict(current_project)
        backup_path = None
        if replace:
            new_guide = incoming_guide
            written = sum(
                1 for key in (*_style.STYLE_GUIDE_FIELDS, "free_notes")
                if str(new_guide.get(key) or "").strip())
            written += len(new_guide.get("banned_words") or [])
            changed = new_guide != current_guide
            if changed:
                backup_path = _write_style_backup(pid, current_guide)
                updated["style_guide"] = new_guide
                try:
                    core.save_project(updated)
                except Exception:
                    if backup_path is not None:
                        try:
                            backup_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                    raise
        else:
            new_guide, written = _style_additive_merge(
                current_guide, result.get("added_entries") or [],
                incoming_guide)
            changed = new_guide != current_guide
            if changed:
                updated["style_guide"] = new_guide
                core.save_project(updated)
        return _decorate(
            result, dry_run=False, applied=True, changed=changed,
            written=written, replaced=bool(replace),
            replace_requested=bool(replace),
            backup_path=str(backup_path) if backup_path else None,
            guide=new_guide,
            store={"kind": "style", "written": written,
                   "skipped": int(result.get("skipped") or 0),
                   "target": f"project:{pid}"})


def apply_import(path: str | os.PathLike[str], *,
                 project_id: str | None = None,
                 target_lang: str = "",
                 kind: str = "",
                 apply: bool = False,
                 replace: bool = False,
                 data_dir: Any = None) -> dict:
    """Preview (default) or apply one glossary/TM/style file import."""
    if data_dir is not None:
        _pin_data_dir(data_dir)
    file = Path(path)
    expected_kind = str(kind or "").strip().lower()
    asset = ASSET_KINDS.get(file.suffix.lower())
    if expected_kind:
        alias = {"style_guide": "style", "tmx": "tm",
                 "termbase": "glossary"}.get(expected_kind, expected_kind)
        if alias not in {"glossary", "tm", "style"}:
            raise ValueError(f"未知的导入类型：{kind}")
        if asset is not None and alias != asset:
            raise ValueError(
                f"文件格式 {file.suffix} 与指定类型 {kind} 不匹配")
        asset = alias
    if asset is None:
        raise ValueError(
            f"不支持的导入格式：{file.suffix or file.name}（支持 XLSX / CSV / "
            "TBX / TMX / Markdown / DOCX）")
    if not file.is_file():
        raise FileNotFoundError(f"找不到文件：{file}")
    if asset == "glossary":
        return apply_glossary(file, project_id=project_id, target_lang=target_lang,
                              apply=apply, data_dir=data_dir)
    if asset == "tm":
        return apply_tm(file, project_id=project_id, target_lang=target_lang,
                        apply=apply, data_dir=data_dir)
    return apply_style(file, project_id=project_id, target_lang=target_lang,
                       apply=apply, replace=replace, data_dir=data_dir)


__all__ = [
    "ASSET_KINDS",
    "MAX_STYLE_BYTES",
    "MAX_TERMBASE_BYTES",
    "apply_glossary",
    "apply_import",
    "apply_style",
    "apply_tm",
    "preview_glossary",
    "preview_import",
    "preview_style",
    "preview_tm",
]
