"""Project asset export for glossary, translation memory and style (#1062 C4).

Exports are read-only with respect to the project and its memory; only the
explicit output file is created.  Existing output files are never overwritten.
Every result lists fields that the chosen file format cannot carry back on a
round-trip before/alongside the exported file metadata.
"""
from __future__ import annotations

import hashlib
import io
import xml.etree.ElementTree as ET  # nosec B405 - plain text output only
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from folith import assets as _assets
from folith import models as _models
from folith import project_style as _style
from folith import project_style_assets as _style_assets
from folith import translation_memory as _tm_scope
from folith.application.cli_run import CliCommandError
from folith.textual import language_tag

GLOSSARY_EXPORT_FORMATS = ("xlsx", "tbx")
TM_EXPORT_FORMATS = ("tmx",)
STYLE_EXPORT_FORMATS = ("markdown",)
_STYLE_FORMAT_ALIASES = {"md": "markdown", "markdown": "markdown"}

_GLOSSARY_UNSUPPORTED_FIELDS = (
    "confidence", "evidence", "id", "occurrences", "proposed_target",
)
_GLOSSARY_STANDARD_COLUMNS = (
    "Source", "Target", "Behavior", "Status", "Preferred", "Forbidden",
    "Scope", "Note", "SourceAliases", "Domain",
)
_TM_SUPPORTED_RECORD_FIELDS = frozenset({"target", "target_lang", "reviewed"})


def _fail(code: str, message: str, **kw: Any) -> CliCommandError:
    return CliCommandError(code, message, **kw)


def _core():
    import core  # noqa: PLC0415

    return core


def _pick_export_args(target: Any, destination: Any, *, project_id: Any,
                      output: Any) -> Tuple[Any, Any]:
    """Accept both ``export(project_id, path)`` and ``export(path, project_id=...)``."""
    if project_id is None and output is None:
        if destination is None:
            raise _fail(
                "invalid_arguments", "必须同时给出项目 ID 和输出文件路径。",
                hint="用法：folith glossary export --project <ID> --output <文件> --json")
        return target, destination
    if project_id is not None and output is None:
        return project_id, target
    if output is not None and project_id is None:
        return target, output
    return project_id, output


def _pin(data_dir: Any) -> None:
    if data_dir is None:
        return
    from folith.application.inspection import pin_data_dir  # noqa: PLC0415

    pin_data_dir(Path(data_dir))


def _load_project(project_id: Any, data_dir: Any, *, kind: str) -> Dict[str, Any]:
    _pin(data_dir)
    core = _core()
    raw = str(project_id or "").strip()
    if not raw:
        if kind == "tm":
            return dict(core.load_project(core.SYSTEM_PROJECT_ID)
                        or core.system_project_view())
        raise _fail(
            "invalid_arguments", "必须通过 --project 指定项目 ID。",
            hint="用 folith projects list --json 查找项目 ID。",
            next_command="folith projects list --json",
            exit_code=2)
    if core.is_system_project_id(raw):
        project = (core.load_project(core.SYSTEM_PROJECT_ID)
                   or core.system_project_view())
    else:
        project = core.load_project(raw)
        if project is None:
            project = core.find_project_by_name(raw)
    if project is None:
        raise _fail(
            "project_not_found", f"项目不存在：{raw}", exit_code=2,
            hint="项目 ID 写错或项目已被删除；用 folith projects list --json 查看真实 ID。",
            next_command="folith projects list --json")
    project = dict(project)
    if kind in ("glossary", "style") and project.get("is_system"):
        label = "术语" if kind == "glossary" else "风格指南"
        raise _fail(
            "invalid_arguments",
            f"「{project.get('name') or '未分类'}」不保存{label}；请先选择具体项目。",
            hint="用 folith projects list --json 查看项目。",
            next_command="folith projects list --json",
            exit_code=2)
    return project


