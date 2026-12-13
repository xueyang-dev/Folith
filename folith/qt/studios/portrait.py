"""Folded-page studio member portraits rendered from bundled vector SVGs."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from folith.desktop import paths as desktop_paths

#: Native SVG viewBox dimensions (`folith/resources/studio/<role>.svg`).
VIEWBOX_WIDTH = 160.0
VIEWBOX_HEIGHT = 136.0
ASPECT = VIEWBOX_WIDTH / VIEWBOX_HEIGHT

#: Valid studio member SVG roles.
ROLES = ("details", "terms", "translate", "review", "deliver")


@lru_cache(maxsize=8)
def _svg_source(role: str) -> str:
    path = desktop_paths.resource_path("folith", "resources", "studio", f"{role}.svg")
    return path.read_text(encoding="utf-8")


@lru_cache(maxsize=40)
def portrait(role: str, height: int, dpi: float, mode: str) -> QPixmap:
    """Render one bundled SVG mascot at ``height`` logical pixels for ``dpi`` and ``mode``."""
    source = _svg_source(role if role in ROLES else "translate")
    if mode == "dark":
        # Soften pure-white paper body on graphite dark surfaces while keeping accents crisp.
        source = source.replace('fill="#FFFFFF" stroke="#0F1D3A"', 'fill="#E5E7EC" stroke="#0F1D3A"')
        source = source.replace('fill="#FFFFFF" fill-opacity="0.7"', 'fill="#E5E7EC" fill-opacity="0.7"')
    width = round(height * ASPECT)
    image = QPixmap(max(1, round(width * dpi)), max(1, round(height * dpi)))
    image.setDevicePixelRatio(dpi)
    image.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(source.encode("utf-8")))
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(painter, QRectF(0.0, 0.0, float(width), float(height)))
    painter.end()
    return image
