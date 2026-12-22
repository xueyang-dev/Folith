"""窗口左侧的侧栏：品牌、任务库 / 项目、按状态看任务、底部一行常驻入口。

任务库和项目页共用它（窗口把它放在页面栈左边）。这里只画和发信号，数量由
:class:`folith.qt.library_view.HomeView` 给。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QToolButton, QToolTip, QVBoxLayout, QWidget)

from . import branding, components, i18n, icons, library_text, motion
from . import style as style_module
from . import theme as theme_module
from .library_controls import LeadLabel
from .privacy_widgets import PrivacyBadge, PrivacyShield


def mix(a: QColor, b: QColor, share: float) -> QColor:
    """两种颜色之间的一点（含透明度）。"""
    share = max(0.0, min(1.0, share))
    return QColor.fromRgbF(*(a_part + (b_part - a_part) * share for a_part, b_part in zip(
        (a.redF(), a.greenF(), a.blueF(), a.alphaF()),
        (b.redF(), b.greenF(), b.blueF(), b.alphaF()))))


class NavItem(QPushButton):
    """侧栏的一行：图标、名称、右端数量。选中是实心主色，悬停是一层淡灰。

    自己画：名称按剩余宽度省略，数量永远完整；选中与悬停走 :mod:`folith.qt.motion`。
    """

    HEIGHT = 32
    PAD = 9
    ICON = 17
    GAP = 9

    def __init__(self, label: str, icon_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("navItem")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.HEIGHT)
        self._label = label
        self._icon_name = icon_name
        self._count = 0
        self._hover = 0.0
        self._on = 0.0
        self._motion = motion.Motion(self)
        self.badge: components.CountBadge | None = None
        self.setText(label.replace("&", "&&"))
        self.setAccessibleName(label)
        self.toggled.connect(self._sync_on)

    def count(self) -> int:
        return self._count

    def set_count(self, count: int) -> None:
        """右端的数量；0 不显示。"""
        if count != self._count:
            self._count = int(count)
            self.setAccessibleName(f"{self._label} · {self._count:,}" if self._count else self._label)
            self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(self.PAD * 2 + self.ICON + self.GAP + 60, self.HEIGHT)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return self.sizeHint()

    def event(self, event) -> bool:
        """名称被省略时，悬停给出全名（有自己的说明的行仍用说明）。"""
        if event.type() == QEvent.Type.ToolTip and not self.toolTip():
            if self.fontMetrics().horizontalAdvance(self._label) > self._label_room():
                QToolTip.showText(event.globalPos(), self._label, self)
            return True
        return super().event(event)

    def _label_room(self) -> int:
        return self.width() - self.PAD * 2 - self.ICON - self.GAP - self._trailing_width()

    def _set_hover(self, value: float) -> None:
        self._hover = value
        self.update()

    def _set_on(self, value: float) -> None:
        self._on = value
        self.update()

    def _sync_on(self, checked: bool) -> None:
        self._motion.animate("on", self._on, 1.0 if checked else 0.0, self._set_on, kind="select")

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._motion.animate("hover", self._hover, 1.0, self._set_hover, kind="local")
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._motion.animate("hover", self._hover, 0.0, self._set_hover, kind="local")
        super().leaveEvent(event)

    def _font(self, weight=QFont.Weight.Normal) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(theme_module.FONT_SIZES["body"])
        font.setWeight(weight)
        return font

    def label_font(self) -> QFont:
        return self._font(QFont.Weight.Medium if self.isChecked() else QFont.Weight.Normal)

    def _trailing_width(self) -> int:
        if self.badge is not None and self.badge.isVisibleTo(self):
            return self.badge.width() + self.GAP
        if not self._count:
            return 0
        from PySide6.QtGui import QFontMetrics

        return QFontMetrics(self._count_font()).horizontalAdvance(f"{self._count:,}") + self.GAP

    def _count_font(self) -> QFont:
        font = self._font()
        font.setPixelSize(theme_module.FONT_SIZES["label"])
        return font

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        colour = theme_module.qcolor
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        radius = theme_module.RADIUS["sm"]
        painter.setPen(Qt.PenStyle.NoPen)
        wash = colour(tokens["library-hover"])
        wash.setAlphaF(wash.alphaF() * (max(self._hover, 1.0 if self.isDown() else 0.0)) * (1 - self._on))
        painter.setBrush(wash)
        painter.drawRoundedRect(rect, radius, radius)
        fill = colour(tokens["accent-fill"])
        fill.setAlphaF(fill.alphaF() * self._on)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)
        ink = mix(colour(tokens["library-ink"]), colour(tokens["text-on-accent"]), self._on)

        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft

        def mirrored(x: int, width: int) -> int:
            return self.width() - x - width if rtl else x

        middle = self.height() // 2
        icons.icon(self._icon_name, self.ICON, ink).paint(painter, QRect(
            mirrored(self.PAD, self.ICON), middle - self.ICON // 2 - 1, self.ICON, self.ICON))
        start = self.PAD + self.ICON + self.GAP
        room = self._label_room()
        font = self.label_font()
        painter.setFont(font)
        painter.setPen(ink)
        text = painter.fontMetrics().elidedText(self._label, Qt.TextElideMode.ElideRight, room)
        side = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        painter.drawText(QRect(mirrored(start, room), 0, room, self.height()),
                         int(side | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter), text)
        if self._count and self.badge is None:
            painter.setFont(self._count_font())
            soft = colour(tokens["text-on-accent"])
            soft.setAlphaF(soft.alphaF() * 0.88)
            painter.setPen(mix(colour(tokens["library-ink-3"]), soft, self._on))
            width = self._trailing_width()
            end = Qt.AlignmentFlag.AlignLeft if rtl else Qt.AlignmentFlag.AlignRight
            painter.drawText(QRect(mirrored(self.width() - self.PAD - width, width), 0, width, self.height()),
                             int(end | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter),
                             f"{self._count:,}")
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(mix(colour(tokens["accent"]), colour(tokens["text-on-accent"]), self._on), 2))
            inset = 1 + 1.5 * self._on
            painter.drawRoundedRect(rect.adjusted(inset, inset, -inset, -inset), radius - 1, radius - 1)
        painter.end()


class EngineStatus(QFrame):
    """左下角的模型状态：没配置时是「配置翻译模型」，配好了是当前连接的名字。"""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("engineCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(28)
        row = QHBoxLayout(self)
        row.setContentsMargins(NavItem.PAD - 1, 0, theme_module.SPACE["xs"], 0)
        row.setSpacing(theme_module.SPACE["sm"])
        self.dot = QLabel()
        self.dot.setObjectName("engineDot")
        self.dot.setFixedSize(8, 8)
        self.dot.setProperty("state", "warn")
        self.label = LeadLabel()
        self.label.setObjectName("engineState")
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.label, 1, Qt.AlignmentFlag.AlignVCenter)

    def show_state(self, text: str, state: str, tooltip: str = "") -> None:
        self.label.setText(text)
        # 标签自己的提示会盖住整块的提示：两处写同一句。
        self.label.setToolTip(tooltip or text)
        self.setToolTip(tooltip or text)
        self.setAccessibleName(text)
        self.setAccessibleDescription(tooltip)
        if self.dot.property("state") != state:
            # ⚠️ 属性名是 **state** 不是 tone：`QLabel[tone="…"]` 是 chip 的全局选择器。
            self.dot.setProperty("state", state)
            style_module.repolish(self.dot)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


def tool_button(icon_name: str, label: str) -> QToolButton:
    """侧栏底部和页头的图标按钮：28px 见方，静止时没有底。"""
    button = QToolButton()
    button.setObjectName("libraryTool")
    button.setText(label)
    button.setToolTip(label)
    button.setAccessibleName(label)
    button.setIcon(icons.icon(icon_name, 17, "library-ink-2"))
    button.setIconSize(QSize(17, 17))
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class LibrarySidebar(QWidget):
    """侧栏整体。宽度固定，长语言的文字在行内省略，不把侧栏撑宽。"""

    WIDTH = 204
    MARK_HEIGHT = 26
    PAD = 10

    tasksRequested = Signal()
    projectsRequested = Signal()
    #: 点了「状态」组里的一项（:data:`folith.qt.library_text.GROUPS`）。
    groupRequested = Signal(str)
    engineClicked = Signal()
    settingsRequested = Signal()
    privacyToggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(self.WIDTH)
        self._page = "tasks"
        self._group = ""
        self._brand_key: tuple = ()
        space = theme_module.SPACE

        column = QVBoxLayout(self)
        column.setSpacing(0)
        self._column = column
        self.set_top_inset(0)

        # ---- 品牌：标准图标 + 名称 ----
        brand = QHBoxLayout()
        column.addLayout(brand)
        brand.setContentsMargins(NavItem.PAD - 2, 0, NavItem.PAD, 0)
        brand.setSpacing(space["sm"] + 2)
        self.brand_mark = QLabel()
        self.brand_name = QLabel()
        self.brand_name.setObjectName("brandName")
        self.brand_local = LeadLabel()
        self.brand_local.setObjectName("brandLocal")
        brand.addWidget(self.brand_mark, 0, Qt.AlignmentFlag.AlignVCenter)
        brand.addWidget(self.brand_name, 0, Qt.AlignmentFlag.AlignVCenter)
        brand.addWidget(self.brand_local, 1, Qt.AlignmentFlag.AlignVCenter)
        column.addSpacing(space["xl"])

        # ---- 任务库 / 项目 ----
        self.tasks_button = NavItem(i18n.tr('任务库'), "library")
        self.projects_button = NavItem(i18n.tr('项目'), "folder")
        self.projects_button.setToolTip(
            i18n.tr('项目：术语库、翻译记忆和待确认的候选术语都在项目里'))
        self.pending_badge = components.CountBadge("", "warn", self.projects_button)
        self.pending_badge.setVisible(False)
        self.projects_button.badge = self.pending_badge
        self.projects_button.installEventFilter(self)
        for button in (self.tasks_button, self.projects_button):
            column.addWidget(button)

        # ---- 状态 ----
        column.addSpacing(space["xl"])
        self.group_title = QLabel(i18n.tr('状态'))
        self.group_title.setObjectName("navSection")
        self.group_title.setIndent(NavItem.PAD)
        column.addWidget(self.group_title)
        column.addSpacing(space["xs"] + 2)
        icon_names = {"active": "clock", "ready": "upload",
                      "delivered": "check-circle", "errored": "alert-circle"}
        self.group_buttons: dict[str, NavItem] = {}
        for key in library_text.GROUPS:
            button = NavItem(library_text.group_label(key), icon_names[key])
            button.clicked.connect(lambda _checked=False, name=key: self._pick_group(name))
            self.group_buttons[key] = button
            column.addWidget(button)
        self.tasks_button.clicked.connect(self._pick_tasks)
        self.projects_button.clicked.connect(self._pick_projects)
        column.addStretch(1)

        # ---- 底部 ----
        footer_box = QFrame()
        footer_box.setObjectName("sidebarFooterGG")
        self.footer_layout = QVBoxLayout(footer_box)
        self.footer_layout.setContentsMargins(0, 0, 0, 0)
        self.footer_layout.setSpacing(space["sm"])
        self.privacy_badge = PrivacyBadge()
        self.privacy_badge.setVisible(False)
        self.footer_layout.addWidget(self.privacy_badge)
        footer = QHBoxLayout()
        self.footer_layout.addLayout(footer)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(space["xxs"])
        self.engine = EngineStatus()
        self.engine.clicked.connect(self.engineClicked)
        self.privacy_control = PrivacyShield()
        self.privacy_control.toggled_mode.connect(self.privacyToggled)
        self.privacy_badge.clicked.connect(
            lambda: self.privacy_control.open_panel(self.privacy_badge))
        self.settings_button = tool_button("sliders", i18n.tr('设置…'))
        self.settings_button.clicked.connect(self.settingsRequested)
        footer.addWidget(self.engine, 1)
        footer.addWidget(self.privacy_control, 0, Qt.AlignmentFlag.AlignVCenter)
        footer.addWidget(self.settings_button, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addWidget(footer_box)

        self.refresh_brand()
        self._sync_position()

    # ---- 顶部让出系统标题栏 ----
    def set_top_inset(self, inset: int) -> None:
        """macOS 的内容伸到窗口顶部：红绿灯在侧栏上方，品牌排在它下面。"""
        self._column.setContentsMargins(self.PAD, int(inset) + theme_module.SPACE["lg"] - 2,
                                        self.PAD, theme_module.SPACE["md"])

    # ---- 品牌 ----
    def refresh_brand(self) -> None:
        theme = style_module.current_theme()
        ratio = max(1.0, self.devicePixelRatioF())
        # 换主题色（不换主题）也要重画标记：键里带上主题色与屏幕像素比。
        key = (theme, theme_module.accent(), ratio, i18n.language())
        if key == self._brand_key:
            return
        self._brand_key = key
        self.brand_mark.setPixmap(branding.mark_pixmap(
            self.MARK_HEIGHT, branding.mark_variant(theme, theme_module.accent()), ratio))
        name, _dot, local = branding.wordmark(i18n.language())[0].partition(" · ")
        self.brand_name.setText(name)
        self.brand_local.setText(local)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self.refresh_brand()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            # 样式表先换、当前主题名后改（window.apply_theme_preference）：下一轮再取。
            QTimer.singleShot(0, self, self.refresh_brand)

    # ---- 当前位置 ----
    def _pick_tasks(self) -> None:
        self.set_position("tasks", "")
        self.groupRequested.emit("")
        self.tasksRequested.emit()

    def _pick_projects(self) -> None:
        self._sync_position()       # 项目页可能因为没保存的改动而打不开：以窗口的结果为准
        self.projectsRequested.emit()

    def _pick_group(self, key: str) -> None:
        self.set_position("tasks", key)
        self.groupRequested.emit(key)
        self.tasksRequested.emit()

    def set_position(self, page: str, group: str | None = None) -> None:
        self._page = page
        if group is not None:
            self._group = group
        self._sync_position()

    def _sync_position(self) -> None:
        on_tasks = self._page == "tasks"
        self.tasks_button.setChecked(on_tasks and self._group not in self.group_buttons)
        self.projects_button.setChecked(self._page == "projects")
        for key, button in self.group_buttons.items():
            button.setChecked(on_tasks and key == self._group)

    def set_counts(self, total: int, groups: dict[str, int]) -> None:
        self.tasks_button.set_count(total)
        for key, button in self.group_buttons.items():
            button.set_count(groups.get(key, 0))

    # ---- 待确认术语的角标 ----
    def set_pending(self, count: int) -> None:
        self.pending_badge.setText(str(count) if count < 1000 else "999+")
        self.pending_badge.setVisible(count > 0)
        self.projects_button.setToolTip(
            i18n.tr('项目：术语库、翻译记忆和待确认的候选术语都在项目里')
            + (" · " + i18n.tr('{v0} 条待确认', v0=count) if count else ""))
        self._place_badge()

    def _place_badge(self) -> None:
        """角标放在行尾：LTR 靠右，RTL 靠左，跟着文字方向走。"""
        button, badge = self.projects_button, self.pending_badge
        badge.adjustSize()
        x = NavItem.PAD if button.layoutDirection() == Qt.LayoutDirection.RightToLeft \
            else button.width() - badge.width() - NavItem.PAD
        badge.move(x, (button.height() - badge.height()) // 2)
        button.update()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if watched is getattr(self, "projects_button", None) and event.type() in (
                QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutDirectionChange):
            self._place_badge()
        return super().eventFilter(watched, event)
