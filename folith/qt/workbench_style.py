"""工作台和审校页的样式表（由 :func:`folith.qt.style.build_qss` 接在最后）。

只有两种底：内容是 ``bg-library``（白），右侧检查器和审校列表是 ``bg-shell``（浅灰），
和任务库、交付页同一套。这里没有卡片、没有胶囊；颜色只留给状态。
"""
from __future__ import annotations

from . import theme as theme_module


def text_selection(t: dict) -> str:
    """选中文字的底色：要在当前行的淡底色上也看得出来（``accent-soft`` 和它几乎一样）。"""
    colour = theme_module.qcolor(t["accent"])
    return f"rgba({colour.red()},{colour.green()},{colour.blue()},.30)"


def rules(t: dict, *, control_box, reading_family: str) -> str:
    return "".join((_header(t), _table(t, control_box, reading_family),
                    _inspector(t, control_box), _review(t)))


def _header(t: dict) -> str:
    r, f = theme_module.RADIUS, theme_module.FONT_SIZES
    return f"""
/* ================= 工作台顶栏：一行，底边一条发丝线 ================= */
QFrame#unifiedToolbar {{
    background: {t['bg-library']}; border: none; border-bottom: 1px solid {t['library-line']};
}}
QFrame#stageTrack {{ background: transparent; border: none; }}
QLabel#workbenchTitle {{ font-size: {f['reading']}px; font-weight: 600; color: {t['library-ink']}; background: transparent; }}
/* 图标按钮不画圆圈，悬停才有底。 */
QFrame#unifiedToolbar QToolButton#roundButton {{
    background: transparent; border: 1px solid transparent; border-radius: {r['sm']}px;
}}
QFrame#unifiedToolbar QToolButton#roundButton:hover {{ background: {t['library-hover']}; }}
QFrame#unifiedToolbar QToolButton#roundButton:pressed,
QFrame#unifiedToolbar QToolButton#roundButton:open,
QFrame#unifiedToolbar QToolButton#roundButton:checked {{ background: {t['library-field']}; }}
QFrame#unifiedToolbar QToolButton#roundButton:focus {{ border-color: {t['accent']}; }}
QFrame#unifiedToolbar QToolButton#roundButton::menu-indicator {{ image: none; width: 0px; }}
QLabel#runStatusLine, QLabel#runStatusPercent {{ font-size: {f['label']}px; color: {t['library-ink-2']}; }}
QLabel#runStatusLine[tone="running"], QLabel#runStatusLine[tone="waiting"] {{ color: {t['accent']}; }}
QLabel#runStatusLine[tone="retrying"], QLabel#runStatusLine[tone="stalled"] {{ color: {t['library-warn']}; }}
QLabel#runStatusLine[tone="failed"] {{ color: {t['library-danger']}; }}
/* 开工前要确认的译法：顶栏下面通栏的一行。 */
QFrame#approvalBanner {{
    background: {t['accent-soft']}; border: none; border-bottom: 1px solid {t['library-line']};
    border-radius: 0;
}}
"""


