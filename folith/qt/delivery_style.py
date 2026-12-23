"""交付页和文件格式标签的样式表（由 :func:`folith.qt.style.build_qss` 接入）。

格式色只从 ``format-*`` token 取：固定的颜色，不随强调色变。按钮不在这里写样式，
见 :mod:`folith.qt.button_style`；缩略图是自己画的，见 :mod:`folith.qt.file_tiles`。
"""
from __future__ import annotations

from . import theme as theme_module

FORMAT_FAMILIES = ("doc", "pdf", "book", "sheet", "data", "other")


def rules(t: dict) -> str:
    r, f, sp = theme_module.RADIUS, theme_module.FONT_SIZES, theme_module.SPACE
    badges = "\n".join(
        f"QLabel#formatBadge[format=\"{family}\"] {{ background: {t[f'format-{family}-soft']};"
        f" color: {t[f'format-{family}-ink']}; }}" for family in FORMAT_FAMILIES)
    return f"""
/* ================= 文件格式标签 ================= */
QLabel#formatBadge {{ font-size: {f['micro']}px; font-weight: 600;
    border: none; border-radius: {r['sm']}px; padding: 2px 7px; }}
{badges}

/* ================= 交付页：一块平面 ================= */
QWidget#deliveryPage {{ background: {t['bg-library']}; border: none; border-top: 1px solid {t['library-line']}; }}
QLabel#deliveryTitle {{ font-size: {f['title']}px; font-weight: 600; color: {t['library-ink']}; background: transparent; }}
QLabel#deliveryStatus {{ font-size: {f['body']}px; color: {t['library-ink-2']}; background: transparent; }}
QLabel#deliverySection {{ font-size: {f['reading']}px; font-weight: 600; color: {t['library-ink']}; background: transparent; }}
QLabel#deliveryHint {{ font-size: {f['label']}px; color: {t['library-ink-3']}; background: transparent; }}
QLineEdit#deliveryNote {{
    background: {t['library-field']}; border: 1px solid transparent; border-radius: {r['md']}px;
    padding: 0 {sp['md']}px; min-height: {theme_module.CONTROL['lg'] - 2}px; color: {t['library-ink']};
}}
QLineEdit#deliveryNote:hover {{ background: {t['library-field-hover']}; }}
QLineEdit#deliveryNote:focus {{ background: {t['bg-library']}; border-color: {t['accent']}; }}
QLineEdit#deliveryNote:disabled {{ background: transparent; border-color: {t['border-faint']}; color: {t['disabled-ink']}; }}
QFrame#deliveryFooter, QFrame#footerDock {{
    background: {t['bg-library']}; border: none; border-top: 1px solid {t['library-line']};
}}
QFrame#footerDock > QFrame {{ border: none; }}
/* 缩略图上的「打开」「···」：盖在图上，所以要有自己的不透明底。 */
QToolButton#fileTileAction {{
    background: {t['format-page']}; border: 1px solid {t['format-line']}; border-radius: {r['sm']}px; padding: 0;
}}
QToolButton#fileTileAction:hover {{ background: {t['bg-shell']}; }}
QToolButton#fileTileAction:pressed, QToolButton#fileTileAction:open {{ background: {t['bg-library']}; }}
QToolButton#fileTileAction:focus {{ border: 2px solid {t['accent']}; }}
QToolButton#fileTileAction::menu-indicator {{ image: none; width: 0px; }}
"""
