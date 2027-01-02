"""Top-level dispatcher: decide which converter to call and build the record.

All converters return ``(epub_bytes, record)``.  The record has a stable shape
that the import pipeline stores alongside the task and the followup panel reads
to populate the import-scope explanation.
"""
from __future__ import annotations

import io
import zipfile

from .fb2 import convert_fb2
from .kepub import convert_kepub
from .htmlconv import convert_html
from .epub_builder import EbookConvertError, attach_record

# ---------------------------------------------------------------------------
# Public suffix list — single authority, imported by job_config
# ---------------------------------------------------------------------------

#: Lower-cased suffixes this package can convert to EPUB.
#: ``.fb2.zip`` is tested as a compound suffix before the normal check.
CONVERTIBLE_SUFFIXES: tuple[str, ...] = (
    ".fb2",
    ".fb2.zip",
    ".kepub",
    ".html",
    ".htm",
)

# Safety limits (unpacked bytes, entry count, compression ratio)
_MAX_UNPACKED = 256 * 1024 * 1024  # 256 MiB
_MAX_ZIP_ENTRIES = 4096
_MAX_RATIO = 200  # compressed × ratio must not exceed unpacked limit

# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def convert_to_epub(filename: str, data: bytes) -> tuple[bytes, dict]:
    """Convert *data* to internal EPUB bytes and return a structured record.

    Parameters
    ----------
    filename:
        Original file name; used only for format detection and the record.
    data:
        Raw file bytes.

    Returns
    -------
    epub_bytes:
        A minimal, well-formed EPUB 3 archive ready for the normal import
        pipeline.
    record:
        A plain dict with keys: ``format``, ``encoding``, ``title``, ``author``,
        ``language``, ``paragraphs``, ``chapters``, ``images_kept``,
        ``dropped`` (list of ``{kind, count}`` dicts) and ``notes``
        (human-readable strings).  It is also stored inside the EPUB.

    Raises :class:`EbookConvertError` when the file cannot be converted.
    """
    lower = filename.lower()
    _check_zip_safety(lower, data)

    try:
        if lower.endswith(".fb2.zip"):
            epub_bytes, record = _unzip_fb2_and_convert(data)
        elif lower.endswith(".fb2"):
            epub_bytes, record = convert_fb2(data)
        elif lower.endswith(".kepub"):
            epub_bytes, record = convert_kepub(data)
        elif lower.endswith((".html", ".htm")):
            epub_bytes, record = convert_html(data)
        else:
            raise EbookConvertError(
                f"不支持的格式：{filename}；"
                f"本模块只处理 {', '.join(CONVERTIBLE_SUFFIXES)} 文件。"
            )
    except EbookConvertError:
        raise
    except Exception as exc:
        raise EbookConvertError(f"转换失败：{exc}") from exc

    return attach_record(epub_bytes, record), record


def imported_filename(filename: str) -> str:
    """The name a file has once imported: converted formats become ``.epub``."""
    lower = filename.lower()
    for suffix in sorted(CONVERTIBLE_SUFFIXES, key=len, reverse=True):
        if lower.endswith(suffix):
            return filename[:-len(suffix)] + ".epub"
    return filename


def import_bytes(filename: str, data: bytes) -> bytes:
    """What a task stores for this file: the converted book, or *data* as it is.

    Converting where the file is read keeps every later step (cover, outline,
    context, export) on one format.  The user's own file is never changed.
    """
    if imported_filename(filename) == filename:
        return data
    return convert_to_epub(filename, data)[0]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _check_zip_safety(lower: str, data: bytes) -> None:
    """Raise EbookConvertError for zip bombs, DRM and oversized archives."""
    if not (lower.endswith(".fb2.zip") or lower.endswith(".kepub")):
        return
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            entries = zf.infolist()
            if len(entries) > _MAX_ZIP_ENTRIES:
                raise EbookConvertError(
                    f"压缩包条目数 {len(entries)} 超出上限 {_MAX_ZIP_ENTRIES}，拒绝解压。"
                )
            total_uncompressed = sum(e.file_size for e in entries)
            if total_uncompressed > _MAX_UNPACKED:
                raise EbookConvertError(
                    f"解压后预计体积 {total_uncompressed // (1024*1024)} MiB 超出上限 "
                    f"{_MAX_UNPACKED // (1024*1024)} MiB，拒绝解压。"
                )
            for entry in entries:
                if entry.compress_size > 0:
                    ratio = entry.file_size // entry.compress_size
                    if ratio > _MAX_RATIO:
                        raise EbookConvertError(
                            f"条目 {entry.filename!r} 压缩比 {ratio} 超出上限 {_MAX_RATIO}，"
                            "可能是压缩炸弹，拒绝解压。"
                        )
                # path traversal guard: reject absolute paths and any ".." component
                name = entry.filename.replace("\\", "/")
                parts = name.split("/")
                if any(part == ".." for part in parts) or (parts and parts[0] == ""):
                    raise EbookConvertError(
                        f"压缩包条目含路径穿越：{entry.filename!r}，拒绝解压。"
                    )
    except EbookConvertError:
        raise
    except zipfile.BadZipFile as exc:
        raise EbookConvertError(f"压缩包损坏：{exc}") from exc


def _unzip_fb2_and_convert(data: bytes) -> tuple[bytes, dict]:
    """Extract a single .fb2 from a .fb2.zip, then convert it."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        fb2_names = [n for n in zf.namelist() if n.lower().endswith(".fb2")]
        if not fb2_names:
            raise EbookConvertError(".fb2.zip 内没有找到 .fb2 文件。")
        if len(fb2_names) > 1:
            raise EbookConvertError(
                f".fb2.zip 内有 {len(fb2_names)} 本书，请解压后逐本导入。")
        fb2_data = zf.read(fb2_names[0])
    epub_bytes, record = convert_fb2(fb2_data)
    record["format"] = "fb2.zip"
    record.setdefault("notes", []).insert(
        0, f"已从 .fb2.zip 解压 {fb2_names[0]} 并转换。"
    )
    return epub_bytes, record
