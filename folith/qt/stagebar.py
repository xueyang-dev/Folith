"""阶段步骤条：准备 → 翻译 → 审校 → 交付，加上旁路入口「更多」。

它取代了工作台原来的十个页签。主线四步各自带一句状态（"22 段未完成"），读一眼就知道
卡在哪；次要页面（原页、检查与修复、运行记录，以及学术模式的报告/案例/合规）收进
"更多"。步骤按钮是自绘的：QSS 无法在同一个按钮里画"圆形序号 + 标签 + 弱化提示"。

只发信号，不碰任何业务状态：选哪一页由 `WorkbenchView` 决定。
"""
from __future__ import annotations

from typing import NamedTuple

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QFrame, QHBoxLayout, QMenu, QPushButton, QSizePolicy, QWidget,
)

from . import components
from . import i18n
from . import icons
from . import stage as stage_model
from . import style as style_module
from . import theme as theme_module
from .layout_direction import set_layout_direction

#: 步骤 id → 页面 id（页面 id 与 `WorkbenchView` 的页面表一致）。
STEP_PAGES = {stage_model.PREPARE: "translate", stage_model.TRANSLATE: "translate",
              stage_model.REVIEW: "review", stage_model.DELIVER: "deliver"}


class StepGeometry(NamedTuple):
    """一个步骤里各部分的位置（控件坐标，已按书写方向镜像）。"""

    highlight: QRectF
    marker: QRectF | None
    label: QRectF
    hint: QRectF | None


