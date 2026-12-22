"""Qt 样式层：把既有品牌 token 编译成 QSS，并提供少量语义化控件。

设计约束（与文档 §6.B 一致）：

* **一套真值**：颜色只来自 :mod:`folith.qt.theme`（即 ``folith.ui.theme_tokens``），
  这里不写任何颜色字面值，因此三套主题天然一致，也不会与旧界面分叉；
* **Qt 支持什么就用什么**：QSS 没有 ``box-shadow``，层级靠 token 里的
  surface / hairline 组合表达；focus ring 用 accent 边框表达；
* **不覆盖平台行为**：下拉框、滚动条等只做轻量修饰，避免破坏 macOS 原生手感。
"""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetrics, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFrame,
                               QLabel, QPushButton, QRadioButton, QSizePolicy,
                               QStatusBar, QStyledItemDelegate, QWidget)

from . import i18n
from . import theme as theme_module
from .flow_layout import FlowRow

# 状态芯片的语义色调 -> 用哪几个 token
CHIP_TONES = {
    "ok": ("success-soft", "success"),
    "warn": ("warning-soft", "warning"),
    "danger": ("danger-soft", "danger"),
    "info": ("accent-soft", "accent"),
    "muted": ("bg-surface-sunken", "text-secondary"),
    "brand": ("accent-soft", "brand-ink"),
    # 设计稿的"已暂停"紫色 / PDF 红色文档标签。
    "violet": ("info-soft", "info"),
    "pdf": ("danger-soft", "danger"),
}

#: 格式标签的语义色调：**唯一来源**（交付面板的文件标签与准备页的矩阵/芯片共用）。
#: QSS 里按 ``formatBadge[format="<tone>"]`` 取底色，另见 ``delivery_summary``。
FORMAT_TONES: dict[str, str] = {
    "DOCX": "accent",     # 蓝
    "PDF": "danger",      # 红
    "EPUB": "info",       # 冷色（现调色板没有青色 token，见 #759 的说明）
    "XLSX": "success",    # 绿
    "TBX": "info",        # 紫（info 的紫罗兰）
    "TMX": "accent",      # 蓝
    "JSON": "warning",    # 橙
    "JSONL": "warning",   # 橙
    "CSV": "success", "ZIP": "muted", "MD": "muted",
}


def format_tone(name: str) -> str:
    """格式名 -> 语义色调；未知格式用 muted。"""
    return FORMAT_TONES.get(str(name or "").strip().upper(), "muted")


def format_badge(text: str = "", parent=None) -> "QLabel":
    """格式标签（DOCX / PDF / EPUB / XLSX…）：唯一的外观来源，颜色按格式取。"""
    from PySide6.QtWidgets import QLabel

    label = QLabel(str(text or "").upper(), parent)
    label.setObjectName("formatBadge")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setProperty("format", format_tone(text))
    return label


#: 原外观页主题预览色卡的几何（px，色卡已不用，QSS 仍引用）。QSS 与它
#: 共用这一份真值：2×pad + 色块 + 间隙 + 主题名行高 + 2×2px 边框 = 卡片高度，
#: 内容不再被裁掉。改这里时 QSS 里的 #themeCard 会自动跟上（同一常量）。
THEME_CARD = {"width": 124, "height": 84, "swatch": 40, "gap": 6, "pad": 8, "accent": 10}


#: 当前生效的主题名。由窗口在应用主题时写入；视图与对话框只读取，
#: 因此"谁在用哪套主题"只有一个来源。
_CURRENT_THEME = {"name": "light"}


def current_theme() -> str:
    return _CURRENT_THEME["name"]


def set_current_theme(name: str) -> None:
    _CURRENT_THEME["name"] = theme_module.resolve(name)


def night_mode() -> bool:
    """当前是否夜间主题。

    夜间有一小组**结构性**差异（表格整块不再是一个盒子、按下不再变蓝…）。
    这些规则只挂在夜间：浅色的观感是既定基线，本轮不动它们
    （见任务约束"不要改变现有 Light Mode"）。
    """
    return current_theme() == "dark"


def qcolor(value) -> "QColor":
    """token 值 → QColor（走 :func:`folith.qt.theme.qcolor`，支持 ``rgba(...)``）。"""
    return theme_module.qcolor(value)


def _night_surface_rules(t: dict) -> str:
    """夜间专属结构规则：去盒子。

    夜间主题的层级由 **面** 表达（页面 #1C1C1E → 卡片 #242426），分隔靠极弱反光线；
    因此把"整块表格 = 一个大盒子"这条结构去掉：表格落到页面底上，表头用
    token 里那一条底线分隔，行与行之间由 :class:`RowDelegate` 自绘发丝线。
    这不动任何布局、列宽、行高或交互，只换材质。
    """
    return f"""
/* ================= 夜间：去盒子（只换材质，不动结构） ================= */
/* 表格 / 列表 / 树：不再是"页面里的一张深蓝色卡片"，而是页面本身 +
   表头的一条底线。行背景透明，选区由 accent 低透明度渍表达。 */
QTableWidget, QListWidget, QTreeWidget, QTableView#segmentGrid {{
    background: transparent;
    border: none;
    border-radius: 0;
    alternate-background-color: transparent;
}}
/* 按下 = 比静止更深一档（macOS 的 push button 是"按下去"，不是"变蓝"）；
   带 kind 属性的按钮（primary / plain / danger）各自保留自己的按下态。 */
QPushButton:pressed {{ background: {t['bg-surface-sunken']}; }}
/* 悬停用**不透明**的浮起面：bg-hover 是半透明白，铺在页面上只抬 4 级亮度，
   按钮的悬停会几乎看不出来；而带 id 的按钮各有自己的 :hover，不受这条影响。 */
QPushButton:hover {{ background: {t['bg-surface-raised']}; }}
/* 选中：``::item:selected`` 的背景在本机会被 Qt 画三遍 —— 走 ``super().paint()``
   的委托（``RowDelegate``）里，QSS 规则一遍、基样式一遍，再叠上
   ``selection-background-color`` 一遍。token 写 ``.18``，**真实窗口里渲出来的
   是 ``#4b5d83``（等效 alpha ≈ .46）**，选中行因此变成一块饱和蓝，比主行动按钮
   还抢眼。这里只留 ``selection-background-color`` 那一层：token 是多少就渲染多少
   （``#2e3546``）。自绘的委托不调 ``super().paint()``、自己铺一次，本来就只有一层，
   实测不受这条影响。 */
QTableWidget::item:selected, QListWidget::item:selected, QTreeWidget::item:selected, QTableView#segmentGrid::item:selected {{
    background: transparent;
}}
QTableWidget, QListWidget, QTreeWidget, QTableView#segmentGrid {{
    selection-background-color: {t['bg-selected']};
}}
/* 悬停：``::item:hover`` 是**格**级选择器 —— 实测鼠标停在"状态"列上时，只有那一格
   铺了底色，整行其余部分是空的，看起来像一格误亮。macOS 列表的悬停是**行**级的，
   所以夜间交给 :class:`RowDelegate` 自己按行铺（它知道当前悬停的是哪一行），
   这里把格级的那层关掉，避免同一格叠两层。 */
QTableWidget::item:hover, QListWidget::item:hover, QTreeWidget::item:hover, QTableView#segmentGrid::item:hover {{
    background: transparent;
}}
"""


