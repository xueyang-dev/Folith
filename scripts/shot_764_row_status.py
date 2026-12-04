"""Render #764 screenshots: row status markers + the "back to the segment" hint.

Headless (QT_QPA_PLATFORM=offscreen), synthetic data only.  No catch-all: a
failure stops the run rather than saving a blank workbench.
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


def rows() -> list:
    data = []
    for index in range(30):
        reviewed = index % 3 == 0
        stale = index % 3 == 1
        data.append(WorkbenchRow(
            index=index, segment_uid=f"u{index}",
            source=f"Segment {index + 1} — the publisher acknowledges support.",
            target=f"第 {index + 1} 段——出版方致谢。",
            status="已审校" if reviewed else "待审校",
            reviewed=reviewed, human_edited=False, excluded=False,
            stale_draft=stale))
    return data


def build(lang: str, width: int):
    i18n.set_language(lang)
    app = QApplication.instance()
    app.setLayoutDirection(
        Qt.LayoutDirection.RightToLeft if i18n.is_rtl()
        else Qt.LayoutDirection.LeftToRight)
    bench_rows = rows()
    state = {"job_id": f"job-{lang}", "target_lang": "简体中文",
             "filename": "Demonstration Book.docx",
             "pairs": [{"index": r.index + 1, "source": r.source,
                        "target": r.target} for r in bench_rows],
             # CX-98: a real finding uses the projection's own severity words
             # (blocking / actionable), and notes live in the job's note store —
             # not in the task state, which the grid never reads.
             "findings": [
                 {"segment_index": 1, "kind": "term", "severity": "actionable",
                  "reason": "术语与术语表不一致", "resolved": False},
                 {"segment_index": 5, "kind": "style", "severity": "blocking",
                  "reason": "语气与全文不一致", "resolved": False},
                 {"segment_index": 7, "kind": "term", "severity": "actionable",
                  "reason": "已经处理过的告警", "resolved": True},
             ]}
    view = WorkbenchView(None)
    view.resize(width, 820)
    view.load(state["job_id"], adapter.EngineConfig(target_lang="简体中文"),
              state, bench_rows, [])
    view.apply(state["job_id"], state, bench_rows, {}, [])
    # a real saved note, through the same API the UI uses
    adapter.save_segment_note(state["job_id"], bench_rows[3].segment_uid,
                              "核对出版社名，与方法页面确认。")
    # the note store is read on a grid rebuild; force it so the ✎ shows up
    view._notes = adapter.segment_notes(state["job_id"])
    view._render_segments()
    view.segment_list.selectRow(24)
    view.show()
    app.processEvents()
    # after show(), jump to the top: the selected row is now off-screen
    view.segment_list.scrollToTop()
    app.processEvents()
    view._update_offscreen_hint()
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
            path = out / f"row-status-{lang}-{theme}.png"
            view.grab().save(str(path))
            made.append(str(path))
            view.close()
    for theme in ("light", "dark"):
        style.apply_theme(app, theme)
        for lang in ("zh-CN", "ar", "en"):
            for width in (980, 1440):
                view = build(lang, width)
                suffix = "" if theme == "light" else "-dark"
                path = out / f"row-status-{lang}-{width}px{suffix}.png"
                view.grab().save(str(path))
                made.append(str(path))
                view.close()
    for path in made:
        print(path)


if __name__ == "__main__":
    main()