class StepButton(QAbstractButton):
    """一个步骤：✓ / ! + 标签；卡住或跳过的一步后面带一句弱化的提示。

    当前所在的一步是灰底黑字（位置，不是状态，所以不用强调色）；已完成的前面一个对勾，
    卡住的前面一个警示色叹号，还没轮到的只有浅色文字。
    """

    artifactRequested = Signal(str)

    HEIGHT = 30
    MARKER = 13
    RADIUS = 8
    #: 放得下时四步一样宽，切换步骤时文字不会左右挪。
    WIDTH = 78
    #: Horizontal padding on each side of the label. Never shrink this to gain
    #: width: 980 px is handled by compact non-active steps instead.
    PAD = 13
    #: 窄窗里标签可以省略到的最小宽度（左侧内边距 + 一个省略号 + 右侧内边距）。
    #: 四步都按这个下限参与最小宽度计算：980 逻辑 px 的窗口要把工具栏
    #: 一起收窄，步骤标签先省略、完整文字留在提示与无障碍名称里，而不是让整页
    #: 拒绝缩到目标宽度。
    MIN_LABEL = 28
    #: 只写一个序号时两边的留白。
    TIGHT_PAD = theme_module.SPACE["sm"]

    def __init__(self, step_id: str, number: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.step_id = step_id
        self.number = number
        self._compact = False
        self._tight = False
        self._quiet = False
        self._label = ""
        self._hint = ""
        self._role = ""
        self._role_status = ""
        self._role_active = False
        self._artifact = ""
        self._state = stage_model.TODO
        self._active = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # ``Minimum`` treats sizeHint as a floor, which would keep every stage
        # hint in the toolbar and block window narrowing. ``Preferred`` may
        # shrink to minimumSizeHint, where paintEvent omits the nonessential
        # hint but retains the stage label and accessible description.
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.HEIGHT)

    # ---- 数据 ---------------------------------------------------------------
    def set_step(self, label: str, state: str, hint: str, *,
                 full_label: str | None = None,
                 role: str = "", role_status: str = "",
                 artifact: str = "", role_active: bool = False) -> None:
        full_label = full_label or label
        if (label, state, hint, full_label) == (self._label, self._state,
                                                self._hint, getattr(self, "_full_label", label)) \
                and (role, role_status, artifact, role_active) == (
                    self._role, self._role_status, self._artifact, self._role_active):
            return
        self._label, self._state, self._hint = label, state, hint
        self._full_label = full_label
        self._role, self._role_status = role, role_status
        self._artifact, self._role_active = artifact, bool(role_active)
        # 「准备」一旦完成就不再是一个可去的地方：设置已写进任务，翻译页就是它的延续。
        inert = (state == stage_model.LOCKED
                 or (self.step_id == stage_model.PREPARE and state == stage_model.DONE))
        self.setEnabled(not inert)
        self.setCursor(Qt.CursorShape.ArrowCursor if inert
                       else Qt.CursorShape.PointingHandCursor)
        tip = (f"{full_label} · {i18n.tr('译前设置已保存到本任务')}"
               if self.step_id == stage_model.PREPARE and state == stage_model.DONE
               else f"{full_label} {hint}".strip())
        role_line = role + (f" · {role_status}" if role_status else "") if role else ""
        if role_line or artifact:
            extra = [tip] if tip else []
            if role_line:
                extra.append(role_line)
            if artifact:
                extra.append(artifact)
            tip = "\n".join(extra)
        self.setToolTip(tip)
        # W-84: the self-drawn stage bar is invisible to UIA except through the
        # accessible name; it must carry the complete step name (the compact
        # label may be a number only).  The status hint stays appended — the
        # existing contract test and screen readers both rely on it.
        self.setAccessibleName(f"{full_label} {hint}".strip())
        self.setAccessibleDescription("\n".join(
            line for line in (hint, role_line, artifact) if line))
        self.updateGeometry()
        self.update()

    def set_compact(self, compact: bool) -> None:
        """Narrow window: non-active steps show only their number + state marker."""
        if compact != self._compact:
            self._compact = compact
            self.updateGeometry()
            self.update()

    def set_tight(self, tight: bool) -> None:
        """顶栏放不下时少占一点地方：报的宽度里去掉提示，非当前步只按序号算。"""
        if tight != self._tight:
            self._tight = tight
            self.updateGeometry()

    def set_quiet(self, quiet: bool) -> None:
        """不给状态提示留位置（提示仍在悬停提示和读屏名称里）。"""
        if quiet != self._quiet:
            self._quiet = quiet
            self.updateGeometry()

    def hint_width(self) -> int:
        """状态提示要多占多宽；没有提示时是 0。"""
        return (self._size_hint(show_hint=self._shows_hint()).width()
                - self._size_hint(show_hint=False).width())

    def _pad(self) -> int:
        return self.TIGHT_PAD if self._tight and not self._active else self.PAD

    def full_width(self) -> int:
        """写全步骤名要多宽；不受当前是否收紧影响。"""
        width = self._size_hint(show_hint=False).width()
        return max(self.WIDTH, width + 2 * (self.PAD - self._pad()))

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self.updateGeometry()
            self.update()

    def state(self) -> str:
        return self._state

    def hint(self) -> str:
        return self._hint

    def role(self) -> str:
        return self._role

    def role_status(self) -> str:
        return self._role_status

    def role_active(self) -> bool:
        return self._role_active

    def artifact(self) -> str:
        return self._artifact

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if self._artifact:
            self.artifactRequested.emit(self._artifact)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def is_active(self) -> bool:
        return self._active

    def visible_label(self) -> str:
        """What paintEvent shows: the label, or the step number when compacted."""
        if self._compact and not self._active:
            return str(self.number)
        label_font, _hint_font = self._fonts()
        cursor = float(self._pad())
        if self._has_marker():
            cursor += self.MARKER + 5
        limit = max(0, int(self.width() - cursor - self._pad()))
        if limit <= 0:
            return ""
        text = QFontMetrics(label_font).elidedText(
            self._label, Qt.TextElideMode.ElideRight, limit)
        # Non-active steps fall back to their number rather than a fragment such
        # as "Re…"; the full name stays in the tooltip/accessible name.
        return text if self._active or text == self._label else str(self.number)

    # ---- 尺寸 ---------------------------------------------------------------
    def _fonts(self) -> tuple[QFont, QFont]:
        label = QFont(self.font())
        label.setPixelSize(theme_module.FONT_SIZES["body"])
        label.setWeight(QFont.Weight.DemiBold if self._active else QFont.Weight.Medium)
        hint = QFont(self.font())
        hint.setPixelSize(theme_module.FONT_SIZES["caption"])
        return label, hint

    def _shows_hint(self) -> bool:
        """提示只在这一步卡住或被跳过时出现；进行中的一步由顶栏右边的状态文字说。"""
        # 跳过的一步总是带着"未启用"：否则它和还没轮到的一步长得一样。
        return bool(self._hint) and self._state in (
            stage_model.ATTENTION, stage_model.SKIPPED)

    def _has_marker(self) -> bool:
        return self._state in (stage_model.DONE, stage_model.ATTENTION)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        if self._tight:
            return (self._size_hint(show_hint=False) if self._active
                    else self.minimumSizeHint())
        if self._quiet:
            return self._size_hint(show_hint=False)
        # When the widget has already been squeezed narrower than the with-hint
        # preferred width, report the without-hint width so the layout stops
        # reserving room for a hint that will not be drawn (no trailing gutter).
        if self._shows_hint() and self.width() > 0 and not self.hint_visible_at(self.width()):
            return self._size_hint(show_hint=False)
        return self._size_hint(show_hint=self._shows_hint())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        # The hint is useful context, not an input that has to remain at every
        # window width. Keeping it in the minimum width made the unified toolbar
        # (and therefore the workbench) refuse to shrink below a normal desktop
        # width. The label may elide too: paintEvent keeps it inside the capsule
        # and the full text stays in the tooltip and accessible name, so a
        # 980-logical-px window can still show all four steps.
        if self._active:
            label_min = max(self.MIN_LABEL,
                            QFontMetrics(self._fonts()[0]).horizontalAdvance(self._label) + 8)
        else:
            label_min = 18 if self._compact else self.MIN_LABEL
        width = self._pad() + label_min + self._pad()
        if self._has_marker():
            width += self.MARKER + 5
        return QSize(width, self.HEIGHT)

    def _size_hint(self, *, show_hint: bool) -> QSize:
        label_font, hint_font = self._fonts()
        label_width = max(self.MIN_LABEL,
                          QFontMetrics(label_font).horizontalAdvance(self._label) + 8)
        width = self._pad() + label_width + self._pad()
        if self._has_marker():
            width += self.MARKER + 5
        if show_hint:
            width += 6 + QFontMetrics(hint_font).horizontalAdvance(self._hint)
        return QSize(max(width, self.WIDTH), self.HEIGHT)

    def hint_visible_at(self, width: int) -> bool:
        """这段宽度下是否会给状态提示留位置（尺寸与绘制共用这一个判断）。

        这是 B-134 的根因修复点：以前 ``paintEvent`` 用
        ``self.width() >= self.sizeHint().width()`` 现算，而 ``sizeHint()`` 本身
        又把 hint 宽度算了进去——二者互相依赖，宽度只需比含 hint 的 preferred
        小几像素，绘制就彻底丢掉 hint，但控件仍占着接近含 hint 的宽度，右侧于是
        空出一大截高亮胶囊。

        现在尺寸与绘制用**同一个**判定：提示只在「放得下带提示的完整标签」时才
        画（即分配宽度 ≥ 含提示的 sizeHint）。``_fit_width`` 据此在 same
        reason 上把控件收紧到无提示宽度，``paintEvent`` 也据此决定画不画，
        因此不会出现「不画却占着宽」的空底。判定是纯函数，便于单测。
        """
        if not self._shows_hint():
            return False
        return int(width) >= self._size_hint(show_hint=True).width()

    def _fit_width(self) -> int:
        """当前分配宽度下「应该占」的宽度：放不下提示就收紧到无提示宽度。

        ``QHBoxLayout`` 按 ``sizeHint`` 分配空间。含提示的 ``sizeHint`` 比实际
        可用宽度大时，布局可能给一个介于两者之间的宽度；此时若仍画无提示的胶囊，
        就要让 ``sizeHint`` 跟着变成无提示宽度，否则布局会继续按「含提示」的
        宽度预留空间，右侧留白。
        """
        width = self.width()
        if self._shows_hint() and not self.hint_visible_at(width):
            return self._size_hint(show_hint=False).width()
        return width

    # ---- 绘制 ---------------------------------------------------------------
    def content_geometry(self) -> StepGeometry:
        """标记、标签、提示各画在哪，以及包住它们的高亮范围（绘制只用这一份）。

        高亮从控件起始边开始，到最后一段文字之后再留一个 ``PAD``（至少 ``WIDTH`` 宽）：
        两侧留白相等，标记也在里面。提示放不下时高亮跟着收到标签末尾，不留空底（B-134）。
        """
        label_font, hint_font = self._fonts()
        width, height = float(self.width()), float(self.height())
        end = float(self._pad())
        marker = hint = None
        if self._has_marker():
            marker = QRectF(end, (height - self.MARKER) / 2, self.MARKER, self.MARKER)
            end += self.MARKER + 5
        limit = max(0.0, width - end - self._pad())
        advance = QFontMetrics(label_font).horizontalAdvance(self.visible_label())
        # 文字框比字宽多 2px，免得最后一笔被裁；留白按字宽算。
        label = QRectF(end, 0, min(limit, advance + 2), height)
        end += min(limit, advance)
        if self.hint_visible_at(self.width()):
            hint_advance = QFontMetrics(hint_font).horizontalAdvance(self._hint)
            hint = QRectF(label.right() + 6, 0, hint_advance + 2, height)
            end = hint.left() + hint_advance
        content = end + self._pad()
        highlight = QRectF(0, 0, min(width, max(content, self.WIDTH)), height)
        # 短标签的一步有富余宽度：内容居中，两侧留白仍然相等。
        shift = max(0.0, (highlight.width() - content) / 2)
        parts = (highlight, *(None if part is None else part.translated(shift, 0)
                              for part in (marker, label, hint)))
        if self.isRightToLeft():
            # 阿拉伯语里整条步骤条是镜像的：自绘内容也要跟着镜像。
            parts = tuple(None if part is None else QRectF(
                width - part.right(), part.y(), part.width(), part.height()) for part in parts)
        return StepGeometry(*parts)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        hovered = self.underMouse() and self.isEnabled()

        state = self._state
        label_font, hint_font = self._fonts()
        geometry = self.content_geometry()
        capsule, radius = geometry.highlight, self.RADIUS
        if self._active or hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme_module.qcolor(
                tokens["library-field" if self._active else "library-hover"]))
            painter.drawRoundedRect(capsule, radius, radius)

        if geometry.marker is not None:
            marker = geometry.marker
            if state == stage_model.DONE:
                pixmap = icons.pixmap("check", self.MARKER,
                                      theme_module.qcolor(tokens["library-ink-2"]),
                                      dpr=self.devicePixelRatioF())
                painter.drawPixmap(marker.topLeft(), pixmap)
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(theme_module.qcolor(tokens["warning"]))
                painter.drawEllipse(marker)
                painter.setPen(theme_module.qcolor(tokens["text-on-status"]))
                bang = QFont(self.font())
                bang.setPixelSize(theme_module.FONT_SIZES["micro"])
                bang.setWeight(QFont.Weight.Bold)
                painter.setFont(bang)
                painter.drawText(marker, int(Qt.AlignmentFlag.AlignCenter), "!")
        if state in (stage_model.LOCKED, stage_model.SKIPPED) and not self._active:
            label_color = tokens["library-ink-3"]
        elif self._active:
            label_color = tokens["library-ink"]
        elif state == stage_model.TODO:
            label_color = tokens["library-ink-3"]
        else:
            label_color = tokens["library-ink-2"]
        align = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        painter.setFont(label_font)
        painter.setPen(theme_module.qcolor(label_color))
        painter.drawText(geometry.label, align, self.visible_label())
        if geometry.hint is not None:
            painter.setFont(hint_font)
            hint_color = tokens["warning"] if state == stage_model.ATTENTION else tokens["text-secondary"]
            painter.setPen(theme_module.qcolor(hint_color))
            painter.drawText(geometry.hint, align, self._hint)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(theme_module.qcolor(tokens["focus-ring"]), 2))
            painter.drawRoundedRect(capsule.adjusted(1.5, 1, -1.5, -1), radius - 1, radius - 1)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)