def build_qss(theme: str) -> str:
    """把一套主题的 token 编译成 QSS。

    视觉语言（对齐旧 Web 界面的观感）：

    * **层级靠面**：页面底色 → 白色卡片 → 卡片内的浅色分区（sunken），配 1px 发丝线；
      QSS 没有 box-shadow，卡片投影由 :func:`apply_card_shadow` 用
      ``QGraphicsDropShadowEffect`` 叠加（token 里的 shadow-* 值）。
    * **字号阶梯**：display(页面标题) / title(卡片标题) / section(区块) / body / caption / label，
      配 700/600/400 三档字重与 text-primary/secondary/muted 三档颜色。
    * **控件高度**：按钮、输入框、下拉框统一 30px（CONTROL["md"]，见 :func:`box`
      —— QSS 的 min-height 只管内容盒，写设计值会渲染成 40px），表格行高 36px；
      Web 界面里没有 22px 高的控件。
    * **按钮有层级**：primary(实心 accent) / secondary(白底描边) / subtle(浅灰无描边) /
      ghost(透明) / danger(红字) / link(蓝字无框)；工具栏图标按钮是方形。
    * **状态用小圆角芯片**，不要整块彩色背景。
    """
    t = dict(theme_module.tokens(theme))
    t.update(theme_module.qa_surface_tokens(theme))
    r = theme_module.RADIUS
    # 侧栏选中项的「玻璃片」：浅色半透明面 + 同色系的亮边，投影由 components.glass_selection 加。
    # 第三轮试用反馈：选中态太抢、投影太重——改成平的半透明面（不再上白下灰的渐变），
    # 亮边几乎看不出来，投影只剩一道贴边的接触影。
    if theme_module.resolve(theme) == "dark":
        glass_fill = "rgba(255,255,255,0.08)"
        glass_rim = "rgba(255,255,255,0.06)"
    else:
        glass_fill = "rgba(255,255,255,0.62)"
        glass_rim = "rgba(255,255,255,0.7)"
    f = theme_module.FONT_SIZES
    c = theme_module.CONTROL
    # 任务卡封面玻璃上的文字色：暗玻璃（夜间）用白色系，浅色磨砂用正文色系。
    if theme_module.resolve(theme) == "dark":
        cover = {"title": "#ffffff", "meta": "rgba(255,255,255,0.78)",
                 "status": "rgba(255,255,255,0.92)", "danger": "#ff9f9a", "ok": "#8fe6ad"}
    else:
        cover = {"title": t["text-primary"], "meta": t["text-secondary"],
                 "status": t["text-primary"], "danger": t["danger"], "ok": t["success"]}
    sp = theme_module.SPACE
    #: 阅读区的字体族链（设置 · 阅读，F6）。默认（跟随界面字体）是空串：不写
    #: ``font-family``，阅读区继承应用字体；用户另选一个族时，中文 / 阿拉伯文 /
    #: 西里尔文的回退族仍然留在链上（见 theme.reading_font_stack）。
    reading_families = reading_font_families()
    reading_family = (f"font-family: {', '.join(repr(name) for name in reading_families)};"
                      if reading_families else "")

    def box(token: str, *, pad_y: int, border: int = 1) -> int:
        """设计高度 → QSS 的 ``min-height``。

        Qt 的 QSS ``min-height`` 只管**内容盒**（不含 padding 与边框），而
        ``CONTROL`` 里的值是"看起来的高度"。把设计值直接写进 min-height 会渲染成
        ``30 + 4×2 + 1×2 = 40``（实测），三页的按钮/输入框就一起胖了一圈 ——
        这正是设置页"控件过高、要滚很久"的根因。这里把 padding 与边框减掉。
        """
        return max(0, c[token] - 2 * pad_y - 2 * border)

    def chip_rules() -> str:
        # Qt 不会把超出半高的圆角自动夹到半高，过大的半径会退回直角。
        rules = []
        for tone, (bg, fg) in CHIP_TONES.items():
            rules.append(
                f'QLabel[tone="{tone}"] {{'
                f' background: {t[bg]}; color: {t[fg]};'
                f' border: 1px solid {t["border-hairline"]};'
                f' border-radius: {r["sm"]}px; padding: 2px 10px;'
                f' font-size: {f["caption"]}px; font-weight: 600; }}')
        return "\n".join(rules)

    def role_rules() -> str:
        """文字角色与状态语气（theme.TEXT_ROLES / STATUS_TONES）：同一种信息处处同一个样子。"""
        rules = [f'QLabel[textRole="{name}"] {{ font-size: {size}px; font-weight: {weight};'
                 f' color: {t[colour]}; }}'
                 for name, (size, weight, colour) in theme_module.TEXT_ROLES.items()]
        rules += [f'QLabel[textRole="status"][tone="{tone}"] {{ color: {t[token]}; }}'
                  for tone, token in theme_module.STATUS_TONES.items()]
        return "\n".join(rules)

    def strip_rules() -> str:
        """内联提示条：中性面 + 正文色，**颜色只在图标上**（色彩审校 C3）。

        整条着色的横幅（暖黄底橙字、浅蓝底）放在冷色页面上是全屏最响的一块；
        提示的语气由图标颜色表达就够了。只有错误保留浅红底：它要求立刻处理。
        """
        rules = []
        for name, bg, border, fg in (
            ("noticeStrip", "bg-surface", "border-subtle", "text-primary"),
            ("warnStrip", "bg-surface", "border-subtle", "text-primary"),
            ("dangerStrip", "danger-soft", "border-subtle", "danger"),
            ("successStrip", "bg-surface", "border-subtle", "text-primary"),
        ):
            rules.append(
                f'QFrame#{name} {{ background: {t[bg]};'
                f' border: 1px solid {t[border]}; border-radius: {r["md"]}px; }}')
            rules.append(f'QFrame#{name} QLabel {{ color: {t[fg]}; background: transparent; }}')
        return "\n".join(rules)

    return f"""
/* ================= 基础 ================= */
/* 只设文字与字号，**不在这里刷背景**：给每个 QWidget 都刷页面底色，会让所有
   容器型控件（表单字段外壳、色卡容器、复选框文字区…）在卡片里露出一道灰条。
   背景由顶层窗口与显式声明了 objectName 的面负责。 */
QWidget {{
    color: {t['text-primary']};
    font-size: {f['body']}px;
}}
QMainWindow, QDialog, QStackedWidget, QTabWidget::pane {{ background: {t['bg-page']}; }}
/* 应用自己的确认 / 通知：窗口本身就是一张纸（最亮的表面），里面不再套卡片。 */
QDialog#promptDialog {{ background: {t['bg-surface-raised']}; }}
QDialog#promptDialog QScrollArea,
QDialog#promptDialog QScrollArea > QWidget > QWidget {{
    background: transparent; border: none;
}}
QToolTip {{
    background: {t['bg-surface-raised']};
    color: {t['text-primary']};
    border: 1px solid {t['border-subtle']};
    border-radius: {r['sm']}px;
    padding: {sp['xs']}px {sp['sm']}px;
}}
QWidget#transparent, QFrame#transparent, QStackedWidget#transparent {{ background: transparent; }}
/* 选项卡片（视觉与识别的读取方式、默认翻译方式）：白面 + 发丝框；选中换成强调色描边。 */
QPushButton#optionCard {{ background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px; padding: 0; text-align: left; }}
QPushButton#optionCard:hover {{ border-color: {t['accent-border']}; }}
QPushButton#optionCard:checked {{ border: 2px solid {t['accent']}; }}
QPushButton#optionCard:disabled {{ background: {t['bg-surface-sunken']}; border-color: {t['border-subtle']}; }}
QPushButton#optionCard QLabel {{ background: transparent; }}
QLabel#optionTitle {{ font-size: {f['reading']}px; font-weight: 600; color: {t['text-primary']}; }}
QPushButton#optionCard:checked QLabel#optionTitle {{ color: {t['accent']}; }}
QPushButton#optionCard:disabled QLabel#optionTitle,
QPushButton#optionCard:disabled QLabel#optionDetail {{ color: {t['text-muted']}; }}
QLabel#optionDetail {{ font-size: {f['label']}px; color: {t['text-secondary']}; }}
/* 设置 · 通用的主题色点：只有色点和名称，没有底和框（选中靠色点外圈）。 */
QPushButton#accentOption {{ background: transparent; border: none; padding: 0;
    min-height: 32px; color: {t['text-secondary']}; font-size: {f['body']}px; }}
QPushButton#accentOption:checked, QPushButton#accentOption:hover {{ color: {t['text-primary']}; }}

/* ================= 文本层级 ================= */
QLabel {{ background: transparent; }}
{role_rules()}
/* 页面标题用衬线展示字（macOS 的 New York，中文回退宋体）：和正文的无衬线拉开，
   层级不只靠字号。字体在 apply_theme 里从系统字体文件注册，没有就退回无衬线。 */
QLabel#displayTitle {{ font-size: {f['title']}px; font-weight: 600; color: {t['text-primary']}; }}
/* 页面标题与任务库同一种字（E 层次 v2）：无衬线 22/600 正文色，不再一页衬线一页无衬线。 */
QLabel#pageTitle {{ font-size: {f['title']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#statsLine {{ font-size: {f['body']}px; color: {t['text-secondary']}; }}
QLabel#brandName {{ font-size: {f['section']}px; font-weight: 700; color: {t['brand-ink']}; }}
QLabel#brandSub {{ font-size: {f['micro']}px; color: {t['text-muted']}; }}
QLabel#sectionTitle {{ font-size: {f['section']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#cardTitle {{ font-size: {f['card']}px; font-weight: 600; color: {t['text-primary']}; }}
/* 分组标题：与说明拉开字号/字重；保留正常字距，适用于阿拉伯语连写。 */
QLabel#sectionLabel {{
    font-size: {f['label']}px; font-weight: 600; color: {t['text-secondary']};
}}
QLabel#subtitle {{ font-size: {f['body']}px; color: {t['text-secondary']}; }}
/* 页头副标题：与页面标题**同一行**（标题右侧），所以是 caption 档 + muted。
   页面标题从 28px 降到 title(22px)：桌面软件的窗口标题栏已经在说"这是哪个应用"，
   内容区不必再喊一次；省下的纵向空间全部给任务列表。 */
QLabel#pageSubtitle {{ font-size: {f['caption']}px; color: {t['text-muted']}; }}
/* 工作台工具区的文件名：它是**当前任务的标题**，不是页面大标题。22px 的 pageTitle
   放进 30px 高的工具条会把整条带子顶高，16px 半粗体在 macOS 工具区里更像标题。 */
QLabel#workbenchTitle {{ font-size: {f['section']}px; font-weight: 600; color: {t['brand-ink']}; }}
/* 工作台运行时说明（状态芯片右侧那一行）。出错时整行转红。
   ⚠️ 这里用 `error` 而**不是** `tone`：`QLabel[tone="…"]` 是 chip 的全局选择器，
   同名会让这一行套上芯片的底色/描边/padding（同 StatStrip 的坑）。 */
QLabel#workbenchNote {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
QLabel#workbenchNote[error="true"] {{ color: {t['danger']}; }}
QLabel#caption, QLabel#hint {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
QLabel#faint {{ font-size: {f['caption']}px; color: {t['text-muted']}; }}
QLabel#metric {{ font-size: {f['metric']}px; font-weight: 700; color: {t['text-primary']}; }}
/* These existing semantic names previously fell through to the body style. */
QLabel#termsHeading {{ font-size: {f['section']}px; font-weight: 600; color: {t['text-primary']}; }}
/* U-8: TermsPanel roots autoFillBackground=True.  Without a QSS background
   it fills with palette(window), which is dark on macOS light theme -> the
   whole panel (banner/table margins/action rows) turns black.  Paint the root
   with the panel token so everything laid directly on it inherits it. */
QWidget#termsPanelRoot {{
    background: {t['bg-surface']};
}}
/* U-8: selection changes only the row background.  Setting `color` here
   overrides the status cell's own foreground, making a selected "暂定" row's
   dot and text black instead of the status colour. */
QTableView#termsTable::item:selected {{
    background: {t['bg-surface-subtle']};
}}
/* The review readiness line is a secondary status strip now, not a page title;
   the compact metric overview above it carries the visual weight. */
QLabel#reviewHeadline {{ font-size: {f['body']}px; font-weight: 600; color: {t['text-secondary']}; }}
QLabel#reviewItemTitle {{ font-size: {f['card']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel[role="muted"] {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
QLabel#statusError {{ color: {t['danger']}; font-weight: 600; }}
QLabel#statusOk {{ color: {t['success']}; font-weight: 600; }}
QLabel#statusWarn {{ color: {t['warning']}; font-weight: 600; }}
/* 新手指南：左侧步骤栏（当前步骤强调色、已完成淡化），第 4 步的两张大按钮。 */
QFrame#onboardingSide {{ background: {t['bg-surface-sunken']}; border: none;
    border-right: 1px solid {t['border-hairline']}; }}
QLabel#onboardingStep {{ font-size: {f['body']}px; color: {t['text-muted']}; padding: 4px 0; }}
QLabel#onboardingStep[state="current"] {{ color: {t['accent']}; font-weight: 700; }}
QLabel#onboardingStep[state="done"] {{ color: {t['text-secondary']}; }}
QFrame#onboardingChoice {{ background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px; }}
QFrame#onboardingChoice:hover, QFrame#onboardingChoice:focus {{ border-color: {t['accent']}; }}
/* 不可点的选择卡同样是"没有面"：去掉填充，只留一圈极淡的轮廓（F7）。 */
QFrame#onboardingChoice:disabled {{ background: transparent; border-color: {t['border-faint']}; }}
QFrame#onboardingChoice QLabel {{ background: transparent; }}
QLabel#link {{ color: {t['accent']}; font-weight: 600; }}
/* ================= 交付工作区 ================= */
/* 顶部成果身份：标题 + 冻结版本芯片 + 文件名 + 统计行（文件数 / 总大小 / 交付时间）。
   统计与状态同源（冻结快照的 manifest），这里只负责字号层级，不画彩底。 */
QLabel#deliveryTitle {{ font-size: {f['display']}px; font-weight: 700; color: {t['text-primary']}; }}
QLabel#deliveryDocName {{ font-size: {f['card']}px; color: {t['text-secondary']}; }}
QLabel#deliveryMeta {{ font-size: {f['footnote']}px; color: {t['text-secondary']}; }}
QFrame#deliveryMetaDivider {{ background: {t['border-hairline']}; border: none;
    min-width: 1px; max-width: 1px; }}
/* 内容分组：扁平的一张面，只有发丝线，没有投影——参考图的文件列表就是这种分层。 */
QFrame#deliveryGroup {{
    background: {t['bg-surface']};
    border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
}}
QLabel#deliveryGroupTitle {{ font-size: {f['card']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#deliveryGroupHint {{ font-size: {f['footnote']}px; color: {t['text-secondary']}; }}
/* 分组图标：浅色圆角方块 + 语义色图标；色调只表达"成果类别"，不是状态。 */
QFrame#deliveryTile {{ background: {t['accent-soft']}; border: none;
    border-radius: {r['md']}px; }}
QFrame#deliveryTile[tone="bilingual"] {{ background: {t['info-soft']}; }}
QFrame#deliveryTile[tone="terms"] {{ background: {t['success-soft']}; }}
QFrame#deliveryTile[tone="technical"] {{ background: {t['bg-surface-sunken']}; }}
/* 格式标签：按格式取色，同一个格式在整页里永远同一个颜色与宽度。 */
/* 冻结版本芯片：浅绿底 + 绿字 + 勾选图标（图标在控件里，不只靠颜色）。 */
QFrame#frozenPill {{
    background: {t['success-soft']};
    border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
}}
QLabel#frozenPillText {{ font-size: {f['footnote']}px; font-weight: 600;
    color: {t['success']}; background: transparent; }}
QLabel#formatBadge {{ font-size: {f['micro']}px; font-weight: 600;
    background: {t['bg-surface-sunken']}; color: {t['text-secondary']};
    border: 1px solid {t['border-hairline']}; border-radius: {r['sm']}px;
    padding: 1px 6px; }}
QLabel#formatBadge[format="accent"] {{ background: {t['accent-soft']}; color: {t['accent']}; }}
QLabel#formatBadge[format="success"] {{ background: {t['success-soft']}; color: {t['success']}; }}
QLabel#formatBadge[format="warning"] {{ background: {t['warning-soft']}; color: {t['warning']}; }}
QLabel#formatBadge[format="info"] {{ background: {t['info-soft']}; color: {t['info']}; }}
QLabel#formatBadge[format="muted"] {{ background: {t['bg-surface-sunken']}; color: {t['text-secondary']}; }}
QLabel#formatBadge[format="danger"] {{ background: {t['danger-soft']}; color: {t['danger']}; }}
/* 文件行：只有悬停才浮一点底色；行与行之间是一条发丝线，不是独立卡片。 */
QFrame#deliveryFileRow {{ background: transparent; border: none;
    border-radius: {r['sm']}px; }}
QFrame#deliveryFileRow[hover="true"] {{ background: {t['bg-hover']}; }}
QLabel#deliveryFileName {{ font-size: {f['body']}px; color: {t['text-primary']}; }}
QLabel#deliveryFileName[missing="true"] {{ color: {t['text-secondary']}; }}
QLabel#deliveryFileSize {{ font-size: {f['footnote']}px; color: {t['text-muted']}; }}
QLabel#deliveryFileSize[missing="true"] {{ color: {t['danger']}; font-weight: 600; }}
QFrame#deliveryHairline, QFrame#deliveryDivider {{
    background: {t['border-hairline']}; border: none;
}}
/* 技术附件：低视觉权重的一块（浅底、无投影），展开后才与内容分组同亮度。 */
QFrame#deliveryTechnical {{
    background: {t['bg-surface-subtle']};
    border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
}}
QFrame#deliveryTechnical[open="true"] {{ background: {t['bg-surface']}; }}
QFrame#deliveryTechnicalHeader {{ background: transparent; border: none;
    border-radius: {r['md']}px; }}
QFrame#deliveryTechnicalHeader[hover="true"] {{ background: {t['bg-hover']}; }}
QFrame#deliveryTechnicalHeader:focus {{ border: 1px solid {t['accent-border']}; }}
/* 图标按钮挂菜单时不画系统下拉箭头（菜单由点击打开，不另开一个小三角热区）。 */
QPushButton#iconButton::menu-indicator, QToolButton#iconButton::menu-indicator {{
    image: none; width: 0px;
}}
/* 「更多」用 QToolButton 才能用键盘打开菜单；外观与图标按钮同一套。 */
QToolButton#iconButton {{
    min-width: {box('md', pad_y=0)}px; max-width: {box('md', pad_y=0)}px;
    min-height: {box('md', pad_y=0)}px; max-height: {box('md', pad_y=0)}px;
    padding: 0; border-radius: {c['md'] // 2 - 1}px;
    background: transparent; border: 1px solid transparent;
    color: {t['text-secondary']};
}}
QToolButton#iconButton:hover {{ background: {t['bg-hover']}; color: {t['text-primary']}; }}
QToolButton#iconButton:pressed {{ background: {t['bg-selected']}; }}
QToolButton#iconButton:focus {{ border-color: {t['accent']}; }}
QToolButton#iconButton::menu-indicator {{ image: none; width: 0px; }}
{chip_rules()}

/* ================= 面（卡片） ================= */
/* 填充、内描边和投影由 Surface 统一绘制，QSS 不重复占用边距。 */
QFrame#card, QWidget#card, QFrame#headerCard, QWidget#headerCard,
QFrame#sectionCard, QFrame#settingsGroup, QFrame#continueCard, QFrame#surface,
QFrame#gridCard {{
    background: transparent; border: none;
}}
/* 卡片上的表格：表格与表头都透明，只留表头下的一条发丝线（面由卡片给）。 */
QFrame#gridCard QTableWidget, QFrame#gridCard QTableView#segmentGrid {{ background: transparent; border: none; border-radius: 0; }}
QFrame#gridCard QHeaderView::section {{ background: transparent; }}
/* 卡片内的分区（事实列表、编辑器外壳） */
QFrame#sunken, QWidget#sunken {{
    background: {t['bg-surface-sunken']};
    border: 1px solid {t['border-faint']};
    border-radius: {r['md']}px;
}}
/* 虚线卡片：Web 界面的"系统任务区/空槽位" */
QFrame#dashedCard, QWidget#dashedCard {{
    background: transparent;
    border: 1px dashed {t['border-strong']};
    border-radius: {r['md']}px;
}}
QFrame#cardHeader {{ background: transparent; border: none;
    border-bottom: 1px solid {t['border-hairline']}; }}
QFrame#cardFooter {{ background: transparent; border: none;
    border-top: 1px solid {t['border-hairline']}; }}
QFrame#hairline {{ background: {t['border-hairline']}; max-height: 1px; border: none; }}
/* 空状态：Web 界面里"还没有任务 / 没有被排除的段落"是居中的图标 + 标题 + 说明，
   不是一块空白列表；虚线卡与 `dashedCard` 同源，避免每页各画一种空槽位。 */
QFrame#emptyState, QWidget#emptyState {{
    background: {t['bg-surface-subtle']};
    border: 1px dashed {t['border-strong']};
    border-radius: {r['md']}px;
}}
QLabel#emptyTitle {{ font-size: {f['body']}px; font-weight: 600; color: {t['text-primary']}; }}
/* 整页空状态：直接放在页面底色上，不是卡里的虚线卡 */
QFrame#emptyState[page="true"] {{ background: transparent; border: none; }}
QFrame#emptyState[page="true"] QLabel#emptyTitle {{ font-size: {f['card']}px; }}
QFrame#emptyState[page="true"] QLabel#emptyHint {{ font-size: {f['body']}px; }}
QLabel#emptyHint {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
/* 表单：标签在输入框**上方**（旧界面如此），而不是右对齐挤在左侧窄列里 */
/* 字段标签比输入框里的正文小一档（macOS 设置窗口的做法），层级才分得开。 */
QLabel#fieldLabel {{ font-size: {f['footnote']}px; color: {t['text-secondary']}; font-weight: 500; }}
QLabel#fieldHint {{ font-size: {f['caption']}px; color: {t['text-muted']}; }}
/* 密钥输入：一个"输入框外壳"，右侧放显示/隐藏按钮（QSS 没有 :focus-within） */
QFrame#inputGroup {{
    background: {t['bg-surface']};
    border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
}}
QFrame#inputGroup[focus="true"] {{ border-color: {t['accent']}; }}
QLineEdit#inputBare {{
    background: transparent; border: none;
    padding: 0 {sp['xs']}px; min-height: {box('md', pad_y=0, border=1)}px;
    color: {t['text-primary']};
}}
QLineEdit#inputBare:focus {{ border: none; }}
/* 输入框内的图标按钮：不要自成一块方框，只保留悬停/选中的底色。
   高度与同框的裸输入框对齐（都按"外壳吃掉 1px 边框"算），
   这样整个密钥框 = CONTROL md，和普通 QLineEdit 一样高。 */
QFrame#inputGroup QPushButton#iconButton {{
    border: none; background: transparent;
    min-width: {box('md', pad_y=0, border=1)}px;
    max-width: {box('md', pad_y=0, border=1)}px;
    min-height: {box('md', pad_y=0, border=1)}px;
}}
QFrame#inputGroup QPushButton#iconButton:hover {{ background: {t['bg-hover']}; }}
QPushButton#iconButton:checked {{ background: {t['bg-selected']}; border-color: {t['accent-border']}; }}
/* 外观页的主题预览卡：一张"可点的色卡"。
   ⚠️ 尺寸必须写在这里（min/max-width/height），**不能只靠代码里的 setFixedSize**：
   Qt 的 QSS ``min-height`` 会**覆盖** setFixedSize 设下的下限（实测：泛用的
   ``QPushButton {{ min-height: 30px }}`` 把 78px 的色卡压成 30px，色块、主题名、
   说明全部被裁掉）。且 QSS 的 min/max 指的是**内容盒**（不含 2×2px 边框），
   所以这里写 THEME_CARD 减去边框 —— 渲染出来正好等于 THEME_CARD，
   与代码里的 setFixedSize 三处一致。 */
QPushButton#themeCard {{
    background: transparent;
    border: 2px solid {t['border-hairline']};
    border-radius: {r['md']}px;
    padding: 0;
    min-width: {THEME_CARD['width'] - 4}px; max-width: {THEME_CARD['width'] - 4}px;
    min-height: {THEME_CARD['height'] - 4}px; max-height: {THEME_CARD['height'] - 4}px;
}}
QPushButton#themeCard:hover {{ border-color: {t['border-strong']}; background: {t['bg-hover']}; }}
/* 焦点态必须自己写一条：``QPushButton:focus`` 是 0 个 id 的规则，压不过上面的
   #themeCard（Qt 按"id 数 > 伪类数"排优先级），于是键盘焦点在这张卡上不可见。 */
QPushButton#themeCard:focus {{ border-color: {t['accent']}; }}
QPushButton#themeCard:checked {{
    border-color: {t['accent']}; background: {t['accent-soft']};
}}
/* 首页卡片视图：任务卡 + 项目分组标题（旧 Web 界面"按项目分组"的那一屏） */
/* 滚动区的画布：QScrollArea 的 viewport 不画背景，没有这一层就会露出未绘制的
   黑色区域（尤其卡片视图里分组不足一行时）。 */
QWidget#pageCanvas {{ background: {t['bg-page']}; }}
QFrame#taskCard {{
    background: {t['bg-surface']};
    border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
}}
QFrame#taskCard:hover {{ border-color: {t['border-strong']}; background: {t['bg-hover']}; }}
QFrame#taskCard[selected="true"] {{
    border: 2px solid {t['accent']}; background: {t['accent-soft']};
}}
QLabel#taskCardTitle {{ font-size: {f['card']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#taskCardMeta {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
/* Golden Gate 任务卡：上半是沉底的"文档区"（左上格式角标、右上更新时间），
   下半是文字。卡片自身的圆角 12，文档区只圆上两角，和卡片外轮廓同心。 */
QFrame#tileThumb {{
    background: {t['bg-surface-sunken']}; border: none;
    border-bottom: 1px solid {t['border-hairline']};
    border-top-left-radius: {r['md']}px; border-top-right-radius: {r['md']}px;
}}
QFrame#taskCard[selected="true"] QFrame#tileThumb {{ background: {t['accent-soft']}; }}
QFrame#taskCard:focus {{ border: 2px solid {t['accent']}; }}
QLabel#tileBadge {{
    background: {t['bg-surface']}; color: {t['text-secondary']};
    border: 1px solid {t['border-hairline']}; border-radius: {r['sm']}px;
    padding: 1px 6px; font-size: {f['micro']}px; font-weight: 700;
}}
QLabel#tileTime {{ font-size: {f['micro']}px; color: {t['text-muted']}; background: transparent; }}
QLabel#taskCardStatus {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
QLabel#taskCardStatus[state="danger"] {{ color: {t['danger']}; }}
QLabel#taskCardStatus[state="ok"] {{ color: {t['success']}; }}
/* 继续上次的工作：页面里唯一一张"抬起"的卡 */
/* 小标题（"继续上次的工作"）不是动作也不是选中：不用主色（色彩审校 C6）。 */
QLabel#eyebrow {{ font-size: {f['caption']}px; font-weight: 600; color: {t['text-secondary']}; }}
QLabel#continueTitle {{ font-size: {f['reading']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#continueStatus {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
/* ================= 译前准备：翻译风格（Golden Gate） ================= */
QFrame#styleCard {{
    background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
}}
QFrame#styleCard:hover {{ border-color: {t['border-strong']}; }}
QFrame#styleCard:focus {{ border-color: {t['accent']}; }}
QFrame#styleCard[selected="true"] {{ border: 2px solid {t['accent']}; background: {t['bg-surface']}; }}
QFrame#styleCard QLabel {{ background: transparent; }}
QLabel#styleCardTitle {{ font-size: {f['card']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#styleCardSummary {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
QLabel#radioRing {{ border: 1.5px solid {t['border-strong']}; border-radius: 9px; background: transparent; }}
QLabel#styleSample {{
    background: {t['bg-surface-sunken']}; border-radius: {r['sm']}px;
    padding: {sp['sm']}px {sp['md']}px; font-size: {f['label']}px; color: {t['text-primary']};
}}
QSlider::groove:horizontal {{ height: 4px; background: {t['bg-surface-sunken']}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {t['accent']}; border-radius: 2px; }}
QSlider::sub-page:horizontal:disabled {{ background: {t['border-strong']}; }}
QSlider::handle:horizontal {{
    background: {t['bg-surface-raised']}; border: 1px solid {t['control-border']};
    width: 16px; height: 16px; margin: -7px 0; border-radius: 8px;
}}
/* 卡片右下角的"打开任务 →"：**静止态不用强调色**。
   一屏 14 张卡片时，14 条 accent 蓝链接比卡片标题还抢眼，整屏都是"蓝色小尾巴"；
   它是"这张卡可点开"的提示，所以静止态退成 muted，悬停 / 选中才升为 accent。
   入口与功能一个没少（双击、单击选中、提示文字都还在）。 */
/* ⚠️ 卡片里的「打开任务 →」必须是**独占** objectName：`QLabel#link` 是全局可点链接
   的 accent 规则，而 Qt 在"短选择器 vs 后代选择器"同时命中同一个控件时把短的排在
   前面 —— `QFrame#taskCard QLabel#link` 这类后代规则会被它永久盖掉（实测真实窗口里
   107 张卡的同一句话全是 accent 蓝）。所以这里用单条 #id 规则把它压成 muted，
   悬停反馈交给卡片自己的 background（同一层级、没有竞争选择器，实测生效）。 */
QLabel#taskCardLink {{ color: {t['text-muted']}; font-weight: 500; }}
QLabel#groupHeading {{ font-size: {f['section']}px; font-weight: 600; color: {t['text-primary']}; }}
{strip_rules()}

/* ================= 指标条（首页） =================
   四张 69px 高的指标卡是 Web Dashboard 的语法：它们把"任务总数 / 运行中 / 已交付 /
   有错误"这四个**同一档**的数字各占一个大盒子，抢走了列表的纵向空间。
   这里改成一行内联指标：标签 muted(12) + 数值 primary/semibold(14)，用 1px 发丝线
   分隔。信息一个不少，视觉权重降到"一行说明"。没有卡片、没有投影、没有描边。 */
QFrame#statStrip {{ background: transparent; border: none; }}
QFrame#statStrip QLabel {{ background: transparent; }}
QLabel#statLabel {{ font-size: {f['caption']}px; color: {t['text-muted']}; }}
/* ⚠️ 这里的动态属性叫 **emphasis**，不叫 tone：`QLabel[tone="…"]` 是 chip 的**全局**
   属性选择器（见 :data:`CHIP_TONES`），只要某个 QLabel 身上有同名属性，它就会连
   chip 的底色/描边/padding 一起套上（实测：统计条里的 "0" 被画成一个圆角小盒子）。
   两个组件共用一个动态属性名，就是"另一个组件的规则悄悄生效"的来源。 */
QLabel#statValue {{ font-size: {f['body']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#statValue[emphasis="accent"] {{ color: {t['accent']}; }}
QLabel#statValue[emphasis="danger"] {{ color: {t['danger']}; }}
QLabel#statValue[emphasis="ok"] {{ color: {t['success']}; }}
QLabel#statValue[emphasis="muted"] {{ color: {t['text-muted']}; font-weight: 500; }}
QFrame#statSeparator {{ background: {t['border-hairline']}; border: none; max-width: 1px; }}

/* ================= 侧栏 ================= */
/* 侧栏属于"外壳"那一层：透明，外壳的渐变从它后面透出来；不再有右边线。 */
QWidget#sidebar {{ background: transparent; border: none; }}
QWidget#sidebar QLabel {{ background: transparent; }}
QPushButton#navItem {{
    background: transparent; border: 1px solid transparent;
    border-radius: {r['sm'] + 2}px; padding: 0 {sp['sm'] + 2}px;
    min-height: 34px; max-height: 34px; text-align: left; color: {t['text-secondary']};
    font-size: {f['nav']}px; font-weight: 400;
}}
QPushButton#navItem:hover {{ background: {t['bg-hover']}; color: {t['text-primary']}; }}
/* 选中 = 一片浅色玻璃（2026-10-16 验收：浅蓝底不醒目，强调色描边又太硬）：半透明亮面、
   同色亮边、柔和投影（components.glass_selection），加强调色双色图标（图标引擎按
   QIcon.State.On 给出）。 */
QPushButton#navItem:checked {{
    background: {glass_fill}; border-color: {glass_rim};
    color: {t['accent-active']}; font-weight: 600;
}}
/* 侧栏小节标题（"最近项目"）与项目条目 */
QLabel#navSection {{ font-size: {f['body']}px; font-weight: 600; color: {t['text-muted']}; }}
QPushButton#navProject {{
    background: transparent; border: 1px solid transparent;
    border-radius: {r['sm']}px; padding: {sp['xs']}px {sp['md']}px;
    min-height: {36 - 2 * sp['xs'] - 2}px; text-align: left; color: {t['text-secondary']};
    font-size: {f['body']}px; font-weight: 500;
}}
QPushButton#navProject:hover {{ background: {t['bg-hover']}; color: {t['text-primary']}; }}
QPushButton#navProject:checked {{
    background: {glass_fill}; border-color: {glass_rim};
    color: {t['accent-active']}; font-weight: 600;
}}
QPushButton#navItem:focus, QPushButton#navProject:focus {{ border-color: {t['accent']}; }}

/* 项目主从导航：用一个公共底面承载全部行，侧标记跟随文字方向。 */
QFrame#projectNavigator {{
    background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
}}
QFrame#projectDivider {{ background: {t['border-subtle']}; border: none; }}
QFrame#projectNavigator QPushButton#navProject {{
    background: transparent; border: 1px solid transparent; border-radius: {r['sm']}px;
    padding: 0; min-height: 54px;
}}
QFrame#projectNavigator QPushButton#navProject:hover {{ background: {t['bg-surface-sunken']}; }}
QFrame#projectNavigator QPushButton#navProject:checked,
QFrame#projectNavigator QPushButton#navProject:pressed {{
    background: {t['accent-soft-hover']};
}}
QFrame#projectNavigator QPushButton#navProject:focus {{ border-color: {t['accent']}; }}
QFrame#currentProjectMark {{ background: {t['accent']}; border: none; border-radius: 2px; }}
QLabel#projectRowName[currentProject="true"] {{ color: {t['accent-active']}; }}
/* 侧栏底部（引擎状态 + 配置入口）：一条 1px 分隔 + 透明底，不再是一张浮起的小卡。
   它贴着侧栏底边，是"常驻的属性区"，不是内容卡片。 */
QFrame#sidebarFooter {{
    background: transparent; border: none;
    border-top: 1px solid {t['border-sidebar']};
}}
QFrame#sidebarFooter QLabel {{ background: transparent; }}
/* #518：侧栏左下角轻量更新提醒卡（设置行上方）。柔和 accent 浅底区分中性控制行，
   顶行图标 + 标题 + 版本徽章 + 关闭 ×，底行满宽均衡双按钮（无空洞留白）。 */
QFrame#updatePill {{
    background: {t['accent-soft']}; border: 1px solid {t['accent-border']};
    border-radius: {r['md']}px;
}}
QLabel#updateCardIcon {{
    background: transparent; border: none;
}}
QLabel#updateCardTitle {{
    background: transparent; color: {t['text-primary']};
    font-size: {f['caption']}px; font-weight: 600;
}}
QLabel#updateCardVersion {{
    background: {t['bg-surface']}; color: {t['accent']};
    border: 1px solid {t['accent-border']}; border-radius: {r['sm']}px;
    padding: 0px 5px; font-size: {f['micro']}px; font-weight: 600;
}}
QLabel#updateCardPct {{
    background: transparent; color: {t['accent']};
    font-size: {f['caption']}px; font-weight: 600;
}}
QLabel#updateCardMeta {{
    background: transparent; color: {t['text-secondary']};
    font-size: {f['micro']}px;
}}
QToolButton#updateCardClose {{
    background: transparent; border: none; border-radius: {r['sm']}px; padding: 2px;
}}
QToolButton#updateCardClose:hover {{ background: {t['bg-hover']}; }}
QProgressBar#updateCardProgress {{
    background: {t['bg-surface']}; border: none; border-radius: 2px;
    max-height: 4px; min-height: 4px;
}}
QProgressBar#updateCardProgress::chunk {{
    background: {t['accent-fill']}; border-radius: 2px;
}}
QTextBrowser#updateHighlights {{
    background: {t['bg-surface-sunken']}; border: 1px solid {t['border-faint']};
    border-radius: {r['md']}px; padding: {sp['sm']}px;
    color: {t['text-primary']}; min-height: 150px;
}}
/* #518 Phase 2：独立更新弹窗（版本头 + 进度条 + 更新内容卡片 + 双按钮底栏）。 */
QDialog#updateDialog {{
    background: {t['bg-page']};
}}
QFrame#updateProgressBlock {{
    background: transparent; border: none;
}}
QLabel#updateProgressStatus {{
    color: {t['text-primary']}; font-weight: 600;
}}
QLabel#updateProgressBytes {{
    color: {t['text-secondary']}; font-size: {f['caption']}px;
}}
QProgressBar#updateDialogProgress {{
    background: {t['bg-surface-sunken']}; border: none; border-radius: 2px;
    max-height: 6px; min-height: 6px;
}}
QProgressBar#updateDialogProgress::chunk {{
    background: {t['accent']}; border-radius: 2px;
}}
QLabel#updateDialogHint {{
    background: transparent; border: none; padding: 0;
    color: {t['text-muted']}; font-size: {f['caption']}px;
}}
QLabel#updateDialogHint[alert="true"] {{
    color: {t['danger']};
}}
QTextBrowser#updateNotesCard {{
    background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px; padding: {sp['md']}px;
    color: {t['text-primary']}; min-height: 180px;
}}
/* 引擎状态点：8px 圆点。属性名同样避开 chip 的 `tone`（原因见统计条那段注释）。 */
QLabel#engineDot {{ border-radius: 4px; }}
QLabel#engineDot[state="ok"] {{ background: {t['success']}; }}
QLabel#engineDot[state="warn"] {{ background: {t['warning']}; }}
QLabel#engineDot[state="muted"] {{ background: {t['text-muted']}; }}
QLabel#engineDot[state="error"] {{ background: {t['danger']}; }}
/* 设置窗口顶部的页签（macOS 设置窗口的工具栏样式：图标在上、文字在下）。 */
QToolButton#settingsTab {{
    background: transparent; border: 1px solid transparent; border-radius: {r['sm']}px;
    padding: {sp['xs'] - 1}px {sp['sm'] - 1}px; color: {t['text-secondary']};
    font-size: {f['caption']}px; min-width: 64px;
}}
QToolButton#settingsTab:hover {{ background: {t['bg-hover']}; }}
QToolButton#settingsTab:checked {{ background: {t['accent-soft-hover']}; color: {t['accent-active']}; }}
QToolButton#settingsTab:focus {{ border-color: {t['accent']}; }}
QFrame#settingsToolbar {{ background: {t['bg-surface']}; border: none;
    border-bottom: 1px solid {t['border-hairline']}; }}
/* C-35 (U-7)：设置底栏与内容同色，只用一条发丝线分隔，状态与按钮同一行。 */
QWidget#settingsFooter {{ background: {t['bg-surface']};
    border-top: 1px solid {t['border-hairline']}; }}
QLabel#monoValue {{ font-family: "SF Mono", Menlo, monospace; font-size: {f['caption']}px;
    color: {t['text-secondary']}; }}
QLabel#metricInline {{ font-weight: 600; color: {t['text-primary']}; }}
QLabel#formatFile {{ font-size: {f['micro']}px; color: {t['text-muted']}; }}
QLabel#betaBadge {{ font-size: {f['micro']}px; font-weight: 700; color: {t['warning']};
    border: 1px solid {t['warning']}; border-radius: {r['sm']}px; padding: 0 4px; }}
QLabel#engineState {{ font-size: {f['body']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#engineModel {{ font-size: {f['caption']}px; color: {t['text-muted']}; }}
/* 引擎状态：侧栏底部一枚浅色圆角条（状态点 + 已配置 + 模型名），与品牌行之间一条发丝线 */
QFrame#engineCard {{
    background: {t['bg-surface-sunken']}; border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
}}
QFrame#engineCard QLabel {{ background: transparent; }}
/* 圆形工具按钮（侧栏底部的设置、工具栏的返回/检查器）：QToolButton 自己的圆角必须
   等于半高（32px → 16），否则 Qt 画成直角。 */
QToolButton#roundButton {{
    background: {t['control-bg']}; border: 1px solid {t['control-border']};
    border-radius: 16px; min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px;
    padding: 0; color: {t['text-secondary']};
}}
QToolButton#roundButton:hover {{ background: {t['bg-hover']}; color: {t['text-primary']}; }}
QToolButton#roundButton:pressed {{ background: {t['bg-selected']}; }}
QToolButton#roundButton:focus {{ border-color: {t['accent']}; }}
QToolButton#roundButton:checked {{ background: {t['accent-soft']}; border-color: {t['accent-border']}; }}
/* 轻浮窗（运行记录、任务详情）：Qt.Popup，点外面 / Esc 关闭。 */
QFrame#popover {{ background: transparent; border: none; }}
QFrame#popover QListWidget {{ background: transparent; border: none; }}
QFrame#popover QScrollArea, QFrame#popover QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
/* #520 小通知卡片：与页面同一层表面，圆角 + 发丝线；语气只在图标和文字上，不铺彩底。 */
QFrame#noticeToast {{ background: {t['bg-surface']}; border: 1px solid {t['border-hairline']}; border-radius: {r['md']}px; }}
QFrame#noticeBanner {{ background: {t['bg-surface']}; border: 1px solid {t['border-hairline']}; border-radius: {r['md']}px; }}
/* #944 审批：工作台横条、审批卡片与引文块只用主题 token；文字字号/颜色交给 style 角色。 */
QFrame#approvalBanner {{
    background: {t['bg-surface']}; border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
}}
QFrame#approvalBanner QLabel {{ background: transparent; }}
QFrame#approvalProposalCard {{
    background: {t['bg-surface']}; border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
}}
QFrame#approvalProposalCard QLabel {{ background: transparent; }}
QFrame#approvalQuoteBlock {{
    background: {t['bg-surface-sunken']}; border: 1px solid {t['border-hairline']};
    border-left: 2px solid {t['border-strong']}; border-radius: {r['sm']}px;
}}
QFrame#approvalQuoteBlock QLabel {{ background: transparent; }}
/* #521：准备页与交付页共用的交付摘要行：一张带圆角的浅面，图标 + 方案 + 文件数。 */
QFrame#deliverySummaryRow {{ background: {t['bg-surface']}; border: 1px solid {t['border-hairline']}; border-radius: {r['md']}px; }}
/* 检查与修复是浮层里的内容：底色交给浮层（「凸」字卡片同一层表面），自己不再铺一层。 */
QFrame#followupDrawer {{ background: transparent; border: none; }}
QFrame#followupDrawer QScrollArea, QFrame#followupDrawer QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollArea#segmentReferences, QWidget#segmentReferencesBody {{ background: {t['bg-surface']}; border: none; }}
/* 检查与修复：每一项一张卡，同一个结构（图标 / 标题 / 一句说明 / 动作）。
   严重程度只靠图标颜色区分（✕ 红 / ⚠ 黄 / ✓ 绿），不铺整块彩色底。 */
QFrame#issueCard {{
    background: {t['bg-surface']}; border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
}}
/* 下拉卡片里的各项不再是卡中卡：没有边框和底色，只用一道发丝线隔开。 */
QFrame#followupDrawer QFrame#issueCard {{
    background: transparent; border: none; border-bottom: 1px solid {t['border-hairline']};
    border-radius: 0;
}}
QToolButton#issueToggle {{ background: transparent; border: none; border-radius: {r['sm']}px;
    padding: 0; min-width: 20px; min-height: 20px; }}
QToolButton#issueToggle:hover {{ background: {t['bg-hover']}; }}
/* 运行记录翻上去后浮在底部的"回到最新"：胶囊高 28，圆角取半高（大于半高 Qt 会画成方角） */
QPushButton#jumpLatest {{
    background: {t['bg-surface']}; color: {t['text-primary']};
    border: 1px solid {t['border-strong']}; border-radius: 14px;
    min-height: 26px; max-height: 26px; padding: 0 12px; font-size: {f['caption']}px;
}}
QPushButton#jumpLatest:hover {{ background: {t['bg-hover']}; }}
QLabel#issueTitle {{ font-size: {f['body']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#issueSummary {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
QLabel#issueEvidence {{ font-size: {f['caption']}px; color: {t['text-primary']}; }}
QLabel#issueWarning {{ font-size: {f['caption']}px; color: {t['warning']}; }}
QLabel#groupCaption {{ font-size: {f['label']}px; font-weight: 600; color: {t['text-secondary']};
    padding: 2px 2px 0 2px; }}
QListWidget#issueList {{ background: {t['bg-surface-sunken']}; border: none;
    border-radius: {r['md']}px; font-size: {f['caption']}px; }}
/* 审校队列：与"检查与修复"的列表同一套沉底面板，不用输入框的描边盒子。 */
QListWidget#reviewQueue {{ background: transparent; border: 1px solid transparent;
    border-radius: {r['sm']}px; font-size: {f['label']}px; }}
QListWidget#reviewQueue::item {{ border-radius: {r['sm']}px; padding: 4px 9px; }}
QListWidget#reviewQueue::item:hover {{ background: {t['qa-hover']}; }}
QListWidget#reviewQueue::item:selected {{
    background: {t['accent-soft-hover']}; color: {t['accent-active']};
    border: 1px solid {t['accent-border']}; border-left: 3px solid {t['accent']};
    padding: 3px 8px 3px 6px;
}}
QListWidget#reviewQueue[rtl="true"]::item:selected {{
    border-left: 1px solid {t['accent-border']}; border-right: 3px solid {t['accent']};
    padding: 3px 6px 3px 8px;
}}
QListWidget#reviewQueue:focus {{ border-color: {t['qa-hover']}; }}
/* 决策工作台：分组标题是一行轻量的分节标题，不是一排大按钮——扁平、左对齐、
   只在悬停时给极浅底色，让左栏读起来像一份队列而不是一排控件。 */
QPushButton#reviewGroupHeader {{
    text-align: left; padding: 4px 8px; border: none; border-radius: {r['md']}px;
    background: transparent; color: {t['text-secondary']};
    font-size: {f['label']}px; font-weight: 600;
}}
QPushButton#reviewGroupHeader:hover {{ background: {t['bg-hover']}; color: {t['text-primary']}; }}
QPushButton#reviewGroupHeader:checked {{ background: transparent; color: {t['text-primary']}; }}
QFrame#qaQueue QPushButton#filterChip {{
    text-align: left; padding: 0; border: 1px solid {t['border-hairline']};
    border-radius: {r['sm']}px; background: {t['bg-surface']};
}}
QFrame#qaQueue QPushButton#filterChip:hover {{
    border-color: {t['border-strong']};
}}
QFrame#qaQueue QPushButton#filterChip:checked {{
    background: {t['accent-soft']}; border-color: {t['accent-border']};
}}
QFrame#qaQueue QPushButton#filterChip:focus {{
    border-color: {t['focus-ring']};
}}
QFrame#qaQueue QPushButton#filterChip QLabel#filterChipLabel,
QFrame#qaQueue QPushButton#filterChip QLabel#filterChipCount {{
    background: transparent; color: {t['text-secondary']};
}}
QFrame#qaQueue QPushButton#filterChip:checked QLabel#filterChipLabel,
QFrame#qaQueue QPushButton#filterChip:checked QLabel#filterChipCount {{
    color: {t['accent']}; font-weight: 600;
}}
QLabel#attentionHeading {{ font-size: {f['label']}px; font-weight: 700; color: {t['warning']}; }}
/* 底栏字数：本身可点（打开字数浮窗）。 */
QLabel#wordTotal {{ color: {t['text-secondary']}; font-size: {f['caption']}px; background: transparent; }}
QLabel#wordTotal:hover {{ color: {t['accent']}; text-decoration: underline; }}
QLabel#wordTotal:focus {{ color: {t['accent']}; }}
/* 运行状态组：进度条 + 百分比 + 状态说明，整组可点（打开运行记录）。 */
QFrame#runStatus {{ background: transparent; border: 1px solid transparent; border-radius: {r['md']}px; }}
QFrame#runStatus:hover {{ background: {t['bg-hover']}; }}
QFrame#runStatus:focus {{ border-color: {t['focus-ring']}; }}
/* 运行记录展开时，状态组画成「凸」字的上半截（RunStatusGroup.paintEvent），这里只让出底色。 */
QFrame#runStatus[tethered="true"] {{ background: transparent; border-color: transparent; }}
QLabel#runStatusLine {{ color: {t['text-secondary']}; font-size: {f['micro']}px; background: transparent; }}
QLabel#runStatusLine[tone="retrying"], QLabel#runStatusLine[tone="stalled"] {{ color: {t['warning']}; }}
QLabel#runStatusLine[tone="failed"] {{ color: {t['danger']}; }}
QLabel#runStatusPercent {{ color: {t['text-secondary']}; font-size: {f['micro']}px; background: transparent; }}
/* 检查与修复：进度条旁的状态图标；有问题时变黄 / 变红。 */
QToolButton#roundButton[check="warning"] {{ border-color: {t['warning']}; background: {t['warning-soft']}; }}
QToolButton#roundButton[check="danger"] {{ border-color: {t['danger']}; background: {t['danger-soft']}; }}
QLabel#countBadge {{
    background: {t['danger']}; color: {t['text-on-status']}; border-radius: 7px;
    min-width: 8px; min-height: 14px; max-height: 14px; padding: 0 3px;
    font-size: {f['micro']}px; font-weight: 600;
}}
QToolButton#roundButton[check="warning"] QLabel#countBadge {{ background: {t['warning']}; }}

/* ================= 按钮 ================= */
QPushButton {{
    background: {t['control-bg']};
    color: {t['text-primary']};
    border: 1px solid {t['control-border']};
    border-radius: {r['md']}px;
    padding: {sp['xs']}px {sp['md'] + 2}px;
    min-height: {box('md', pad_y=sp['xs'])}px;
    font-weight: 500;
}}
QPushButton:hover {{ background: {t['bg-hover']}; border-color: {t['border-strong']}; }}
QPushButton:pressed {{ background: {t['bg-selected']}; }}
QPushButton:focus {{ border-color: {t['accent']}; }}
/* 禁用态**没有填充**：可以点的按钮才有一块"面"，不可点的只剩灰字与一道极淡的
   轮廓。以前禁用是 bg-surface-sunken（#f2f4f7）的实底，压在页面上比可用的白按钮
   更有分量，可点性被读反（F7，2026-11-04 审查）。 */
QPushButton:disabled {{
    background: transparent; color: {t['disabled-ink']};
    border-color: {t['border-faint']};
}}
/* 展开行的原文浮层：看起来就是表格里的字，只是可以选中 */
QPlainTextEdit#inlineSource {{
    background: transparent; border: none; padding: 0; color: {t['text-primary']};
}}
/* 阅读区比界面正文大一档：段落网格、原文浮层、译文编辑框是用户真正在读的文字。
   字体走"阅读字体"那条回退链（设置 · 阅读；默认跟随界面字体，见
   ``theme.reading_font_stack``）——西文、中文、阿拉伯文都要有字可用。
   行距不在这里：Qt 的 QSS 没有 line-height，块级行距由
   :func:`reading_line_height` / :func:`set_reading_line_height` 交给绘制方。 */
QTableView#segmentGrid, QPlainTextEdit#inlineSource, QPlainTextEdit#targetEdit {{
    font-size: {f['reading']}px;{reading_family}
}}
QPlainTextEdit#inlineSource:focus {{ border: none; }}
/* 右栏：术语、前后文、需要注意 */
/* 术语：浅强调色底的条目，首选译名加粗；被点开（全文定位）时描边强调色。 */
QFrame#termChip {{
    background: {t['accent-soft']}; border: 1px solid transparent;
    border-radius: {r['sm']}px;
}}
QFrame#termChip:hover, QFrame#termChip:focus {{ border-color: {t['accent-border']}; }}
QFrame#termChip[active="true"] {{ border-color: {t['accent']}; background: {t['accent-soft-hover']}; }}
QFrame#termChip QLabel {{ background: transparent; }}
QFrame#tmCandidateCard {{
    background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['sm']}px;
}}
QLabel#candidateText {{ color: {t['text-primary']}; }}
QLabel#termSource {{ color: {t['text-primary']}; }}
QLabel#termArrow {{ color: {t['text-muted']}; }}
QLabel#termTarget {{ color: {t['text-primary']}; font-weight: 600; }}
QLabel#termCount {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}
/* #761: 编辑与插入是同一类轻量图标按钮，尺寸、底色、边框、hover 完全一致；
   以前 #termEdit 没有规则，落回 QToolButton 默认样式，于是留下灰底边框。 */
QToolButton#termEdit, QToolButton#termInsert {{
    background: transparent; border: none; border-radius: {r['sm']}px;
    color: {t['accent']}; font-weight: 700; min-width: 22px; min-height: 20px; padding: 0;
}}
QToolButton#termEdit:hover, QToolButton#termInsert:hover {{
    background: {t['bg-hover']};
}}
QToolButton#termEdit:disabled, QToolButton#termInsert:disabled {{
    color: {t['text-muted']};
}}
QLabel#termMissing {{ color: {t['warning']}; font-size: {f['caption']}px; }}
/* 全文定位条：「Pixie · 第 3 / 12 处 ↑ ↓ ✕」 */
QFrame#termFocusBar {{
    background: {t['accent-soft']}; border: 1px solid {t['accent-border']};
    border-radius: {r['md']}px;
}}
QFrame#termFocusBar QLabel {{ background: transparent; }}
/* 任务库的书面卡片：文字浮在底部磨砂玻璃上。夜间是暗玻璃配白字；浅色主题是浅色
   磨砂配正文色（components.CoverArt 按主题画玻璃，色彩审校 C4）。 */
QWidget#coverOverlay, QWidget#coverOverlay QLabel {{ background: transparent; }}
QLabel#coverTitle {{ font-size: {f['reading']}px; font-weight: 600; color: {cover['title']}; }}
QLabel#coverMeta {{ font-size: {f['caption']}px; color: {cover['meta']}; }}
QLabel#coverStatus {{ font-size: {f['caption']}px; color: {cover['status']}; }}
QLabel#coverStatus[state="danger"] {{ color: {cover['danger']}; }}
QLabel#coverStatus[state="ok"] {{ color: {cover['ok']}; }}
QWidget#contextRow {{
    background: transparent; border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
}}
QWidget#contextRow:hover {{ background: {t['bg-hover']}; }}
QLabel#contextSource {{ color: {t['text-secondary']}; }}
QLabel#contextTarget {{ color: {t['text-primary']}; }}
QLabel#forbiddenTerm {{ color: {t['danger']}; }}
QLabel#warningText {{ color: {t['warning']}; }}
QWidget#draftsBanner {{
    background: {t['warning-soft']}; border-radius: {r['md']}px;
}}
QWidget#attentionItem {{
    background: {t['bg-surface-subtle']}; border-radius: {r['md']}px;
}}
QLabel#agentAnswer {{ color: {t['text-primary']}; }}
/* 就地编辑的保存条：未保存是普通提示色，草稿基于旧译文是危险色 */
QLabel#inlineState {{ color: {t['accent']}; }}
QLabel#inlineState[error="true"] {{ color: {t['danger']}; }}
/* 工作台步骤条右侧的旁路入口（术语 / 更多）：平时是幽灵按钮，正在看这一页时亮起 */
QPushButton#stageUtility {{
    background: transparent; border-color: transparent; color: {t['text-secondary']};
    padding: {sp['xs']}px {sp['sm']}px; font-weight: 500;
}}
QPushButton#stageUtility:hover {{ background: {t['bg-hover']}; color: {t['text-primary']}; }}
QPushButton#stageUtility:checked {{
    background: {t['accent-soft']}; border-color: {t['accent-border']}; color: {t['brand-ink']};
}}
QPushButton#stageUtility::menu-indicator {{ image: none; width: 0px; }}
/* 统一工具栏：贴住窗口顶边的一行，底部一条发丝线（Golden Gate） */
QFrame#unifiedToolbar {{
    background: {t['bg-surface']}; border: none;
    border-bottom: 1px solid {t['border-hairline']};
}}
/* 阶段胶囊：工具栏中间的主控件（半高圆角 = 胶囊；步骤自绘） */
QFrame#stageTrack {{
    background: {t['control-bg']}; border: 1px solid {t['control-border']};
    border-radius: 16px;
}}
/* 对话框里的详情区（诊断 JSON / 异常堆栈）：默认收起，展开后是只读面板 */
QTextBrowser#dialogDetail {{
    font-family: {", ".join(repr(name) for name in theme_module.MONO_STACK)};
    background: {t['bg-surface-sunken']};
    border: 1px solid {t['border-faint']};
    border-radius: {r['md']}px;
    padding: {sp['sm']}px;
    color: {t['text-secondary']};
}}
/* 工具栏方形图标按钮 */
QPushButton#iconButton {{
    min-width: {box('md', pad_y=0)}px; max-width: {box('md', pad_y=0)}px;
    min-height: {box('md', pad_y=0)}px; padding: 0; border-radius: {c['md'] // 2 - 1}px;
    background: transparent; border-color: transparent; color: {t['text-secondary']};
}}
QPushButton#iconButton:hover {{ background: {t['bg-hover']}; color: {t['text-primary']}; }}
/* 焦点必须看得见：这个 id 把 border-color 设成了 transparent，通用的
   QPushButton:focus 被 id 选择器压过去，Tab 到行内「打开」时原本没有任何视觉反馈。 */
QPushButton#iconButton:focus {{ border-color: {t['accent']}; }}
QPushButton#iconButton:checked {{ background: {t['accent-soft']}; color: {t['brand-ink']}; }}

/* 按钮只有 4 种 × 2 尺寸（设计审校 40 号第三节），用 ``set_button(button, kind, small=)``
   设定；不再按"放在哪里"另起 objectName（以前有 inspectorPrimary / panelPrimary /
   heroAction / primaryAction 四个名字表达同一件事）。
   * secondary（默认，不设 kind 也是它）：描边控件面；
   * primary：实心强调色，一屏最多一个；
   * plain：无框、强调色文字，悬停才浮出底色（原来的链接按钮与幽灵按钮）；
   * danger：描边 + 危险色文字，悬停浮出浅红（macOS 的破坏性按钮也是红字）。
   small：26px 高、12px 字，给检查器、分组行里的紧凑操作。
   ⚠️ 每种的 :hover / :pressed / :disabled 都要显式写：属性选择器与伪类同权重，
   平手时取后出现的那条。 */
QPushButton[kind="primary"] {{
    background: {t['accent-fill']}; color: {t['text-on-accent']};
    border: 1px solid {t['accent-fill']}; font-weight: 600;
}}
QPushButton[kind="primary"]:hover {{ background: {t['accent-fill-hover']}; border-color: {t['accent-fill-hover']}; }}
QPushButton[kind="primary"]:pressed {{ background: {t['accent-fill-active']}; border-color: {t['accent-fill-active']}; }}
QPushButton[kind="primary"]:focus {{ border-color: {t['focus-ring']}; }}
QPushButton[kind="primary"]:disabled {{
    background: transparent; color: {t['disabled-ink']}; border-color: {t['border-faint']};
}}
QPushButton[kind="plain"] {{
    background: transparent; border-color: transparent; color: {t['accent']}; font-weight: 600;
}}
QPushButton[kind="plain"]:hover {{ background: {t['bg-hover']}; border-color: transparent; color: {t['accent-hover']}; }}
QPushButton[kind="plain"]:pressed {{ background: {t['bg-selected']}; }}
QPushButton[kind="plain"]:focus {{ border-color: {t['accent']}; }}
QPushButton[kind="plain"]:checked {{ color: {t['text-muted']}; }}
QPushButton[kind="plain"]:disabled {{ background: transparent; border-color: transparent; color: {t['disabled-ink']}; }}
QToolButton[kind="plain"] {{
  background: transparent; border: 1px solid transparent; border-radius: 6px;
  color: {t['accent']}; font-weight: 600; padding: 0 8px;
}}
QToolButton[kind="plain"]:hover {{ background: {t['bg-hover']}; color: {t['accent-hover']}; }}
QToolButton[kind="plain"]:pressed, QToolButton[kind="plain"]:open {{ background: {t['bg-selected']}; }}
QToolButton[kind="plain"]:disabled {{ color: {t['disabled-ink']}; }}
QToolButton[kind="plain"]::menu-indicator {{ image: none; width: 0; }}
QPushButton[kind="danger"] {{ color: {t['danger']}; }}
QPushButton[kind="danger"]:hover {{ background: {t['danger-soft']}; border-color: {t['danger']}; }}
QPushButton[kind="danger"]:pressed {{ background: {t['danger-soft']}; }}
QPushButton[kind="danger"]:disabled {{
    background: transparent; color: {t['disabled-ink']}; border-color: {t['border-faint']};
}}
QPushButton[small="true"] {{
    padding: {sp['xxs']}px {sp['sm'] + 2}px;
    min-height: {box('sm', pad_y=sp['xxs'])}px;
    font-size: {f['label']}px;
}}
QPushButton[small="true"]::menu-indicator {{ image: none; width: 0px; }}

/* 分段控件（全部 / 待审校 / 已审校） */
QFrame#segmentTrack {{
    background: {t['bg-surface-sunken']};
    border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
}}
QPushButton#segment {{
    background: transparent; border: 1px solid transparent;
    border-radius: {r['sm']}px; padding: {sp['xxs']}px {sp['md']}px;
    min-height: {box('sm', pad_y=sp['xxs'])}px; color: {t['text-secondary']}; font-weight: 500;
}}
QPushButton#segment:hover {{ color: {t['text-primary']}; }}
QPushButton#segment:checked {{
    background: {t['bg-surface-raised']}; border-color: {t['control-border']};
    color: {t['text-primary']}; font-weight: 600;
}}

/* 工具条按钮（筛选、查找替换、术语、结构、翻译范围）：
   用**控件底 + 发丝边**（和普通按钮同一层），不是沉底。
   以前用 bg-surface-sunken（#f2f4f7）压在页面上（#f4f6f8）：两颗灰几乎同色，
   整排按钮读起来像"已禁用"（F7，2026-11-04 审查）。
   禁用态**去掉填充**：可点的是"浮起的一小块面"，不可点的只剩灰字，
   轻重顺序与可点性一致（审查 F7 的另一半：禁用按钮不该比可用按钮重）。 */
/* #765: secondary toolbar buttons are ghost buttons — no standing border, the
   底色 only appears on hover / press / open / active.  A row of identical
   outlined capsules gave every control the same weight. */
QToolButton#toolbarButton {{
    background: transparent; border: 1px solid transparent;
    border-radius: {r['md']}px; padding: {sp['xxs'] + 2}px {sp['md']}px;
    min-height: {box('sm', pad_y=sp['xxs']) + 2}px;
    color: {t['text-secondary']}; font-weight: 500;
}}
QToolButton#toolbarButton:hover {{ color: {t['text-primary']}; background: {t['bg-hover']}; border-color: transparent; }}
QToolButton#toolbarButton:pressed, QToolButton#toolbarButton:open {{ background: {t['bg-selected']}; }}
QToolButton#toolbarButton:focus {{ border-color: {t['focus-ring']}; }}
QToolButton#toolbarButton:disabled {{
    background: transparent; border-color: transparent; color: {t['disabled-ink']};
}}
QToolButton#toolbarButton[active="true"] {{
    background: {t['accent-soft']}; border-color: {t['accent-border']}; color: {t['accent']}; font-weight: 600;
}}
QToolButton#toolbarButton::menu-indicator {{ image: none; width: 0px; }}
/* #783：关于页。品牌卡、品牌磁贴、诊断卡与更新胶囊；颜色全部走语义 token。 */
QFrame#aboutHero, QFrame#aboutDiagnostics {{
    background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
}}
QFrame#aboutUpdateDrawer {{ background: transparent; border: none; }}
QFrame#aboutUpdateDrawer::before {{ image: none; }}
QToolButton#aboutTile {{
    background: {t['bg-surface']}; border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px; padding: {sp['xs']}px {sp['xxs']}px;
    color: {t['text-secondary']}; font-size: {f['caption']}px;
}}
QToolButton#aboutTile:hover {{
    background: {t['bg-hover']}; border-color: {t['border-strong']};
    color: {t['text-primary']};
}}
QToolButton#aboutTile:pressed {{ background: {t['bg-selected']}; }}
QToolButton#aboutTile:focus {{ border-color: {t['accent']}; }}
QToolButton#aboutCopyVersion {{
    background: transparent; border: 1px solid transparent;
    border-radius: {r['sm']}px; padding: 1px;
}}
QToolButton#aboutCopyVersion:hover {{ background: {t['bg-hover']}; }}
QLabel#aboutUpdateBadge {{
    background: {t['accent-soft']}; border: 1px solid {t['accent-border']};
    border-radius: {r['pill']}px; padding: 1px {sp['xs']}px;
    color: {t['accent']}; font-size: {f['caption']}px;
}}
/* #764：选中段滚出可视区时的回跳提示。浮在表格上方的一条轻提示，不是常驻栏。 */
QPushButton#segmentOffscreenHint {{
    background: {t['accent-soft']}; border: 1px solid {t['accent-border']};
    border-radius: {r['md']}px; padding: {sp['xxs'] + 2}px {sp['md']}px;
    color: {t['accent']}; font-weight: 600;
}}
QPushButton#segmentOffscreenHint:hover {{
    background: {t['accent-soft-hover']}; border-color: {t['accent']};
}}

/* #765: 段落操作末端的「更多」must look like the buttons beside it, not bare text. */
/* #765: 更多 sits in the same row as the outlined secondary buttons, so it
   takes the same outlined capsule instead of bare blue text. */
QToolButton#segmentMore {{
    background: {t['control-bg']}; border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px; padding: {sp['xxs'] + 2}px {sp['md']}px;
    color: {t['text-secondary']}; font-weight: 500;
}}
QToolButton#segmentMore:hover {{ color: {t['text-primary']}; background: {t['bg-hover']}; }}
QToolButton#segmentMore:pressed, QToolButton#segmentMore:open {{ background: {t['bg-selected']}; }}
QToolButton#segmentMore::menu-indicator {{ image: none; width: 0px; }}
QToolButton#toolbarButton:checked {{ background: {t['accent-soft']}; border-color: {t['accent-border']}; color: {t['accent']}; font-weight: 600; }}

/* ================= 翻译模式选项（译前准备 Level 1） =================
   三个紧凑的"图标 + 标题 + 一行摘要"，横排。静止 = **沉底**（比卡片低一档），
   选中 = **浮起**（bg-surface-raised）+ 1px accent 描边 —— 这是 macOS 分段控件的
   语法（选中项从轨道里浮起来），不是"选中就刷一片蓝"。三套主题的取值都是同一批
   token，所以不需要夜间专属结构规则。

   ⚠️ 焦点态必须自己写一条：`QPushButton:focus` 是 0 个 id 的规则，而 Qt 按
   "id 数 > 伪类数"排优先级 —— 它压不过 #presetOption（同 #themeCard 的坑）。
   ⚠️ `:checked` 必须写在 `:hover` **之后**：两者 id 数与伪类数相同，平手时 Qt 取
   后出现的那条；`:checked:hover` 再显式写一条，避免悬停把选中态洗回静止色。 */
QWidget#modeTrack {{
    background: {t['bg-surface-sunken']}; border-radius: {r['md']}px;
}}
QPushButton#presetOption {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {r['sm']}px;
    padding: 0;
}}
QPushButton#presetOption:hover {{
    background: {t['bg-hover']}; border-color: transparent;
}}
QPushButton#presetOption:checked {{
    background: {t['bg-surface-raised']}; border-color: {t['accent']};
}}
QPushButton#presetOption:checked:hover {{
    background: {t['bg-surface-raised']}; border-color: {t['accent']};
}}
QPushButton#presetOption:focus {{ border-color: {t['accent']}; }}
QLabel#presetTitle {{ font-size: {f['card']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#presetDesc {{ font-size: {f['caption']}px; color: {t['text-secondary']}; }}

/* 译前准备：macOS「系统设置」式的分组列表。分组是一块圆角面，行之间是从标题起的
   缩进发丝线（不穿过左侧图标块）；分组上方是一行小标题。 */
QFrame#settingsGroup QWidget#groupRow, QFrame#settingsGroup QLabel {{ background: transparent; }}
QLabel#rowTitle {{ font-size: {f['body']}px; color: {t['text-primary']}; }}
QLabel#rowValue {{ font-size: {f['label']}px; color: {t['text-secondary']}; }}
QComboBox#primaryCombo {{ font-size: {f['card']}px; padding-left: 12px; }}
QLabel#overviewTitle {{ font-size: {f['section']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#overviewNote {{ font-size: {f['label']}px; color: {t['text-secondary']}; }}
QLabel#groupHeader {{
    font-size: {f['label']}px; font-weight: 600; color: {t['text-secondary']};
    padding-left: 4px;
}}
QPushButton#settingsGroupHeader {{
    background: transparent; border: none; border-radius: {r['md']}px; padding: 0;
    min-height: 44px;
}}
QPushButton#settingsGroupHeader:hover {{ background: {t['bg-hover']}; }}
QPushButton#settingsGroupHeader:focus {{ border: 1px solid {t['accent']}; }}

/* 「高级设置」折叠头：整行可点的一节标题。静止时没有盒子（它是一行标题，不是
   按钮），悬停才浮一点底色；字号仍由内部的 #sectionLabel 决定。
   焦点态同样要自己写：0 个 id 的 `QPushButton:focus` 压不过 #disclosureHeader。 */
QPushButton#disclosureHeader {{
    background: transparent; border: 1px solid transparent;
    border-radius: {r['sm']}px; padding: 0;
}}
QPushButton#disclosureHeader:hover {{ background: {t['bg-hover']}; }}
QPushButton#disclosureHeader:focus {{ border-color: {t['accent']}; }}

/* ================= 输入 ================= */
QLineEdit, QPlainTextEdit, QTextBrowser, QTextEdit {{
    background: {t['bg-surface']};
    color: {t['text-primary']};
    border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
    padding: {sp['xs']}px {sp['sm']}px;
    min-height: {box('md', pad_y=sp['xs'])}px;
    selection-background-color: {t['accent-soft']};
    selection-color: {t['text-primary']};
}}
QPlainTextEdit, QTextEdit, QTextBrowser {{ min-height: 0; }}
QLineEdit:hover {{ border-color: {t['border-strong']}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QTextBrowser:focus {{
    border-color: {t['accent']};
}}
QLineEdit:disabled, QPlainTextEdit:disabled {{ background: {t['bg-surface-sunken']}; color: {t['text-muted']}; }}
QLineEdit#searchField {{ padding-left: {sp['xl']}px; }}
QPlainTextEdit#sourceView {{
    background: {t['bg-surface-subtle']}; color: {t['text-secondary']};
    border-color: {t['border-hairline']};
}}
/* 编辑框外壳：Web 界面的"译文可编辑框"观感 */
QPlainTextEdit#targetEdit {{
    border-color: {t['border-strong']}; border-radius: {r['md']}px;
    padding: {sp['sm']}px;
}}
QPlainTextEdit#targetEdit:focus {{ border-color: {t['accent']}; }}
QLineEdit#pathValue {{ background: transparent; border: none; padding: 0; color: {t['text-primary']}; }}
QTextBrowser#diagnosticsView {{ font-family: {", ".join(repr(name) for name in theme_module.MONO_STACK)}; }}
/* 任务详情「全文理解」：只读沉底面板。min-height 必须写在 QSS 里——上面那条
   `QTextBrowser {{ min-height: 0 }}` 会覆盖代码里的 setMinimumHeight。 */
QTextBrowser#understandingView {{
    background: {t['bg-surface-sunken']}; border: 1px solid {t['border-faint']};
    border-radius: {r['md']}px; padding: {sp['sm']}px; color: {t['text-primary']};
    min-height: 300px;
}}
/* 工作台"检查项"：只读报告面（沉底面板），不要输入框那种聚焦边框 */
QTextBrowser#qaView {{
    background: {t['bg-surface-sunken']};
    border: 1px solid {t['border-faint']};
    border-radius: {r['md']}px;
    padding: {sp['sm']}px;
    color: {t['text-primary']};
}}
/* 审校详情：同样是只读报告面；发现项文字长，留出与检查项一致的阅读内边距。 */
QTextBrowser#reviewDetail {{
    background: {t['qa-section']};
    border: none;
    min-height: 0;
    padding: {sp['xs']}px;
    font-size: {f['reading']}px;
    color: {t['text-primary']};
}}
/* 审校：三列各自用深浅不同的表面 token，只在相邻边界留一条线，避免双线。 */
QFrame#qaToolbar {{ background: {t['qa-toolbar']}; border-bottom: 1px solid {t['qa-border']}; }}
QFrame#qaToolbar QLabel#statLabel {{ font-size: {f['label']}px; color: {t['text-secondary']}; }}
QFrame#qaToolbar QLabel#statValue {{ font-size: {f['body']}px; font-weight: 600; }}
QFrame#qaQueue {{ background: {t['qa-queue']}; border: none;
    border-right: 1px solid {t['qa-border']}; }}
QFrame#qaWorkspace {{ background: {t['qa-workspace']}; border: none; }}
QWidget#qaReviewContent {{ background: {t['qa-workspace']}; }}
QFrame#qaEvidence {{ background: {t['qa-inspector']}; border: none;
    border-left: 1px solid {t['qa-border']}; }}
QFrame#qaPanelHeader {{ background: transparent; border-bottom: 1px solid {t['qa-border']}; }}
QFrame#qaActionBar {{ background: {t['qa-toolbar']}; border-top: 1px solid {t['qa-border']}; }}
QTextBrowser#reviewEvidence {{ background: transparent; border: none;
    padding: 4px 0; color: {t['text-primary']}; font-size: {f['body']}px; }}
QComboBox {{
    background: {t['bg-surface']};
    color: {t['text-primary']};
    border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
    padding: {sp['xs']}px {sp['sm']}px;
    min-height: {box('md', pad_y=sp['xs'])}px;
}}
QComboBox:hover {{ border-color: {t['border-strong']}; }}
QComboBox:focus {{ border-color: {t['accent']}; }}
/* #540：禁用的档位下拉（目录里没有的模型）用灰字 + 极淡轮廓，
   与可点的下拉一眼可分；hover/focus 不覆盖禁用态。 */
QComboBox:disabled {{
    background: transparent; color: {t['disabled-ink']};
    border-color: {t['border-faint']};
}}
QComboBox:disabled:hover, QComboBox:disabled:focus {{ border-color: {t['border-faint']}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{
    background: {t['bg-surface-raised']};
    border: 1px solid {t['border-subtle']};
    border-radius: {r['sm']}px;
    padding: {sp['xxs']}px;
    selection-background-color: {t['bg-selected']};
    selection-color: {t['text-primary']};
    outline: none;
}}
/* 全局基础规则给每个 QWidget 都刷了页面底色，会漏进子控件：复选框/单选框的
   **文字区域**因此被刷上一道灰条。这里显式透明，行为与 QLabel 一致。 */
QCheckBox {{ background: transparent; spacing: {sp['sm']}px; color: {t['text-secondary']}; }}
QCheckBox[iconOnly="true"] {{ spacing: 0px; padding: 0px; }}
QCheckBox:hover {{ color: {t['text-primary']}; }}
QCheckBox::indicator {{
    width: 16px; height: 16px;
    border: 1px solid {t['border-strong']};
    border-radius: {r['sm']}px;
    background: {t['bg-surface']};
}}
QCheckBox::indicator:hover {{ border-color: {t['accent']}; }}
QCheckBox::indicator:checked {{ background: {t['accent-fill']}; border-color: {t['accent-fill']}; }}
QCheckBox::indicator:disabled {{
    border-color: {t['border-subtle']};
    background: {t['bg-surface-sunken']};
}}
QRadioButton {{ background: transparent; spacing: {sp['sm']}px; color: {t['text-secondary']}; }}
QRadioButton:hover {{ color: {t['text-primary']}; }}
QRadioButton::indicator {{
    width: 16px; height: 16px;
    border: 1px solid {t['border-strong']};
    border-radius: 8px;
    background: {t['bg-surface']};
}}
QRadioButton::indicator:hover {{ border-color: {t['accent']}; }}
/* 选中态与复选框同构：外圈填 accent，内层圆点由 style.RadioButton 自绘
   （QSS 画不了内层圆，只写 border 会得到一个方角大方块）。 */
QRadioButton::indicator:checked {{
    background: {t['accent-fill']}; border-color: {t['accent-fill']};
}}
QGroupBox {{
    border: 1px solid {t['border-hairline']};
    border-radius: {r['md']}px;
    margin-top: {sp['md']}px;
    padding: {sp['md']}px {sp['md']}px {sp['sm']}px {sp['md']}px;
    font-weight: 600;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: {sp['sm']}px; padding: 0 {sp['xs']}px; color: {t['text-secondary']}; }}

/* ================= 列表 / 表格 ================= */
QListWidget, QTableWidget, QTreeWidget, QTableView#segmentGrid {{
    background: {t['bg-surface']};
    border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
    outline: none;
    gridline-color: {t['border-subtle']};
    alternate-background-color: {t['bg-surface-subtle']};
}}
QListWidget::item {{ padding: {sp['xs']}px {sp['sm']}px; border-radius: {r['sm']}px; }}
QListWidget::item:hover, QTableWidget::item:hover, QTableView#segmentGrid::item:hover {{ background: {t['bg-hover']}; }}
QListWidget::item:selected, QTableWidget::item:selected, QTableView#segmentGrid::item:selected {{
    background: {t['bg-selected']};
    color: {t['text-primary']};
}}
QTableWidget::item, QTableView#segmentGrid::item {{ padding: {sp['sm']}px {sp['sm']}px; border: none; }}
QTableWidget, QTableView#segmentGrid {{ selection-background-color: {t['bg-selected']}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: {t['bg-surface-subtle']};
    color: {t['text-muted']};
    border: none;
    border-bottom: 1px solid {t['border-subtle']};
    padding: {sp['sm']}px {sp['sm']}px;
    font-weight: 700;
    font-size: {f['label']}px;
}}
/* 圆角由表格外框绘制，横向表头只保留底部分隔线。 */
QTableWidget QHeaderView::section:horizontal {{ background: transparent; }}
QTableCornerButton::section {{ background: transparent; border: none; }}
/* 文档结构（#187）：树只表达层级，不再套一层盒子；不可跳转的节点弱化成说明文字。 */
QTreeWidget#outlineTree {{
    background: transparent;
    border: none;
    padding: {sp['xs']}px 0;
}}
QTreeWidget#outlineTree::item {{
    padding: {sp['xs']}px {sp['sm']}px;
    border-radius: {r['sm']}px;
    color: {t['text-secondary']};
}}
QTreeWidget#outlineTree::item:hover, QListWidget#sourceOutlineList::item:hover,
QListWidget#ruleList::item:hover, QListWidget#issueList::item:hover {{
    background: {t['bg-hover']}; color: {t['text-primary']};
}}
QTreeWidget#outlineTree::item:selected, QListWidget#sourceOutlineList::item:selected,
QListWidget#ruleList::item:selected, QListWidget#issueList::item:selected {{
    background: {t['accent-soft-hover']}; color: {t['accent-active']};
}}
/* 列表脚注（选中操作 + 选中摘要）：与表格**同一条底边**，只隔一条 1px 发丝线，
   不再是一个浮在 16px 空白里的独立行。 */
QFrame#listFooter {{
    background: transparent; border: none;
    border-top: 1px solid {t['border-hairline']};
}}
QFrame#listFooter QLabel {{ background: transparent; }}

/* ================= 进度 / 分隔 ================= */
QProgressBar {{
    background: {t['bg-surface-sunken']};
    border: none;
    border-radius: 2px;
    height: 6px;
    text-align: center;
    color: {t['text-secondary']};
    font-size: {f['micro']}px;
}}
QProgressBar::chunk {{ background: {t['accent']}; border-radius: 2px; }}
QSplitter::handle {{ background: {t['border-hairline']}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}

/* ================= 菜单 / 状态栏 ================= */
QMenuBar {{ background: {t['bg-page']}; border: none; }}
QMenuBar::item {{ padding: {sp['xs']}px {sp['md']}px; background: transparent; }}
QMenuBar::item:selected {{ background: {t['bg-selected']}; border-radius: {r['sm']}px; }}
QMenu {{
    background: {t['bg-surface-raised']};
    border: 1px solid {t['border-subtle']};
    border-radius: {r['md']}px;
    padding: {sp['xs']}px;
}}
QMenu::item {{ padding: {sp['xs']}px {sp['xl']}px {sp['xs']}px {sp['md']}px; border-radius: {r['sm']}px; }}
QMenu::item:selected {{ background: {t['bg-selected']}; }}
/* 全局 `QWidget` 的文字色会盖掉菜单的禁用调色板：置灰的动作看起来仍然可点。
   这里显式给禁用态一个"确实灰掉"的颜色。 */
QMenu::item:disabled {{ color: {t['disabled-ink']}; }}
QMenu::separator {{ height: 1px; background: {t['border-hairline']}; margin: {sp['xs']}px {sp['sm']}px; }}
QStatusBar {{ background: {t['bg-sidebar']}; border-top: 1px solid {t['border-hairline']}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {t['text-secondary']}; font-size: {f['caption']}px; }}
/* 底栏三段的职责（彼此不重叠，见 :class:`StatusBar`）：
   左 = 瞬时消息（导入/删除/保存…）｜右 = 数据目录（常驻属性）｜最右 = 模型状态。 */
QStatusBar QLabel#statusMessage {{ color: {t['text-secondary']}; font-size: {f['caption']}px; }}
QStatusBar QLabel#statusMessage[error="true"] {{ color: {t['danger']}; }}
QStatusBar QLabel#statusPath {{ color: {t['text-muted']}; font-size: {f['micro']}px; }}

/* ================= 滚动条 ================= */
/* 细一点（试用反馈 H5：常显的粗滚动条把列表框成"页面里又一层"）：手柄 5px。 */
QScrollBar:vertical {{ background: transparent; width: 9px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 9px; margin: 2px; }}
QScrollBar::handle {{ background: {t['border-strong']}; border-radius: 2px; min-height: 28px; min-width: 28px; }}
QScrollBar::handle:hover {{ background: {t['text-muted']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ================= 标签页 ================= */
QTabWidget::tab-bar {{ alignment: left; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {t['border-hairline']}; top: -1px; }}
/* 下划线式标签：Web 界面里是"图标 + 文字 + 选中下划线"，不是一排盒子 */
QTabBar::tab {{
    background: transparent; color: {t['text-secondary']};
    padding: {sp['sm']}px {sp['xxs']}px; margin-right: {sp['xl']}px;
    border: none; border-bottom: 2px solid transparent;
    font-weight: 500;
}}
QTabBar::tab:hover {{ color: {t['text-primary']}; }}
QTabBar::tab:selected {{
    background: transparent; color: {t['brand-ink']};
    border-bottom: 2px solid {t['accent']}; font-weight: 600;
}}

/* ================= 组件库（folith/qt/components.py） ================= */
/* 图标徽标：圆底 + 双色图标；底色按语义色调（与芯片同一批 token） */
/* （图标徽标 IconBadge 是自绘的圆：QSS 的 border-radius 超过半高会退化成直角。） */
/* 指标卡：图标徽标 + 标签 / 大号数字。数字只在"需要被看见"时上色。 */
QFrame#metricCard {{ background: transparent; border: none; }}
/* 拖入文档格：虚线 → 拖到上方时强调色实线 → 结果（成功绿 / 部分橙 / 失败红）。 */
QFrame#dropTile {{ background: transparent; border: 1.5px dashed {t['border-strong']}; border-radius: {r['md']}px; }}
QFrame#dropTile:hover, QFrame#dropTile:focus {{ border-color: {t['accent']}; background: {t['accent-soft']}; }}
QFrame#dropTile[state="ready"] {{ border: 2px solid {t['accent']}; background: {t['accent-soft']}; }}
QFrame#dropTile[state="busy"] {{ border: 1.5px solid {t['accent-border']}; background: {t['accent-soft']}; }}
QFrame#dropTile[state="done"] {{ border: 1.5px solid {t['success']}; background: {t['success-soft']}; }}
QFrame#dropTile[state="warn"] {{ border: 1.5px solid {t['warning']}; background: {t['warning-soft']}; }}
QFrame#dropTile[state="reject"], QFrame#dropTile[state="error"] {{ border: 1.5px solid {t['danger']}; background: {t['danger-soft']}; }}
QFrame#dropTile QLabel {{ background: transparent; }}
QLabel#dropTitle {{ font-size: {f['body']}px; font-weight: 500; color: {t['text-primary']}; }}
QLabel#dropDetail {{ font-size: {f['label']}px; color: {t['text-muted']}; }}
QLabel#stageLine {{ font-size: {f['label']}px; color: {t['text-muted']}; }}
/* 概览凹槽（E 层次 v2）：比页面深一档，格子没有描边。 */
QFrame#glanceStrip {{ background: {t['bg-surface-sunken']}; border: none; border-radius: {r['md']}px; }}
QFrame#glanceTile {{ background: transparent; border: none; border-radius: {r['md']}px; }}
QFrame#glanceTile:hover {{ background: {t['bg-surface']}; }}
QFrame#glanceTile QLabel {{ background: transparent; }}
QLabel#glanceLabel {{ font-size: {f['label']}px; color: {t['text-secondary']}; }}
QLabel#glanceValue {{ font-size: {f['title']}px; font-weight: 600; color: {t['text-primary']}; }}
QLabel#glanceValue[emphasis="warn"] {{ color: {t['warning']}; }}
QLabel#glanceValue[emphasis="accent"] {{ color: {t['accent']}; }}
QLabel#glanceValue[emphasis="danger"] {{ color: {t['danger']}; }}
QLabel#glanceValue[emphasis="muted"] {{ color: {t['text-muted']}; }}
QLabel#glanceHint {{ font-size: {f['label']}px; color: {t['text-muted']}; }}
QLabel#metricLabel {{ font-size: {f['caption']}px; font-weight: 500; color: {t['text-secondary']}; }}
QLabel#metricValue {{ font-size: {f['metric']}px; font-weight: 700; color: {t['text-primary']}; }}
QLabel#metricValue[emphasis="accent"] {{ color: {t['accent']}; }}
QLabel#metricValue[emphasis="danger"] {{ color: {t['danger']}; }}
QLabel#metricValue[emphasis="ok"] {{ color: {t['success']}; }}
QLabel#metricValue[emphasis="muted"] {{ color: {t['text-muted']}; }}
/* 搜索框：药丸形，聚焦时描边转强调色；右侧 ⌘K 提示是一枚小键帽 */
QLineEdit#searchBar {{
    background: {t['control-bg']}; border: 1px solid {t['control-border']};
    border-radius: {c['lg'] // 2}px; padding: 0 {sp['md']}px;
    min-height: {box('lg', pad_y=0)}px; color: {t['text-primary']};
}}
QLineEdit#searchBar:focus {{ border: 1px solid {t['accent']}; }}
QLabel#keyHint {{
    background: {t['bg-surface-sunken']}; color: {t['text-muted']};
    border: 1px solid {t['border-hairline']}; border-radius: {r['sm']}px;
    padding: 1px {sp['sm']}px; font-size: {f['micro']}px; font-weight: 600;
}}
/* 药丸分段 / 筛选芯片：选中 = 浅色底 + 强调色字 */
QFrame#pillTrack {{
    background: {t['bg-surface-sunken']}; border: 1px solid {t['border-hairline']};
    border-radius: {(c['sm'] + 6) // 2}px;
}}
QPushButton#pill {{
    background: transparent; border: 1px solid transparent; border-radius: {c['sm'] // 2}px;
    padding: {sp['xxs']}px {sp['md']}px; min-height: {box('sm', pad_y=sp['xxs'])}px;
    color: {t['text-secondary']}; font-weight: 500;
}}
QPushButton#pill:hover {{ background: transparent; border-color: transparent; color: {t['text-primary']}; }}
QPushButton#pill:checked {{
    background: {t['accent-soft']}; border-color: transparent;
    color: {t['accent']}; font-weight: 600;
}}
/* 容器卡 + 头部条；卡内的表格不再自带描边（外框由卡片给） */
QFrame#sectionHeader {{
    background: transparent; border: none; border-bottom: 1px solid {t['border-hairline']};
}}
QFrame#sectionCard QWidget#pageCanvas {{ background: transparent; }}
QFrame#plainSection, QFrame#plainSection QFrame#sectionHeader {{ background: transparent; border: none; }}
QFrame#plainSection QTableWidget, QFrame#plainSection QTableView#segmentGrid {{ background: {t['bg-surface']}; border: 1px solid {t['border-subtle']}; border-radius: {r['md']}px; }}
QFrame#sectionCard QTableWidget, QFrame#sectionCard QTableView#segmentGrid {{
    border: none; border-radius: 0; background: transparent;
}}

/* ================= 对话框 ================= */
QDialogButtonBox QPushButton {{ min-width: 84px; }}
""" + (_night_surface_rules(t) if theme_module.resolve(theme) == "dark" else "")


