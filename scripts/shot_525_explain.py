"""Render #525 screenshots: the AI-explain result area, zh/en x light/dark.

Runs headless (QT_QPA_PLATFORM=offscreen) so it does not need a window server.
The panel is fed a fake explanation — no provider is contacted, no job is touched.
"""
import pathlib
import sys

# Running ``python scripts/x.py`` puts scripts/ first on sys.path, which can
# import a *different* Folith checkout.  Pin the root this file lives in.
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication

from folith.qt import i18n, style
from folith.qt.review_panel import ReviewPanel

OUT = sys.argv[1] if len(sys.argv) > 1 else "."

SAMPLE = (
    "这条问题判为真：原文 Crown 是出版社名，译文写作“皇冠”会让读者以为是皇冠品牌。\n\n"
    "理由：本段属于版权页，同一批次的术语表把 Crown 登记为机构名；上下文中没有出现“皇冠”作为器物的用法。\n\n"
    "建议：改为“Crown 出版社”，保留英文原名并把类别词放在后面。\n\n"
    "依据：术语表 entry=Crown（机构）、本段原文 “Crown colophon”、以及该批次没有其它同名术语。"
)


def render(lang: str, theme: str) -> str:
    i18n.set_language(lang)
    style.apply_theme(QApplication.instance(), theme)
    panel = ReviewPanel()
    panel.resize(1180, 760)
    panel.show()
    # fill the evidence inspector so the shot looks like a real session
    panel.evidence_body.setPlainText(
        i18n.tr("实体冲突：Crown（机构）与译文“皇冠”不一致。"))
    panel._show_explain_loading()
    panel.explain_area.setVisible(True)
    panel._apply_explanation(
        (panel._explain_ticket, {"ok": True, "text": SAMPLE, "cached": False}))
    panel.repaint()
    QApplication.processEvents()
    path = f"{OUT}/ai-explain-{lang}-{theme}.png"
    panel.grab().save(path)
    panel.close()
    return path


def main() -> None:
    QApplication.instance() or QApplication([])
    made = []
    for lang in ("zh-CN", "en"):
        for theme in ("light", "dark"):
            made.append(render(lang, theme))
    for path in made:
        print(path)


if __name__ == "__main__":
    main()
