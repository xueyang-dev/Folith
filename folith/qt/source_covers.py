"""书里自带的封面：EPUB 的封面图、PDF 的第一页。

任务库、「继续上次」、准备页和交付页的 :class:`folith.qt.library_cover.BookCover` 都先画
书名封面，后台读到原书封面后再换上；没有封面的书、DOCX 和纯文本一直用书名封面。
读文件用 :mod:`folith.qt.thumbnails` 现成的解析与后台缓存，不碰任务数据。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from . import thumbnails

#: 最宽的封面约 200px，按 Retina 两倍存；再大只费内存。
COVER_WIDTH = 400
FORMATS = ("EPUB", "PDF")

_LOADER: thumbnails.PreviewLoader | None = None


def render_cover(source: Path, fmt: str) -> QImage | None:
    """读一本书自带的封面；没有就返回 ``None``（继续用书名封面）。在后台线程里跑。"""
    data = Path(source).read_bytes()
    image = (thumbnails._epub_cover(data) if fmt == "EPUB"
             else thumbnails._pdf_first_page(data, COVER_WIDTH) if fmt == "PDF" else None)
    if image is None or image.isNull() or min(image.width(), image.height()) < 2:
        return None
    if image.width() > COVER_WIDTH:
        image = image.scaledToWidth(COVER_WIDTH, Qt.TransformationMode.SmoothTransformation)
    return image


def loader() -> thumbnails.PreviewLoader:
    """进程内唯一的加载器：封面在各页之间共用，回到任务库不用重读。"""
    global _LOADER
    if _LOADER is None:
        _LOADER = thumbnails.PreviewLoader(render=render_cover)
    return _LOADER


def request(job_id: str, fmt: str) -> QImage | None:
    """已经读到就返回封面；否则排队，读完由 ``loader().ready`` 通知。"""
    if fmt not in FORMATS or not job_id:
        return None
    from . import adapter

    return loader().request(job_id, adapter.source_path(job_id), fmt)