def font_for(theme: str, *, mono: bool = False) -> QFont:
    stack = theme_module.MONO_STACK if mono else theme_module.FONT_STACK
    # Ask Qt for the platform UI face (macOS uses a private system family),
    # then keep the project's CJK fallback faces. No downloaded font required.
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont if mono
                                   else QFontDatabase.SystemFont.GeneralFont)
    font.setFamilies(list(dict.fromkeys([font.family(), *stack])))
    font.setPixelSize(theme_module.FONT_SIZES["body"])
    return font


#: 中日韩字符：阅读行距按"这行是不是中文/日文/韩文"取 1.7，其余取 1.5（F6）。
#: 西里尔文（俄文）与阿拉伯文按拉丁那一档：它们的字面高度与拉丁接近，
#: 阿拉伯文的附加符号由字体自己的行距向上容纳。
_CJK_RANGES = ((0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF),
               (0xF900, 0xFAFF), (0xAC00, 0xD7AF))


def reading_font_families() -> tuple[str, ...]:
    """阅读区的 QSS 字体族链（设置 · 阅读）。空元组 = 跟随界面字体（不写死任何族）。"""
    return theme_module.reading_font_stack()


def reading_line_height(text: str) -> float:
    """一段阅读文字该用的**行距倍率**（F6）：中文 1.7，拉丁 1.5。

    只看这段文字里有没有中日韩字符，不看界面语言——一本书的原文与译文往往
    是两种文字系统，两栏各按自己的行距排，才轮到"两栏基线对齐"这件事。
    """
    for character in str(text or ""):
        code = ord(character)
        if any(start <= code <= end for start, end in _CJK_RANGES):
            return theme_module.READING_LINE_HEIGHT["cjk"]
    return theme_module.READING_LINE_HEIGHT["latin"]