class _Connector(QWidget):
    """步骤之间的细线（已完成的一段用成功色）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._done = False
        self.setFixedSize(20, StepButton.HEIGHT)

    def set_done(self, done: bool) -> None:
        if done != self._done:
            self._done = done
            self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        colour = tokens["success"] if self._done else tokens["border-strong"]
        painter.setPen(QPen(theme_module.qcolor(colour), 1.5))
        y = self.height() / 2
        painter.drawLine(QPointF(3, y), QPointF(self.width() - 3, y))


class StageBar(QWidget):
    """主线四步 + 旁路入口。"""

    #: 请求切到某一页（页面 id）。
    pageRequested = Signal(str)
    #: 双击步骤条上一步的角色产物：打开真实产物文件。
    artifactRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("stageBar")
        self._active_page = ""
        #: B-134：阶段模型给出的当前主线步（运行期可能领先于用户所在的页）。
        self._stage_current = ""
        self._stage_running = False
        self._more: list[tuple[str, str]] = []
        self._actions: list[tuple[str, str]] = []
        self._badge = 0
        self._tight = False
        self._side_visible = True
        self._role_steps: dict = {}
        self._active_roles: list = []

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        # 四步并排在顶栏正中，外面没有框。
        self.track = QFrame()
        self.track.setObjectName("stageTrack")
        track_row = QHBoxLayout(self.track)
        track_row.setContentsMargins(0, 0, 0, 0)
        track_row.setSpacing(theme_module.SPACE["xxs"])
        self.steps: dict[str, StepButton] = {}
        self._connectors: list[_Connector] = []
        for number, step_id in enumerate(stage_model.STEP_IDS, start=1):
            if number > 1:
                # 连接线保留为状态对象（"上一步是否完成"），胶囊版式里不再画出来。
                connector = _Connector()
                connector.setVisible(False)
                self._connectors.append(connector)
                track_row.addWidget(connector)
            button = StepButton(step_id, number)
            button.clicked.connect(
                lambda _checked=False, s=step_id: self.pageRequested.emit(STEP_PAGES[s]))
            button.artifactRequested.connect(self.artifactRequested.emit)
            self.steps[step_id] = button
            track_row.addWidget(button)
        # 旁路入口「更多」紧跟在四步右边。
        row.addStretch(1)
        row.addWidget(self.track)
        row.addSpacing(theme_module.SPACE["sm"])

        def utility(text: str) -> QPushButton:
            button = QPushButton(text)
            button.setObjectName("stageUtility")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(StepButton.HEIGHT + 4)
            return button

        # 术语、检查与修复、运行记录、任务详情都在「更多」里（设计审校 40 号第四节）：
        # 头部只留返回、文件名、步骤条和一个主按钮。
        self.more_button = utility(i18n.tr('更多'))
        self.more_button.setIcon(icons.icon("chevron-down", 16,
                                            "text-secondary"))
        self.more_button.setIconSize(QSize(16, 16))
        set_layout_direction(self.more_button, Qt.LayoutDirection.RightToLeft)
        self.more_menu = QMenu(self.more_button)
        self.more_button.setMenu(self.more_menu)
        components.enable_menu_enter(self.more_button)
        row.addWidget(self.more_button)
        row.addStretch(1)
        self.more_button.setVisible(False)

    # ---- 数据 ---------------------------------------------------------------
    def _sync_compact(self) -> None:
        """At narrow widths keep the current name; other steps show their number."""
        if not self.isVisible():
            return
        compact = self._tight or self.width() < 320
        for button in self.steps.values():
            active = button.is_active()
            button.set_compact(compact and not active)
            button.setMinimumWidth(0)
            if (compact and active) or not compact:
                button.setMinimumWidth(button._size_hint(show_hint=False).width())

    def full_width(self) -> int:
        """四步都写全名字要多宽；顶栏据此决定要不要收紧。"""
        width = (sum(button.full_width() for button in self.steps.values())
                 + self.track.layout().spacing() * (len(self.steps) - 1)
                 + theme_module.SPACE["sm"])
        return width if self.more_button.isHidden() else (
            width + self.more_button.sizeHint().width())

    def hint_width(self) -> int:
        return sum(button.hint_width() for button in self.steps.values())

    def set_quiet(self, quiet: bool) -> None:
        """顶栏放不下「必须处理 2」这类提示时，只留步骤名。"""
        for button in self.steps.values():
            button.set_quiet(quiet)

    def set_tight(self, tight: bool) -> None:
        """顶栏放不下四个名字时，非当前步只写序号。"""
        if tight == self._tight:
            return
        self._tight = tight
        for button in self.steps.values():
            button.set_tight(tight)
        self._sync_compact()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._sync_compact()

    def set_stages(self, view: dict) -> None:
        steps = {item["id"]: item for item in view.get("steps") or []}
        role_steps = view.get("role_steps") or {}
        self._role_steps = dict(role_steps) if isinstance(role_steps, dict) else {}
        self._active_roles = list(view.get("active_roles") or ())
        # B-134：记住阶段模型给出的当前步。运行期它与「当前页」可能不同（正在译后
        # 检查时用户仍停在翻译页），步骤条高亮要跟**阶段**走，见 ``_sync_active``。
        self._stage_current = str(view.get("current") or "")
        #: B-134：只有「这次运行正在进行」时，阶段当前步才压过用户所在的页
        #: （正在译后检查时用户仍停在翻译页）。跑完后浏览页面不抢高亮。
        self._stage_running = bool(view.get("running"))
        previous_done = False
        for index, step_id in enumerate(stage_model.STEP_IDS):
            item = steps.get(step_id)
            button = self.steps[step_id]
            if item is None:
                button.set_step(i18n.tr(stage_model.STEP_SHORT_LABELS[step_id]),
                                stage_model.LOCKED, "",
                                full_label=i18n.tr(stage_model.STEP_LABELS[step_id]))
            else:
                role = role_steps.get(step_id) or {}
                button.set_step(item.get("short_label") or item["label"],
                                item["state"], item.get("hint", ""),
                                full_label=item["label"],
                                role=str(role.get("role_label") or ""),
                                role_status=str(role.get("status_label") or ""),
                                artifact=str(role.get("artifact_path") or ""),
                                role_active=bool(role.get("active")))
            if index > 0:
                self._connectors[index - 1].set_done(previous_done)
            # 跳过的一步不挡路：后面那段连线照样算通。
            previous_done = button.state() in (stage_model.DONE, stage_model.SKIPPED)
        self._sync_active()
        self._sync_compact()

    def role_steps(self) -> dict:
        return {key: dict(value) for key, value in self._role_steps.items()
                if isinstance(value, dict)}

    def active_roles(self) -> list:
        return [dict(item) for item in self._active_roles if isinstance(item, dict)]

    def set_more_pages(self, pages: list[tuple[str, str]], *, badge: int = 0,
                       actions: list[tuple[str, str]] = ()) -> None:
        """"更多"菜单：上半是页面（页面 id, 标签，可勾选），分隔线下是打开面板的
        动作（检查与修复、运行记录、任务详情——不是页面，不勾选）。都没有时整个入口收起。"""
        # 每秒都会被调用（随任务状态刷新）：内容没变就不要动菜单，否则用户正打开着
        # "更多"时它会被清掉重建，菜单当场消失。
        if list(pages) == self._more and list(actions) == self._actions \
                and int(badge) == self._badge:
            return
        self._more = list(pages)
        self._actions = list(actions)
        self._badge = int(badge)
        self.more_menu.clear()
        for page_id, label in self._more:
            action = self.more_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(page_id == self._active_page)
            action.triggered.connect(
                lambda _checked=False, p=page_id: self.pageRequested.emit(p))
        if self._more and self._actions:
            self.more_menu.addSeparator()
        for page_id, label in self._actions:
            action = self.more_menu.addAction(label)
            action.triggered.connect(
                lambda _checked=False, p=page_id: self.pageRequested.emit(p))
        self.more_button.setVisible(self._side_visible and bool(self._more or self._actions))
        self._sync_active()

    def set_side_visible(self, visible: bool) -> None:
        """旁路入口「更多」显示或收起（另外受菜单里是否有内容约束）。"""
        self._side_visible = bool(visible)
        self.more_button.setVisible(self._side_visible and bool(self._more or self._actions))

    def more_page_ids(self) -> list[str]:
        return [page_id for page_id, _label in self._more]

    def set_active_page(self, page_id: str) -> None:
        self._active_page = page_id
        self._sync_active()

    def _sync_active(self) -> None:
        page = self._active_page
        # B-134：运行期高亮要跟**阶段**走，而不是只跟「用户当前所在的页」。正在
        # 译后检查 / 审校时阶段当前步是审校，即便用户还停在翻译页——否则会出现
        # 「底栏已译 100%、步骤条却还亮着翻译」的自相矛盾。只在当前页也属于主线
        # 步骤时这样做；用户主动切到术语 / 更多等旁路页时不抢它的高亮。
        if self._stage_running and page in STEP_PAGES.values():
            target = self._stage_current
            if target == stage_model.PREPARE:
                started = self.steps[stage_model.TRANSLATE].state() != stage_model.LOCKED
                target = stage_model.TRANSLATE if started else stage_model.PREPARE
            for step_id, button in self.steps.items():
                button.set_active(step_id == target)
        else:
            for step_id, button in self.steps.items():
                if STEP_PAGES[step_id] != page:
                    button.set_active(False)
                elif page == "translate":
                    started = self.steps[stage_model.TRANSLATE].state() != stage_model.LOCKED
                    button.set_active(step_id == (stage_model.TRANSLATE if started
                                                  else stage_model.PREPARE))
                else:
                    button.set_active(True)
        self.more_button.setChecked(page in self.more_page_ids())
        # 正在看"更多"里的某一页时，按钮就写这一页的名字：只亮不写字，用户不知道自己在哪。
        title = next((label for page_id, label in self._more if page_id == page),
                     i18n.tr('更多'))
        self.more_button.setText(title + (f" ({self._badge})" if self._badge else ""))
        for action, (page_id, _label) in zip(self.more_menu.actions()[:len(self._more)], self._more):
            action.setChecked(page_id == page)
        self._sync_compact()
