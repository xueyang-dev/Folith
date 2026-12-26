"""翻译页表格上方的一行：搜索、「全部段落」菜单、常用工具和「···」。

状态（待审校、已审校、已锁定）和筛选条件在同一个菜单里，按钮上写着当前看的是哪些段落；
查找替换、语料检索、术语、文档结构在窄栏只放图标，名称和快捷键在悬停提示里。翻译范围作用于整份
文档、很少用，收在「···」里。

这里只建控件并挂到工作台上（``bench.search_edit`` 等属性名不变），点了做什么仍由
:class:`folith.qt.views.WorkbenchView` 决定。
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLayout, QMenu, QPushButton, QSizePolicy,
                               QToolButton, QVBoxLayout, QWidget)

from . import components, i18n, icons, style as style_module, theme as theme_module
from .fitting_placeholder import FittingPlaceholder

HEIGHT = 52
#: 表格、工具栏和底栏共用的左右留白：左边对齐段号，右边对齐译文的末端。
MARGIN = theme_module.SPACE["xl"] + theme_module.SPACE["xs"]
SEARCH_WIDTH, SEARCH_MIN = 230, 96

#: 状态筛选的四个值；``全部`` 在菜单和按钮上写「全部段落」。
STATUSES = ("全部", "待审校", "已审校", "已锁定")


def status_label(name: str) -> str:
    return i18n.tr('全部段落') if name == "全部" else i18n.tr(name)


class ArrowButton(QToolButton):
    """「返回」「上一段」这样有方向的箭头：从右到左的界面里要反过来指。"""

    MIRRORED = {"chevron-left": "chevron-right", "chevron-right": "chevron-left"}

    def __init__(self, icon: str, parent=None) -> None:
        super().__init__(parent)
        self._arrow = icon
        self._point()               # 一开始就是从右到左时，不会再收到方向改变的事件

    def _point(self) -> None:
        name = self.MIRRORED[self._arrow] if self.isRightToLeft() else self._arrow
        self.setIcon(icons.icon(name, 16, "library-ink-2"))

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if event.type() == event.Type.LayoutDirectionChange:
            self._point()


def icon_button(icon: str, label: str, tip: str = "") -> QToolButton:
    """只有图标的工具按钮；``text()`` 仍是名称，读屏读得到。"""
    button = ArrowButton(icon) if icon in ArrowButton.MIRRORED else QToolButton()
    button.setObjectName("workbenchTool")
    button.setText(label)
    button.setAccessibleName(label)
    button.setToolTip(tip or label)
    if not isinstance(button, ArrowButton):
        button.setIcon(icons.icon(icon, 16, "library-ink-2"))
    button.setIconSize(QSize(16, 16))
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def menu_button(icon: str, label: str) -> tuple[QToolButton, QMenu]:
    """点开就是菜单的图标按钮；回车和空格都能打开。"""
    button = icon_button(icon, label)
    menu = QMenu(button)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    button.setMenu(menu)
    components.enable_menu_enter(button)
    return button, menu


def text_menu_button(name: str) -> tuple[QToolButton, QMenu]:
    """写着当前选择、后面跟一个小箭头的菜单按钮（「全部段落 ⌄」「全部风险 ⌄」）。"""
    button = QToolButton()
    button.setObjectName(name)
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    reading = QGuiApplication.layoutDirection()
    rtl = reading == Qt.LayoutDirection.RightToLeft
    button.setLayoutDirection(Qt.LayoutDirection.LeftToRight if rtl
                              else Qt.LayoutDirection.RightToLeft)     # 箭头在文字后面
    button.setIcon(icons.icon("chevron-down", 12, "library-ink-3"))
    button.setIconSize(QSize(12, 12))
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    menu = QMenu(button)
    menu.setLayoutDirection(reading)
    button.setMenu(menu)
    components.enable_menu_enter(button)
    return button, menu


class MirrorMenu:
    """「···」菜单：每一项点的是一个同名按钮。

    能不能用、要不要出现只在按钮上判断一次，菜单打开时照抄；按钮放在永久隐藏的
    ``holder`` 里，``isHidden()`` 说的仍是它自己。
    """

    def __init__(self, menu: QMenu, holder: QWidget) -> None:
        self.menu = menu
        menu.setToolTipsVisible(True)
        self._holder = holder
        self._hosts = holder.layout() or QVBoxLayout(holder)
        holder.hide()
        self._pairs: list[tuple[QAction, QWidget, str]] = []
        menu.aboutToShow.connect(self.sync)

    def add(self, host: QWidget, icon: str, *, keys: str = "",
            action: QAction | None = None) -> QAction:
        """``keys`` 是写在菜单项末尾的快捷键文字（快捷键本身绑在页面上）。"""
        self._hosts.addWidget(host)
        if action is None:
            action = self.menu.addAction(icons.icon(icon, 16, "text-secondary"), host.text())
            action.triggered.connect(lambda _checked=False: host.click())
        self._pairs.append((action, host, keys))
        return action

    def move(self, host: QWidget, row: QLayout | None = None, index: int = -1) -> None:
        """把按钮收进菜单，或者放回 ``row`` 的第 ``index`` 位；它自己藏没藏不变。"""
        hidden = host.isHidden()
        if row is None:
            self._hosts.addWidget(host)
        else:
            row.insertWidget(index, host)
        host.setVisible(not hidden)

    def holds(self, host: QWidget) -> bool:
        return host.parentWidget() is self._holder

    def sync(self) -> None:
        for action, host, keys in self._pairs:
            if action.menu() is None:
                action.setText(host.text() + (f"\t{keys}" if keys else ""))
            action.setVisible(self.holds(host) and not host.isHidden())
            action.setEnabled(host.isEnabled())
            action.setToolTip(host.toolTip())

    def empty(self) -> bool:
        return not any(self.holds(host) and not host.isHidden()
                       for _action, host, _keys in self._pairs)


class _Search(components.SearchBar):
    """灰底搜索框。平时按完整提示的长度占位，表格变窄时它先收窄，提示随之换成短的。"""

    def __init__(self, scope: QWidget) -> None:
        super().__init__(i18n.tr('搜索原文、译文或段号'), action="find", shortcut_scope=scope)
        self.setProperty("library", "true")
        self.setAccessibleName(i18n.tr('搜索原文、译文或段号'))
        self.setToolTip(
            f"{i18n.tr('搜索原文或译文，或输入段号')} ({components.key_hint_text('find')})")
        self.setFixedHeight(theme_module.CONTROL["md"])
        self.setMinimumWidth(SEARCH_MIN)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._prompt = FittingPlaceholder(
            self, i18n.tr('搜索原文、译文或段号'), i18n.tr('搜索'),
            room=lambda text: self.width() - self._chrome(text), changed=self._sync_hint)

    def _whole(self, text: str) -> bool:
        return text == i18n.tr('搜索原文、译文或段号')

    def _chrome(self, text: str) -> int:
        """提示以外占掉的宽度：32 是前面的放大镜；末尾是两边的空隙，写整句时还有键帽。"""
        return 32 + 16 + (self.hint.sizeHint().width() + 8 if self._whole(text) else 0)

    def _sync_hint(self, *args) -> None:
        """窄到只能写短句时，键帽先让位。"""
        super()._sync_hint(*args)
        if not self._whole(self.placeholderText()):
            self.hint.hide()
            self.setTextMargins(0, 0, 0, 0)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        # 始终按完整提示算，不看眼下写的是哪一句，宽度才不会来回跳。
        whole = self._prompt.choices[0]
        width = self.fontMetrics().horizontalAdvance(whole) + self._chrome(whole)
        return QSize(max(SEARCH_WIDTH, width), self.height())


def _filter_menu(bench) -> None:
    button, menu = text_menu_button("segmentFilter")
    group = QActionGroup(menu)
    bench.status_actions = {}
    for name in STATUSES:
        action = menu.addAction(status_label(name))
        action.setCheckable(True)
        action.setChecked(name == "全部")
        group.addAction(action)
        action.triggered.connect(lambda _checked=False, value=name: bench.set_status_filter(value))
        bench.status_actions[name] = action
    menu.addSeparator()
    # 勾选多个时取交集（"含项目术语"且"原文质量问题"……）。
    bench.filter_actions = {}
    for key, label in (("edited", '只看人工修改'), ("issues", '只看必须处理'),
                       ("terms", '含项目术语'), ("tm", '使用了翻译记忆'),
                       ("source_quality", '原文质量问题'), ("term_issues", '术语问题'),
                       ("notes", '有批注')):
        action = menu.addAction(i18n.tr(label))
        action.setCheckable(True)
        action.toggled.connect(bench._filters_changed)
        bench.filter_actions[key] = action
    menu.addSeparator()
    bench.clear_filters_action = menu.addAction(i18n.tr('清除全部筛选'))
    bench.clear_filters_action.triggered.connect(bench.clear_filters)
    bench.filter_button, bench.filter_menu = button, menu
    bench.only_edited_box = bench.filter_actions["edited"]
    bench.only_issues_box = bench.filter_actions["issues"]
    sync_filter(bench, "全部")


def sync_filter(bench, status: str) -> None:
    """按钮上写明现在看的是哪些段落；筛过的列表整颗按钮换成强调色。"""
    checked = sum(action.isChecked() for action in bench.filter_actions.values())
    text = i18n.tr('筛选 · {v0}', v0=checked + (status != "全部")) if checked \
        else status_label(status)
    active = bool(checked) or status != "全部"
    button = bench.filter_button
    button.setText(text)
    button.setAccessibleName(text)
    button.setProperty("active", "true" if active else "false")
    bench.clear_filters_action.setEnabled(active)
    style_module.repolish(button)


def _drafts_banner(bench) -> QWidget:
    """未提交的修改必须看得见："切换段落 / 筛选 / 任务都不丢稿"的承诺在这里兑现。"""
    banner = QWidget()
    banner.setObjectName("draftsBanner")
    banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    row = QHBoxLayout(banner)
    row.setContentsMargins(MARGIN, theme_module.SPACE["xs"], MARGIN, theme_module.SPACE["xs"])
    bench.drafts_label = QLabel("")
    bench.save_all_drafts_button = QPushButton(i18n.tr('全部保存'))
    bench.save_all_drafts_button.clicked.connect(bench._save_all_drafts)
    bench.discard_all_drafts_button = QPushButton(i18n.tr('全部丢弃'))
    style_module.set_button(bench.discard_all_drafts_button, "plain")
    bench.discard_all_drafts_button.clicked.connect(bench._discard_all_drafts)
    row.addWidget(bench.drafts_label, 1)
    row.addWidget(bench.discard_all_drafts_button)
    row.addWidget(bench.save_all_drafts_button)
    banner.setVisible(False)
    return banner


class _Toolbar(QWidget):
    """Keep search usable when a sidebar takes space from the bilingual grid."""

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        row = self.layout()
        # Reserve the full search prompt, filter, More, spacing and margins.
        tools = self.actions_with_labels
        remaining = (self.width() - SEARCH_WIDTH - self.filter.sizeHint().width()
                     - MARGIN - theme_module.SPACE["lg"] - 3 * row.spacing()
                     - 5 * theme_module.CONTROL["sm"] - 4 * theme_module.SPACE["xs"])
        for button in tools:
            extra = button.fontMetrics().horizontalAdvance(button.text()) + 16
            show = remaining >= extra
            if show:
                remaining -= extra
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon if show
                                      else Qt.ToolButtonStyle.ToolButtonIconOnly)


def build(bench) -> QWidget:
    """建好工具栏，把控件挂到 ``bench`` 上，返回这一行。"""
    bar = _Toolbar()
    bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    bar.setObjectName("workbenchToolbar")
    bar.setFixedHeight(HEIGHT)
    row = QHBoxLayout(bar)
    row.setContentsMargins(MARGIN, 0, theme_module.SPACE["lg"], 0)
    row.setSpacing(theme_module.SPACE["sm"])

    bench.search_edit = _Search(bar)
    bench.search_edit.textChanged.connect(bench._filters_changed)
    row.addWidget(bench.search_edit)
    _filter_menu(bench)
    row.addWidget(bench.filter_button)
    row.addStretch(1)

    tr, key = i18n.tr, components.KeyHint.html
    bench.find_replace_button = icon_button("swap", tr('查找替换…'))
    bench.find_replace_button.clicked.connect(bench._request_find_replace)
    # 语料检索（#149）：绑定与提示同源 platform_ui，左栏展开。
    bench.concordance_button = icon_button(
        "book-open", tr('语料检索'),
        tr('在项目 TM 与任务中检索双语语料（{v0}）', v0=key("concordance")))
    bench.concordance_button.clicked.connect(
        lambda checked: bench.set_concordance_open(checked))
    # 术语、文档结构和 PDF 原页在左侧同一个位置展开；原页的入口在检查器的「···」里。
    bench.terms_button = icon_button("tag", tr('术语'), tr('在左侧展开本任务的术语表'))
    bench.terms_button.clicked.connect(lambda checked: bench.set_terms_open(checked))
    # #765: the segment panel has 段落结构, so this one says 文档结构.
    bench.outline_button = icon_button(
        "list", tr('文档结构'), tr('在左侧展开文档结构（{v0}）', v0=key("outline")))
    bench.outline_button.clicked.connect(lambda checked: bench.set_outline_open(checked))
    for button in (bench.concordance_button, bench.terms_button, bench.outline_button):
        button.setCheckable(True)
    bench.terms_button.setVisible(False)
    bench.outline_button.setVisible(False)

    bench.toolbar_more_button, menu = menu_button("more", tr('更多'))
    # 翻译范围：译前按页/章/节批量排除（issue #28）。
    bench.scope_action = QAction(icons.icon("eye-off", 16, "text-secondary"),
                                 tr('翻译范围…'), menu)
    bench.scope_action.setToolTip(
        tr('按页、章或节排除不需要翻译的内容：排除不产生模型调用，原文保留、随时可恢复'))
    bench.scope_action.triggered.connect(bench.scopeRequested.emit)
    menu.setToolTipsVisible(True)
    menu.addAction(bench.scope_action)
    bench.toolbar_more_button.setVisible(False)

    tools = QHBoxLayout()
    row.addLayout(tools)
    tools.setSpacing(theme_module.SPACE["xs"])
    for button in (bench.find_replace_button, bench.concordance_button, bench.terms_button,
                   bench.outline_button, bench.toolbar_more_button):
        tools.addWidget(button)
    bar.filter = bench.filter_button
    bar.actions_with_labels = (bench.terms_button, bench.outline_button,
                               bench.concordance_button, bench.find_replace_button)
    bench.toolbar_bar = bar
    bench.drafts_banner = _drafts_banner(bench)
    return bar