def set_reading_line_height(document, ratio: float) -> None:
    """给一个 ``QTextDocument`` 显式行距（阅读区的编辑框、预览都走它）。

    ``ratio`` 是**相对字号**的倍率（``reading_line_height`` 给的 1.5 / 1.7，
    也就是"行高 = 1.5 × 字号"）——审查报告量到的 1.2 / 1.4 就是这个口径。

    用 ``MinimumHeight`` 而不是 ``ProportionalHeight``：比例是相对**每个 run 自己
    字体的天然行距**算的，中文回退字体（PingFang SC 19.6px）与拉丁字体（16.7px）
    天然行距不同，同一个百分比会排出一大一小两种行距（实测 1.5 倍率得到 21.4 / 25.2）。
    ``MinimumHeight`` 给的是**像素**，两种文字按同一个目标排；同时它是"最小值"，
    比目标更高的字形（阿拉伯文附加符号、超大字号）不会被裁掉。

    ``QPlainTextEdit`` 没有行距接口，块格式是唯一入口：对整篇生效，Qt 自己处理
    标点、混排与换行。注意它是块格式，``setPlainText`` 之后要重新调用。
    """
    from PySide6.QtGui import QFontMetricsF, QTextBlockFormat, QTextCursor

    font = document.defaultFont()
    metrics = QFontMetricsF(font)
    size = font.pixelSize() if font.pixelSize() > 0 else metrics.height()
    target = max(1.0, float(ratio)) * size
    block = QTextBlockFormat()
    # PySide 的 setLineHeight 只接受 (float, int)；这层枚举要显式取 .value。
    block.setLineHeight(target,
                        QTextBlockFormat.LineHeightTypes.MinimumHeight.value)
    cursor = QTextCursor(document)
    cursor.select(QTextCursor.SelectionType.Document)
    cursor.mergeBlockFormat(block)