def _normalize_format(value: Any, suffix: str, kind: str) -> str:
    raw = str(value or "").strip().casefold()
    ext = str(suffix or "").strip().lower().lstrip(".")
    if kind == "glossary":
        allowed = GLOSSARY_EXPORT_FORMATS
        if not raw:
            if ext in allowed:
                return ext
            if ext in {"", "xlsx"}:
                return "xlsx"
        elif raw in allowed:
            return raw
        raise _fail(
            "invalid_arguments",
            f"glossary export 不支持的格式：{raw or ext or '（空）'}（支持 xlsx / tbx）。",
            hint="例如 --format xlsx 或 --format tbx。",
            next_command="folith schema glossary --json", exit_code=2)
    if kind == "tm":
        if raw in ("", "tmx") and (not raw or ext in ("", "tmx")):
            if raw == "tmx" or ext in ("", "tmx"):
                return "tmx"
        raise _fail(
            "invalid_arguments",
            f"tm export 不支持的格式：{raw or ext or '（空）'}（支持 tmx）。",
            hint="例如 --format tmx 或输出 .tmx 文件。",
            next_command="folith schema tm --json", exit_code=2)
    normalized = _STYLE_FORMAT_ALIASES.get(raw) or (
        "markdown" if not raw and ext in ("", "md", "markdown", "txt") else "")
    if normalized == "markdown":
        return "markdown"
    raise _fail(
        "invalid_arguments",
        f"style export 不支持的格式：{raw or ext or '（空）'}（支持 markdown / md）。",
        hint="例如 --format markdown 或输出 .md 文件。",
        next_command="folith schema style --json", exit_code=2)


def _output_path(output: Any) -> Path:
    raw = str(output or "").strip()
    if not raw:
        raise _fail(
            "invalid_arguments", "必须指定输出文件路径。",
            hint="例如 --output ./project-assets/glossary.xlsx。",
            exit_code=2)
    return Path(raw).expanduser()


def _write_new_file(path: Path, data: bytes) -> None:
    if path.exists():
        raise _fail(
            "export_not_ready",
            f"目标文件已存在，未覆盖：{path.name}。",
            hint="请另选输出路径；资产导出不会覆盖已有文件。",
            details={"path": str(path)})
    try:
        with open(path, "xb") as stream:
            stream.write(data)
    except FileExistsError as exc:
        raise _fail(
            "export_not_ready",
            f"目标文件已存在，未覆盖：{path.name}。",
            hint="请另选输出路径；资产导出不会覆盖已有文件。",
            details={"path": str(path)}) from exc
    except OSError as exc:
        raise _fail(
            "export_not_ready",
            f"无法写入导出文件：{path.name}（{type(exc).__name__}）。",
            hint="请检查输出目录是否存在且可写。",
            details={"path": str(path)}) from exc


def _base_result(kind: str, path: Path, data: bytes, fmt: str,
                 project: Mapping[str, Any], *, explicit_project: bool,
                 count: int, unsupported: Sequence[str]) -> Dict[str, Any]:
    unsupported_fields = sorted(set(str(field) for field in unsupported))
    warnings = [
        f"以下字段无法保存到 {fmt}：{'、'.join(unsupported_fields)}。"
    ] if unsupported_fields else []
    return {
        "ok": True,
        "kind": kind,
        "asset": kind,
        "format": fmt,
        "path": str(path),
        "output": str(path),
        "name": path.name,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "project_id": (str(project.get("project_id") or "")
                       if explicit_project else ""),
        "project_name": str(project.get("name") or ""),
        "is_system": bool(project.get("is_system")),
        "exported": True,
        "count": int(count),
        "total": int(count),
        "written": int(count),
        "counts": {"total": int(count), "exported": int(count)},
        "unsupported_fields": unsupported_fields,
        "omitted_fields": list(unsupported_fields),
        "warnings": warnings,
    }


def _project_direction(core: Any, project: Mapping[str, Any]) -> Tuple[str, str]:
    try:
        direction = core.project_direction(dict(project))
    except Exception:  # noqa: BLE001 - fall back to stored metadata
        direction = {}
    source = str(direction.get("source_lang")
                 or project.get("source_lang") or "").strip()
    target = str(direction.get("target_lang")
                 or project.get("target_lang") or "").strip()
    return source, target


def _glossary_unsupported(entries: Sequence[Mapping[str, Any]],
                          fmt: str) -> List[str]:
    fields = set(_GLOSSARY_UNSUPPORTED_FIELDS)
    for entry in entries:
        if str(entry.get("origin") or "").strip():
            fields.add("origin")
        if str(entry.get("source_status") or "").strip():
            fields.add("source_status")
        if fmt == "tbx":
            target = str(entry.get("target") or "").strip()
            preferred = str(entry.get("preferred") or "").strip()
            if target and preferred and target != preferred:
                fields.add("target")
    return sorted(fields)


