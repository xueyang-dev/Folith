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

import hashlib
import json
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


def _configured_plan(state: Dict[str, Any], job_id: str) -> tuple[List[str], set[str]]:
    from folith.engine._link import core as _c

    configured = state.get("delivery_config")
    config = _c.normalize_delivery_config(
        configured or {}, enable_report=state.get("report_enabled", False),
        enable_annotate=state.get("enable_annotate", False))
    names: List[str] = []
    optional: set[str] = set()

    def add(*items: str, is_optional: bool = False) -> None:
        for item in items:
            if not item:
                continue
            if item not in names:
                names.append(item)
            if is_optional:
                optional.add(item)

    if state.get("source_cleanup_done"):
        add("source_cleanup.json")
    if state.get("p2_done") and state.get("pairs"):
        if config["deliver_plain_docx"]:
            add("translation.docx", "docx_export_report.json")
        if config.get("deliver_original_docx"):
            is_docx, _is_pdf = _source_applicable(state.get("filename"))
            if is_docx:
                add("original_format.docx", "original_format_report.json",
                    is_optional=True)
        if config["deliver_bilingual_docx"]:
            add("bilingual.docx")
        if config["deliver_pdf"]:
            add("translation.pdf")
        if config["deliver_original_pdf"]:
            _is_docx, is_pdf = _source_applicable(state.get("filename"))
            if is_pdf:
                add("original_layout.pdf", "original_layout_report.json",
                    is_optional=True)
        if config["deliver_epub"]:
            add("translation.epub", "epub_export_report.json",
                is_optional=True)
        if config["deliver_bilingual_epub"]:
            add("bilingual.epub", "bilingual_epub_export_report.json",
                is_optional=True)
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
        add("academic_workspace.zip", is_optional=True)
    if config["enable_report"] and state.get("p3_md"):
        add("report.md")
        if _report_docx_expected(state, job_id):
            add("report.docx", is_optional=True)
    add("delivery_manifest.json")
    return names, optional


def _legacy_plan(state: Dict[str, Any], job_id: str) -> tuple[List[str], set[str]]:
    from folith.engine._link import core as _c

    names: List[str] = []
    optional: set[str] = set()

    def add(*items: str, is_optional: bool = False) -> None:
        for item in items:
            if not item:
                continue
            if item not in names:
                names.append(item)
            if is_optional:
                optional.add(item)

    if state.get("p1_done") and state.get("paras"):
        add("stage1_cleaned.docx")
    if state.get("source_cleanup_done"):
        add("source_cleanup.json")
    if state.get("auto_terms"):
        add("auto_terms.xlsx")
    if state.get("p2_done") and state.get("pairs"):
        add("stage2_bilingual.docx")
    if state.get("p3_md"):
        add("stage3_report.docx", is_optional=True)
    add("terms.tbx", "memory.tmx", "bilingual.jsonl")
    excluded = _c.excluded_segments_manifest(state)
    if excluded.get("count"):
        add("excluded_segments.md", "excluded_segments.json")
    if state.get("p2_done"):
        add("segment_evidence.jsonl")
        if state.get("findings"):
            add("review_report.md")
    add("delivery_manifest.json")
    return names, optional


def _expected_plan(state: Dict[str, Any], job_id: str) -> tuple[List[str], set[str]]:
    configured = state.get("delivery_config")
    if isinstance(configured, dict) and configured:
        return _configured_plan(state, job_id)
    return _legacy_plan(state, job_id)


def expected_asset_names(state: Dict[str, Any], job_id: str) -> List[str]:
    return _expected_plan(state, job_id)[0]


def plan_export(state: Dict[str, Any], job_id: str, destination: str | os.PathLike[str],
                config: Any = None) -> Dict[str, Any]:
    """Return a build-free plan for exporting the current working translation."""
    if not state.get("p2_done"):
        raise ExportError("这个任务还没有可导出的译文。")
    dest_dir = Path(destination).expanduser()
    source_name = str(state.get("filename") or "")
    asset_names, optional_assets = _expected_plan(state, job_id)
    names = [delivery_file_name(source_name, name) for name in asset_names]
    optional = [delivery_file_name(source_name, name)
                for name in asset_names if name in optional_assets]
    conflicts = sorted(name for name in names if (dest_dir / name).exists())
    return {
        "destination": dest_dir,
        "missing": [],
        "conflicts": conflicts,
        "names": names,
        "optional": optional,
        "revision": int(state.get("snapshot_revision") or 0),
    }


def _disk_revision(job_id: str) -> int:
    from folith.engine._link import core as _c

    revision = None
    try:
        revision = _c._job_repo.snapshot_revision(job_id)
    except Exception:  # noqa: BLE001 - fall back to loading the state
        revision = None
    if revision is None:
        try:
            revision = (_c.load_job_state(job_id) or {}).get("snapshot_revision")
        except Exception:  # noqa: BLE001
            revision = None
    try:
        return int(revision or 0)
    except (TypeError, ValueError):
        return 0