def reading_text_height(text: str, font, width: int) -> int:
    """一段阅读文字按 F6 行距排出来之后占多高（像素，向上取整）。

    阅读区的**绘制**与**行高测量**必须走同一个口径，否则 1.5 / 1.7 倍的行距会被裁字：
    ``QFontMetrics.boundingRect(...)`` 量的是字体自带的 1.2 / 1.4，比显式行距矮
    17→21 / 20→23.8 那么多。这里用 ``QTextDocument`` 按同一段文字、同一宽度排一遍，
    块级行距与绘制时完全一致（内部就是 :func:`set_reading_line_height`）。

    ``width`` 要传**与绘制相同的可用宽度**（单元格 / 编辑框的内容宽度），
    它决定换行位置，进而决定行数。
    """
    import math

    from PySide6.QtGui import QTextDocument

    document = QTextDocument()
    document.setDefaultFont(font)
    document.setDocumentMargin(0)
    document.setPlainText(str(text or "") or " ")
    set_reading_line_height(document, reading_line_height(text))
    document.setTextWidth(max(1, int(width)))
    return math.ceil(document.size().height())


#: 阅读字体偏好只在**第一次套用主题**时从客户端偏好里读一次（见 :func:`load_reading_font`）。
_READING_PREFERENCE_LOADED = False


def load_reading_font() -> str:
    """从客户端偏好里读一次"阅读字体"，返回生效的族名（``""`` = 跟随界面字体）。

    ``apply_theme`` 是每个进程都会经过的唯一入口（启动、切换外观、从设置页改字体
    都走它），所以读取放在那里、并且只读一次：``QSettings`` 的往返不进入逐帧路径。
    """
    global _READING_PREFERENCE_LOADED
    if _READING_PREFERENCE_LOADED:
        return theme_module.reading_font()
    _READING_PREFERENCE_LOADED = True
    stored = ""
    try:
        from . import preferences

        stored = preferences.settings().value(theme_module.READING_FONT_KEY, "")
    except Exception:  # noqa: BLE001 - 读不到偏好就是"跟随界面字体"，不挡启动
        stored = ""
    theme_module.set_reading_font(str(stored or ""))
    return theme_module.reading_font()


def save_reading_font(family: str) -> str:
    """保存"阅读字体"偏好（空串 = 跟随界面字体，直接把键删掉）。返回生效的族名。"""
    theme_module.set_reading_font(family)
    try:
        from . import preferences

        settings = preferences.settings()
        if theme_module.reading_font():
            settings.setValue(theme_module.READING_FONT_KEY, theme_module.reading_font())
        else:
            settings.remove(theme_module.READING_FONT_KEY)
        settings.sync()
    except Exception:  # noqa: BLE001 - 存不下偏好不该让设置窗口崩掉
        pass
    return theme_module.reading_font()


def apply_reading_font(app, family: str | None = None) -> str:
    """设置 · 阅读里换字体：存偏好并**立刻**重编译样式表（阅读区马上换字）。

    字体只活在 QSS 的族链里，所以改完重编译 ``build_qss(current_theme())`` 就够了，
    不用重启、也不用重算调色板。
    """
    if family is not None:
        save_reading_font(family)
    if app is not None:
        # 只重编译样式表：**不**走 apply_theme——那个会按显式主题钉住原生窗口外观，
        # 用户选的是"跟随系统"时会被钉成当前那一套（macOS 标题栏跟着变）。
        app.setStyleSheet(build_qss(current_theme()))
    return theme_module.reading_font()


