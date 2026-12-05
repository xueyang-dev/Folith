"""Render #765 screenshots: workbench toolbar + inspector with a real loaded job.

Headless (QT_QPA_PLATFORM=offscreen), synthetic data only.  Exceptions are NOT
swallowed: a blank workbench is worse than a failed run (CX-92 blocker 2).
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from folith.qt import adapter, i18n, style
from folith.qt.views import WorkbenchView
from folith.workbench_rows import WorkbenchRow

OUT = sys.argv[1] if len(sys.argv) > 1 else "."

SENTENCES = [
    ("Crown colophon", "皇冠版权页"),
    ("The publisher acknowledges the generous support of the Bibliothèque "
     "nationale de France for this edition.", "出版方感谢法国国家图书馆对本版次的慷慨支持。"),
    ("Colophon", "版权页"),
    ("All rights reserved.", "版权所有。"),
    ("Printed in the European Union.", "在欧盟境内印刷。"),
]


def state_for(lang: str) -> dict:
    return {
        "job_id": f"job-demo-{lang}",
        "filename": "Demonstration Book.docx",
        "target_lang": "简体中文",
        "pairs": [
            {"index": index + 1, "source": source, "target": target,
             "status": "reviewed", "reviewed": True}
            for index, (source, target) in enumerate(SENTENCES)
        ],
        "outline": {
            "version": 1,
            "nodes": [{"id": "n1", "title": "Chapter One", "level": 1,
                       "segment_index": 1}],
        },
        "notes": [{"segment_index": 2, "text": "这里需要再核对一次出版社名。"}],
        "terms": [{"source": "Crown colophon", "target": "皇冠版权页",
                   "status": "confirmed"}],
        "review_stats": {"total": len(SENTENCES), "reviewed": len(SENTENCES)},
    }


def rows_for() -> list:
    return [
        WorkbenchRow(index=index, segment_uid=f"u{index}", source=source,
                     target=target, status="reviewed", reviewed=True,
                     human_edited=False, excluded=False)
        for index, (source, target) in enumerate(SENTENCES)
    ]


def build(lang: str, width: int) -> WorkbenchView:
    i18n.set_language(lang)
    app = QApplication.instance()
    app.setLayoutDirection(
        Qt.LayoutDirection.RightToLeft if i18n.is_rtl()
        else Qt.LayoutDirection.LeftToRight)
    view = WorkbenchView(None)
    view.resize(width, 900)
    state = state_for(lang)
    rows = rows_for()
    config = adapter.EngineConfig(target_lang="简体中文")
    view.load(state["job_id"], config, state, rows, [])
    view.apply(state["job_id"], state, rows, {}, [])
    # CX-95: drive the real outline callback so 「文档结构」 becomes visible.
    view.update_outline({"pending": False, "outline": state["outline"]}, {})
    view.segment_list.selectRow(1)          # show a selected segment + its note
    view.show()
    app.processEvents()
    return view


def main() -> None:
    out = pathlib.Path(OUT)
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    made = []
    for lang in ("zh-CN", "en", "ar"):
        for theme in ("light", "dark"):
            style.apply_theme(app, theme)
            view = build(lang, 1280)
            path = out / f"workbench-{lang}-{theme}.png"
            view.grab().save(str(path))
            made.append(str(path))
            view.close()
    for theme in ("light", "dark"):
        style.apply_theme(app, theme)
        for lang in ("zh-CN", "ar", "en"):
            for width in (980, 1440):
                view = build(lang, width)
                suffix = "" if theme == "light" else "-dark"
                path = out / f"workbench-{lang}-{width}px{suffix}.png"
                view.grab().save(str(path))
                made.append(str(path))
                view.close()
    for path in made:
        print(path)


if __name__ == "__main__":
    main()