def _table(t: dict, box, reading_family: str) -> str:
    r, f, sp = theme_module.RADIUS, theme_module.FONT_SIZES, theme_module.SPACE
    return f"""
/* ================= 工具栏、双语对照表、底栏：同一块白底 ================= */
QWidget#gridCard, QWidget#workbenchToolbar {{ background: {t['bg-library']}; border: none; }}
QToolButton#workbenchTool {{
    background: transparent; border: 1px solid transparent; border-radius: {r['sm']}px;
    min-width: {box('sm', pad_y=0)}px;
    min-height: {box('sm', pad_y=0)}px; max-height: {box('sm', pad_y=0)}px; padding: 0;
}}
QToolButton#workbenchTool:hover {{ background: {t['library-hover']}; }}
QToolButton#workbenchTool:pressed, QToolButton#workbenchTool:open,
QToolButton#workbenchTool:checked {{ background: {t['library-field']}; }}
QToolButton#workbenchTool:focus {{ border-color: {t['accent']}; }}
QToolButton#workbenchTool::menu-indicator {{ image: none; width: 0px; }}
QToolButton#segmentFilter {{
    background: transparent; border: 1px solid transparent; border-radius: {r['sm']}px;
    min-height: {box('sm', pad_y=0)}px; padding: 0 {sp['sm']}px;
    color: {t['library-ink-2']}; font-weight: 500;
}}
QToolButton#segmentFilter:hover {{ background: {t['library-hover']}; color: {t['library-ink']}; }}
QToolButton#segmentFilter:pressed, QToolButton#segmentFilter:open {{ background: {t['library-field']}; }}
QToolButton#segmentFilter:focus {{ border-color: {t['accent']}; }}
/* 筛过的列表一眼就能认出来：按钮整颗换成强调色，不只是菜单里打勾。 */
QToolButton#segmentFilter[active="true"] {{ background: {t['accent-soft']}; color: {t['accent']}; font-weight: 600; }}
QToolButton#segmentFilter::menu-indicator {{ image: none; width: 0px; }}
QWidget#draftsBanner {{ background: {t['warning-soft']}; border: none; }}
/* 阅读区比界面正文大一档：段落网格、原文浮层、译文编辑框是用户真正在读的文字。
   字体走"阅读字体"那条回退链（设置 · 阅读；默认跟随界面字体，见
   ``theme.reading_font_stack``）。行距不在这里：Qt 的 QSS 没有 line-height，
   由 :mod:`folith.qt.workbench_grid` 和 :func:`style.set_reading_line_height` 给。
   底色、分隔线、选中都由委托画，QSS 只负责不再多画一层。 */
QTableView#segmentGrid, QPlainTextEdit#inlineSource, QPlainTextEdit#targetEdit {{
    font-size: {f['reading']}px;{reading_family}
}}
QTableView#segmentGrid {{
    background: transparent; border: none; outline: none;
    selection-background-color: transparent; selection-color: {t['library-ink']};
}}
QTableView#segmentGrid::item, QTableView#segmentGrid::item:hover,
QTableView#segmentGrid::item:selected {{ background: transparent; border: none; padding: 0; }}
/* 当前行的两个浮层：看起来就是表格里的字，边框由外面的圆角框画。 */
QPlainTextEdit#inlineSource, QPlainTextEdit#targetEdit,
QPlainTextEdit#inlineSource:focus, QPlainTextEdit#targetEdit:focus {{
    background: transparent; border: none; border-radius: 0; padding: 0; color: {t['library-ink']};
    selection-background-color: {text_selection(t)}; selection-color: {t['library-ink']};
}}
/* #764：选中段滚出可视区时的回跳提示，浮在表格上方。 */
QPushButton#segmentOffscreenHint {{
    background: {t['bg-surface-raised']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px; padding: {sp['xs']}px {sp['md']}px;
    color: {t['accent']}; font-weight: 500;
}}
QPushButton#segmentOffscreenHint:hover {{ border-color: {t['accent']}; }}
QFrame#workbenchFooter {{
    background: {t['bg-library']}; border: none; border-top: 1px solid {t['library-line']};
}}
QLabel#wordTotal, QLabel#footerText {{
    font-size: {f['label']}px; background: transparent;
}}
"""