def style_hints():
    """QApplication 的 ``QStyleHints``（没有 QApplication 或老 Qt 时 ``None``）。

    集中在一处取，测试可以替换成模拟 macOS 的版本。
    """
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return None
    try:
        return app.styleHints()
    except (AttributeError, RuntimeError):  # noqa: BLE001
        return None


#: 我们当前**钉住**的原生外观（``None`` = 没钉，交给系统）。
#: 不能用 ``hints.colorScheme()`` 判断：跟随系统时它报的是系统实际的 Light / Dark，
#: 永远不等于 ``Unknown``，于是每次应用主题都会再写一次 ``setColorScheme(Unknown)``，
#: 平台为此重发一轮主题变更（全部控件重新 polish、再触发 colorSchemeChanged）——
#: 这就是"跟随系统"之后整个客户端变卡的原因。
_PINNED_SCHEME = None


def release_native_appearance() -> None:
    """撤销钉住的原生外观，让 ``colorScheme()`` 重新报系统的真实外观。

    必须在**读系统外观之前**调用：钉住夜间后 ``colorScheme()`` 报的是我们自己钉的
    Dark，不是系统；不先撤销就读，会把"系统是深色"当成事实，窗口留在夜间。
    """
    global _PINNED_SCHEME
    if _PINNED_SCHEME is None:
        return
    hints = style_hints()
    _PINNED_SCHEME = None
    if hints is None:
        return
    from PySide6.QtCore import Qt

    try:
        hints.setColorScheme(Qt.ColorScheme.Unknown)
    except (AttributeError, RuntimeError, TypeError):  # noqa: BLE001 - 老 Qt / 非 cocoa
        pass


def system_is_dark() -> bool:
    """系统当前是不是深色（先撤销我们钉住的外观，所以读到的一定是系统自己的）。"""
    release_native_appearance()
    hints = style_hints()
    if hints is None:
        return False
    from PySide6.QtCore import Qt

    try:
        return hints.colorScheme() == Qt.ColorScheme.Dark
    except (AttributeError, RuntimeError):  # noqa: BLE001
        return False


def _sync_native_appearance(preference: str, resolved: str) -> None:
    """让**原生窗口外观**跟着界面主题走（macOS 标题栏因此与内容同一材质）。

    Qt 6.8+ 的 ``QStyleHints::setColorScheme`` 会把外观交给平台：macOS 上它设置
    NSApp 的 appearance，原生标题栏 / 菜单 / sheet 随之变深或变浅。没有这一步时
    "显式选夜间、系统仍是浅色"会让标题栏留在浅色，与内容区形成断层。

    跟随系统时撤销钉住（把决定权还给系统），只有显式选择才钉住外观；
    只在**状态变化**时才调用 —— ``setColorScheme`` 会发 ``colorSchemeChanged`` 并让
    平台重发主题变更，而窗口接了这个信号，无脑写会形成回环、拖慢整个界面。
    """
    global _PINNED_SCHEME
    from PySide6.QtCore import Qt

    if preference not in theme_module.THEME_ORDER:
        release_native_appearance()
        return
    hints = style_hints()
    if hints is None:
        return
    wanted = Qt.ColorScheme.Dark if resolved == "dark" else Qt.ColorScheme.Light
    if _PINNED_SCHEME == wanted:
        return
    _PINNED_SCHEME = wanted
    try:
        hints.setColorScheme(wanted)
    except (AttributeError, RuntimeError, TypeError):  # noqa: BLE001 - 老 Qt / 非 cocoa
        pass


_DISPLAY_FONT_LOADED = False


def _register_display_font() -> None:
    """macOS 自带的 New York 衬线字体不在 Qt 的字体列表里（系统私有名），从字体文件注册一次。"""
    global _DISPLAY_FONT_LOADED
    if _DISPLAY_FONT_LOADED:
        return
    _DISPLAY_FONT_LOADED = True
    import os

    for path in ("/System/Library/Fonts/NewYork.ttf",):
        if os.path.exists(path):
            QFontDatabase.addApplicationFont(path)


def apply_theme(app, theme: str, *, system_dark: bool = False) -> str:
    """把主题应用到 QApplication；返回实际生效的主题名。"""
    _register_display_font()
    # 阅读字体是 QSS 里的一条族链（F6）：进程内第一次套主题时从偏好读一次，
    # 之后由 :func:`apply_reading_font` 维护。没有这一步，重启后阅读区会悄悄
    # 退回界面字体——设置看起来"没生效"。
    load_reading_font()
    preference = str(theme or "").strip().lower()
    resolved = theme_module.resolve(theme, system_dark=system_dark)
    t = theme_module.tokens(resolved)
    # 主题名必须**先**改：下面的 setStyleSheet / setPalette 会同步给每个控件发
    # StyleChange / PaletteChange，自己写颜色的控件（侧栏隐私模式行、顶栏隐私徽标）
    # 就在那一刻按 current_theme() 取色。名字放到最后才改，它们会拿旧主题重算一遍，
    # 之后再没有事件来纠正——浅色切夜间后那一行仍是白底。
    set_current_theme(resolved)
    # A repeated application of the exact same sheet (e.g. a second MainWindow
    # in tests or a reopen with unchanged appearance) must not force Qt to
    # re-polish the whole widget tree: setStyleSheet is the dominant startup
    # cost once a sheet is installed. New widgets already inherit the app's
    # existing sheet when they are created/shown.
    sheet = build_qss(resolved)
    if app.styleSheet() != sheet:
        app.setStyleSheet(sheet)
    font = font_for(resolved)
    if app.font() != font:
        app.setFont(font)
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, qcolor(t["bg-page"]))
    palette.setColor(QPalette.ColorRole.WindowText, qcolor(t["text-primary"]))
    palette.setColor(QPalette.ColorRole.Base, qcolor(t["bg-surface"]))
    palette.setColor(QPalette.ColorRole.AlternateBase, qcolor(t["bg-surface-subtle"]))
    palette.setColor(QPalette.ColorRole.Text, qcolor(t["text-primary"]))
    palette.setColor(QPalette.ColorRole.Button, qcolor(t["bg-surface"]))
    palette.setColor(QPalette.ColorRole.ButtonText, qcolor(t["text-primary"]))
    palette.setColor(QPalette.ColorRole.Highlight, qcolor(t["accent-fill"]))
    palette.setColor(QPalette.ColorRole.HighlightedText, qcolor(t["text-on-accent"]))
    palette.setColor(QPalette.ColorRole.ToolTipBase, qcolor(t["bg-surface-raised"]))
    palette.setColor(QPalette.ColorRole.ToolTipText, qcolor(t["text-primary"]))
    if resolved == "dark":
        # 只有夜间需要补齐这些角色：不补时它们落回**平台（浅色）调色板**，
        # 一个没被 QSS 覆盖的控件（占位文字、原生边框、链接）就会在深色界面上
        # 露出浅色底。浅色下平台值本来就是浅色的，补了反而改动既有观感，
        # 所以它们不在这两套主题里出现。
        palette.setColor(QPalette.ColorRole.PlaceholderText, qcolor(t["text-muted"]))
        palette.setColor(QPalette.ColorRole.Link, qcolor(t["accent"]))
        palette.setColor(QPalette.ColorRole.LinkVisited, qcolor(t["accent"]))
        palette.setColor(QPalette.ColorRole.BrightText, qcolor(t["text-primary"]))
        palette.setColor(QPalette.ColorRole.Mid, qcolor(t["border-subtle"]))
        palette.setColor(QPalette.ColorRole.Midlight, qcolor(t["bg-surface"]))
        palette.setColor(QPalette.ColorRole.Light, qcolor(t["bg-surface-raised"]))
        palette.setColor(QPalette.ColorRole.Dark, qcolor(t["bg-surface-sunken"]))
        palette.setColor(QPalette.ColorRole.Shadow, qcolor(t["bg-surface-sunken"]))
    if app.palette() != palette:
        app.setPalette(palette)
    _sync_native_appearance(preference, resolved)
    return resolved


def repolish(widget: QWidget) -> None:
    """动态属性（如 chip 的 tone）改动后必须重新 polish 才会生效。

    很多地方每秒都随轮询调用它，而属性其实没变：那时什么都不做。否则每次都是一次
    重新套样式 + 重绘，透明的祖先链跟着重画，后台的 Folith 在台前调度里一直闪
    （2026-10-16 试用反馈）。键 = 对象名、动态属性、自身样式表与当前主题；
    换主题时 Qt 已经整体重套过样式，这里键里的主题名变了也会再套一次。
    """
    names = [bytes(name).decode(errors="replace") for name in widget.dynamicPropertyNames()]
    # Qt 样式表引擎自己的属性（_q_styleSheetWidgetFont 等）的 repr 带对象地址、每次都不同：不算；
    # PySide 给被事件过滤器看过的对象挂的 _PySideInvalidatePtr 读不出值，也不算。
    try:
        key = (widget.objectName(), widget.styleSheet(), current_theme(),
               tuple((name, repr(widget.property(name))) for name in names
                     if not name.startswith(("_q_", "_PySide"))))
    except (RuntimeError, TypeError):
        key = None  # 有读不出来的属性：不知道变没变，照常重套
    if key is not None and getattr(widget, "_folith_polish_key", None) == key:
        return
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()
    try:
        widget._folith_polish_key = key
    except AttributeError:  # pragma: no cover - a wrapper that refuses attributes
        pass


#: 按钮的四种外观（设计审校 40 号第三节）。不按位置起名：检查器里的主操作和
#: 页面上的主操作是同一种按钮。
BUTTON_KINDS = ("primary", "secondary", "plain", "danger")


def set_button(button, kind: str = "secondary", *, small: bool = False) -> None:
    """给按钮定外观：``kind`` 四选一，``small`` 是紧凑尺寸（26px 高）。

    用动态属性而不是 objectName：属性选择器只在 polish 时解析，所以这里总是
    重新 polish——构造之后才改外观的按钮（QDialogButtonBox 造出来的那种）也立刻生效。
    属性名不能叫 ``size``：那是 QWidget 自己的属性，设成字符串会去改控件尺寸。
    """
    if kind not in BUTTON_KINDS:
        raise ValueError(f"unknown button kind: {kind!r}")
    button.setProperty("kind", kind)
    button.setProperty("small", "true" if small else "false")
    repolish(button)


def mark_primary(button) -> None:
    """把按钮标成主行动并让它立刻生效（``set_button(button, "primary")``）。"""
    set_button(button, "primary")


class Chip(QLabel):
    """状态芯片：小圆角标签，颜色由语义色调决定（QSS 属性选择器）。"""

    def __init__(self, text: str = "", tone: str = "muted",
                 parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_tone(tone)

    def set_tone(self, tone: str) -> None:
        self.setProperty("tone", tone if tone in CHIP_TONES else "muted")
        repolish(self)


def shadow_ink() -> QColor:
    """当前主题投影的墨色（取 ``shadow-sm`` 的 rgb，不透明度由 ELEVATION 给）。"""
    parts = _shadow_parts(theme_module.tokens(current_theme()).get("shadow-sm", ""))
    return QColor(parts[3].red(), parts[3].green(), parts[3].blue()) if parts else QColor(15, 23, 42)


def paint_elevation(painter: QPainter, rect: QRectF, radius: float, level: str = "raised",
                    *, strength: float = 1.0) -> None:
    """在 ``rect`` 外面画一档投影（几层叠加的圆角矩形，模拟模糊）。

    ``strength`` 让悬停抬起可以在 raised 与 floating 之间平滑过渡（动画时传 0–1）。
    """
    layers = theme_module.ELEVATION.get(level, ())
    if not layers:
        return
    ink = shadow_ink()
    gain = theme_module.ELEVATION_NIGHT_GAIN if night_mode() else 1.0
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    for spread, offset, alpha in layers:
        colour = QColor(ink)
        colour.setAlphaF(max(0.0, min(1.0, alpha * gain * strength)))
        painter.setBrush(colour)
        painter.drawRoundedRect(rect.adjusted(-spread, -spread * 0.5 + offset, spread, spread + offset),
                                radius + spread, radius + spread)
    painter.restore()


def paint_paper_shadow(painter: QPainter, rect: QRectF, radius: float, level: str = "raised",
                       *, strength: float = 1.0) -> None:
    """卡片的投影：**只往下画**，水平方向不外扩。

    2026-11-04 UI 审查 F14：卡片曾经在自己矩形里内缩 4px 画影子（四周都要留白），
    可见的"纸"因此比布局矩形窄 4px，同一列里带卡片与不带卡片的控件左边差 4px。
    纸面改成与布局矩形同宽同高之后，影子不能往左右扩（会立刻被控件矩形裁掉，
    留下硬边），所以这里只保留朝下的那一半：纸压在一张桌面上，影子在纸下。

    与 :func:`paint_elevation` 的分工：那个给浮层（弹层、菜单）用，四周留白由调用方
    自己给；卡片用这一个。层数与不透明度仍然来自 ``theme.ELEVATION``，不另造一套。
    """
    layers = theme_module.ELEVATION.get(level, ())
    if not layers:
        return
    ink = shadow_ink()
    gain = theme_module.ELEVATION_NIGHT_GAIN if night_mode() else 1.0
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    for spread, offset, alpha in layers:
        colour = QColor(ink)
        colour.setAlphaF(max(0.0, min(1.0, alpha * gain * strength)))
        painter.setBrush(colour)
        # 左/右/上都不外扩：纸面不透光，扩张的部分也只会被它自己盖住。
        shadow = QRectF(rect.left(), rect.top(), rect.width(), rect.height() + spread + offset)
        painter.drawRoundedRect(shadow, radius + spread, radius + spread)
    painter.restore()


def paint_selection_ring(painter: QPainter, rect: QRectF, radius: float) -> None:
    """选中 / 键盘焦点：白色间隙 + 半透明主色环（全界面同一种选中样子）。"""
    ring = theme_module.SELECTION_RING
    tokens = theme_module.tokens(current_theme())
    gap, width = ring["gap"], ring["width"]
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(theme_module.qcolor(tokens["bg-surface"]), gap * 2))
    painter.drawRoundedRect(rect, radius, radius)
    colour = theme_module.qcolor(tokens["accent"])
    colour.setAlphaF(ring["alpha"])
    painter.setPen(QPen(colour, width))
    grow = gap + width / 2
    painter.drawRoundedRect(rect.adjusted(-grow, -grow, grow, grow), radius + grow, radius + grow)
    painter.restore()


class Surface(QFrame):
    """内容面板用内侧细线区分相邻底色。悬浮层额外绘制投影。

    QSS 没有 box-shadow，``QGraphicsDropShadowEffect`` 又只有一层且会让文字失去
    次像素抗锯齿，所以面自己画。**纸面就是控件自己的矩形**（2026-11-04 审查 F14：
    曾经在矩形里内缩 4px 画影子，导致同一列里卡片与不带卡片的控件左边差 4px）；
    投影只往下方那圈留白里画（``theme.ELEVATION_PAD``，下 9px），左右不外扩，
    因此卡片的左边线与同列其它控件对齐。留白同时是控件的 ``contentsMargins``，
    布局排在它里面，所以调用方照旧给布局写设计边距即可（别再对面本身调
    ``setContentsMargins``，那会吃掉影子的位置）。

    子类 / 调用方可以设 ``elevation``（flat / raised / floating）、``fill``（颜色 token）、
    ``selected``（画选中环）。QSS 里这些对象名的背景一律透明（见 build_qss 的面一节）。
    """

    RADIUS = theme_module.RADIUS["md"]

    def __init__(self, parent: QWidget | None = None, *, object_name: str = "surface",
                 elevation: str = "raised", fill: str = "bg-surface") -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._elevation = elevation
        self._fill = fill
        self._selected = False
        self._lift = 0.0
        pad = self.pad()
        self.setContentsMargins(pad.left(), pad.top(), pad.right(), pad.bottom())

    @staticmethod
    def pad():
        from PySide6.QtCore import QMargins

        return QMargins(*theme_module.ELEVATION_PAD)

    def paper_rect(self) -> QRectF:
        """卡片的"纸"：布局矩形本身（只减掉下方留给投影的那一条）。"""
        pad = self.pad()
        return QRectF(self.rect()).adjusted(pad.left(), pad.top(), -pad.right(), -pad.bottom())

    def set_elevation(self, level: str) -> None:
        self._elevation = level
        self.update()

    def set_fill(self, token: str) -> None:
        self._fill = token
        self.update()

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self.setProperty("selected", "true" if selected else "false")
        self.update()

    def set_lift(self, value: float) -> None:
        """0 = 静止，1 = 悬停抬起（在 raised 与 floating 之间插值）。"""
        self._lift = max(0.0, min(1.0, float(value)))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.paper_rect()
        if self._elevation != "flat":
            strength = 0.5 if self._elevation == "raised" else 1.0
            paint_paper_shadow(painter, rect, self.RADIUS, self._elevation,
                               strength=strength * (1.0 - self._lift))
            if self._lift:
                paint_paper_shadow(painter, rect, self.RADIUS, "floating", strength=self._lift)
        painter.setPen(Qt.PenStyle.NoPen)
        tokens = theme_module.tokens(current_theme())
        if self._fill != "none":          # "none"：内容直接放在页面上，不画面
            painter.setBrush(theme_module.qcolor(tokens.get(self._fill, tokens["bg-surface"])))
            painter.drawRoundedRect(rect, self.RADIUS, self.RADIUS)
            # 只勾勒中性内容面。透明容器、选中色和警告底色保留自己的语义。
            if self._fill in ("bg-surface", "bg-surface-subtle") and not self._selected:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(theme_module.qcolor(tokens["border-subtle"]), 1.0))
                painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5),
                                        self.RADIUS - 0.5, self.RADIUS - 0.5)
        if self._selected:
            paint_selection_ring(painter, rect, self.RADIUS)
        painter.end()
        super().paintEvent(event)


class Card(Surface):
    """内容卡片：沿用共享面板的细边线与圆角。

    ``raised=True`` 是旧的"抬起卡"（页头卡），现在与普通卡同一档投影——全界面只有
    "卡片"这一种静止层级。
    """

    def __init__(self, parent: QWidget | None = None, *, raised: bool = False) -> None:
        super().__init__(parent, object_name="headerCard" if raised else "card")


# ================= 视觉积木（Web 界面观感的复用件） =================

_SHADOW_RE = None


def _shadow_parts(value: str) -> tuple[int, int, int, QColor] | None:
    """把 token 里的 `0 2px 8px rgba(16,24,40,.06), …` 解析成投影参数。

    QSS 没有 box-shadow，所以卡片层级用 QGraphicsDropShadowEffect 表达；
    这里只取**第一层**阴影（Web 界面里那层最轻的浮起感）。
    """
    global _SHADOW_RE
    if _SHADOW_RE is None:
        import re

        _SHADOW_RE = re.compile(
            r"(-?\d+)px\s+(-?\d+)px\s+(\d+)px\s+rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,"
            r"\s*([\d.]+)\s*,\s*([\d.]+)\s*\)")
    match = _SHADOW_RE.search(str(value or ""))
    if not match:
        return None
    dx, dy, blur, red, green, blue, alpha = match.groups()
    color = QColor(int(float(red)), int(float(green)), int(float(blue)))
    color.setAlphaF(max(0.0, min(1.0, float(alpha))))
    return int(dx), int(dy), int(blur), color


def apply_card_shadow(widget: QWidget, *, level: str = "md") -> None:
    """给卡片加 token 定义的投影（`shadow-sm` / `shadow-md` / `shadow-lg`）。"""
    from PySide6.QtWidgets import QGraphicsDropShadowEffect

    parts = _shadow_parts(theme_module.tokens(current_theme()).get(f"shadow-{level}", ""))
    if parts is None:
        return
    dx, dy, blur, color = parts
    effect = QGraphicsDropShadowEffect(widget)
    effect.setOffset(dx, dy)
    effect.setBlurRadius(blur)
    effect.setColor(color)
    widget.setGraphicsEffect(effect)


def set_text_role(label: QLabel, role: str) -> QLabel:
    """给标签一个文字角色（theme.TEXT_ROLES）；未知角色直接报错，免得又长出新变体。"""
    if role not in theme_module.TEXT_ROLES:
        raise ValueError(f"unknown text role: {role}")
    label.setProperty("textRole", role)
    repolish(label)
    return label


def text_color(name: str = "text-primary") -> str:
    """取当前主题里的文字色（图标着色用）。"""
    return theme_module.tokens(current_theme())[name]