def _build_glossary_xlsx(entries: Sequence[Mapping[str, Any]]) -> bytes:
    import pandas as pd  # noqa: PLC0415 - lazy like the import parser

    rows: List[Dict[str, str]] = []
    for entry in entries:
        target = str(entry.get("target") or entry.get("preferred") or "")
        preferred = str(entry.get("preferred") or target)
        rows.append({
            "Source": str(entry.get("source") or ""),
            "Target": target,
            "Behavior": str(entry.get("behavior") or "translate"),
            "Status": str(entry.get("status") or "provisional"),
            "Preferred": preferred,
            "Forbidden": "; ".join(
                str(item) for item in entry.get("forbidden") or []),
            "Scope": str(entry.get("scope") or ""),
            "Note": str(entry.get("note") or ""),
            "SourceAliases": "; ".join(
                str(item) for item in entry.get("source_aliases") or []),
            "Domain": str(entry.get("domain") or ""),
        })
    frame = pd.DataFrame(rows, columns=list(_GLOSSARY_STANDARD_COLUMNS))
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        frame.to_excel(writer, index=False, sheet_name="Glossary")
    return buffer.getvalue()


def _build_glossary_tbx(entries: Sequence[Mapping[str, Any]],
                        source_lang: str, target_lang: str) -> bytes:
    source_tag = language_tag(source_lang) if source_lang else "und"
    target_tag = language_tag(target_lang) if target_lang else "und"
    return _assets.build_tbx(
        [dict(entry) for entry in entries], source_tag, target_tag)


def export_glossary(target: Any = None, destination: Any = None, *,
                    project_id: Any = None, output: Any = None,
                    path: Any = None,
                    format: str = "", data_dir: Any = None) -> Dict[str, Any]:
    """Export a project's glossary as XLSX or TBX without overwriting."""
    if output is None:
        output = path
    pid, out = _pick_export_args(target, destination, project_id=project_id,
                                 output=output)
    project = _load_project(pid, data_dir, kind="glossary")
    path = _output_path(out)
    fmt = _normalize_format(format, path.suffix, "glossary")
    entries = _models.normalize_glossary(project.get("glossary") or [])
    unsupported = _glossary_unsupported(entries, fmt)
    if fmt == "xlsx":
        data = _build_glossary_xlsx(entries)
    else:
        source_lang, target_lang = _project_direction(_core(), project)
        data = _build_glossary_tbx(entries, source_lang, target_lang)
    _write_new_file(path, data)
    return _base_result(
        "glossary", path, data, fmt, project,
        explicit_project=True, count=len(entries), unsupported=unsupported)


def _tm_records(project_id: Any, data_dir: Any) -> Tuple[Dict[str, Any], List[dict]]:
    _pin(data_dir)
    core = _core()
    tm = core.load_tm(project_id)
    records: List[dict] = []
    for key, record in dict(tm).items():
        if not isinstance(record, Mapping):
            continue
        if not record.get("reviewed"):
            continue
        source = str(_tm_scope.tm_unscope_key(key)[1] or "")
        target = str(record.get("target") or "")
        if not source or not target:
            continue
        declared = str(record.get("target_lang") or "").strip()
        if not declared:
            declared = str(_tm_scope.tm_record_language(key, record) or "")
        target_tag = language_tag(declared) if declared else "und"
        records.append({
            "key": str(key),
            "source": source,
            "target": target,
            "language": declared,
            "target_tag": target_tag,
            "record": dict(record),
        })
    records.sort(key=lambda item: (item["target_tag"], item["source"]))
    return tm, records


def _tm_unsupported(records: Sequence[Mapping[str, Any]]) -> List[str]:
    fields = set()
    for item in records:
        record = item.get("record") or {}
        if not isinstance(record, Mapping):
            continue
        for field in record:
            if str(field) not in _TM_SUPPORTED_RECORD_FIELDS:
                fields.add(str(field))
    return sorted(fields)


