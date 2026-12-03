"""Render #765 screenshots: workbench toolbar + inspector, zh/en/ar x light/dark.

Headless (QT_QPA_PLATFORM=offscreen) with synthetic task data only.
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from folith.qt import i18n, style
from folith.qt.views import WorkbenchView

OUT = sys.argv[1] if len(sys.argv) > 1 else "."

PAIRS = [
    {"index": 1, "source": "Crown colophon", "target": "皇冠版权页",
     "status": "reviewed", "flags": []},
    {"index": 2, "source": "The publisher acknowledges the generous support of the "
                           "Bibliothèque nationale de France for this edition.",
     "target": "出版方感谢法国国家图书馆对本版次的慷慨支持。",
     "status": "reviewed", "flags": []},
    {"index": 3, "source": "Colophon", "target": "版权页",
     "status": "needs_review", "flags": ["term"]},
]


def fake_view(lang: str) -> dict:
    return {
        "job_id": f"job-demo-{lang}",
        "title": "Demonstration Book",
        "pairs": PAIRS,
        "items": [{"id": "f1", "kind": "term", "severity": "high",
                   "summary": "Crown colophon 与术语表不一致",
                   "segment_index": 1}],
        "handled": [],
        "auto": [],
        "terms": [{"source": "Crown colophon", "target": "皇冠版权页", "status": "confirmed"}],
        "search": "",
        "current_index": 2,
        "review_stats": {"total": 3, "reviewed": 2},
    }


def main() -> None:
    out = pathlib.Path(OUT)
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    made = []
    for lang in ("zh-CN", "en", "ar"):
        for theme in ("light", "dark"):
            i18n.set_language(lang)
            app.setLayoutDirection(
                Qt.LayoutDirection.RightToLeft if i18n.is_rtl()
                else Qt.LayoutDirection.LeftToRight)
            style.apply_theme(app, theme)
            view = WorkbenchView(None)
            view.resize(1280, 860)
            try:
                view.apply(fake_view(lang))
            except Exception as exc:              # noqa: BLE001 - printed for triage
                print(f"apply failed for {lang}: {type(exc).__name__}: {exc}")
            view.show()
            app.processEvents()
            path = out / f"workbench-{lang}-{theme}.png"
            view.grab().save(str(path))
            made.append(str(path))
            view.close()
    for lang in ("zh-CN", "ar"):
        i18n.set_language(lang)
        app.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if i18n.is_rtl()
            else Qt.LayoutDirection.LeftToRight)
        style.apply_theme(app, "light")
        view = WorkbenchView(None)
        view.resize(980, 860)
        try:
            view.apply(fake_view(lang))
        except Exception as exc:                  # noqa: BLE001
            print(f"apply failed for {lang}@980: {type(exc).__name__}: {exc}")
        view.show()
        app.processEvents()
        path = out / f"workbench-{lang}-980px.png"
        view.grab().save(str(path))
        made.append(str(path))
        view.close()
    for path in made:
        print(path)


if __name__ == "__main__":
    main()