def _inspector(t: dict, box) -> str:
    r, f, sp = theme_module.RADIUS, theme_module.FONT_SIZES, theme_module.SPACE
    return f"""
/* ================= 右侧栏：浅灰底，只有输入框和按钮是白的 ================= */
QScrollArea#segmentInspectorScroll, QWidget#segmentInspector,
QScrollArea#segmentReferences, QWidget#segmentReferencesBody {{
    background: {t['bg-shell']}; border: none;
}}
QLabel#inspectorTitle {{ font-size: {f['reading']}px; font-weight: 600; color: {t['library-ink']}; background: transparent; }}
QLabel#segmentState {{ font-size: {f['label']}px; color: {t['library-ink-2']}; background: transparent; }}
QLabel#inspectorHeading {{ font-size: {f['label']}px; font-weight: 400; color: {t['library-ink-2']}; background: transparent; }}
QLabel#attentionHeading {{ font-size: {f['label']}px; font-weight: 600; color: {t['library-warn']}; background: transparent; }}
QFrame#askBox {{
    background: {t['bg-surface-raised']}; border: 1px solid {t['control-rim']};
    border-radius: {r['md']}px;
}}
QFrame#askBox[focused="true"] {{ border-color: {t['accent']}; }}
QLineEdit#askInput, QLineEdit#askInput:hover, QLineEdit#askInput:focus {{
    background: transparent; border: none; border-radius: 0; padding: 0;
    min-height: {box('sm', pad_y=0) - sp['xs']}px;
}}
/* 共用的次要按钮，只是底换成白的：这一栏本身就是灰底，灰按钮放上去看不出边。 */
QWidget#segmentInspector QPushButton[kind="secondary"] {{ background: {t['bg-surface-raised']}; padding: 0 {sp['sm']}px; min-height: {box('md', pad_y=0)}px; }}
QWidget#segmentInspector QPushButton[kind="secondary"]:hover {{ border-color: {t['border-strong']}; }}
QWidget#segmentInspector QPushButton[kind="secondary"]:pressed {{ background: {t['control-fill-active']}; }}
QWidget#segmentInspector QPushButton[kind="secondary"]:focus {{ border-color: {t['accent']}; }}
QWidget#segmentInspector QPushButton[kind="secondary"]:disabled {{ background: transparent; border-color: {t['border-faint']}; }}
/* 文字按钮：分组标题末端的「添加」「采用」，输入框里的「提问」「按要求重译」。 */
QPushButton#inspectorLink {{
    background: transparent; border: none; border-bottom: 1px solid transparent; border-radius: 0;
    padding: 0; min-height: {box('sm', pad_y=0) - sp['xs']}px;
    color: {t['library-ink-2']}; font-size: {f['label']}px; font-weight: 500;
}}
QPushButton#inspectorLink[accent="true"] {{ color: {t['accent']}; }}
QPushButton#inspectorLink:hover {{ color: {t['library-ink']}; }}
QPushButton#inspectorLink[accent="true"]:hover {{ color: {t['accent-hover']}; }}
QPushButton#inspectorLink:focus {{ border-bottom-color: {t['accent']}; }}
QPushButton#inspectorLink:disabled, QPushButton#inspectorLink[accent="true"]:disabled {{ color: {t['disabled-ink']}; }}
/* 术语：一行一条，没有底；被点开（全文定位）时原文换成强调色。 */
QFrame#termChip {{ background: transparent; border: none; border-bottom: 1px solid transparent; }}
QFrame#termChip:focus {{ border-bottom-color: {t['accent']}; }}
QLabel#termSource {{ color: {t['library-ink-2']}; background: transparent; }}
QLabel#termTarget {{ color: {t['library-ink']}; font-weight: 600; background: transparent; }}
QFrame#termChip[active="true"] QLabel#termSource {{ color: {t['accent']}; }}
QWidget#termActions {{ background: transparent; }}
QWidget#termActions[lit="true"] {{ background: {t['bg-shell']}; }}
QToolButton#termEdit, QToolButton#termInsert {{
    background: transparent; border: none; border-radius: {r['sm']}px;
    color: transparent; font-weight: 700; min-width: 22px; min-height: 20px; padding: 0;
}}
QToolButton#termEdit[lit="true"], QToolButton#termInsert[lit="true"] {{ color: {t['accent']}; }}
QToolButton#termEdit[lit="true"]:hover, QToolButton#termInsert[lit="true"]:hover,
QToolButton#termEdit[lit="true"]:focus, QToolButton#termInsert[lit="true"]:focus {{
    background: {t['library-field-hover']};
}}
QToolButton#termEdit[lit="true"]:disabled, QToolButton#termInsert[lit="true"]:disabled {{ color: {t['disabled-ink']}; }}
QLabel#termMissing {{ color: {t['library-warn']}; font-size: {f['label']}px; }}
QLabel#forbiddenTerm {{ color: {t['library-danger']}; }}
QLabel#candidateText, QLabel#agentAnswer {{ color: {t['library-ink']}; }}
QWidget#contextRow {{ background: transparent; border: none; }}
QWidget#contextRow:hover {{ background: {t['library-hover']}; }}
QLabel#contextSource {{ color: {t['library-ink-2']}; }}
QLabel#contextTarget {{ color: {t['library-ink']}; }}
QWidget#attentionItem {{ background: transparent; }}
QWidget#segmentInspector QLabel#hint {{ color: {t['library-ink-2']}; }}
/* 批注：平时只有一句提示，点进去才有一条线。 */
QPlainTextEdit#noteEdit {{
    background: transparent; border: none; border-bottom: 1px solid transparent;
    border-radius: 0; padding: 0; color: {t['library-ink']};
}}
QPlainTextEdit#noteEdit:focus {{ border-bottom-color: {t['accent']}; }}
"""


