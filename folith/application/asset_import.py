"""Read-only previews for glossary, translation-memory and style imports (#1062).

Previewing must not write a single byte: no project record, TM file, import
report, backup or temporary file inside the data directory.  The functions
here reuse the existing parsers/decisions (``parse_termbase*``, the extracted
``classify_tmx_unit``, ``plan_term_merge``, ``language_compatibility`` and
``project_style.import_file``) so the preview and a later real import cannot
drift into two rule sets.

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
import os
import re
import tempfile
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


def _tbx_entries_with_locations(data: bytes, expected: str) -> dict:
    root, lines = _parse_xml_with_lines(data, "termEntry")
    accepted: list[int] = []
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
    return {"accepted": accepted, "rejected": rejected}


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
        for index, entry in enumerate(entries):
            line = accepted_lines[index] if index < len(accepted_lines) else 1
            entry_locations.append(({"line": line, "row": line}, index))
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
        entry = entries[index]
        normalized = _models.normalize_glossary_entry(dict(entry))
        source = _text(entry.get("source"))
        target = _text(entry.get("target"))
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


__all__ = [
    "ASSET_KINDS",
    "MAX_STYLE_BYTES",
    "MAX_TERMBASE_BYTES",
    "preview_glossary",
    "preview_import",
    "preview_style",
    "preview_tm",
]
