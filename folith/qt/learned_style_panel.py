"""项目页「风格」：学到的文风和自定规则（#1223）。

读资料、统计和写盘都在后台线程，走 :mod:`folith.application.learned_style_ops`；
这里只显示和收集操作。自定规则沿用 ``StyleGuidePanel``，放在第二个页签里。
"""
from __future__ import annotations

import html

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from folith.application import learned_style_ops as ops
from folith.learned_style import reader, traits
from folith.project_style import STYLE_GUIDE_FIELDS

from . import components, i18n, icons, learned_style_text as wording, style as style_module
from . import theme as theme_module
from .flow_layout import FlowRow
from .learned_style_dialogs import AddSourcesDialog, RemoveSourceDialog
from .style_rules_panel import _clear_layout
from .style_trial_panel import StyleTrialPage
from .workers import TaskRunner

EXAMPLES_SHOWN = 2
_SUFFIXES = tuple(f".{kind}" for kind in reader.FORMATS)


def _label(text: str = "", role: str = "body", *, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    return style_module.set_text_role(label, role)


def _hairline() -> QFrame:
    line = QFrame()
    line.setObjectName("hairline")
    line.setFixedHeight(1)
    return line


def _scroll() -> tuple[QScrollArea, QVBoxLayout]:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.viewport().setAutoFillBackground(False)
    holder = QWidget()
    holder.setObjectName("transparent")
    area.setWidget(holder)
    box = QVBoxLayout(holder)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(0)
    return area, box


def _quote(body: str, size: int, role: str) -> QLabel:
    """衬线体的例句；``body`` 是已经转义过的富文本。"""
    label = QLabel(wording.serif(body, size))
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return style_module.set_text_role(label, role)


class _TextTabs(style_module.SegmentedControl):
    """纯文字的页签：上面已经有一排胶囊页签，这里不再叠一层。"""

    TRACK = "textTrack"
    BUTTON = "textTab"


class _Edge(QWidget):
    """翻译要求左边的一条强调色。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(3)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme_module.qcolor(theme_module.tokens(style_module.current_theme())["accent"]))
        painter.end()


class _Bar(QWidget):
    """一份资料的占比条。"""

    def __init__(self, share: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._share = max(0.0, min(1.0, share))
        self.setFixedHeight(8)
        self.setMinimumWidth(30)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        track = QRectF(0, 1, self.width(), 6)
        painter.setBrush(theme_module.qcolor(tokens["border-subtle"]))
        painter.drawRoundedRect(track, 3, 3)
        if self._share:
            filled = QRectF(track)
            filled.setWidth(max(6.0, track.width() * self._share))
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
                filled.moveRight(track.right())
            painter.setBrush(theme_module.qcolor(tokens["warning"]))
            painter.drawRoundedRect(filled, 3, 3)
        painter.end()


class SourceCard(QFrame):
    """一份资料：勾选表示参考；「···」里改文本类型和删除。"""

    toggled = Signal(str, bool)
    genreRequested = Signal(str, str)
    removeRequested = Signal(str)

    def __init__(self, source: dict, tone: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.source, self._tone = source, tone
        self.setFixedHeight(50)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 6, 4)
        row.setSpacing(18)
        self.check = style_module.CheckBox("")
        self.check.setChecked(source["enabled"])
        self.check.setAccessibleName(i18n.tr('参考「{v0}」', v0=source["name"]))
        self.check.toggled.connect(lambda on: self.toggled.emit(source["id"], on))
        row.addWidget(self.check)
        texts = QVBoxLayout()
        row.addLayout(texts)
        texts.setSpacing(0)
        self.name = style_module.ElideLabel(source["name"])
        style_module.set_text_role(self.name, "name" if source["enabled"] else "body")
        self.name.setMinimumWidth(min(170, self.name.fontMetrics().horizontalAdvance(source["name"]) + 8))
        self.meta = _label(i18n.tr('{v0}，{v1}', v0=wording.genre_label(source["genre"]),
                                   v1=wording.amount(source["units"], source["language"])), "meta")
        texts.addWidget(self.name)
        texts.addWidget(self.meta)
        self.more = style_module.icon_button("more", i18n.tr('更多操作'))
        self.more.clicked.connect(self._menu)
        row.addWidget(self.more)

    def set_paused(self, paused: bool) -> None:
        """总开关关掉时勾选不起作用；「···」照样能用，暂停时也可以删资料。"""
        self.check.setEnabled(not paused)
        self.update()

    def build_menu(self) -> QMenu:
        menu = QMenu(self)
        kinds = menu.addMenu(i18n.tr('文本类型'))
        for genre, label in wording.GENRES:
            action = kinds.addAction(i18n.tr_dynamic(label))
            action.setCheckable(True)
            action.setChecked(genre == self.source["genre"])
            action.triggered.connect(lambda _c=False, g=genre: self.genreRequested.emit(self.source["id"], g))
        menu.addSeparator()
        menu.addAction(i18n.tr('删除资料…')).triggered.connect(
            lambda: self.removeRequested.emit(self.source["id"]))
        return menu

    def _menu(self) -> None:
        self.build_menu().popup(self.more.mapToGlobal(self.more.rect().bottomLeft()))

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        on = self.source["enabled"]
        pen = QPen(theme_module.qcolor(tokens["border-subtle" if on else "border-strong"]), 1)
        if not on:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(theme_module.qcolor(tokens["bg-surface"]) if on else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, theme_module.RADIUS["md"], theme_module.RADIUS["md"])
        # 书脊：勾选框和书名之间的一条颜色。
        box, name = self.check.geometry(), self.name.geometry()
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        x = ((name.right() + box.left()) if rtl else (box.right() + name.left())) / 2 - 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setOpacity(1.0 if on and self.check.isEnabled() else 0.4)
        painter.setBrush(theme_module.qcolor(tokens[self._tone]))
        painter.drawRoundedRect(QRectF(x, 10, 5, self.height() - 20), 2, 2)
        painter.end()


class TraitRow(QWidget):
    """一个特点占一行：勾选即启用，点行看依据。"""

    toggled = Signal(str, bool)
    picked = Signal(str)

    def __init__(self, trait: dict, language: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key, self.selected, self._hover = trait["key"], False, False
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 0, 10, 0)
        row.setSpacing(10)
        title = i18n.tr_dynamic(trait["title"])
        self.setAccessibleName(title)
        self.check = style_module.CheckBox("")
        self.check.setAccessibleName(title)
        self.check.setChecked(trait["enabled"])
        self.check.toggled.connect(lambda on: self.toggled.emit(self.key, on))
        row.addWidget(self.check)
        self.title = style_module.ElideLabel(title)
        style_module.set_text_role(self.title, "body" if trait["enabled"] else "meta")
        row.addWidget(self.title, 1)
        value = (i18n.tr('已停用') if not trait["enabled"] else i18n.tr('已改写') if trait["rewritten"]
                 else wording.value_text(trait, language))
        self.value = _label(value, "status" if trait["rewritten"] else "meta")
        if trait["enabled"] and trait["rewritten"]:
            self.value.setProperty("tone", "attention")
        row.addWidget(self.value)
        for label in (self.title, self.value):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_selected(self, selected: bool) -> None:
        self.selected = selected
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.picked.emit(self.key)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.picked.emit(self.key)
        else:
            super().keyPressEvent(event)

    def enterEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        self._hover = True
        self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        self._hover = False
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        if not (self.selected or self._hover or self.hasFocus()):
            return
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(theme_module.qcolor(tokens["accent"]), 1) if self.hasFocus() and not self.selected
                       else Qt.PenStyle.NoPen)
        painter.setBrush(theme_module.qcolor(tokens["accent-soft" if self.selected else "bg-surface-sunken"]))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 7, 7)
        painter.end()


class TraitDetail(style_module.Card):
    """右侧：翻译要求、数字、资料原句；可以改写要求。"""

    requirementChanged = Signal(str, str)
    allExamplesRequested = Signal(str)
    trialRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.trait: dict | None = None
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.area, self.body = _scroll()
        self.body.setContentsMargins(20, 18, 20, 14)
        self.body.setSpacing(8)
        box.addWidget(self.area, 1)
        box.addWidget(_hairline())
        foot = QHBoxLayout()
        box.addLayout(foot)
        foot.setContentsMargins(20, 10, 16, 10)
        foot.setSpacing(8)
        self.edit_button = QPushButton(i18n.tr('改写要求'))
        self.save_button = QPushButton(i18n.tr('保存'))
        self.cancel_button = QPushButton(i18n.tr('取消'))
        self.reset_button = QPushButton(i18n.tr('恢复学到的写法'))
        for button, kind in ((self.edit_button, "secondary"), (self.save_button, "primary"),
                             (self.cancel_button, "secondary"), (self.reset_button, "quiet")):
            style_module.set_button(button, kind, small=True)
        self.edit_button.clicked.connect(lambda: self._edit(True))
        self.cancel_button.clicked.connect(lambda: self._edit(False))
        self.save_button.clicked.connect(self._save)
        self.reset_button.clicked.connect(lambda: self.requirementChanged.emit(self.trait["key"], ""))
        foot.addWidget(self.edit_button)
        foot.addWidget(self.save_button)
        foot.addWidget(self.cancel_button)
        foot.addStretch(1)
        foot.addWidget(self.reset_button)
        self.trial_button = QPushButton(i18n.tr('用这条试译'))
        style_module.set_button(self.trial_button, "quiet", small=True)
        self.trial_button.clicked.connect(lambda: self.trialRequested.emit(self.trait["key"]))
        foot.addWidget(self.trial_button)
        self.editor: QPlainTextEdit | None = None
        self.requirement: QLabel | None = None

    def editing(self) -> bool:
        return self.editor is not None and not self.editor.isHidden() \
            and self.editor.toPlainText().strip() != self._shown_requirement()

    def _shown_requirement(self) -> str:
        trait = self.trait or {}
        text = str(trait.get("requirement") or "")
        return text if trait.get("rewritten") else i18n.tr_dynamic(text)

    def _edit(self, on: bool) -> None:
        if self.editor is None:
            return
        if on:
            self.editor.setPlainText(self._shown_requirement())
        self.editor.setVisible(on)
        self.requirement.setVisible(not on)
        self.edit_button.setVisible(not on)
        self.save_button.setVisible(on)
        self.cancel_button.setVisible(on)
        self.trial_button.setVisible(not on)
        self.reset_button.setVisible(not on and bool(self.trait and self.trait["rewritten"]))
        if on:
            self.editor.setFocus()

    def _save(self) -> None:
        text = self.editor.toPlainText().strip()
        if not text or text == self._shown_requirement():
            self._edit(False)
            return
        # 改回学到的原话等于恢复，不留一份"改写"。
        self.requirementChanged.emit(
            self.trait["key"], "" if text == i18n.tr_dynamic(self.trait["learned_requirement"]) else text)

    def show_trait(self, trait: dict, sources: dict, language: str) -> None:
        self.trait = trait
        _clear_layout(self.body)
        box = self.body
        box.addWidget(_label(i18n.tr_dynamic(trait["title"]), "card-title", wrap=True))
        box.addSpacing(4)
        box.addWidget(_label(i18n.tr('翻译要求'), "meta"))
        quoted = QHBoxLayout()
        box.addLayout(quoted)
        quoted.setSpacing(12)
        quoted.addWidget(_Edge())
        self.requirement = _label(self._shown_requirement(), "body", wrap=True)
        self.requirement.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.editor = QPlainTextEdit()
        self.editor.setFixedHeight(96)
        quoted.addWidget(self.requirement, 1)
        quoted.addWidget(self.editor, 1)
        box.addSpacing(6)
        box.addWidget(_label(i18n.tr_dynamic(trait["metric"]), "meta", wrap=True))
        number = QHBoxLayout()
        box.addLayout(number)
        number.setSpacing(10)
        number.addWidget(_label(wording.value_text(trait, language), "page-title"))
        number.addWidget(_label(wording.basis_text(trait, language), "meta"), 0, Qt.AlignmentFlag.AlignVCenter)
        number.addStretch(1)
        largest = max((part["value"] for part in trait["by_source"]), default=0) or 1
        for part in trait["by_source"] if len(trait["by_source"]) > 1 else []:
            line = QHBoxLayout()
            box.addLayout(line)
            line.setSpacing(10)
            full = sources.get(part["id"], {}).get("name", "")
            name = _label(role="meta")
            name.setText(name.fontMetrics().elidedText(full, Qt.TextElideMode.ElideRight, 72))
            name.setToolTip(full)
            name.setFixedWidth(76)
            line.addWidget(name)
            line.addWidget(_Bar(part["value"] if trait["kind"] == "ratio" else part["value"] / largest), 1)
            count = _label(wording.source_text(trait, part, language), "meta")
            count.setMinimumWidth(76)
            count.setAlignment(Qt.AlignmentFlag.AlignTrailing | Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(count)
        box.addSpacing(6)
        head = QHBoxLayout()
        box.addLayout(head)
        self.quotes_title = _label(i18n.tr('少数例外') if trait["examples_are_exceptions"]
                                   else i18n.tr('资料原句'), "meta")
        head.addWidget(self.quotes_title)
        head.addStretch(1)
        self.all_button = QPushButton(i18n.tr('查看全部'))
        style_module.set_button(self.all_button, "plain", small=True)
        self.all_button.clicked.connect(lambda: self.allExamplesRequested.emit(trait["key"]))
        head.addWidget(self.all_button)
        self.all_button.setVisible(len(trait["examples"]) > EXAMPLES_SHOWN)
        self.quotes_title.setVisible(bool(trait["examples"]))
        self.quotes = QVBoxLayout()
        box.addLayout(self.quotes)
        self.quotes.setSpacing(8)
        box.addStretch(1)
        self._edit(False)

    def show_examples(self, rows: list[dict], sources: dict) -> None:
        _clear_layout(self.quotes)
        for index, row in enumerate(rows):
            if index:
                self.quotes.addWidget(_hairline())
            line = QHBoxLayout()
            self.quotes.addLayout(line)
            line.setSpacing(14)
            texts = QVBoxLayout()
            line.addLayout(texts, 1)
            texts.setSpacing(3)
            if row["source"] and len(row["source"]) <= 220:
                texts.addWidget(_quote(html.escape(row["source"]), 13, "meta"))
            texts.addWidget(_quote(wording.excerpt(row["text"], row["start"], row["end"]), 15, "body"))
            place = "\n".join(filter(None, (sources.get(row["source_id"], {}).get("name", ""), row["where"])))
            where = _label(place, "meta", wrap=True)
            where.setFixedWidth(84)
            where.setAlignment(Qt.AlignmentFlag.AlignTrailing | Qt.AlignmentFlag.AlignTop)
            line.addWidget(where)


class DropArea(QFrame):
    """首次使用的虚线框：点按钮选择，或把文件拖进来。"""

    chosen = Signal()
    dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMinimumHeight(220)
        self._active = False
        box = QVBoxLayout(self)
        box.addStretch(1)
        self.button = QPushButton(i18n.tr('选择资料'))
        style_module.set_button(self.button, "primary")
        self.button.clicked.connect(self.chosen)
        box.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        hint = _label(i18n.tr('或拖到这里。支持 TMX、DOCX、EPUB、TXT'), "meta", wrap=True)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addSpacing(6)
        box.addWidget(hint)
        box.addStretch(1)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(theme_module.qcolor(tokens["accent" if self._active else "border-strong"]), 1.5,
                            Qt.PenStyle.SolidLine if self._active else Qt.PenStyle.DashLine))
        painter.setBrush(theme_module.qcolor(tokens["bg-surface"]))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 12, 12)
        painter.end()

    def _set_active(self, active: bool) -> None:
        self._active = active
        self.update()

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if dropped_files(event):
            self._set_active(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        self._set_active(False)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._set_active(False)
        event.acceptProposedAction()
        self.dropped.emit(dropped_files(event))


def dropped_files(event) -> list[str]:
    return [url.toLocalFile() for url in event.mimeData().urls()
            if url.toLocalFile().lower().endswith(_SUFFIXES)]


def _inspect_all(project_id: str, paths: list[str]) -> list:
    return [ops.inspect_file(project_id, path) for path in paths]


class LearnedStylePage(QWidget):
    """「风格」页签的整页。``guide`` 是原有的自定规则与风格指南编辑器。"""

    messageRequested = Signal(str)

    def __init__(self, guide: QWidget, parent: QWidget | None = None, *, config=lambda: None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        self.guide = guide
        self._runner = TaskRunner(self, max_threads=2)
        self._project_id, self._generation, self._busy = "", 0, False
        self._view: dict = {"enabled": True, "sources": [], "traits": [], "target_lang": ""}
        self._rule_count, self._selected, self._tab, self._loaded = 0, "", "traits", False
        self._filter, self._trying, self._tasks = "all", False, []
        self.source_cards: list[SourceCard] = []
        self.trait_rows: list[TraitRow] = []

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 8, 4)
        box.setSpacing(10)
        self.head = self._build_head()
        box.addWidget(self.head)
        self.stack = QStackedWidget()
        box.addWidget(self.stack, 1)
        self.first_use = self._build_first_use()
        self.main = self._build_main()
        self.loading = QWidget()
        self.loading.setObjectName("transparent")
        self.stack.addWidget(self.loading)
        self.stack.addWidget(self.first_use)
        self.stack.addWidget(self.main)
        self.trial = StyleTrialPage(config)
        self.trial.closed.connect(self._close_trial)
        self.trial.traitRequested.connect(self._show_trait)
        self.stack.addWidget(self.trial)
        self._render()

    # ---- 搭界面 ---------------------------------------------------------------
    def _build_head(self) -> QWidget:
        head = QWidget()
        head.setObjectName("transparent")
        box = QVBoxLayout(head)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        line = QHBoxLayout()
        box.addLayout(line)
        line.setSpacing(12)
        line.addWidget(_label(i18n.tr('使用学到的文风'), "card-title"))
        self.switch = components.Switch()
        self.switch.setAccessibleName(i18n.tr('使用学到的文风'))
        self.switch.toggled.connect(self._set_enabled)
        line.addWidget(self.switch)
        self.switch_hint = _label("", "meta", wrap=True)
        line.addWidget(self.switch_hint, 1)
        self.trial_button = QPushButton(i18n.tr('试译对比'))
        style_module.set_button(self.trial_button, "primary")
        self.trial_button.clicked.connect(lambda: self.open_trial())
        line.addWidget(self.trial_button)
        cards = QWidget()
        cards.setObjectName("transparent")
        self.card_row = FlowRow(cards, spacing=10, fill=False)
        self.card_row.setContentsMargins(0, 0, 0, 0)
        box.addWidget(cards)
        self.cards_host = cards
        self.add_button = QPushButton(i18n.tr('添加资料'))
        self.add_button.setIcon(icons.icon("plus", 16, "accent"))
        style_module.set_button(self.add_button, "plain")
        self.add_button.clicked.connect(self.choose_files)
        box.addWidget(_hairline())
        return head

    def _build_main(self) -> QWidget:
        page = QWidget()
        page.setObjectName("transparent")
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(20)
        left = QVBoxLayout()
        row.addLayout(left, 10)
        left.setSpacing(8)
        bar = QHBoxLayout()
        left.addLayout(bar)
        bar.setSpacing(4)
        self.tabs = _TextTabs([("traits", ""), ("rules", "")])
        self.tabs.changed.connect(self.show_tab)
        bar.addWidget(self.tabs)
        bar.addStretch(1)
        self.filter_button = QPushButton("")
        style_module.set_button(self.filter_button, "quiet", small=True)
        self.filter_button.clicked.connect(
            lambda: self.build_filter_menu().popup(
                self.filter_button.mapToGlobal(self.filter_button.rect().bottomLeft())))
        bar.addWidget(self.filter_button)
        self.search_button = style_module.icon_button("search", i18n.tr('搜索特点'))
        self.search_button.clicked.connect(self._toggle_search)
        bar.addWidget(self.search_button)
        self.rule_bar = QWidget()
        self.rule_bar.setObjectName("transparent")
        tools = QHBoxLayout(self.rule_bar)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(8)
        self.rule_search = QLineEdit()
        self.rule_search.setPlaceholderText(i18n.tr('搜索规则'))
        self.rule_search.setClearButtonEnabled(True)
        self.rule_search.setMinimumWidth(90)
        self.rule_search.setMaximumWidth(190)
        self.rule_search.textChanged.connect(self.guide.rules_panel.set_filter)
        self.guide_button = QPushButton(i18n.tr('导入风格指南') + " ▾")
        self.guide_button.clicked.connect(lambda: self.build_guide_menu().popup(
            self.guide_button.mapToGlobal(self.guide_button.rect().bottomLeft())))
        self.new_rule_button = QPushButton(i18n.tr('添加规则'))
        self.new_rule_button.clicked.connect(self._add_rule)
        tools.addWidget(self.rule_search)
        for button in (self.guide_button, self.new_rule_button):
            style_module.set_button(button, "secondary", small=True)
            tools.addWidget(button)
        bar.addWidget(self.rule_bar)
        self.search = QLineEdit()
        self.search.setPlaceholderText(i18n.tr('搜索特点'))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._fill_traits)
        self.search.setVisible(False)
        left.addWidget(self.search)
        self.bodies = QStackedWidget()
        left.addWidget(self.bodies, 1)
        self.trait_area, self.trait_box = _scroll()
        self.nothing = _label("", "body", wrap=True)
        self.nothing.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for body in (self.trait_area, self.nothing, self.guide):
            self.bodies.addWidget(body)
        self.detail = TraitDetail()
        self.detail.requirementChanged.connect(
            lambda key, text: self._write(ops.set_trait, key, requirement=text))
        self.detail.allExamplesRequested.connect(lambda key: self._load_examples(key, 0))
        self.detail.trialRequested.connect(self.open_trial)
        row.addWidget(self.detail, 11)
        return page

    def build_guide_menu(self) -> QMenu:
        menu = QMenu(self)
        for text, slot in ((i18n.tr('从 Markdown 导入…'), self.guide.import_md_button.click),
                           (i18n.tr('从 Word 导入…'), self.guide.import_docx_button.click),
                           ("", None),
                           (i18n.tr('编辑全部栏目'), self.guide.edit_guide),
                           (i18n.tr('导出 Markdown'), self.guide.export_button.click)):
            if slot is None:
                menu.addSeparator()
            else:
                menu.addAction(text).triggered.connect(lambda _c=False, fn=slot: fn())
        return menu

    def _add_rule(self) -> None:
        self.rule_search.clear()
        self.guide.rules_panel.start_new_rule()

    # ---- 试译 -----------------------------------------------------------------
    def open_trial(self, key: str = "") -> None:
        if self.detail.editing():
            self.messageRequested.emit(i18n.tr('请先保存或取消正在改写的要求。'))
            return
        title = next((i18n.tr_dynamic(t["title"]) for t in self._view["traits"] if t["key"] == key), "")
        self._trying = True
        self._render()
        self.trial.open(self._project_id, self._tasks, key, title)

    def _close_trial(self) -> None:
        self._trying = False
        self._render()

    def _show_trait(self, key: str) -> None:
        self._trying, self._tab, self._selected, self._filter = False, "traits", key, "all"
        self.search.clear()
        self._render()

    def _filters(self) -> tuple:
        return (("all", i18n.tr('全部')), ("on", i18n.tr('已启用')), ("off", i18n.tr('已停用')),
                ("rewritten", i18n.tr('已改写')))

    def build_filter_menu(self) -> QMenu:
        menu = QMenu(self)
        for key, label in self._filters():
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(key == self._filter)
            action.triggered.connect(lambda _c=False, k=key: self.set_filter(k))
        return menu

    def set_filter(self, key: str) -> None:
        self._filter = key
        self._fill_traits()

    def _toggle_search(self) -> None:
        opening = self.search.isHidden()
        self.search.setVisible(opening)
        if opening:
            self.search.setFocus()
        else:
            self.search.clear()

    def _build_first_use(self) -> QWidget:
        page = QWidget()
        page.setObjectName("transparent")
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 18, 0, 0)
        row.setSpacing(36)
        left = QVBoxLayout()
        row.addLayout(left, 5)
        left.setSpacing(8)
        left.addWidget(_label(i18n.tr('让新书沿用你以前的文风'), "page-title", wrap=True))
        left.addWidget(_label(i18n.tr('放入文体相近的旧译文，或你自己写的文章，合计 1 万字以上为好。') + "\n"
                              + i18n.tr('Folith 会归纳你的习惯，每一条都能查看依据、改写或停用。'), "body", wrap=True))
        left.addSpacing(10)
        self.drop = DropArea()
        self.drop.chosen.connect(self.choose_files)
        self.drop.dropped.connect(self.inspect)
        left.addWidget(self.drop, 1)
        other = QHBoxLayout()
        left.addLayout(other)
        other.setSpacing(14)
        other.addWidget(_label(i18n.tr('没有旧译文？'), "meta"))
        self.rules_link = QPushButton("")
        style_module.set_button(self.rules_link, "plain")
        self.rules_link.clicked.connect(lambda: self.show_tab("rules"))
        other.addWidget(self.rules_link)
        other.addStretch(1)
        left.addStretch(1)
        side = QVBoxLayout()
        row.addLayout(side, 4)
        card = style_module.Card()
        side.addWidget(card)
        side.addStretch(1)
        sample = QVBoxLayout(card)
        sample.setContentsMargins(20, 16, 20, 18)
        sample.setSpacing(8)
        sample.addWidget(_label(i18n.tr('示例'), "meta"))
        sample.addWidget(_label(i18n.tr('引导词以“说”为主'), "card-title", wrap=True))
        quoted = QHBoxLayout()
        sample.addLayout(quoted)
        quoted.setSpacing(12)
        quoted.addWidget(_Edge())
        quoted.addWidget(_label(i18n.tr('原文只写 said 时，优先用“说”。'), "body", wrap=True), 1)
        sample.addWidget(_quote("“I thought you weren’t coming,” she said.", 13, "meta"))
        self.sample_quote = _quote("", 15, "body")
        sample.addWidget(self.sample_quote)
        return page

    # ---- 读取 -----------------------------------------------------------------
    def apply_project(self, project_id: str, detail: dict) -> None:
        guide = (detail or {}).get("style_guide") or {}
        rules = (detail or {}).get("style_rules") or []
        self._rule_count = len(rules) + sum(1 for field in (*STYLE_GUIDE_FIELDS, "banned_words", "free_notes")
                                                  if guide.get(field))
        self._tasks = [dict(task) for task in (detail or {}).get("tasks") or []]
        if project_id != self._project_id:
            self._trying = False
            self.rule_search.clear()
            self._project_id, self._selected, self._tab, self._loaded = project_id, "", "traits", False
            self._view = {"enabled": True, "sources": [], "traits": [], "target_lang": ""}
            self._busy = False
        self.reload()

    def clear_project(self) -> None:
        self._project_id, self._trying = "", False
        self.trial.close_page()
        self._generation += 1

    def has_unsaved_changes(self) -> bool:
        return self.detail.editing()

    def discard_unsaved_changes(self) -> None:
        self.detail._edit(False)

    def reload(self) -> None:
        if not self._project_id:
            return
        self._generation += 1
        generation = self._generation

        def done(view) -> None:
            if generation == self._generation and not self.detail.editing():
                self._loaded, self._view = True, view
                self._render()

        def failed(message: str, _detail: str) -> None:
            if generation == self._generation:
                self.messageRequested.emit(i18n.tr('风格资料读不出来：{v0}', v0=i18n.tr_dynamic(message)))
        self._runner.submit(ops.view, self._project_id, on_done=done, on_error=failed, label="learned-style-view")
        self._render()

    # ---- 显示 -----------------------------------------------------------------
    def _render(self) -> None:
        sources = self._view["sources"]
        self.head.setVisible(bool(sources) and not self._trying)
        usable = any(trait["enabled"] for trait in self._view["traits"])
        self.trial_button.setEnabled(usable)
        self.trial_button.setToolTip("" if usable else i18n.tr('没有启用的特点，两版译文不会有区别。'))
        on = self._view["enabled"]
        self.switch.blockSignals(True)
        self.switch.setChecked(on)
        self.switch.blockSignals(False)
        self.switch_hint.setText(i18n.tr('用于新任务的翻译和审校，已有译文不会改动') if on
                                 else i18n.tr('已暂停，自定规则照常生效'))
        self._fill_sources()
        self.rules_link.setText(i18n.tr('查看自定规则（{v0}）', v0=self._rule_count) if self._rule_count
                                else i18n.tr('自己写规则或导入风格指南'))
        self.sample_quote.setText(wording.serif(f"“我还以为你不来了。”她{wording.mark('说')}。", 15))
        self.tabs.set_options([("traits", i18n.tr('学到的特点 {v0}', v0=len(self._view["traits"]))),
                               ("rules", i18n.tr('自定规则 {v0}', v0=self._rule_count))])
        self._fill_traits()
        self.show_tab(self._tab)

    def show_tab(self, key: str) -> None:
        self._tab = key
        self.tabs.set_value(key)
        first = not self._view["sources"] and key == "traits"
        # 还没读完时不先闪一下「首次使用」。
        self.stack.setCurrentWidget(self.trial if self._trying else self.loading if first and not self._loaded
                                    else self.first_use if first else self.main)
        listing = key == "traits" and bool(self._view["traits"])
        self.filter_button.setVisible(listing)
        self.search_button.setVisible(listing)
        self.rule_bar.setVisible(key == "rules")
        self.search.setVisible(listing and bool(self.search.text() or self.search.isVisible()))
        self.detail.setVisible(listing and bool(self.trait_rows))
        if key == "rules":
            self.bodies.setCurrentWidget(self.guide)
        else:
            self.bodies.setCurrentWidget(self.trait_area if self._view["traits"] else self.nothing)
            self.nothing.setText(
                i18n.tr('没有参考任何资料。勾选上面的资料后，这里会列出学到的特点。')
                if not any(s["enabled"] for s in self._view["sources"]) else
                i18n.tr('这些资料里没有找到明显的习惯。可以再添加一些文体相近的译文。'))

    def _fill_sources(self) -> None:
        self.card_row.removeWidget(self.add_button)
        _clear_layout(self.card_row)
        self.source_cards = []
        for index, source in enumerate(self._view["sources"]):
            tones = components.PROJECT_DOT_TOKENS
            card = SourceCard(source, tones[(index + 2) % len(tones)], self.cards_host)
            card.toggled.connect(lambda sid, on: self._write(ops.set_source_enabled, sid, on))
            card.genreRequested.connect(lambda sid, genre: self._write(ops.set_source_genre, sid, genre))
            card.removeRequested.connect(self._ask_remove)
            card.set_paused(not self._view["enabled"])
            self.card_row.addWidget(card)
            self.source_cards.append(card)
        self.card_row.addWidget(self.add_button)

    def _visible_traits(self) -> list[dict]:
        needle = self.search.text().strip().casefold()
        wanted = {"on": lambda t: t["enabled"], "off": lambda t: not t["enabled"],
                  "rewritten": lambda t: t["rewritten"]}.get(self._filter, lambda _t: True)
        return [t for t in self._view["traits"] if wanted(t) and (
            not needle or needle in i18n.tr_dynamic(t["title"]).casefold()
            or needle in str(t["requirement"]).casefold())]

    def _fill_traits(self, *_args) -> None:
        focused = next((row.key for row in self.trait_rows if row.check.hasFocus()), "")
        _clear_layout(self.trait_box)
        self.trait_rows = []
        shown, group = self._visible_traits(), ""
        self.filter_button.setText(dict(self._filters())[self._filter] + " ▾")
        for trait in shown:
            if trait["group"] != group:
                group = trait["group"]
                title = _label(i18n.tr_dynamic(traits.GROUPS[group]), "meta")
                title.setContentsMargins(10, 8 if self.trait_rows else 0, 0, 4)
                self.trait_box.addWidget(title)
            row = TraitRow(trait, self._view["target_lang"])
            row.toggled.connect(lambda key, on: self._write(ops.set_trait, key, enabled=on))
            row.picked.connect(self.pick)
            row.check.setEnabled(self._view["enabled"])
            self.trait_box.addWidget(row)
            self.trait_rows.append(row)
            if trait["key"] == focused:
                row.check.setFocus()  # 键盘勾选后列表会重建，焦点留在原处
        if not shown and self._view["traits"]:
            self.trait_box.addWidget(_label(i18n.tr('没有符合条件的特点。'), "meta"))
        self.trait_box.addStretch(1)
        if self.detail.editing():  # 改写到一半时搜索、筛选：右边原样留着
            for row in self.trait_rows:
                row.set_selected(row.key == self._selected)
            return
        keys = [trait["key"] for trait in shown]
        if keys:
            self.pick(self._selected if self._selected in keys else keys[0], force=True)
        else:
            self._selected = ""
        self.detail.setVisible(bool(keys) and self._tab == "traits")

    def pick(self, key: str, *, force: bool = False) -> None:
        if not force and key != self._selected and self.detail.editing():
            self.messageRequested.emit(i18n.tr('请先保存或取消正在改写的要求。'))
            return
        trait = next((t for t in self._view["traits"] if t["key"] == key), None)
        if trait is None or (key == self._selected and not force):
            return
        self._selected = key
        for row in self.trait_rows:
            row.set_selected(row.key == key)
        self.detail.show_trait(trait, self._names(), self._view["target_lang"])
        self._load_examples(key, EXAMPLES_SHOWN)

    def _names(self) -> dict:
        return {source["id"]: source for source in self._view["sources"]}

    def _load_examples(self, key: str, limit: int) -> None:
        if limit == 0:
            self.detail.all_button.setVisible(False)
        generation, project = self._generation, self._project_id

        def done(rows) -> None:
            if (generation, project, key) == (self._generation, self._project_id, self._selected):
                self.detail.show_examples(rows, self._names())
        if project:
            self._runner.submit(ops.examples, project, key, limit, on_done=done,
                                on_error=lambda *_a: None, label="learned-style-examples")

    # ---- 操作 -----------------------------------------------------------------
    def _write(self, fn, *args, **kwargs) -> None:
        """写一项设置；成功和失败都重新读一遍，界面不会停在没保存的样子。"""
        project = self._project_id

        def done(_result) -> None:
            if project == self._project_id:
                if fn is ops.set_trait and "requirement" in kwargs:
                    self.detail._edit(False)
                self.reload()

        def failed(message: str, _detail: str) -> None:
            if project == self._project_id:
                self.messageRequested.emit(i18n.tr('操作失败：{v0}', v0=i18n.tr_dynamic(message)))
                self.reload()
        self._runner.submit(fn, project, *args, on_done=done, on_error=failed, label="learned-style-write", **kwargs)

    def _set_enabled(self, on: bool) -> None:
        self._write(ops.set_enabled, on)

    def choose_files(self) -> None:
        paths, _kind = QFileDialog.getOpenFileNames(
            self, i18n.tr('选择资料'), "", i18n.tr('译文资料 (*.tmx *.docx *.epub *.txt)'))
        self.inspect(paths)

    def inspect(self, paths: list[str]) -> None:
        """在后台检查文件，再打开「添加资料」窗口。"""
        if not paths or self._busy or not self._project_id:
            return
        project = self._project_id
        self._set_busy(True)
        self.messageRequested.emit(i18n.tr('正在读取资料…'))

        def done(candidates) -> None:
            self._set_busy(False)
            if project != self._project_id:
                return
            self.messageRequested.emit("")
            dialog = AddSourcesDialog(candidates, self)
            if dialog.exec() == AddSourcesDialog.DialogCode.Accepted:
                self._write(ops.add_sources, dialog.selected())

        def failed(message: str, _detail: str) -> None:
            self._set_busy(False)
            if project == self._project_id:
                self.messageRequested.emit(i18n.tr_dynamic(message))
        self._runner.submit(_inspect_all, project, list(paths), on_done=done, on_error=failed,
                            label="learned-style-inspect")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.add_button.setEnabled(not busy)
        self.drop.button.setEnabled(not busy)

    def _ask_remove(self, source_id: str) -> None:
        source = self._names().get(source_id)
        if source is None:
            return
        # Re-measures every remaining source, so never on the window's own thread.
        project = self._project_id
        self._set_busy(True)

        def done(lost) -> None:
            self._set_busy(False)
            if project == self._project_id:
                self._confirm_remove(source, source_id, lost)

        def failed(message: str, _detail: str) -> None:
            self._set_busy(False)
            if project == self._project_id:
                self.messageRequested.emit(
                    i18n.tr('操作失败：{v0}', v0=i18n.tr_dynamic(message)))
        self._runner.submit(ops.removal_impact, project, source_id, on_done=done,
                            on_error=failed, label="learned-style-removal")

    def _confirm_remove(self, source, source_id: str, lost) -> None:
        dialog = RemoveSourceDialog(source["name"], lost, in_use=source["enabled"], parent=self)
        dialog.exec()
        if dialog.accepted_by_user:
            self._write(ops.remove_source, source_id)
        elif dialog.only_disable:
            self._write(ops.set_source_enabled, source_id, False)
