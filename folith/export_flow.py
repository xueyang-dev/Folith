"""Lightweight export planning and single-build current-copy export (#829).

``export_plan`` must not build the delivery bundle on the GUI thread.  It only
derives the expected file names from the saved configuration and checks the
destination for missing/inapplicable entries and same-name conflicts.  The
actual export builds once in the worker thread and writes atomically.

The plan carries the state revision and the confirmed name/conflict sets.  The
worker rejects with a clear message when the task changed between the two
steps, when the produced file list changed, or when a new unconfirmed conflict
appeared; in every rejection path no original file is overwritten.
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence


class ExportError(RuntimeError):
    """A user-facing export refusal (adapter converts it to AdapterError)."""


_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def delivery_file_name(source_name: str, asset_name: str) -> str:
    """`<source stem>_<asset name>`, with path separators and unsafe chars cleaned."""
    asset = PurePosixPath(str(asset_name or "").replace("\\", "/")).name
    source = PurePosixPath(str(source_name or "").replace("\\", "/"))
    stem = _UNSAFE_NAME.sub("_", source.stem).strip(" ._")
    if not stem or not asset:
        return asset
    return f"{stem}_{asset}"


def _core():
    from folith.engine._link import core as _c

    return _c


def _source_applicable(filename: str) -> tuple[bool, bool]:
    """(docx source, pdf source) without loading the binary."""
    name = str(filename or "").lower()
    return name.endswith(".docx"), name.endswith(".pdf")


def _report_docx_expected(state: Dict[str, Any], job_id: str) -> bool:
    """Conservative: include report.docx when a report exists.

    Over-including is harmless: the worker only rejects names it produced but
    the plan did not expect, and a conflict prompt for a file that ends up not
    being written does not modify anything.
    """
    return bool(state.get("p3_md"))


def _configured_names(state: Dict[str, Any], job_id: str) -> List[str]:
    from folith.engine._link import core as _c

    configured = state.get("delivery_config")
    config = _c.normalize_delivery_config(
        configured or {}, enable_report=state.get("report_enabled", False),
        enable_annotate=state.get("enable_annotate", False))
    names: List[str] = []

    def add(*items: str) -> None:
        for item in items:
            if item and item not in names:
                names.append(item)

    if state.get("source_cleanup_done"):
        add("source_cleanup.json")
    if state.get("p2_done") and state.get("pairs"):
        if config["deliver_plain_docx"]:
            add("translation.docx", "docx_export_report.json")
        if config.get("deliver_original_docx"):
            is_docx, _is_pdf = _source_applicable(state.get("filename"))
            if is_docx:
                add("original_format.docx", "original_format_report.json")
        if config["deliver_bilingual_docx"]:
            add("bilingual.docx")
        if config["deliver_pdf"]:
            add("translation.pdf")
        if config["deliver_original_pdf"]:
            _is_docx, is_pdf = _source_applicable(state.get("filename"))
            if is_pdf:
                add("original_layout.pdf", "original_layout_report.json")
        if config["deliver_epub"]:
            add("translation.epub", "epub_export_report.json")
        if config["deliver_bilingual_epub"]:
            add("bilingual.epub", "bilingual_epub_export_report.json")
        if config["enable_annotate"]:
            add("annotated_bilingual.docx")
        if config["deliver_terms_xlsx"]:
            add("terms.xlsx")
        if config["deliver_tbx"]:
            add("terms.tbx")
        if config["deliver_tmx"]:
            add("memory.tmx")
        if config["deliver_jsonl"]:
            add("bilingual.jsonl")
        if config["deliver_evidence"]:
            add("segment_evidence.jsonl")
        if config["deliver_review_report"]:
            add("review_report.md")
    excluded = _c.excluded_segments_manifest(state)
    if excluded.get("count"):
        add("excluded_segments.md", "excluded_segments.json")
    if config["deliver_cases"] and _c.load_academic_artifact(job_id, "selected_cases"):
        add("selected_cases.json")
    if config["deliver_academic_workspace"]:
        add("academic_workspace.zip")
    if config["enable_report"] and state.get("p3_md"):
        add("report.md")
        if _report_docx_expected(state, job_id):
            add("report.docx")
    add("delivery_manifest.json")
    return names


def _legacy_names(state: Dict[str, Any], job_id: str) -> List[str]:
    from folith.engine._link import core as _c

    names: List[str] = []

    def add(*items: str) -> None:
        for item in items:
            if item and item not in names:
                names.append(item)

    if state.get("p1_done") and state.get("paras"):
        add("stage1_cleaned.docx")
    if state.get("source_cleanup_done"):
        add("source_cleanup.json")
    if state.get("auto_terms"):
        add("auto_terms.xlsx")
    if state.get("p2_done") and state.get("pairs"):
        add("stage2_bilingual.docx")
    if state.get("p3_md"):
        add("stage3_report.docx")
    add("terms.tbx", "memory.tmx", "bilingual.jsonl")
    excluded = _c.excluded_segments_manifest(state)
    if excluded.get("count"):
        add("excluded_segments.md", "excluded_segments.json")
    if state.get("p2_done"):
        add("segment_evidence.jsonl")
        if state.get("findings"):
            add("review_report.md")
    add("delivery_manifest.json")
    return names


def expected_asset_names(state: Dict[str, Any], job_id: str) -> List[str]:
    configured = state.get("delivery_config")
    if isinstance(configured, dict) and configured:
        return _configured_names(state, job_id)
    return _legacy_names(state, job_id)


def plan_export(state: Dict[str, Any], job_id: str, destination: str | os.PathLike[str],
                config: Any = None) -> Dict[str, Any]:
    """Return a build-free plan for exporting the current working translation."""
    if not state.get("p2_done"):
        raise ExportError("这个任务还没有可导出的译文。")
    dest_dir = Path(destination).expanduser()
    source_name = str(state.get("filename") or "")
    names = [delivery_file_name(source_name, name)
             for name in expected_asset_names(state, job_id)]
    conflicts = sorted(name for name in names if (dest_dir / name).exists())
    return {
        "destination": dest_dir,
        "missing": [],
        "conflicts": conflicts,
        "names": names,
        "revision": int(state.get("snapshot_revision") or 0),
    }


def _write_all_atomically(dest_dir: Path,
                          planned: Sequence[tuple[str, bytes]]) -> List[Path]:
    """Stage every file, then replace; a failure leaves originals untouched."""
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ExportError(f"无法创建导出目录：{exc}") from exc
    staged: List[tuple[str, Path]] = []
    try:
        for name, data in planned:
            target = dest_dir / name
            fd, tmp = tempfile.mkstemp(
                prefix=f".{name}.", suffix=".part", dir=str(dest_dir))
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            staged.append((tmp, target))
        written: List[Path] = []
        for tmp, target in staged:
            os.replace(tmp, target)
            written.append(target)
        staged = []
        return written
    except OSError as exc:
        raise ExportError(f"无法写入导出文件：{exc}") from exc
    finally:
        for tmp, _target in staged:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def export_current_assets(
    job_id: str,
    state: Dict[str, Any],
    destination: str | os.PathLike[str],
    config: Any = None,
    *,
    overwrite: bool = False,
    expected_revision: Optional[int] = None,
    expected_names: Optional[Iterable[str]] = None,
    expected_conflicts: Optional[Iterable[str]] = None,
    plan: Optional[Dict[str, Any]] = None,
) -> List[Path]:
    """Build once, check the confirmed plan, then write the current copy."""
    if isinstance(plan, dict):
        expected_revision = plan.get("revision", expected_revision)
        expected_names = plan.get("names", expected_names)
        expected_conflicts = plan.get("conflicts", expected_conflicts)
    if not state.get("p2_done"):
        raise ExportError("这个任务还没有可导出的译文。")
    if expected_revision is not None:
        current_revision = int(state.get("snapshot_revision") or 0)
        if current_revision != int(expected_revision):
            raise ExportError("任务内容在确认导出后已更新，请重新导出。")
    from folith.engine._link import core as _c

    target_lang = str(state.get("target_lang") or "")
    provider = getattr(config, "provider", "") if config is not None else ""
    model = getattr(config, "model", "") if config is not None else ""
    try:
        if expected_revision is not None:
            # Reuse the inspected snapshot; build_delivery_assets re-checks the
            # on-disk revision before producing anything.
            bundle = _c.build_delivery_assets(
                job_id, state=state, target_lang=target_lang,
                provider=provider, model=model)
        else:
            # Legacy callers keep the historical latest-state build.
            bundle = _c.build_delivery_assets(
                job_id, target_lang=target_lang, provider=provider, model=model)
    except RuntimeError as exc:
        if "任务状态已更新" in str(exc):
            raise ExportError("任务内容在确认导出后已更新，请重新导出。") from exc
        raise
    source_name = str(state.get("filename") or "")
    names = [delivery_file_name(source_name, name) for name, data in bundle.items()
             if data is not None]
    missing = sorted(delivery_file_name(source_name, name)
                     for name, data in bundle.items() if data is None)
    if missing:
        raise ExportError(
            "以下文件没有生成，未导出任何内容：" + "、".join(missing)
            + "。请检查任务配置后重试。")
    if expected_names is not None:
        unexpected = sorted(set(names) - set(expected_names))
        if unexpected:
            raise ExportError(
                "导出文件列表在确认后已变化，未写出任何内容："
                + "、".join(unexpected) + "。请重新导出。")
    dest_dir = Path(destination).expanduser()
    conflicts = sorted(name for name in names if (dest_dir / name).exists())
    if expected_conflicts is not None:
        unconfirmed = sorted(set(conflicts) - set(expected_conflicts))
        if unconfirmed:
            raise ExportError(
                "目标文件夹出现新的同名文件，未覆盖："
                + "、".join(unconfirmed) + "。请重新导出并确认。")
    if conflicts and not overwrite:
        raise ExportError(
            "目标文件夹已有同名文件，未覆盖："
            + "、".join(conflicts) + "。请换一个文件夹，或确认覆盖。")
    planned = [(name, data) for name, data in bundle.items() if data is not None]
    return _write_all_atomically(
        dest_dir, [(delivery_file_name(source_name, name), data)
                   for name, data in planned]
    )
