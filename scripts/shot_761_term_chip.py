"""Render #761 screenshots: two-row TermChip, zh/en/ar(RTL), light/dark, 980 px.

Headless (QT_QPA_PLATFORM=offscreen); synthetic terms only, no job data.
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from folith.qt import i18n, style
from folith.qt.segment_assist import TermChip

OUT = sys.argv[1] if len(sys.argv) > 1 else "."

TERMS = [
    ("Crown Colophon International Publishing Group", "皇冠版权页国际出版集团", 12),
    ("Bibliothèque nationale de France", "法国国家图书馆", 4),
    ("United Nations Educational, Scientific and Cultural Organization", "联合国教科文组织", 7),
    ("plain term", "普通术语", 2),
]

TERMS_EN = [
    ("Crown Colophon International Publishing Group", "Crown Colophon Press", 12),
    ("Bibliothèque nationale de France", "National Library of France", 4),
    ("United Nations Educational, Scientific and Cultural Organization", "UNESCO", 7),
    ("plain term", "plain term", 2),
]

TERMS_AR = [
    ("Crown Colophon International Publishing Group", "مجموعة النشر الدولية", 12),
    ("Bibliothèque nationale de France", "المكتبة الوطنية الفرنسية", 4),
    ("United Nations Educational, Scientific and Cultural Organization", "اليونسكو", 7),
    ("plain term", "مصطلح عادي", 2),
]


def build(rows):
    page = QWidget()
    page.setObjectName("page")
    layout = QVBoxLayout(page)
    layout.setContentsMargins(12, 12, 12, 12)
    layout.setSpacing(6)
    for source, target, count in rows:
        layout.addWidget(TermChip(
            {"source": source, "target": target, "status": "confirmed"}, count))
    layout.addStretch(1)
    return page


def main() -> None:
    out = pathlib.Path(OUT)
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    made = []
    for lang, rows in (("zh-CN", TERMS), ("en", TERMS_EN), ("ar", TERMS_AR)):
        for theme in ("light", "dark"):
            i18n.set_language(lang)
            # The app sets this once (window.py:732); the shot script must do the
            # same or Arabic renders left-to-right and the mirroring is untested.
            app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if i18n.is_rtl()
                                   else Qt.LayoutDirection.LeftToRight)
            style.apply_theme(app, theme)
            page = build(rows)
            page.resize(300, 320)          # the inspector column width
            page.show()
            app.processEvents()
            path = out / f"term-chip-{lang}-{theme}.png"
            page.grab().save(str(path))
            made.append(str(path))
            page.close()
    # 980 px narrow window, zh + ar
    for lang, rows in (("zh-CN", TERMS), ("ar", TERMS_AR)):
        i18n.set_language(lang)
        app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if i18n.is_rtl()
                               else Qt.LayoutDirection.LeftToRight)
        style.apply_theme(app, "light")
        page = build(rows)
        page.resize(980, 320)
        page.show()
        app.processEvents()
        path = out / f"term-chip-{lang}-980px.png"
        page.grab().save(str(path))
        made.append(str(path))
        page.close()
    for path in made:
        print(path)


if __name__ == "__main__":
    main()