def html_color(name: str = "text-primary", over: str = "bg-surface") -> str:
    """富文本里用的颜色：不透明的 ``#rrggbb``。

    夜间的文字色是 ``rgba(…, .92)``；Qt 富文本解析不了这种写法，会退回黑色
    （夜间统计行里的数字几乎看不见）。这里按透明度把它叠到底色上，换成实色。
    """
    tokens = theme_module.tokens(current_theme())
    colour = theme_module.qcolor(tokens[name])
    alpha = colour.alphaF()
    if alpha >= 0.999:
        return colour.name()
    base = theme_module.qcolor(tokens.get(over, tokens["bg-surface"]))
    mix = lambda a, b: round(a * alpha + b * (1 - alpha))  # noqa: E731
    from PySide6.QtGui import QColor
    return QColor(mix(colour.red(), base.red()), mix(colour.green(), base.green()),
                  mix(colour.blue(), base.blue())).name()


#: 折行中文段落的行高（%）。字体栈里拉丁字体在前，中文回退到苹方时沿用的是拉丁字体的
#: 行距（约 1.2 倍），中文挤成一团；折行说明统一放宽到 1.5 倍（画布 E 层次 v2）。
PARAGRAPH_LINE_HEIGHT = 150


class ParagraphLabel(QLabel):
    """折行的说明文字：中文行高统一为 :data:`PARAGRAPH_LINE_HEIGHT`。

    QLabel 不支持 ``line-height`` 的 QSS，但它的富文本支持；这里把纯文本转义后包进一个
    带行高的段落。``text()`` 仍然返回调用方给的纯文本（测试、读屏、复制都不受影响）。
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._plain = ""
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setWordWrap(True)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt 命名
        import html

        self._plain = str(text or "")
        body = html.escape(self._plain).replace("\n", "<br>")
        super().setText(f'<p style="margin:0; line-height:{PARAGRAPH_LINE_HEIGHT}%">{body}</p>'
                        if body else "")

    def text(self) -> str:  # noqa: D401 - Qt 命名
        return self._plain


class ElideButton(QPushButton):
    """文字放不下时省略（"…"）而不是被截成半个字的按钮：侧栏导航、导入按钮。

    外语界面里同一个标签可能长出一倍（"Terms and translation memory"、
    "Импортировать документ…"）；QPushButton 自己不会省略，只会把字裁掉。
    ``text()`` 仍返回完整文字，完整文字也放进悬停提示。
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = ""
        #: 调用方给的说明性悬停提示（例如"这个按钮会做什么/为什么不可用"）。
        #: 省略逻辑只在**没有**说明时才用完整文字补位，不能把说明覆盖掉。
        self._hint = ""
        # QPushButton 默认水平策略是 Minimum（只许变宽），布局会把它的 sizeHint
        # 当成硬下限——长语言里按钮就把整栏（乃至窗口）撑住。既然这个类本来就会
        # 在空间不足时省略，策略要允许收缩：Preferred 带 ShrinkFlag，布局的下限
        # 走 minimumSizeHint，文字仍以省略号 + 悬停提示保持可读。
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Preferred)
        self.setSizePolicy(policy)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt 命名
        self._full_text = str(text or "")
        self._apply_elide()

    def text(self) -> str:  # noqa: D401 - Qt 命名
        return self._full_text

    def sizeHint(self):  # noqa: N802 - Qt 命名
        """按**完整文字**算宽度：省略只影响画出来的那一行。

        QPushButton 的 sizeHint 来自当前文字，而 :meth:`_apply_elide` 把文字换成省略后
        的短版——放进由 sizeHint 决定宽度的布局（交付页那排操作按钮）就成了循环：宽度
        变小 → 文字再被省略一次 → sizeHint 再变小，按钮最后塌成最小宽度。
        """
        hint = super().sizeHint()
        metrics = self.fontMetrics()
        shown = QPushButton.text(self)
        extra = (metrics.horizontalAdvance(self._full_text)
                 - metrics.horizontalAdvance(shown))
        return QSize(hint.width() + max(0, extra), hint.height())

    def minimumSizeHint(self):  # noqa: N802 - Qt 命名
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), self.iconSize().width() + 48), hint.height())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._apply_elide()

    def setToolTip(self, text: str) -> None:  # noqa: N802 - Qt 命名
        self._hint = str(text or "")
        self._apply_tooltip()

    def _apply_tooltip(self) -> None:
        shown = QPushButton.text(self)
        if self._hint:
            QPushButton.setToolTip(self, self._hint)
        elif shown != self._full_text:
            QPushButton.setToolTip(self, self._full_text)
        else:
            QPushButton.setToolTip(self, "")

    def _apply_elide(self) -> None:
        metrics = self.fontMetrics()
        shown = self._full_text
        # 按钮自己占的地方（图标 + 内边距）从可用宽度里扣掉：sizeHint 与整段文字
        # 宽度的差就是这些。写死一个常数会让明明放得下的文字也被省略。
        chrome = max(0, self.sizeHint().width() - metrics.horizontalAdvance(self._full_text))
        room = self.width() - chrome
        if self.width() > 0 and metrics.horizontalAdvance(shown) > room:
            shown = metrics.elidedText(shown, Qt.TextElideMode.ElideRight, max(room, 20))
        # 「&」在按钮文字里是助记符标记（"Terms & memory" 会显示成 "Terms _memory"）：转义。
        QPushButton.setText(self, shown.replace("&", "&&"))
        self._apply_tooltip()


class ElideLabel(QLabel):
    """单行省略标签：宽度变了就按当前宽度重新省略，完整文本留在悬停提示里。

    为什么需要它：``QLabel`` 的 sizeHint 是**文字的完整宽度**，放进一行布局里要么把
    同行控件挤走、要么自己被裁掉半句。长路径（数据目录）和长说明（页头副标题、
    底栏瞬时消息）必须"省略显示"，而不是撑开容器或裁成半句。
    """

    def __init__(self, text: str = "", *, mode=Qt.TextElideMode.ElideRight,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = str(text or "")
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        # 构造时也要挂上完整文字：以前只有外部再调 setText() 才设 tooltip，
        # 于是"用构造函数建的省略标签"省略了却没有悬停提示。
        self.setToolTip(self._full_text)
        self._apply(0)

    def setText(self, value: str) -> None:  # noqa: N802 - Qt 命名
        text = str(value or "")
        # 文案没变就什么都不做：后台每秒刷新都会调到这里，Qt 对相同文本的
        # setToolTip 仍会发一次 ToolTipChange（辅助技术跟着被叫醒）。
        if text == self._full_text and self.toolTip() == text:
            return
        self._full_text = text
        self.setToolTip(text)
        self._apply(self.width())

    def set_elide_mode(self, mode) -> None:
        self._mode = mode
        self._apply(self.width())

    def fullText(self) -> str:  # noqa: N802 - Qt 命名
        return self._full_text

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._apply(event.size().width())

    def _apply(self, width: int) -> None:
        # width 还是 0（首次布局前）时先按完整文本放着：布局给出的第一版宽度会再触发一次。
        text = (self._full_text if width <= 0
                else self.fontMetrics().elidedText(self._full_text, self._mode, width))
        super().setText(text)


class SectionLabel(QLabel):
    """分组标题：中粗体与次要色，正常字距保留各语言的自然字形。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("sectionLabel")
        font = self.font()
        font.setPixelSize(theme_module.FONT_SIZES["label"])
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)


class NoticeStrip(QFrame):
    """内联提示条：图标 + 文字（+ 可选动作）。比整块彩色 banner 克制。"""

    TONES = {"info": "noticeStrip", "warn": "warnStrip",
             "danger": "dangerStrip", "ok": "successStrip"}
    ICONS = {"info": "info", "warn": "alert", "danger": "alert", "ok": "check-circle"}
    #: 提示条的语气只靠图标颜色表达（条本身是中性面）。
    ICON_TOKENS = {"info": "accent", "warn": "warning", "danger": "danger", "ok": "success"}

    def __init__(self, text: str = "", *, tone: str = "info",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(self.TONES.get(tone, "noticeStrip"))
        self._tone = tone if tone in self.TONES else "info"
        from PySide6.QtWidgets import QHBoxLayout

        row = QHBoxLayout(self)
        row.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["sm"],
                               theme_module.SPACE["md"], theme_module.SPACE["sm"])
        row.setSpacing(theme_module.SPACE["sm"])
        from . import icons

        self._icon = icons.IconLabel(size=16)
        self._label = ParagraphLabel(text)
        self._action = QPushButton("")
        set_button(self._action, "plain")
        self._action.setVisible(False)
        row.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self._label, 1)
        row.addWidget(self._action, 0, Qt.AlignmentFlag.AlignTop)
        self.set_tone(self._tone)
        # 没有父窗口时 setVisible(True) 会闪出顶层小窗；有文字的条放进布局后自然可见。
        if parent is not None or not text:
            self.setVisible(bool(text))

    def set_tone(self, tone: str) -> None:
        self._tone = tone if tone in self.TONES else "info"
        self.setObjectName(self.TONES[self._tone])
        self._icon.set_icon(self.ICONS[self._tone], self.ICON_TOKENS[self._tone])
        repolish(self)

    def set_text(self, text: str) -> None:
        self._label.setText(text)
        self.setVisible(bool(text))

    def text(self) -> str:
        return self._label.text()

    def set_action(self, label: str, slot) -> None:
        self._action.setText(label)
        self._action.setVisible(bool(label))
        try:
            self._action.clicked.disconnect()
        except Exception:  # noqa: BLE001 - 没连过就断开，Qt 会抛，忽略即可
            pass
        if label:
            self._action.clicked.connect(slot)

    def action_button(self):
        return self._action


class SegmentedControl(QFrame):
    """分段控件：一条浅色轨道 + 若干可选中段（Web 界面的"全部/待审校/已审校"）。"""

    changed = Signal(str)
    #: QSS 的 objectName：轨道与分段。子类（``components.FilterChips``）换一套皮肤。
    TRACK = "segmentTrack"
    BUTTON = "segment"

    def __init__(self, options: list[tuple[str, str]], *, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(self.TRACK)
        from PySide6.QtWidgets import QButtonGroup

        # 分段会折行：俄语/西语的筛选项比中文宽得多，固定一行会把所在页面的
        # 最小宽度撑到窗口装不下（审校页七个页签，实测 948px）。
        row = FlowRow(self, spacing=2, fill=False)
        row.setContentsMargins(2, 2, 2, 2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for value, label in options:
            self._add_button(str(value), str(label), row)
        if options:
            self._buttons[options[0][0]].setChecked(True)
        self._value = options[0][0] if options else ""

    def _add_button(self, value: str, label: str, row) -> None:
        button = QPushButton(label)
        button.setObjectName(self.BUTTON)
        button.setCheckable(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _checked=False, v=value: self._pick(v))
        self._group.addButton(button)
        row.addWidget(button)
        self._buttons[value] = button

    def set_options(self, options: list[tuple[str, str]]) -> None:
        """替换分段（译前准备面板要先拿到目录再填选项）。

        新增按钮沿用同一 objectName("segment")，所以不引入任何新的 QSS 规则。

        选项的 key 和顺序都没变（例如审校筛选每次只是计数变了）时只改文字：
        每次都销毁重建按钮，新按钮要重新套用整份全局 QSS，刷新一次就是几百毫秒。
        选中状态的处理与重建时完全一样（先清空，由调用方 set_value 回填）。
        """
        keys = [str(value) for value, _label in options]
        if keys and keys == list(self._buttons):
            for value, label in options:
                self._buttons[str(value)].setText(str(label))
            self._group.setExclusive(False)
            for button in self._buttons.values():
                button.setChecked(False)
            self._group.setExclusive(True)
            self._value = ""
            if len(self._buttons) == 1:
                self.set_value(next(iter(self._buttons)))
            return
        for button in self._buttons.values():
            self._group.removeButton(button)
            self.layout().removeWidget(button)
            button.hide()  # before detaching (see segment_assist._clear)
            button.setParent(None)
            button.deleteLater()
        self._buttons = {}
        row = self.layout()
        for value, label in options:
            self._add_button(str(value), str(label), row)
        # 目录变化后旧选中项可能已不存在：先清空，再由调用方 set_value 回填。
        self._group.setExclusive(False)
        for button in self._buttons.values():
            button.setChecked(False)
        self._group.setExclusive(True)
        self._value = ""
        if len(self._buttons) == 1:
            self.set_value(next(iter(self._buttons)))

    def _pick(self, value: str) -> None:
        if value == self._value:
            return
        self._value = value
        self.changed.emit(value)

    def value(self) -> str:
        return self._value

    def set_value(self, value: str) -> None:
        """选中某个分段；``value`` 为空表示**不选中任何一段**。

        空值是有意义的状态：策略与预设不一致时不该假装还停在某个预设上。
        QButtonGroup 独占模式下不能直接取消唯一选中项，所以要临时解除独占。
        """
        if value == self._value:
            return
        if not value:
            self._group.setExclusive(False)
            for button in self._buttons.values():
                button.setChecked(False)
            self._group.setExclusive(True)
            self._value = ""
            return
        button = self._buttons.get(value)
        if button is None:
            return
        button.setChecked(True)
        self._value = value

    def button(self, value: str):
        return self._buttons.get(value)


class PreferredElideLabel(ElideLabel):
    """有空间时紧贴全文宽度，空间不足时允许省略。"""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(1)

    def sizeHint(self) -> QSize:  # noqa: N802
        # 首次布局或窄窗里已经省略过的文本不能决定下一次布局的宽度。
        hint = super().sizeHint()
        hint.setWidth(self.fontMetrics().horizontalAdvance(self.fullText()) + 2)
        return hint


class StatStrip(QFrame):
    """内联指标条：一行里若干「标签 + 数值」，用 1px 发丝线分隔。

    取代首页那四张 69px 高的指标卡。信息一个不少（总数 / 运行中 / 已交付 / 有错误），
    但视觉权重从"四块大盒子"降成"一行说明"，纵向省下 40+ px 直接还给任务列表。

    `emphasis` 用来把**需要注意**的数字挑出来：原先"0 有错误"与"107 任务总数"同字号同
    字重，扫一眼分不出哪个是要紧的。
    """

    def __init__(self, items: list[tuple[str, str]], *,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statStrip")
        from PySide6.QtWidgets import QHBoxLayout

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme_module.SPACE["md"])
        self._values: dict[str, QLabel] = {}
        self._cells: dict[str, QWidget] = {}
        for position, (key, label) in enumerate(items):
            if position:
                rule = QFrame(self)
                rule.setObjectName("statSeparator")
                rule.setFixedWidth(1)
                rule.setFixedHeight(13)
                row.addWidget(rule, 0, Qt.AlignmentFlag.AlignVCenter)
            cell = QWidget(self)
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(theme_module.SPACE["xs"])
            # 指标名可省略：长语言（西语/俄语）里四个指标横排能把审校页的最小
            # 宽度撑到 1000+，窗口因此拒绝缩到窄窗（S3-04）。数值永远完整，
            # 名称放不下时省略、完整文字进悬停提示。
            name = PreferredElideLabel(label)
            name.setObjectName("statLabel")
            # #523：ElideLabel 的 sizePolicy 是 Ignored（最小宽 0），加上 row 末尾的
            # stretch，四个标签会被挤成 0 宽、名字全没了。给名称一个最小宽度，
            # 只让数值和发丝线有 stretch；真放不下时才由 ElideLabel 省略。
            name.setMinimumWidth(max(28, min(120, len(label) * 9 + 12)))
            value = QLabel("—")
            value.setObjectName("statValue")
            cell_layout.addWidget(name)
            cell_layout.addWidget(value)
            row.addWidget(cell, 1)
            self._cells[key] = cell
            self._values[key] = value
        # Cells already stretch; a trailing stretch would take all extra width
        # and squeeze the labels back to their minimum.

    def set_value(self, key: str, value, *, emphasis: str = "default") -> None:
        label = self._values.get(key)
        if label is None:
            return
        label.setText(str(value))
        if label.property("emphasis") != emphasis:
            label.setProperty("emphasis", emphasis)
            repolish(label)

    def value(self, key: str) -> str:
        label = self._values.get(key)
        return label.text() if label is not None else ""

    def cell(self, key: str):
        return self._cells.get(key)


class StatusBar(QStatusBar):
    """状态栏：左 = 瞬时消息，右 = 常驻属性（数据目录 / 模型），全部由布局定位。

    为什么不用 ``QStatusBar::showMessage`` 的那块画布：Qt 把临时消息**画在状态栏自己的
    ``paintEvent`` 里**（一条整宽的 band），而"显示消息时隐藏普通控件"只对**已经在屏幕上**
    的控件生效。启动时先 ``showMessage`` 再 ``show()`` 窗口，普通控件会被重新显示 →
    消息与左侧控件**叠印在同一个 x 上**（真实窗口实测：``数据目录：/Users/…`` 与
    ``数据目录（relative）已更正为 /Users/…`` 逐字穿插，两行都读不出来）。

    这里把消息写进一个真实的 ``QLabel``：由布局决定它有多宽、超出就省略，因此
    **结构上不可能**再压到别的控件上。``currentMessage()`` 返回同一条文本，
    既有调用方与用例语义不变。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._message = ""
        self._permanent: QWidget | None = None
        self.message_label = ElideLabel("", mode=Qt.TextElideMode.ElideRight)
        self.message_label.setObjectName("statusMessage")
        self.addWidget(self.message_label, 1)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._expire)
        self._auto_hide = False

    def set_auto_hide(self, enabled: bool) -> None:
        """没有消息时整条状态栏收起（窗口最下端不留一条空栏或常驻路径）。"""
        self._auto_hide = bool(enabled)
        self._sync_visibility()

    def _sync_visibility(self) -> None:
        if self._auto_hide:
            self.setVisible(bool(self._message))

    def set_permanent_widget(self, widget: QWidget | None) -> None:
        """登记右侧的常驻标签。见 :meth:`_sync_permanent`。"""
        self._permanent = widget
        self._sync_permanent()

    def _sync_permanent(self) -> None:
        """瞬时消息里**已经含了**常驻标签的文本时，把常驻标签暂时收起。

        否则同一句话会并排出现两遍（真实窗口实测：左侧提示 ``数据目录（relative）
        已更正为 /Users/…/data``，右侧常驻属性 ``/Users/…/data``，两条一模一样）。
        消息清掉后常驻标签自动回来，所以"我的数据在哪"这个入口始终可达。
        """
        permanent = self._permanent
        if permanent is None:
            return
        text = permanent.text()
        duplicate = bool(self._message) and bool(text) and text in self._message
        permanent.setVisible(not duplicate)

    def showMessage(self, message: str, timeout: int = 0) -> None:  # noqa: N802 - Qt 命名
        self._message = str(message or "")
        self.message_label.setText(self._message)
        # 新的瞬时消息默认是**普通信息**：先清掉错误色，否则一条错误之后所有后续
        # 正常消息都会继承上一次的红色。真实缺陷：运行状态行（`_sync_running_state`）
        # 直接调 ``showMessage``、不经过 ``_notice``，于是"正在运行 · …"会显示成红字，
        # 而红色语义是"出错了"。需要红色的调用方随后显式调 :meth:`set_message_error`。
        self.set_message_error(False)
        self._sync_permanent()
        self._sync_visibility()
        self._timer.stop()
        if timeout:
            self._timer.start(int(timeout))

    def set_message_error(self, error: bool) -> None:
        self.message_label.setProperty("error", "true" if error else "false")
        repolish(self.message_label)

    def clearMessage(self) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        self._message = ""
        self.message_label.setText("")
        self._sync_permanent()
        self._sync_visibility()

    def currentMessage(self) -> str:  # noqa: N802 - Qt 命名
        return self._message

    def _expire(self) -> None:
        self.clearMessage()


class CheckBox(QCheckBox):
    """复选框：QSS 画不出勾，这里在 indicator 上补一个对勾（否则只是个蓝方块）。"""

    def sizeHint(self):  # noqa: N802 - Qt 命名
        if self.property("iconOnly") and not self.text():
            from PySide6.QtWidgets import QStyle, QStyleOptionButton

            option = QStyleOptionButton()
            option.initFrom(self)
            rect = self.style().subElementRect(
                QStyle.SubElement.SE_CheckBoxIndicator, option, self)
            if rect.isValid() and rect.width() > 0 and rect.height() > 0:
                return rect.size()
        return super().sizeHint()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        if not self.isChecked():
            return
        from PySide6.QtWidgets import QStyle, QStyleOptionButton

        option = QStyleOptionButton()
        option.initFrom(self)
        rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(qcolor(theme_module.tokens(current_theme())["text-on-accent"]))
        pen.setWidthF(max(1.4, rect.width() / 9))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        left, top, size = rect.left(), rect.top(), rect.width()
        painter.drawPolyline([
            QPointF(left + size * 0.24, top + size * 0.52),
            QPointF(left + size * 0.43, top + size * 0.72),
            QPointF(left + size * 0.78, top + size * 0.28),
        ])
        painter.end()