def _build_tmx(records: Sequence[Mapping[str, Any]],
               source_lang: str) -> bytes:
    source_tag = language_tag(source_lang) if source_lang else "und"
    root = ET.Element("tmx", {"version": "1.4"})
    header = ET.SubElement(root, "header", {
        "creationtool": "Folith",
        "segtype": "paragraph",
        "adminlang": "en",
        "srclang": source_tag,
        "datatype": "plaintext",
        "creationdate": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    ET.SubElement(header, "note").text = "Folith project translation memory"
    body = ET.SubElement(root, "body")
    for item in records:
        tu = ET.SubElement(body, "tu")
        src_tuv = ET.SubElement(tu, "tuv", {"xml:lang": source_tag})
        ET.SubElement(src_tuv, "seg").text = str(item["source"])
        tgt_tuv = ET.SubElement(tu, "tuv", {"xml:lang": item["target_tag"]})
        ET.SubElement(tgt_tuv, "seg").text = str(item["target"])
    return (_assets.XML_DECL + ET.tostring(root, encoding="unicode")).encode("utf-8")


def export_tm(target: Any = None, destination: Any = None, *,
              project_id: Any = None, output: Any = None, path: Any = None,
              format: str = "", data_dir: Any = None) -> Dict[str, Any]:
    """Export a project's reviewed translation memory as TMX."""
    if output is None:
        output = path
    pid, out = _pick_export_args(target, destination, project_id=project_id,
                                 output=output)
    explicit = bool(str(pid or "").strip())
    project = _load_project(pid, data_dir, kind="tm")
    path = _output_path(out)
    fmt = _normalize_format(format, path.suffix, "tm")
    core = _core()
    tm_project_id = (str(project.get("project_id") or "") if explicit else None)
    _tm, records = _tm_records(tm_project_id, data_dir)
    source_lang, _target_lang = _project_direction(core, project)
    data = _build_tmx(records, source_lang)
    unsupported = _tm_unsupported(records)
    _write_new_file(path, data)
    return _base_result(
        "tm", path, data, fmt, project,
        explicit_project=explicit, count=len(records), unsupported=unsupported)


def _style_unsupported(project: Mapping[str, Any],
                       guide: Mapping[str, Any]) -> List[str]:
    fields: List[str] = []
    if project.get("style_rules"):
        fields.append("style_rules")
    words = [str(word) for word in guide.get("banned_words") or []]
    if any(any(sep in word for sep in ("\n", "\r", ",", "，", ";", "；"))
           for word in words):
        fields.append("banned_words")
    return sorted(set(fields))


def export_style(target: Any = None, destination: Any = None, *,
                 project_id: Any = None, output: Any = None,
                 path: Any = None,
                 format: str = "", data_dir: Any = None) -> Dict[str, Any]:
    """Export a project's style guide as Markdown without overwriting."""
    if output is None:
        output = path
    pid, out = _pick_export_args(target, destination, project_id=project_id,
                                 output=output)
    project = _load_project(pid, data_dir, kind="style")
    path = _output_path(out)
    fmt = _normalize_format(format, path.suffix, "style")
    guide = _style.normalize_style_guide(project.get("style_guide") or {})
    unsupported = _style_unsupported(project, guide)
    if path.exists():
        raise _fail(
            "export_not_ready",
            f"目标文件已存在，未覆盖：{path.name}。",
            hint="请另选输出路径；资产导出不会覆盖已有文件。",
            details={"path": str(path)})
    try:
        text = _style_assets.export_markdown_path(
            str(project.get("project_id") or ""), str(path))
    except FileExistsError as exc:
        raise _fail(
            "export_not_ready", str(exc),
            hint="请另选输出路径；资产导出不会覆盖已有文件。",
            details={"path": str(path)}) from exc
    except OSError as exc:
        raise _fail(
            "export_not_ready",
            f"无法写入导出文件：{path.name}（{type(exc).__name__}）。",
            hint="请检查输出目录是否存在且可写。",
            details={"path": str(path)}) from exc
    data = text.encode("utf-8")
    count = sum(
        1 for key in (*_style.STYLE_GUIDE_FIELDS, "free_notes")
        if str(guide.get(key) or "").strip())
    count += len(guide.get("banned_words") or [])
    return _base_result(
        "style", path, data, fmt, project,
        explicit_project=True, count=count, unsupported=unsupported)


def export_asset(kind: str, target: Any = None, destination: Any = None, *,
                 project_id: Any = None, output: Any = None,
                 path: Any = None,
                 format: str = "", data_dir: Any = None) -> Dict[str, Any]:
    normalized = str(kind or "").strip().casefold()
    if normalized == "glossary":
        return export_glossary(target, destination, project_id=project_id,
                               output=output, path=path, format=format,
                               data_dir=data_dir)
    if normalized == "tm":
        return export_tm(target, destination, project_id=project_id,
                         output=output, path=path, format=format,
                         data_dir=data_dir)
    if normalized == "style":
        return export_style(target, destination, project_id=project_id,
                            output=output, path=path, format=format,
                            data_dir=data_dir)
    raise _fail(
        "invalid_arguments", f"未知的导出类型：{kind}",
        hint="支持 glossary / tm / style。",
        next_command="folith schema --json", exit_code=2)


__all__ = [
    "GLOSSARY_EXPORT_FORMATS",
    "TM_EXPORT_FORMATS",
    "STYLE_EXPORT_FORMATS",
    "export_asset",
    "export_glossary",
    "export_style",
    "export_tm",
]