def _content_fingerprint(state: Dict[str, Any]) -> str:
    """Hash the inputs that change the exported bytes, not build bookkeeping."""
    from folith import models

    payload = {
        "pairs": [
            [pair.get("source"), pair.get("target"), bool(pair.get("target_is_json"))]
            for pair in state.get("pairs") or [] if isinstance(pair, dict)
        ],
        "paras": list(state.get("paras") or []),
        "glossary": models.normalize_glossary(state.get("glossary") or []),
        "delivery_config": state.get("delivery_config"),
        "annotations": state.get("annotations") or {},
        "p3_md": state.get("p3_md") or "",
        "target_lang": state.get("target_lang"),
        "source_lang": state.get("source_lang"),
        "document_profile": state.get("document_profile"),
        "source_links": (state.get("extraction_report") or {}).get("source_links"),
        "source_cleanup": state.get("source_cleanup"),
        "source_cleanup_done": bool(state.get("source_cleanup_done")),
        "excluded_segments": state.get("excluded_segments") or [],
        "report_enabled": bool(state.get("report_enabled")),
        "enable_annotate": bool(state.get("enable_annotate")),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.blake2b(raw.encode("utf-8"), digest_size=16).hexdigest()


def _rollback(backups: Sequence[tuple[Path, Optional[Path]]]) -> None:
    for target, backup in reversed(backups):
        try:
            if backup is not None:
                os.replace(backup, target)
            else:
                target.unlink(missing_ok=True)
        except OSError:
            # Best effort: keep the backup file if Windows still holds the
            # target; the caller reports the original failure.
            continue


def _write_all_atomically(
    dest_dir: Path,
    planned: Sequence[tuple[str, bytes]],
    *,
    cancel_check: Any = None,
) -> List[Path]:
    """Stage, back up, replace; any failure restores every original target."""
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ExportError(f"无法创建导出目录：{exc}") from exc

    def cancelled() -> bool:
        return bool(cancel_check is not None and cancel_check())

    staged: List[tuple[Path, Path]] = []
    backups: List[tuple[Path, Optional[Path]]] = []
    committed = False
    try:
        for name, data in planned:
            if cancelled():
                raise ExportError("已取消导出，未写出任何文件。")
            fd, tmp = tempfile.mkstemp(
                prefix=f".{name}.", suffix=".part", dir=str(dest_dir))
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            staged.append((Path(tmp), dest_dir / name))
        if cancelled():
            raise ExportError("已取消导出，未写出任何文件。")
        for _tmp, target in staged:
            if target.exists():
                fd, backup_name = tempfile.mkstemp(
                    prefix=f".{target.name}.", suffix=".bak",
                    dir=str(dest_dir))
                os.close(fd)
                os.replace(target, backup_name)
                backups.append((target, Path(backup_name)))
            else:
                backups.append((target, None))
        if cancelled():
            raise ExportError("已取消导出，未写出任何文件。")
        written: List[Path] = []
        for tmp, target in staged:
            if cancelled():
                raise ExportError("已取消导出，未写出任何文件。")
            os.replace(tmp, target)
            written.append(target)
        committed = True
        return written
    except ExportError:
        raise
    except OSError as exc:
        raise ExportError(f"无法写入导出文件：{exc}") from exc
    finally:
        if not committed:
            _rollback(backups)
        else:
            for _target, backup in backups:
                if backup is not None:
                    try:
                        backup.unlink()
                    except OSError:
                        pass
        for tmp, _target in staged:
            try:
                tmp.unlink(missing_ok=True)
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
    optional_names: Optional[Iterable[str]] = None,
    plan: Optional[Dict[str, Any]] = None,
    cancel_check: Any = None,
) -> List[Path]:
    """Build once, check the confirmed plan, then write transactionally."""
    if isinstance(plan, dict):
        expected_revision = plan.get("revision", expected_revision)
        expected_names = plan.get("names", expected_names)
        expected_conflicts = plan.get("conflicts", expected_conflicts)
        optional_names = plan.get("optional", optional_names)
    if not state.get("p2_done"):
        raise ExportError("这个任务还没有可导出的译文。")
    start_revision = int(state.get("snapshot_revision") or 0)
    start_content = _content_fingerprint(state)
    if expected_revision is not None and start_revision != int(expected_revision):
        raise ExportError("任务内容在确认导出后已更新，请重新导出。")
    if cancel_check is not None and cancel_check():
        raise ExportError("已取消导出，未写出任何文件。")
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

    if expected_revision is not None:
        # Re-read after the (potentially long) build.  A build may save its own
        # report artifacts and advance the revision; only a changed translation
        # content is a user edit that invalidates the bundle.
        current_revision = _disk_revision(job_id)
        if current_revision != int(expected_revision):
            current_state = _c.load_job_state(job_id) or {}
            if _content_fingerprint(current_state) != start_content:
                raise ExportError("任务内容在确认导出后已更新，请重新导出。")
    if cancel_check is not None and cancel_check():
        raise ExportError("已取消导出，未写出任何文件。")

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
        produced = set(names)
        expected = set(expected_names)
        optional = set(optional_names or [])
        unexpected = sorted(produced - expected)
        if unexpected:
            raise ExportError(
                "导出文件列表在确认后已变化，未写出任何内容："
                + "、".join(unexpected) + "。请重新导出。")
        missing_expected = sorted((expected - optional) - produced)
        if missing_expected:
            raise ExportError(
                "以下计划内文件没有生成，未导出任何内容："
                + "、".join(missing_expected) + "。请重新导出。")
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
        dest_dir,
        [(delivery_file_name(source_name, name), data) for name, data in planned],
        cancel_check=cancel_check,
    )