class EmptyState(QFrame):
    """空状态：居中图标 + 标题 + 一句说明（+ 可选动作）。

    交付清单为空、被排除段落为空这类"什么都没发生"的位置，如果没有专门表达，
    界面上留下的就是一块空白列表——看起来像加载失败。这里把旧界面（首页"还没有任务"）
    的同一套表达固定成一个控件，各页复用它，不再各写一种空槽位。

    两种用法（设计审校 40 号第五节）：

    * 卡片里的一块空槽位（默认）：浅底虚线框；
    * ``page=True``：**替换整页结构**的空状态——没有表格、筛选、表单和禁用按钮，
      只有居中的说明和最多一个动作（``action``）。它直接放在页面底色上，不再是卡里的卡。
    """

    actionTriggered = Signal()

    def __init__(self, *, icon: str = "info", title: str = "", hint: str = "",
                 action: str = "", action_kind: str = "secondary", page: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("emptyState")
        self.setProperty("page", "true" if page else "false")
        from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

        column = QVBoxLayout(self)
        column.setContentsMargins(theme_module.SPACE["xl"], theme_module.SPACE["lg"],
                                  theme_module.SPACE["xl"], theme_module.SPACE["lg"])
        column.setSpacing(theme_module.SPACE["xs"])
        from . import icons

        self.icon_label = icons.IconLabel(size=40 if page else 30)
        self.set_icon(icon)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("emptyTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_label = ParagraphLabel(hint)
        self.hint_label.setObjectName("emptyHint")
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint_label.setWordWrap(True)
        self.action_button = QPushButton("")
        self.action_button.clicked.connect(self.actionTriggered.emit)
        column.addStretch(1)
        column.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(self.title_label)
        if page:
            # 说明限宽居中：折行的 QLabel 不能直接带 AlignHCenter 放进布局——那样它按
            # 单行宽度取高度，折行后的第二行会被裁掉。放进一个限宽的行里，两侧留弹性。
            # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
            line = QHBoxLayout()
            column.addLayout(line)
            line.addStretch(1)
            self.hint_label.setFixedWidth(420)
            line.addWidget(self.hint_label)
            line.addStretch(1)
        else:
            column.addWidget(self.hint_label)
        column.addSpacing(theme_module.SPACE["sm"])
        column.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addStretch(1)
        self.set_action(action, action_kind)
        if parent is not None or not title:
            self.setVisible(bool(title))
        self._hint_sync_pending = False
        # 同步用**自己的定时器**，不用 QTimer.singleShot：singleShot 挂的是 Python
        # 回调，控件先被删掉的话，回调仍会落到已经销毁的 C++ 对象上（段错误）。
        self._hint_timer = QTimer(self)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.setInterval(0)
        self._hint_timer.timeout.connect(self._sync_hint_height)
        self.hint_label.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if watched is self.hint_label and event.type() == QEvent.Type.Resize:
            # QLabel 要等自己处理完 Resize 才更新富文本排版，所以同步放到下一轮事件循环，
            # 否则量到的是上一个宽度的行数。
            if not self._hint_sync_pending:
                self._hint_sync_pending = True
                self._hint_timer.start()
        return super().eventFilter(watched, event)

    def _sync_hint_height(self) -> None:
        """说明文字折行后的高度要算进最小高度，否则最后一行被切掉半行。

        QLabel 折行时的高度由 ``heightForWidth`` 决定，布局分配的却是**最小**高度
        （一行），外语文案折成三行时多出来的两行就被切掉。宽度定下来之后把实际
        需要的高度写回最小高度，控件就不会被压扁。

        量之前先把最小高度放开：QLabel 的富文本排版按"上一次量到的宽度"缓存着，
        抱着旧的最小高度去量，量到的还是旧宽度的行数。
        """
        self._hint_sync_pending = False
        label = self.hint_label
        width = label.width()
        if width <= 0:
            return
        label.setMinimumHeight(0)
        needed = label.heightForWidth(width)
        if needed > 0:
            label.setMinimumHeight(needed)

    def set_action(self, text: str, kind: str = "secondary") -> None:
        """空状态的唯一动作（空字符串 = 没有动作）。"""
        self.action_button.setText(text)
        set_button(self.action_button, kind)
        self.action_button.setVisible(bool(text))

    def set_icon(self, name: str) -> None:
        self.icon_label.set_icon(name, "text-muted")

    def set_text(self, title: str, hint: str = "") -> None:
        self.title_label.setText(title)
        self.hint_label.setText(hint)
        self.hint_label.setVisible(bool(hint))
        self.setVisible(bool(title))


class RadioButton(QRadioButton):
    """单选框：与 `CheckBox` 同源——QSS 画不出 indicator 里的圆点，这里补一个。"""

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        if not self.isChecked():
            return
        from PySide6.QtWidgets import QStyle, QStyleOptionButton

        option = QStyleOptionButton()
        option.initFrom(self)
        rect = self.style().subElementRect(
            QStyle.SubElement.SE_RadioButtonIndicator, option, self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(qcolor(theme_module.tokens(current_theme())["text-on-accent"]))
        radius = max(2.0, rect.width() * 0.22)
        painter.drawEllipse(QPointF(rect.center()), radius, radius)
        painter.end()


class ComboBox(QComboBox):
    """带主题自绘箭头的下拉框。

    Qt 一旦给 ``QComboBox`` 上了样式表（本项目用 QSS 统一边框/底色），就不再画原生
    下拉箭头；而 QSS 的 ``::down-arrow`` 只能引用磁盘上的图片，本项目的图标却都是
    :mod:`folith.qt.icons` 用 QPainter 画的，没有图片资源。与其为一张箭头引入盘上
    资源、还得按三套主题各存一份颜色，不如在这里用 ``icons.pixmap`` 自绘——颜色随
    主题 token，与 :class:`RadioButton` / :class:`CheckBox` 同构，主题切换时随重绘
    自动跟上。

    为什么必须补：没有箭头，**可编辑**下拉框（模型 / 目标语言 / OCR 语言…）在视觉
    上与纯文本框完全一样，用户会以为只能手填而不知道可以点开选。箭头落在 QSS 为
    ``::drop-down`` 预留的 22px 带里，因此不会压到正文。
    """

    #: 箭头边长（px）。QSS 给 ``::drop-down`` 预留 22px，14px 在其中居中。
    ARROW = 14

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("combo")

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        from PySide6.QtWidgets import QStyle, QStyleOptionComboBox

        from . import icons

        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option,
            QStyle.SubControl.SC_ComboBoxArrow, self)
        if rect.width() <= 0 or rect.height() <= 0:
            # 少数平台样式在可编辑态下返回空矩形：退回 QSS 预留的右侧 22px 带。
            rect = QRect(self.width() - 22, 0, 22, self.height())
        token = "text-secondary" if self.isEnabled() else "text-muted"
        arrow = icons.pixmap("chevron-down", self.ARROW, token)
        painter = QPainter(self)
        painter.drawPixmap(
            int(rect.center().x() - arrow.width() / 2),
            int(rect.center().y() - arrow.height() / 2), arrow)
        painter.end()


def field_label(text: str, parent=None) -> QLabel:
    """表单字段标签：小字号 + 次要色，放在控件上方（旧界面的表单排版）。"""
    label = QLabel(text, parent)
    label.setObjectName("fieldLabel")
    return label


class SecretField(QWidget):
    """密钥输入：输入框 + 右侧"显示/隐藏"眼睛按钮（旧界面的同一交互）。

    `line_edit` 直接暴露给调用方（取值、校验都用它），这里只负责组合外观与焦点态：
    QSS 没有 `:focus-within`，所以焦点进入/离开内层输入框时手动翻转外框属性。
    没有这个按钮时，用户只能盲打 API Key——那是"看起来不像软件"的典型来源。
    """

    def __init__(self, text: str = "", *, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QFrame, QHBoxLayout, QLineEdit

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.frame = QFrame(self)
        self.frame.setObjectName("inputGroup")
        outer.addWidget(self.frame)

        row = QHBoxLayout(self.frame)
        row.setContentsMargins(theme_module.SPACE["sm"], 0,
                               theme_module.SPACE["xs"], 0)
        row.setSpacing(theme_module.SPACE["xxs"])
        self.line_edit = QLineEdit(text, self.frame)
        self.line_edit.setObjectName("inputBare")
        self.line_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.reveal_button = icon_button("eye", i18n.tr('显示密钥'), size=16,
                                         parent=self.frame)
        self.reveal_button.setCheckable(True)
        self.reveal_button.toggled.connect(self._set_revealed)
        row.addWidget(self.line_edit, 1)
        row.addWidget(self.reveal_button)
        self.line_edit.installEventFilter(self)

    def _set_revealed(self, revealed: bool) -> None:
        from PySide6.QtWidgets import QLineEdit

        from . import icons

        self.line_edit.setEchoMode(QLineEdit.EchoMode.Normal if revealed
                                   else QLineEdit.EchoMode.Password)
        self.reveal_button.setToolTip("隐藏密钥" if revealed else "显示密钥")
        self.reveal_button.setIcon(icons.icon(
            "eye-off" if revealed else "eye", 16, "text-secondary"))

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if watched is self.line_edit and event.type() in (
                QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.frame.setProperty(
                "focus", "true" if event.type() == QEvent.Type.FocusIn else "false")
            repolish(self.frame)
        return super().eventFilter(watched, event)

    # -- 透传 QLineEdit 常用接口，调用方不必知道内部结构 --
    def text(self) -> str:
        return self.line_edit.text()

    def setText(self, value: str) -> None:
        self.line_edit.setText(value)

    def setPlaceholderText(self, value: str) -> None:  # noqa: N802 - Qt 命名
        self.line_edit.setPlaceholderText(value)

    def setEnabled(self, value: bool) -> None:  # noqa: N802 - Qt 命名
        super().setEnabled(value)
        self.frame.setEnabled(value)
        self.line_edit.setEnabled(value)
        self.reveal_button.setEnabled(value)


def icons_pixmap(name: str, size: int = 16, token: str = "text-secondary"):
    """按当前主题的 token 颜色取一个图标 pixmap。"""
    from . import icons

    return icons.pixmap(name, size, token)


def fit_button(button, *, max_width: int = 200, mode=Qt.TextElideMode.ElideRight) -> None:
    """按钮文字过长时省略显示，并把完整文字放进悬停提示。

    英文/俄文/阿拉伯文的界面文案普遍比中文长（1.5–2 倍）。248px 的侧栏会把
    「Импортировать документ…」截成半句——这不是翻译问题，是排版问题；按钮自己
    不会省略文字，所以在这里显式处理。
    """
    text = str(button.text() or "")
    if not text:
        return
    # 用**主题正文字号**量宽度：控件此刻还没被 polish，`button.fontMetrics()`
    # 拿到的是默认小字号，量出来偏窄，于是"该省略的没省略"，按钮里被裁成半句。
    font = font_for(current_theme())
    font.setPixelSize(theme_module.FONT_SIZES["body"])
    metrics = QFontMetrics(font)
    available = max(60, max_width)
    button.setToolTip(text)
    if metrics.horizontalAdvance(text) > available:
        button.setText(metrics.elidedText(text, mode, available))


def icon_button(name: str, tooltip: str = "", *, size: int = 16,
                parent: QWidget | None = None) -> QPushButton:
    """方形图标按钮（工具栏用）。"""
    from . import icons

    button = QPushButton(parent)
    button.setObjectName("iconButton")
    button.setIcon(icons.icon(name, size, "text-secondary"))
    button.setIconSize(QSize(size, size))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        button.setToolTip(tooltip)
    return button



# ---------------------------------------------------------------- 阅读区排版 --
#: 阅读行距的 Qt 落地方式：``QTextLine`` **没有**行高接口，行距就是"把下一行的起点
#: 往下推"——绘制按这个位置走，术语高亮矩形也从同一份 layout 取，两者因此天然同源
#: （见 F6 的委托 opt-in，2026-11-04 审查）。
def item_text_rect(option, widget=None) -> QRectF:
    """单元格里文字的可用矩形（与 Qt 画字时的同一个 ``SE_ItemViewItemText`` 口径）。"""
    from PySide6.QtWidgets import QApplication, QStyle

    style = widget.style() if widget is not None else QApplication.style()
    rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, widget)
    margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, widget) + 1
    return QRectF(rect.adjusted(margin, 0, -margin, 0))


def reading_layout(text: str, font, width: float, ratio: float,
                   direction: Qt.LayoutDirection = Qt.LayoutDirection.LeftToRight):
    """按 F6 行距排一段阅读文字，返回**唯一**的 ``QTextLayout``。

    单元格绘制与术语高亮矩形都从这一份 layout 取位置：另建一份"看起来一样"的
    layout 在行距变了之后会把荧光笔画到上一行去。

    ``ratio`` 是相对字号的倍率（:func:`reading_line_height`）；每行的步进取
    ``max(ratio × 字号, 该行天然高度)``——比目标更高的字形（阿拉伯文附加符号、
    不同字体的回退行）不会被裁掉。
    """
    from PySide6.QtGui import QFontMetricsF, QTextLayout, QTextOption

    layout = QTextLayout(str(text or ""), font)
    option = QTextOption()
    # 与 QCommonStyle 画单元格时同一个换行口径（长 URL、连写词不会撑破单元格）。
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    option.setTextDirection(direction)
    layout.setTextOption(option)
    pixel_size = font.pixelSize() if font.pixelSize() > 0 else QFontMetricsF(font).height()
    step = max(1.0, float(ratio)) * pixel_size
    layout.beginLayout()
    y = 0.0
    rtl = direction == Qt.LayoutDirection.RightToLeft
    try:
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(max(1.0, float(width)))
            # 从右往左的语言（阿拉伯文、希伯来文）与基样式一致：右对齐。
            # 偏移写进 line 的位置，绘制与术语矩形（line.x()）因此仍是同一份坐标。
            offset = max(0.0, float(width) - line.naturalTextWidth()) if rtl else 0.0
            line.setPosition(QPointF(offset, y))
            y += max(step, line.height())
    finally:
        layout.endLayout()
    return layout


class RowDelegate(QStyledItemDelegate):
    """表格行观感：底部发丝分隔线、整行悬停（夜间）、选中行左侧强调条（浅色）。

    QSS 画不出"每行之间的细线"，而这条线正是表格"有秩序"的来源，所以由委托补一笔。
    选中行的左侧亮蓝竖线只有浅色还画：夜间用 bg-selected（accent 低透明度渍）
    表达选中，再加一条高饱和竖线就回到 Web 后台表格的观感了。

    **悬停必须是整行的**：``::item:hover`` 是"格"级选择器，只染鼠标所在的那一格
    （真实窗口截图里，鼠标停在"状态"列时整行只有这一格亮起来）。macOS 的列表悬停
    是"行"级的，因此这里由委托记住当前悬停行、按行铺满；夜间同时把格级的那层关掉
    （见 :func:`_night_surface_rules`），浅色不参与，观感与基线逐字节一致。
    """

    def __init__(self, parent=None, *, reading_text: bool = False) -> None:
        super().__init__(parent)
        self._hover_row = -1
        #: 阅读行距（F6）：按 ``reading_line_height`` 排单元格文字。默认关闭——
        #: 只有段落网格需要"书"的排版，其余表格（任务库、术语、交付清单）保持原样。
        self.reading_text = bool(reading_text)
        self._reading_layouts: OrderedDict = OrderedDict()
        self._reading_layout_theme = None
        #: 最近一次绘制用的排版与文字区：术语高亮（term_highlight.text_rects）拿它取位置，
        #: 保证荧光笔和字是同一份 layout，不再另建一份去估。
        self.painted_layout = None
        self.painted_text = ""
        self.painted_cell_rect = QRect()
        self.painted_text_rect = QRectF()
        self._view = parent if isinstance(parent, QAbstractItemView) else None
        if self._view is not None:
            self._view.setMouseTracking(True)
            self._view.viewport().setMouseTracking(True)
            self._view.entered.connect(self._remember_hover_row)
            self._view.viewport().installEventFilter(self)

    def set_reading_text(self, enabled: bool) -> None:
        """开/关阅读行距排版（F6）。开之前请确认行高测量也按同一口径
        （:func:`reading_text_height`），否则多出来的行会被裁掉。"""
        self.reading_text = bool(enabled)
        self.clear_reading_layouts()
        if self._view is not None:
            self._view.viewport().update()

    def clear_reading_layouts(self) -> None:
        self._reading_layouts.clear()
        self.painted_layout = None

    def _remember_hover_row(self, index) -> None:
        self._set_hover_row(index.row())

    def _set_hover_row(self, row: int) -> None:
        if self._view is None or row == self._hover_row:
            return
        self._hover_row = row
        self._view.viewport().update()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if event.type() == QEvent.Type.Leave:
            self._set_hover_row(-1)
        return super().eventFilter(watched, event)

    #: "没有文字的格子"：只用来让基样式画底色（见 _paint_reading_text）。
    _EMPTY_MODEL = None

    @classmethod
    def _empty_index(cls):
        from PySide6.QtGui import QStandardItemModel

        if cls._EMPTY_MODEL is None:
            cls._EMPTY_MODEL = QStandardItemModel(1, 1)
        return cls._EMPTY_MODEL.index(0, 0)

    def _paint_reading_text(self, painter, option, index, styled) -> None:
        """F6：按 1.5 / 1.7 的行距画单元格文字，并把这一份 layout 留给术语高亮。

        底色、选中、焦点框仍旧交给基样式（只把它的文字清空，免得画两遍）；
        文字用 :func:`reading_layout` 排，绘制与高亮矩形因此是同一份 layout。
        """
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

        text = str(styled.text or "")
        # 底色 / 选中 / 焦点框交给基样式，但**不能**让它把字也画一遍：Qt 6 的
        # `QStyledItemDelegate.paint` 会用 index 重新 `initStyleOption`（DisplayRole
        # 有效时会覆盖 option.text），所以只清 option.text 不够——index 也要换成
        # 一个"有格子、没文字"的索引。底色渍（已保存段的高亮）先自己 initStyleOption 取好。
        background = QStyleOptionViewItem(option)
        self.initStyleOption(background, index)
        background.text = ""
        super().paint(painter, background, self._empty_index())

        text_rect = item_text_rect(styled, styled.widget)
        appearance = (current_theme(), theme_module.accent())
        if self._reading_layout_theme != appearance:
            self.clear_reading_layouts()
            self._reading_layout_theme = appearance
        width = text_rect.width()
        ratio = reading_line_height(text)
        device = painter.device()
        key = (text, styled.font.key(), width, ratio, styled.direction,
               device.logicalDpiX(), device.logicalDpiY())
        layout = self._reading_layouts.get(key)
        if layout is None:
            layout = reading_layout(text, styled.font, width, ratio, styled.direction)
            self._reading_layouts[key] = layout
            if len(self._reading_layouts) > 256:
                self._reading_layouts.popitem(last=False)
        else:
            self._reading_layouts.move_to_end(key)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setPen(styled.palette.color(
            QPalette.ColorRole.HighlightedText
            if styled.state & QStyle.StateFlag.State_Selected
            else QPalette.ColorRole.Text))
        layout.draw(painter, text_rect.topLeft())
        painter.restore()
        self.painted_layout = layout
        self.painted_text = text
        self.painted_cell_rect = QRect(option.rect)
        self.painted_text_rect = QRectF(text_rect)

    def paint(self, painter, option, index) -> None:  # noqa: N802 - Qt 命名
        from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

        tokens = theme_module.tokens(current_theme())
        if (night_mode() and index.row() == self._hover_row
                and not (option.state & QStyle.StateFlag.State_Selected)):
            painter.save()
            painter.fillRect(option.rect, qcolor(tokens["bg-hover"]))
            painter.restore()
        styled = None
        if self.reading_text:
            # 视图交给委托的 option 没有填文字（Qt 6 由 `QStyledItemDelegate.paint`
            # 自己 initStyleOption），所以这里先按子类的口径取一次；子类把 text 清空
            # （当前行原文交给浮层）时就不画，保持"不重复画字"的意图。
            styled = QStyleOptionViewItem(option)
            self.initStyleOption(styled, index)
        if styled is not None and str(styled.text or ""):
            self._paint_reading_text(painter, option, index, styled)
        else:
            self.painted_layout = None
            self.painted_text = ""
            super().paint(painter, option, index)
        painter.save()
        rect = option.rect
        pen = QPen(qcolor(tokens["border-hairline"]))
        pen.setWidth(1)
        painter.setPen(pen)
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())
        if (index.column() == 0 and not night_mode()
                and (option.state & QStyle.StateFlag.State_Selected)):
            painter.fillRect(QRectF(rect.left(), rect.top(), 3, rect.height()),
                             qcolor(tokens["accent"]))
        painter.restore()
