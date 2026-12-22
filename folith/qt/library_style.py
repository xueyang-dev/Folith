"""任务库页和侧栏的样式表（由 :func:`folith.qt.style.build_qss` 接在最后）。

只用 ``theme_tokens`` 的颜色和 ``theme`` 的字号、间距档位。封面、导航行、「···」是自己画的
（``library_cover`` / ``library_sidebar`` / ``library_card``），这里只有普通控件。
"""
from __future__ import annotations

from . import theme as theme_module


def rules(t: dict, *, control_box) -> str:
    r, f, sp, c = theme_module.RADIUS, theme_module.FONT_SIZES, theme_module.SPACE, theme_module.CONTROL
    height = c["lg"]
    return f"""
/* ================= 侧栏：一块浅灰平面 ================= */
QWidget#sidebar {{ background: {t['bg-library-sidebar']}; border: none; }}
QWidget#sidebar QLabel {{ background: transparent; }}
QWidget#sidebar QLabel#brandName {{ font-size: {f['card']}px; font-weight: 600; color: {t['library-ink']}; }}
QWidget#sidebar QLabel#brandLocal {{ font-size: {f['reading']}px; font-weight: 500; color: {t['library-ink-2']}; }}
/* 导航行自己画（library_sidebar.NavItem），这里只清掉按钮的默认外观。 */
QPushButton#navItem, QPushButton#navItem:hover, QPushButton#navItem:pressed,
QPushButton#navItem:checked, QPushButton#navItem:focus {{
    background: transparent; border: none; padding: 0; min-height: 32px; max-height: 32px;
}}
QLabel#navSection {{ font-size: {f['label']}px; font-weight: 400; color: {t['library-ink-3']}; }}
QFrame#sidebarFooterGG {{ background: transparent; border: none; }}
QFrame#engineCard {{ background: transparent; border: 1px solid transparent; border-radius: {r['sm']}px; }}
QFrame#engineCard:hover {{ background: {t['library-hover']}; }}
QFrame#engineCard:focus {{ border-color: {t['accent']}; }}
QFrame#engineCard QLabel#engineState {{ font-size: {f['label']}px; font-weight: 400; color: {t['library-ink-2']}; }}
/* 小图标按钮：侧栏底部、页头的视图切换。 */
QToolButton#libraryTool {{
    background: transparent; border: 1px solid transparent; border-radius: {r['sm']}px; padding: 0;
    min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px;
}}
QToolButton#libraryTool:hover {{ background: {t['library-hover']}; }}
QToolButton#libraryTool:pressed, QToolButton#libraryTool:open {{ background: {t['library-field-hover']}; }}
QToolButton#libraryTool:focus {{ border-color: {t['accent']}; }}
QToolButton#libraryMore {{ background: transparent; border: none; padding: 0; }}

/* ================= 内容区：一块平面 ================= */
QWidget#libraryPage {{ background: {t['bg-library']}; }}
QLabel#libraryTitle {{ font-size: {f['title']}px; font-weight: 600; color: {t['library-ink']}; background: transparent; }}
QLabel#libraryScope {{ font-size: {f['reading']}px; font-weight: 600; color: {t['library-ink']}; background: transparent; }}
QLabel#continueName {{ font-size: {f['card']}px; font-weight: 600; color: {t['library-ink']}; background: transparent; }}
QLabel#libraryMeta {{ font-size: {f['label']}px; color: {t['library-ink-3']}; background: transparent; }}
QLabel#libraryHint {{ font-size: {f['label']}px; color: {t['library-ink-3']}; background: transparent; }}
QLabel#libraryHint[state="active"] {{ color: {t['accent']}; }}
QLabel#libraryHint[state="ok"] {{ color: {t['library-ok']}; }}
QLabel#libraryHint[state="warn"] {{ color: {t['library-warn']}; }}
QLabel#libraryHint[state="danger"] {{ color: {t['library-danger']}; }}
QFrame#libraryLine {{ background: {t['library-line']}; border: none; }}
QComboBox#libraryPicker {{ background: transparent; border: none; padding: 0; font-size: {f['body']}px; }}

QLineEdit#searchBar[library="true"] {{
    background: {t['library-field']}; border: 1px solid transparent; border-radius: {r['sm'] + 2}px;
    padding: 0 {sp['xs']}px;
    min-height: {control_box('lg', pad_y=0)}px; color: {t['library-ink']};
}}
QLineEdit#searchBar[library="true"]:hover {{ background: {t['library-field-hover']}; }}
QLineEdit#searchBar[library="true"]:focus {{ background: {t['bg-library']}; border-color: {t['accent']}; }}
QLineEdit#searchBar[library="true"] QLabel#keyHint {{ background: transparent; border: none; padding: 0; font-weight: 400; color: {t['library-ink-3']}; }}
QPushButton[library="true"] {{
    min-height: {height - 2}px; max-height: {height - 2}px; padding: 0 {sp['lg']}px;
    border-radius: {r['sm'] + 2}px; font-weight: 500;
}}
QPushButton[library="true"][kind="secondary"] {{
    background: {t['library-field']}; border-color: transparent; color: {t['library-ink']};
}}
QPushButton[library="true"][kind="secondary"]:hover {{ background: {t['library-field-hover']}; }}
QPushButton[library="true"][kind="secondary"]:pressed {{ background: {t['library-field-hover']}; color: {t['library-ink-2']}; }}
QPushButton[library="true"][kind="secondary"]:focus {{ border-color: {t['accent']}; }}
QPushButton[library="true"][kind="danger"] {{
    background: {t['library-field']}; border-color: transparent; color: {t['library-danger']};
}}
QPushButton[library="true"][kind="danger"]:hover {{ background: {t['danger-soft']}; }}
QPushButton[library="true"][kind="danger"]:focus {{ border-color: {t['library-danger']}; }}

QTableWidget#libraryTable {{ background: transparent; border: none; border-radius: 0; }}
/* 悬停与选中由 library_controls.TableRows 按整行画。 */
QTableWidget#libraryTable::item:hover, QTableWidget#libraryTable::item:selected {{ background: transparent; }}
QTableWidget#libraryTable QHeaderView::section:horizontal {{
    background: transparent; border: none; border-bottom: 1px solid {t['library-line']};
    padding: 0 {sp['sm']}px; font-size: {f['label']}px; font-weight: 400; color: {t['library-ink-3']};
}}
"""