def _review(t: dict) -> str:
    """审校页：左栏浅灰，右边白底；正文、证据和说明在同一块白底上，只用发丝线分开。"""
    f, sp = theme_module.FONT_SIZES, theme_module.SPACE
    return f"""
/* ================= 审校页 ================= */
QFrame#qaQueue {{ background: {t['bg-shell']}; border: none; }}
QWidget#reviewPage, QFrame#qaWorkspace, QWidget#qaReviewContent {{ background: {t['bg-library']}; border: none; }}
/* 清单的每一行由 review_layout.QueueDelegate 画，样式表只负责不再多画一层。 */
QListView#reviewQueue, QListView#reviewQueue:focus {{
    background: transparent; border: none; outline: none; padding: 0;
}}
QLabel#reviewCount, QLabel#reviewCoverage, QLabel#reviewEmpty {{
    font-size: {f['label']}px; color: {t['library-ink-2']};
}}
QLabel#reviewHeadline {{ font-size: {f['label']}px; font-weight: 600; color: {t['library-ink']}; }}
QLabel#reviewItemTitle {{ font-size: {f['title']}px; font-weight: 600; color: {t['library-ink']}; }}
QLabel#reviewItemMeta, QLabel#reviewPosition, QLabel#reviewHint {{
    font-size: {f['body']}px; color: {t['library-ink-2']};
}}
QTextBrowser#reviewDetail, QTextBrowser#reviewEvidence {{
    background: transparent; border: none; padding: 0; min-height: 0; color: {t['library-ink']};
}}
QTextBrowser#reviewDetail {{ font-size: {f['reading']}px; }}
QTextBrowser#reviewEvidence {{ font-size: {f['body']}px; }}
QFrame#qaEvidence, QFrame#qaExplain {{ background: transparent; border: none; }}
QFrame#qaQueue QToolButton#segmentFilter {{ font-size: {f['label']}px; font-weight: 400; }}
/* 自己画的一行；这里只去掉按钮默认的边框、留白和高度。 */
QPushButton#reviewDisclosure {{ border: none; padding: 0; min-height: 48px; max-height: 48px; }}
QWidget#qaReviewContent QRadioButton {{ color: {t['library-ink']}; }}
/* 处理说明：和上面两行一样，只有上边一条线。 */
QLineEdit#reviewNote {{
    background: transparent; border: none; border-top: 1px solid {t['library-line']};
    border-radius: 0; padding: {sp['md']}px 0; color: {t['library-ink']};
}}
QLineEdit#reviewNote:focus {{ border-top-color: {t['accent']}; }}
QFrame#qaActionBar {{
    background: {t['bg-library']}; border: none; border-top: 1px solid {t['library-line']};
}}
/* 成对的箭头是一个形状：走到头的那一半只有箭头变淡，底色不变。 */
QPushButton[step="true"]:disabled {{ background: {t['control-fill']}; }}
QPushButton[step="true"][large="true"] {{ padding-left: {sp['sm'] + 2}px; padding-right: {sp['sm'] + 2}px; }}
"""
