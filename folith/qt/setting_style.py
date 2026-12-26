"""译前准备和设置的样式表（由 :func:`folith.qt.style.build_qss` 接在最后）。

设置行没有框也没有底色，行与行之间的发丝线由 ``components.FormGroup`` 画。这里定字、
分段开关、可编辑下拉里的输入框，以及设置窗口左右两块底。
"""
from __future__ import annotations

from . import theme as theme_module

#: 没有框的下拉（``library_controls.TextPicker``）右端的箭头和它前面的空：样式表和自绘的
#: 箭头用同一组数，可编辑时输入框才不会离箭头太远。
PICKER_ARROW, PICKER_GAP = 12, 4


def rules(t: dict, *, control_box) -> str:
    return "".join((_rows(t), _segments(t, control_box), _windows(t), _access(t), _about(t)))


def _rows(t: dict) -> str:
    r, f, sp = theme_module.RADIUS, theme_module.FONT_SIZES, theme_module.SPACE
    return f"""
/* ================= 设置行 ================= */
QWidget#settingsGroup, QWidget#settingsGroup QWidget#groupRow {{ background: transparent; }}
QLabel#groupHeader {{ font-size: {f['body']}px; font-weight: 600; color: {t['library-ink']}; }}
QScrollArea#agentProjectsScroll,
QScrollArea#agentProjectsScroll > QWidget > QWidget {{ background: transparent; border: none; }}
QLabel#rowTitle {{ font-size: {f['body']}px; color: {t['library-ink']}; }}
QLabel#rowTitle:disabled {{ color: {t['disabled-ink']}; }}
QLabel#rowValue {{ font-size: {f['body']}px; color: {t['library-ink-2']}; }}
QLabel#rowHint, QLabel#overviewNote {{ font-size: {f['label']}px; color: {t['library-ink-3']}; }}
QLabel#rowHint[state="ok"] {{ color: {t['library-ok']}; }}
QLabel#rowHint[state="warn"] {{ color: {t['library-warn']}; }}
QLabel#rowHint[state="danger"] {{ color: {t['library-danger']}; }}
/* 行尾的小按钮：左右只留一点，文字右端和上下行的取值对齐。 */
QWidget#groupRow QPushButton[kind="quiet"][small="true"],
QWidget#settingsGroup QPushButton[kind="plain"][small="true"],
QDialog#connectionEditor QPushButton[kind="plain"][small="true"] {{ padding: 0 {sp['xs']}px; }}
/* 展开行：整行可点，悬停只有一层浅底。 */
QPushButton#settingsGroupHeader {{
    background: transparent; border: 1px solid transparent; border-radius: {r['sm']}px; padding: 0;
    min-height: 42px;
}}
QPushButton#settingsGroupHeader:hover {{ background: {t['library-hover']}; }}
QPushButton#settingsGroupHeader:focus {{ border-color: {t['accent']}; }}
QComboBox#libraryPicker::drop-down {{ width: {PICKER_ARROW + PICKER_GAP}px; border: none; }}
/* 可编辑时里面的输入框由 Qt 按下拉框自己的规则取色，不认它的名字，所以颜色写在这里。 */
QComboBox#libraryPicker {{ color: {t['library-ink-2']}; }}
QComboBox#libraryPicker:hover, QComboBox#libraryPicker:focus {{ color: {t['library-ink']}; }}
QComboBox#libraryPicker:disabled {{ color: {t['disabled-ink']}; }}
"""


def _segments(t: dict, box) -> str:
    r, f, sp = theme_module.RADIUS, theme_module.FONT_SIZES, theme_module.SPACE
    return f"""
/* ================= 分段开关：一条浅灰轨道，选中的一段是白底 ================= */
QFrame#segmentTrack {{ background: {t['library-field']}; border: none; border-radius: {r['md']}px; }}
QPushButton#segment {{
    background: transparent; border: 1px solid transparent; border-radius: {r['md'] - 2}px;
    padding: {sp['xxs']}px {sp['md']}px; min-height: {box('sm', pad_y=sp['xxs'])}px;
    font-size: {f['body']}px; font-weight: 400; color: {t['library-ink-2']};
}}
QPushButton#segment:hover {{ color: {t['library-ink']}; }}
QPushButton#segment:checked {{
    background: {t['library-raise']}; border-color: {t['control-rim']};
    font-weight: 600; color: {t['library-ink']};
}}
QPushButton#segment:focus {{ border-color: {t['accent']}; }}
QPushButton#segment:disabled {{ color: {t['disabled-ink']}; }}
"""


def _windows(t: dict) -> str:
    f = theme_module.FONT_SIZES
    return f"""
/* ================= 两块平面 ================= */
QWidget#setupPage, QWidget#settingsPlane, QWidget#settingsPage {{ background: {t['bg-library']}; }}
/* 页面级的提醒是一整句话，用正常字重；语气由颜色说。 */
QWidget#setupPage QLabel[textRole="status"], QWidget#settingsPlane QLabel[textRole="status"] {{ font-weight: 400; }}
QWidget#settingsNav {{ background: {t['bg-shell']}; }}
QDialog#connectionEditor {{ background: {t['bg-library']}; }}
QLabel#settingsTitle {{ font-size: {f['title']}px; font-weight: 600; color: {t['library-ink']}; }}
QFrame#settingsFooter {{
    background: {t['bg-library']}; border: none; border-top: 1px solid {t['library-line']};
}}
"""


def _access(t: dict) -> str:
    r, f = theme_module.RADIUS, theme_module.FONT_SIZES
    console = theme_module.tokens("dark")
    return f"""
QFrame#cliCommand {{ background: {console['bg-surface-sunken']}; border-radius: {r['sm']}px; }}
QFrame#cliCommand QLabel {{ color: {console['text-primary']}; font-size: {f['body']}px;
    font-family: "SF Mono", Menlo, Consolas, monospace; }}
QFrame#cliCommand QLabel#prompt {{ color: {console['accent']}; font-weight: 700; }}
QFrame#cliCommand QToolButton {{ background: transparent; border: none; border-radius: {r['sm']}px; }}
QFrame#cliCommand QToolButton:hover, QFrame#cliCommand QToolButton:focus {{
    background: {console['border-strong']}; }}
"""


def _about(t: dict) -> str:
    r, f, sp = theme_module.RADIUS, theme_module.FONT_SIZES, theme_module.SPACE
    return f"""
/* ================= 关于 ================= */
QFrame#aboutHero, QFrame#aboutUpdateDrawer {{ background: transparent; border: none; }}
QToolButton#aboutTile {{
    background: {t['library-field']}; border: 1px solid transparent; border-radius: {r['md']}px;
    padding: {sp['sm']}px {sp['xxs']}px; color: {t['library-ink-2']}; font-size: {f['label']}px;
}}
QToolButton#aboutTile:hover {{ background: {t['library-field-hover']}; color: {t['library-ink']}; }}
QToolButton#aboutTile:pressed {{ background: {t['control-fill-active']}; }}
QToolButton#aboutTile:focus {{ border-color: {t['accent']}; }}
QToolButton#aboutCopyVersion {{
    background: transparent; border: 1px solid transparent; border-radius: {r['sm']}px; padding: 1px;
}}
QToolButton#aboutCopyVersion:hover {{ background: {t['library-hover']}; }}
QToolButton#aboutCopyVersion:focus {{ border-color: {t['accent']}; }}
QLabel#aboutUpdateBadge {{ background: transparent; color: {t['accent']}; font-size: {f['label']}px; }}
"""
