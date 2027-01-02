"""Format selection for working-draft exports (#1061).

``folith export JOB --working --format ...`` selects a subset of the existing
delivery products without rewriting the task's saved ``delivery_config``.
Formats are mapped onto the same delivery keys the export pipeline already
understands; only the selected products, their related reports and the delivery
manifest are written.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

MANIFEST_NAME = "delivery_manifest.json"

#: canonical token -> delivery key, produced assets, related reports and the
#: minimal source kind it can be produced from.
FORMAT_SPECS: Dict[str, Dict[str, Any]] = {
    "docx": {
        "key": "deliver_plain_docx",
        "assets": ("translation.docx",),
        "reports": ("docx_export_report.json",),
    },
    "bilingual-docx": {
        "key": "deliver_bilingual_docx",
        "assets": ("bilingual.docx",),
        "reports": (),
    },
    "pdf": {
        "key": "deliver_pdf",
        "assets": ("translation.pdf",),
        "reports": (),
    },
    "original-pdf": {
        "key": "deliver_original_pdf",
        "assets": ("original_layout.pdf",),
        "reports": ("original_layout_report.json",),
        "source": "pdf",
    },
    "original-docx": {
        "key": "deliver_original_docx",
        "assets": ("original_format.docx",),
        "reports": ("original_format_report.json",),
        "source": "docx",
    },
    "epub": {
        "key": "deliver_epub",
        "assets": ("translation.epub",),
        "reports": ("epub_export_report.json",),
    },
    "bilingual-epub": {
        "key": "deliver_bilingual_epub",
        "assets": ("bilingual.epub",),
        "reports": ("bilingual_epub_export_report.json",),
    },
    "markdown": {
        "key": "deliver_markdown",
        "assets": ("translation.md",),
        "reports": ("markdown_export_report.json",),
        "source": "markdown",
    },
    "original-tabular": {
        "key": "deliver_original_tabular",
        "assets": (),
        "reports": ("tabular_export_report.json",),
        "source": "tabular",
    },
    "terms-xlsx": {
        "key": "deliver_terms_xlsx",
        "assets": ("terms.xlsx",),
        "reports": (),
    },
    "evidence": {
        "key": "deliver_evidence",
        "assets": ("segment_evidence.jsonl",),
        "reports": (),
    },
    "tbx": {
        "key": "deliver_tbx",
        "assets": ("terms.tbx",),
        "reports": (),
    },
    "tmx": {
        "key": "deliver_tmx",
        "assets": ("memory.tmx",),
        "reports": (),
    },
    "jsonl": {
        "key": "deliver_jsonl",
        "assets": ("bilingual.jsonl",),
        "reports": (),
    },
    "annotated-docx": {
        "key": "enable_annotate",
        "assets": ("annotated_bilingual.docx",),
        "reports": (),
    },
    "review-report": {
        "key": "deliver_review_report",
        "assets": ("review_report.md",),
        "reports": (),
    },
    "report": {
        "key": "enable_report",
        "assets": ("report.md", "report.docx"),
        "reports": (),
        "requires": "report",
    },
    "cases": {
        "key": "deliver_cases",
        "assets": ("selected_cases.json",),
        "reports": (),
        "requires": "cases",
    },
    "academic-workspace": {
        "key": "deliver_academic_workspace",
        "assets": ("academic_workspace.zip",),
        "reports": (),
        "requires": "workspace",
    },
}

_ALIASES: Dict[str, str] = {
    "plain-docx": "docx",
    "translation-docx": "docx",
    "bilingual_docx": "bilingual-docx",
    "original-pdf": "original-pdf",
    "original-layout-pdf": "original-pdf",
    "original-pdf-layout": "original-pdf",
    "original-docx": "original-docx",
    "original-format-docx": "original-docx",
    "original-docx-format": "original-docx",
    "bilingual_epub": "bilingual-epub",
    "md": "markdown",
    "original-markdown": "markdown",
    "translation-md": "markdown",
    "tabular": "original-tabular",
    "original-csv": "original-tabular",
    "original-tsv": "original-tabular",
    "original-json": "original-tabular",
    "original-po": "original-tabular",
    "original-rpy": "original-tabular",
    "original-yaml": "original-tabular",
    "original-xlsx": "original-tabular",
    "bilingual_epub_docx": "bilingual-docx",
    "terms_xlsx": "terms-xlsx",
    "xlsx": "terms-xlsx",
    "terms": "terms-xlsx",
    "segment-evidence": "evidence",
    "evidence-jsonl": "evidence",
    "bilingual-jsonl": "jsonl",
    "annotated": "annotated-docx",
    "annotate": "annotated-docx",
    "review_report": "review-report",
    "practice-report": "report",
    "translation-report": "report",
    "enable-report": "report",
    "academic_workspace": "academic-workspace",
    "workspace": "academic-workspace",
    "selected-cases": "cases",
}


def _fail(code: str, message: str, **kw: Any):
    from folith.application.cli_run import CliCommandError  # noqa: PLC0415

    return CliCommandError(code, message, **kw)


def _canonical_token(raw: str) -> str:
    token = str(raw or "").strip().lower()
    token = token.replace("_", "-").replace(".", "-").replace(" ", "-")
    token = "-".join(part for part in token.split("-") if part)
    if token in FORMAT_SPECS:
        return token
    if token.startswith("deliver-"):
        candidate = token[len("deliver-"):]
        if candidate in FORMAT_SPECS:
            return candidate
        if candidate in _ALIASES:
            return _ALIASES[candidate]
    return _ALIASES.get(token, token)


def parse_formats(values: Optional[Sequence[str]]) -> Optional[List[str]]:
    """Parse ``--format`` values into canonical, deduplicated tokens.

    Both repeated flags and comma-separated values are accepted.  Unknown or
    empty tokens are rejected explicitly instead of being ignored.
    """
    if values is None:
        return None
    if isinstance(values, str):
        values = [values]
    tokens: List[str] = []
    for value in values:
        for part in str(value or "").split(","):
            raw = part.strip()
            if not raw:
                raise _fail(
                    "invalid_arguments",
                    "--format 不能为空；请指定一个或多个格式，例如 docx,tmx,tbx。",
                    hint="可用格式：" + ", ".join(FORMAT_SPECS),
                    next_command="folith schema export --json",
                )
            token = _canonical_token(raw)
            if token not in FORMAT_SPECS:
                raise _fail(
                    "invalid_arguments",
                    f"不支持的导出格式：{raw}。",
                    hint="可用格式：" + ", ".join(FORMAT_SPECS),
                    next_command="folith schema export --json",
                )
            if token not in tokens:
                tokens.append(token)
    if not tokens:
        raise _fail(
            "invalid_arguments",
            "--format 不能为空；请指定一个或多个格式，例如 docx,tmx,tbx。",
            hint="可用格式：" + ", ".join(FORMAT_SPECS),
            next_command="folith schema export --json",
        )
    return tokens


def _source_kind(state: Mapping[str, Any], job_id: str) -> tuple[str, bytes | None]:
    core = _core()
    filename = str(state.get("filename") or "")
    source = core.load_source(job_id)
    ext = Path(filename.replace("\\", "/")).suffix.lower()
    if core.original_layout_pdf_applicable(filename, source):
        return "pdf", source
    if core.original_format_docx_applicable(filename, source) or ext == ".docx":
        return "docx", source
    if ext in {".md", ".markdown"}:
        return "markdown", source
    from folith.tabular.pipeline import is_tabular_filename  # noqa: PLC0415
    if is_tabular_filename(filename):
        return "tabular", source
    return ext.lstrip(".") or "unknown", source


def _check_source_compatibility(spec: Mapping[str, Any], token: str,
                                state: Mapping[str, Any], job_id: str) -> None:
    required = spec.get("source")
    if not required:
        return
    kind, _source = _source_kind(state, job_id)
    ok = kind == required
    if required == "docx":
        ok = _core().original_format_docx_applicable(
            str(state.get("filename") or ""),
            _core().load_source(job_id)) or kind == "docx"
    if not ok:
        label = {
            "pdf": "PDF",
            "docx": "DOCX",
            "markdown": "Markdown",
            "tabular": "表格/键值（CSV/TSV/JSON/PO/RPY/YAML/XLSX）",
        }.get(required, required.upper())
        raise _fail(
            "invalid_arguments",
            f"格式 {token} 不适用于当前来源（仅支持 {label} 源文件）。",
            hint="去掉该格式，或改用与源文件匹配的交付格式。",
            next_command="folith schema export --json",
        )


def _check_available(spec: Mapping[str, Any], token: str, state: Mapping[str, Any],
                     job_id: str) -> None:
    requires = spec.get("requires")
    if requires == "report":
        if not str((state or {}).get("p3_md") or "").strip():
            raise _fail(
                "export_not_ready",
                f"格式 {token} 需要已生成的实践报告，但当前任务没有可导出的报告内容。",
                hint="先在桌面端生成实践报告，或去掉该格式。",
                next_command=f"folith status {job_id} --json",
            )
    elif requires == "cases":
        core = _core()
        if not core.load_academic_artifact(job_id, "selected_cases"):
            raise _fail(
                "export_not_ready",
                f"格式 {token} 需要已生成的案例候选，但当前任务没有可导出的案例候选。",
                hint="先在桌面端生成案例候选，或去掉该格式。",
                next_command=f"folith status {job_id} --json",
            )
    elif requires == "workspace":
        from folith import academic_writer  # noqa: PLC0415

        core = _core()
        root = core.job_dir(job_id)
        names = ("research_model", "argument_plan", "selected_cases", "outline",
                 "case_analysis_plans", "human_evidence_questions")
        if not any((root / academic_writer.ARTIFACT_FILES[name]).is_file()
                   for name in names):
            raise _fail(
                "export_not_ready",
                f"格式 {token} 需要已生成的学术写作工作区，但当前任务没有可导出的内容。",
                hint="先在桌面端生成学术写作工作区，或去掉该格式。",
                next_command=f"folith status {job_id} --json",
            )


def _core():
    import core  # noqa: PLC0415

    return core


def resolve_formats(formats: Sequence[str]) -> List[str]:
    tokens: List[str] = []
    for raw in formats or []:
        token = _canonical_token(str(raw))
        if token not in FORMAT_SPECS:
            raise _fail(
                "invalid_arguments",
                f"不支持的导出格式：{raw}。",
                hint="可用格式：" + ", ".join(FORMAT_SPECS),
                next_command="folith schema export --json",
            )
        if token not in tokens:
            tokens.append(token)
    return tokens


def _spec_assets(token: str, spec: Mapping[str, Any], state: Mapping[str, Any]) -> tuple[str, ...]:
    if token == "original-tabular":
        from folith.tabular.export import tabular_asset_name  # noqa: PLC0415
        return (tabular_asset_name(str((state or {}).get("filename") or "")),)
    return tuple(spec.get("assets") or ())


def format_selection(state: Mapping[str, Any], job_id: str,
                     formats: Sequence[str]) -> Dict[str, Any]:
    """Resolve a working-draft format selection without touching task state."""
    tokens = resolve_formats(formats)
    core = _core()
    config = {key: False for key in core.DELIVERY_CONFIG_DEFAULTS}
    names: List[str] = []
    for token in tokens:
        spec = FORMAT_SPECS[token]
        _check_source_compatibility(spec, token, state, job_id)
        _check_available(spec, token, state, job_id)
        key = str(spec["key"])
        if key not in config:
            raise _fail(
                "invalid_arguments", f"内部交付格式键不存在：{key}。",
                next_command="folith schema export --json",
            )
        config[key] = True
        names.extend(_spec_assets(token, spec, state))
        names.extend(spec["reports"])
    names.append(MANIFEST_NAME)
    return {
        "formats": tokens,
        "delivery_config": config,
        "expected_names": sorted(dict.fromkeys(names)),
    }


def snapshot_format_selection(state: Mapping[str, Any], job_id: str, version: int,
                              formats: Sequence[str],
                              manifest_assets: Sequence[Mapping[str, Any]]
                              ) -> Dict[str, Any]:
    """Resolve formats for a frozen snapshot against its existing assets only."""
    tokens = resolve_formats(formats)
    available = {str(item.get("name") or "") for item in manifest_assets
                 if isinstance(item, Mapping) and item.get("name")}
    allowed: List[str] = [MANIFEST_NAME]
    missing: List[str] = []
    for token in tokens:
        spec = FORMAT_SPECS[token]
        _check_source_compatibility(spec, token, state, job_id)
        spec_assets = _spec_assets(token, spec, state)
        for name in spec_assets:
            if name not in available:
                missing.append(name)
        allowed.extend(spec_assets)
        allowed.extend(spec["reports"])
    if missing:
        raise _fail(
            "export_not_ready",
            f"冻结快照 v{int(version)} 不包含所选格式所需的文件："
            + "、".join(sorted(dict.fromkeys(missing))),
            hint="按原冻结版本的全部文件导出，或重新生成交付后再导出。",
            next_command=f"folith snapshots {job_id} --json",
        )
    allowed = sorted(dict.fromkeys(allowed))
    return {
        "formats": tokens,
        "allowed_names": allowed,
    }


def finalize_selected_bundle(bundle: Mapping[str, bytes], expected_names: Sequence[str],
                             source_name: str) -> tuple[Dict[str, bytes], List[str]]:
    """Keep only selected products, their reports and a matching manifest."""
    missing = [name for name in expected_names
               if not isinstance(bundle.get(name), bytes)]
    filtered = {name: bytes(bundle[name]) for name in expected_names
                if isinstance(bundle.get(name), bytes)}
    manifest_bytes = filtered.get(MANIFEST_NAME)
    if manifest_bytes is not None:
        try:
            import json
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            manifest = None
        if isinstance(manifest, dict):
            manifest["generated_assets"] = sorted(filtered)
            filtered[MANIFEST_NAME] = (
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
            ).encode("utf-8")
    if missing:
        from folith.application import cli_run  # noqa: PLC0415

        named = sorted(cli_run._filename(source_name, name) for name in missing)
        raise _fail(
            "export_not_ready",
            "以下文件没有生成，未导出任何内容：" + "、".join(named),
            hint="处理阻塞项或检查任务配置后重试。",
        )
    return filtered, missing
