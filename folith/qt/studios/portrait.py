"""Folded-page studio member portraits and 4-frame action sprites."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage, QPixmap

from folith.desktop import paths as desktop_paths

#: Number of horizontal frames packed into each ``folith/resources/studio/<role>_sheet.png``.
FRAME_COUNT = 4
#: Valid studio member sprite roles.
ROLES = ("details", "terms", "translate", "review", "deliver")


@lru_cache(maxsize=16)
def _sheet_image(role: str, mode: str) -> QImage:
    key = role if role in ROLES else "translate"
    path = desktop_paths.resource_path("folith", "resources", "studio", f"{key}_sheet.png")
    image = QImage(str(path)).convertToFormat(QImage.Format.Format_ARGB32)
    if image.isNull() or mode != "dark":
        return image
    # Gently soften pure-white paper highlights on graphite dark surfaces.
    w, h = image.width(), image.height()
    for y in range(h):
        for x in range(w):
            c = image.pixelColor(x, y)
            if c.alpha() > 200 and c.red() >= 238 and c.green() >= 238 and c.blue() >= 238:
                image.setPixelColor(
                    x, y, QColor(round(c.red() * 0.91), round(c.green() * 0.92), round(c.blue() * 0.94), c.alpha())
                )
    return image


@lru_cache(maxsize=160)
def portrait(role: str, height: int, dpi: float, mode: str, frame: int = 0) -> QPixmap:
    """Return one crisp DPR-scaled sprite frame for ``role`` at ``height`` logical pixels."""
    sheet = _sheet_image(role, mode)
    if sheet.isNull():
        return QPixmap()
    idx = max(0, min(FRAME_COUNT - 1, int(frame)))
    frame_w = sheet.width() // FRAME_COUNT
    frame_h = sheet.height()
    cropped = sheet.copy(QRect(idx * frame_w, 0, frame_w, frame_h))
    target_h = max(1, round(height * dpi))
    scaled = cropped.scaledToHeight(target_h, Qt.TransformationMode.SmoothTransformation)
    pixmap = QPixmap.fromImage(scaled)
    pixmap.setDevicePixelRatio(dpi)
    return pixmap
