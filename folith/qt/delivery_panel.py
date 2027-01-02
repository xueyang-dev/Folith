"""交付页：左边是书，右边是拿到的文件，底栏是下一步。

页面回答的问题不是"程序生成了哪些文件"，而是"我要的成果在哪、怎么拿到"。文件横着排成
缩略图（:mod:`folith.qt.file_tiles`）：图案说内容，色带说格式。技术证据和清单收在
「技术附件」里，默认收起。

数据只有一份真值：冻结快照的 manifest（:mod:`folith.qt.delivery_model`）。控件只负责
展示与收集意图；文件操作、门禁判断与写盘都在窗口 / 适配器层。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from . import adapter, i18n, icons
from . import style as style_module
from . import theme as theme_module
from .delivery_header import Book, CoverPanel, DeliveryFooter, StatusLine
from .delivery_model import (  # noqa: F401 - 对外的旧入口：窗口层和用例从这里取
    CONTENT_GROUPS, TECHNICAL_KEY, DeliveryModel, FileEntry, GroupEntry, asset_group, asset_title,
    build_model, count_label, format_label, human_size, local_stamp, moment_text, planned_files,
    shown_size, size_label, technical_text,
)
from .delivery_selector import DeliverySelector, source_reasons
from .delivery_summary import DeliverySummaryRow
from .file_tiles import FileTile, TileGrid, tile_inset
from .flow_layout import FlowRow

#: 格式的颜色家族来自 ``style.FORMAT_TONES``（#759：只留一个来源）。
FORMAT_TONES = style_module.FORMAT_TONES


def _list_separator() -> str:
    """文件名列表的连接符：中文用顿号，其它语言用逗号（不把中文标点漏出去）。"""
    return "、" if i18n.language().startswith("zh") else ", "


def missing_summary(missing: list[int]) -> str:
    """One-based ranges of consecutive untranslated segments, bounded for long books."""
    runs = []
    start = end = missing[0] + 1
    for index in missing[1:]:
        if index != end:
            runs.append(str(start) if start == end else f"{start}–{end}")
            if len(runs) == 5:
                runs.append("…")
                break
            start = index + 1
        end = index + 1
    else:
        runs.append(str(start) if start == end else f"{start}–{end}")
    return i18n.tr("第 {ranges} 段尚未翻译", ranges=_list_separator().join(runs))


def gate_messages(preview: dict, state: dict, blockers: int) -> list[str]:
    """Only collapse empty-target diagnostics covered by the separate range list."""
    from folith import delivery

    report = preview.get("validation") or {}
    redundant = {item.get("message") for item in report.get("issues") or []
                 if delivery.is_untranslated_target_blocker(state, item)}
    findings = [item for item in report.get("blocking_findings") or []
                if delivery.is_untranslated_target_blocker(state, item)]
    redundant.update(delivery.blocking_finding_messages({"blocking_findings": findings}))
    legacy = i18n.tr_n("必须处理的问题 {v0} 个", blockers, v0=blockers)
    return list(dict.fromkeys(
        i18n.tr("交付阻断 {n} 项", n=blockers) if blockers and item == legacy
        else i18n.tr_dynamic(str(item))
        for item in preview.get("issues") or [] if item not in redundant))


def checklist_other_issues(preview: dict, state: dict, blockers: int,
                           pending_review: int) -> list[str]:
    """Return remaining localized gate messages not already shown as checklist rows."""
    from folith import delivery

    report = preview.get("validation") or {}
    redundant = {item.get("message") for item in report.get("issues") or []
                 if delivery.is_untranslated_target_blocker(state, item)}
    findings = [item for item in report.get("blocking_findings") or []
                if delivery.is_untranslated_target_blocker(state, item)]
    redundant.update(delivery.blocking_finding_messages({"blocking_findings": findings}))
    legacy_blocker = i18n.tr_n("必须处理的问题 {v0} 个", blockers, v0=blockers)
    raw_legacy = f"必须处理的问题 {blockers} 个" if blockers else ""
    covered_blocker = i18n.tr("交付阻断 {n} 项", n=blockers) if blockers else ""
    result: list[str] = []
    for raw in preview.get("issues") or []:
        text = str(raw)
        if text in redundant:
            continue
        if blockers and text in (legacy_blocker, raw_legacy, covered_blocker):
            continue
        # Only the "review incomplete" line repeats the pending row. Failed segments and
        # any other issue that merely mentions review must stay visible.
        if pending_review and text.startswith("审校未完成") and "审校失败" not in text:
            continue
        localized = i18n.tr_dynamic(text)
        if localized and localized not in result:
            result.append(localized)
    return result


class DisclosureButton(QPushButton):
    """展开 / 收起下面一块的安静按钮。回车和空格都能切换，读屏听得到当前是开是合。"""

    def __init__(self, icon: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon_name = icon
        self._name = ""
        style_module.set_button(self, "quiet")
        self.setCheckable(True)
        self.setAccessibleDescription(i18n.tr('按空格键展开或收起'))
        self.toggled.connect(lambda _on: self._sync())

    def set_label(self, text: str, name: str = "", tip: str = "") -> None:
        if self.text() != text:
            self.setText(text)
        self._name = name or text
        if self.toolTip() != tip:
            self.setToolTip(tip)
        self._sync()

    def _sync(self) -> None:
        if self._icon_name:
            style_module.set_button_icon(self, self._icon_name)
        else:                                   # 没有自己的图标：文字后面跟一个箭头，指出开合
            rtl = QApplication.layoutDirection() == Qt.LayoutDirection.RightToLeft
            self.setLayoutDirection(Qt.LayoutDirection.LeftToRight if rtl
                                    else Qt.LayoutDirection.RightToLeft)
            style_module.set_button_icon(self, "chevron-down" if self.isChecked() else (
                "chevron-left" if rtl else "chevron-right"), 13)
        state = i18n.tr('已展开') if self.isChecked() else i18n.tr('已折叠')
        spoken = f"{self._name} · {state}"
        if self.accessibleName() != spoken:
            self.setAccessibleName(spoken)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class TechnicalAttachments(QWidget):
    """技术与追溯附件：平时只是一行里的「技术附件 3 ›」，点开才在下面列出缩略图。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        #: 开关放在安静按钮那一行里（由工作区摆放），这里只是它控制的内容。
        self.header = DisclosureButton(parent=parent)
        self.header.toggled.connect(self._sync_open)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, theme_module.SPACE["sm"], 0, 0)
        self.body = TileGrid(self)
        column.addWidget(self.body)
        self._group: GroupEntry | None = None
        self.set_group(None)

    @property
    def rows(self) -> list[FileTile]:
        return self.body.tiles

    def set_group(self, group: GroupEntry | None) -> None:
        self._group = group
        # 没有技术附件时把格子真正清掉：留在树里会被当成当前交付的一部分。
        self.body.set_entries(group.files if group is not None else ())
        if group is not None:
            self.header.set_label(
                i18n.tr('技术附件 {v0}', v0=group.count),
                name=f"{group.title} · {group.meta}",
                tip=f"{group.hint}\n{group.meta}")
        self.header.setVisible(group is not None)
        self._sync_open()

    def set_open(self, opened: bool) -> None:
        self.header.setChecked(bool(opened))

    def is_open(self) -> bool:
        return self.header.isChecked()

    def _sync_open(self, *_args) -> None:
        self.setVisible(self._group is not None and self.header.isChecked())


class _ChecklistRow(QWidget):
    """One actionable row in the pre-delivery checklist: icon + reason + adjacent action."""

    def __init__(self, icon_name: str, tone: str, action: QPushButton | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.line = QFrame(self)
        self.line.setObjectName("hairline")
        self.line.setFixedHeight(1)
        outer.addWidget(self.line)
        row = QHBoxLayout()
        row.setContentsMargins(0, theme_module.SPACE["xs"] + 2, 0, theme_module.SPACE["xs"] + 2)
        row.setSpacing(theme_module.SPACE["sm"])
        outer.addLayout(row)
        self.icon = icons.IconLabel(icon_name, 15, tone, parent=self)
        self.label = QLabel("", self)
        self.label.setObjectName("deliveryStatus")
        self.label.setWordWrap(True)
        row.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.action = action
        if action is not None:
            action.setParent(self)
            row.addWidget(action, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_text(self, text: str) -> None:
        if self.label.text() != text:
            self.label.setText(text)
            self.setAccessibleName(text)


class DeliveryChecklist(QWidget):
    """Actionable pre-delivery checklist separating untranslated, pending review, and blockers."""

    def __init__(self, locate_missing: QPushButton, open_review: QPushButton,
                 inspect_blocking: QPushButton, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("deliveryChecklist")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, theme_module.SPACE["sm"], 0, 0)
        column.setSpacing(0)
        self.missing_row = _ChecklistRow("edit", "warning", locate_missing, self)
        self.review_row = _ChecklistRow("review", "warning", open_review, self)
        self.blocking_row = _ChecklistRow("alert-circle", "danger", inspect_blocking, self)
        self.other_row = _ChecklistRow("info", "warning", None, self)
        self._rows = (self.missing_row, self.review_row, self.blocking_row, self.other_row)
        for row in self._rows:
            row.hide()
            column.addWidget(row)
        self._bottom_line = QFrame(self)
        self._bottom_line.setObjectName("hairline")
        self._bottom_line.setFixedHeight(1)
        column.addWidget(self._bottom_line)
        self._signature: tuple | None = None
        self.hide()

    def set_items(self, *, active: bool, missing_text: str = "", pending_review: int = 0,
                  blocking_count: int = 0, other_text: str = "") -> bool:
        sig = (bool(active), str(missing_text), int(pending_review or 0),
               int(blocking_count or 0), str(other_text))
        if sig == self._signature:
            return not self.isHidden()
        self._signature = sig
        if not active:
            self.hide()
            return False
        self.missing_row.set_text(missing_text)
        self.missing_row.setVisible(bool(missing_text))
        review_text = i18n.tr("待审校 {n} 段", n=pending_review) if pending_review > 0 else ""
        self.review_row.set_text(review_text)
        self.review_row.setVisible(bool(review_text))
        blocking_text = i18n.tr("交付阻断 {n} 项", n=blocking_count) if blocking_count > 0 else ""
        self.blocking_row.set_text(blocking_text)
        self.blocking_row.setVisible(bool(blocking_text))
        self.other_row.set_text(other_text)
        self.other_row.setVisible(bool(other_text))
        any_shown = any(not row.isHidden() for row in self._rows)
        self.setVisible(any_shown)
        return any_shown


class DeliveryWorkspace(QWidget):
    """交付页的内容。底栏 :attr:`footer` 是单独的控件，由页面钉在滚动区下面。

    刷新走签名比对：manifest 没变就不重建任何控件（后台每秒钟都会刷新一次）。
    """

    downloadZipRequested = Signal()
    openFolderRequested = Signal()
    savePackageRequested = Signal()
    supplementRequested = Signal(list)
    deliverRequested = Signal()
    deliverWithRiskRequested = Signal()
    fixBlockingRequested = Signal()
    openReviewRequested = Signal()
    exportCopyRequested = Signal()
    bilingualExportRequested = Signal(bool)
    #: #526: XLIFF 1.2 exchange for *any* task, not only bilingual-file jobs.
    anyXliffExportRequested = Signal()
    anyXliffImportRequested = Signal()
    openFileRequested = Signal(str)
    revealFileRequested = Signal(str)
    saveFileCopyRequested = Signal(str)
    copyFilePathRequested = Signal(str)
    fileInfoRequested = Signal(str)

    #: 五个缩略图排满时，封面 + 间距 + 右栏正好这么宽。
    MAX_WIDTH = 820

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("deliveryWorkspace")
        self._model = DeliveryModel()
        self._model_signature: tuple | None = None
        self._version: int | None = None
        self._book = Book()
        self._planned: tuple[FileEntry, ...] = ()
        self._gate = True
        self._ready = False
        self._status: tuple[str, str, str] = ("", "idle", "")

        #: 右栏的文字从这里开始，和第一张缩略图的左边对齐。
        self._inset = tile_inset()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._column = QWidget(self)
        self._column.setMaximumWidth(self.MAX_WIDTH)
        outer.addWidget(self._column, 1, Qt.AlignmentFlag.AlignHCenter)
        page = QHBoxLayout(self._column)
        page.setContentsMargins(0, theme_module.SPACE["xl"], 0, theme_module.SPACE["xl"])
        page.setSpacing(0)
        self.cover_panel = CoverPanel(self._column)
        page.addWidget(self.cover_panel, 0, Qt.AlignmentFlag.AlignTop)
        self.identity_column = QWidget(self._column)
        page.addWidget(self.identity_column, 1)
        self._body = QVBoxLayout(self.identity_column)
        self._body.setContentsMargins(0, theme_module.SPACE["md"], 0, 0)
        self._body.setSpacing(0)

        self._build_heading()
        self._build_files()
        self._build_actions()
        self._build_supplements()
        self._sections = self._text_block(top=theme_module.SPACE["lg"])
        self._body.addStretch(1)
        self._build_footer(outer)
        self._column.installEventFilter(self)
        self._sync_width()
        self._apply()

    # ---- 搭建 ----
    def _text_block(self, *, top: int = 0) -> QVBoxLayout:
        """右栏里的一段文字内容：两边各缩进 ``_inset``，和缩略图对齐。"""
        block = QVBoxLayout()
        self._body.addLayout(block)
        block.setContentsMargins(self._inset, top, self._inset, 0)
        block.setSpacing(theme_module.SPACE["xs"])
        return block

    def _build_heading(self) -> None:
        block = self._text_block()
        self.title_label = style_module.ElideLabel(
            "", mode=Qt.TextElideMode.ElideMiddle, parent=self.identity_column)
        self.title_label.setObjectName("deliveryTitle")
        block.addWidget(self.title_label)
        self.status_label = StatusLine(self.identity_column)
        block.addWidget(self.status_label)
        self.locate_missing = QPushButton(i18n.tr("定位首个未译段落"))
        style_module.set_button(self.locate_missing, "plain", small=True)
        self.open_review_button = QPushButton(i18n.tr("进入审校"))
        style_module.set_button(self.open_review_button, "plain", small=True)
        self.open_review_button.clicked.connect(self.openReviewRequested.emit)
        self.inspect_blocking_button = QPushButton(i18n.tr("处理阻断"))
        style_module.set_button(self.inspect_blocking_button, "plain", small=True)
        self.inspect_blocking_button.clicked.connect(self.fixBlockingRequested.emit)
        self.checklist = DeliveryChecklist(
            self.locate_missing, self.open_review_button,
            self.inspect_blocking_button, self.identity_column)
        block.addWidget(self.checklist)

        notices = self._text_block(top=theme_module.SPACE["sm"])
        notices.setSpacing(theme_module.SPACE["sm"])
        self.notice = style_module.NoticeStrip("", tone="warn", parent=self.identity_column)
        self.diverged_notice = style_module.NoticeStrip("", tone="info", parent=self.identity_column)
        self.original_layout_notice = style_module.NoticeStrip("", tone="warn", parent=self.identity_column)
        for strip in (self.notice, self.diverged_notice, self.original_layout_notice):
            strip.setVisible(False)
            notices.addWidget(strip)

    def _build_files(self) -> None:
        block = self._text_block(top=theme_module.SPACE["lg"])
        self.files_label = QLabel("", self.identity_column)
        self.files_label.setObjectName("deliverySection")
        block.addWidget(self.files_label)
        self.grid = TileGrid(self.identity_column)
        self._connect_grid(self.grid)
        self._body.addWidget(self.grid)
        self.empty_state = style_module.EmptyState(
            icon="package", title=i18n.tr('还没有要交付的文件'),
            hint=i18n.tr('在「准备」页选好要哪些文件，这里会列出每一份；交付后的版本不可修改。'),
            parent=self.identity_column)
        self.empty_state.setVisible(False)
        self._body.addWidget(self.empty_state)

        note = self._text_block(top=theme_module.SPACE["lg"])
        self.note_edit = QLineEdit(self.identity_column)
        self.note_edit.setObjectName("deliveryNote")
        self.note_edit.setPlaceholderText(i18n.tr('写一句交付说明（可选）'))
        self.note_edit.setAccessibleName(i18n.tr('交付说明'))
        note.addWidget(self.note_edit)

    def _quiet(self, icon: str, text: str, tip: str, slot, parent: QWidget) -> QPushButton:
        button = style_module.ElideButton(text, parent)
        style_module.set_button(button, "quiet")
        style_module.set_button_icon(button, icon)
        button.setToolTip(tip)
        button.clicked.connect(slot)
        return button

    def _build_actions(self) -> None:
        """低频操作收成一行安静按钮：图标 + 名称，说明在悬停提示里。"""
        # 安静按钮的内边距加上图标自己的留白：往外让这么多，图标才和标题左对齐。
        pad = theme_module.SPACE["md"] + 2
        line = QHBoxLayout()
        self._body.addLayout(line)
        line.setContentsMargins(self._inset - pad, theme_module.SPACE["lg"], self._inset - pad, 0)
        line.setSpacing(theme_module.SPACE["sm"])
        #: #526：任何任务都能导出 XLIFF 1.2 交给 CAT 工具，导入就在旁边。
        self.any_xliff = QWidget(self.identity_column)
        line.addWidget(self.any_xliff, 1)
        flow = FlowRow(self.any_xliff, spacing=theme_module.SPACE["xs"], fill=False)
        flow.setContentsMargins(0, 0, 0, 0)
        self.export_button = self._quiet(
            "copy", i18n.tr('导出当前译文副本'),
            i18n.tr('把当前工作版本（还没交付的）译文导出到文件夹'),
            self.exportCopyRequested.emit, self.any_xliff)
        self.supplement_header = DisclosureButton("plus", self.any_xliff)
        self.supplement_header.set_label(i18n.tr('添加导出格式'), tip=i18n.tr(
            '不用重新翻译：从已完成的译文生成，交付会更新为新版本，原有文件保持不变。'))
        self.any_xliff_export = self._quiet(
            "upload", i18n.tr('导出 XLIFF 1.2'), i18n.tr('导出成 XLIFF 1.2，交给 CAT 工具继续处理'),
            self.anyXliffExportRequested.emit, self.any_xliff)
        self.any_xliff_import = self._quiet(
            "download", i18n.tr('导入双语文件'), i18n.tr('把 CAT 工具改过的双语文件读回这个任务'),
            self.anyXliffImportRequested.emit, self.any_xliff)
        for button in (self.export_button, self.supplement_header,
                       self.any_xliff_export, self.any_xliff_import):
            flow.addWidget(button)
        self.technical = TechnicalAttachments(self.identity_column)
        self._connect_grid(self.technical.body)
        line.addWidget(self.technical.header, 0, Qt.AlignmentFlag.AlignTop)

        # 原文就是双语文件（XLIFF / SDLXLIFF / MQXLIFF）时，多两个原样写回的导出。
        self.bilingual_actions = QWidget(self.identity_column)
        self._body.addWidget(self.bilingual_actions)
        bilingual = FlowRow(self.bilingual_actions, spacing=theme_module.SPACE["xs"], fill=False)
        bilingual.setContentsMargins(self._inset - pad, theme_module.SPACE["xs"], self._inset - pad, 0)
        self.bilingual_original = self._quiet(
            "file-code", i18n.tr('原样导出双语文件'), i18n.tr('导出导入时的那份双语文件，不写入译文'),
            lambda: self.bilingualExportRequested.emit(False), self.bilingual_actions)
        self.bilingual_targets = self._quiet(
            "file-code", i18n.tr('导出双语文件并写入译文'), i18n.tr('按原来的双语格式导出，并把当前译文写进去'),
            lambda: self.bilingualExportRequested.emit(True), self.bilingual_actions)
        bilingual.addWidget(self.bilingual_original)
        bilingual.addWidget(self.bilingual_targets)
        self.bilingual_actions.setVisible(False)

        # 只有"为什么现在不能用"才占一行字；平时没有这一行。
        reasons = self._text_block()
        self.any_xliff_reason = self._reason()
        self.bilingual_reason = self._reason()
        reasons.addWidget(self.any_xliff_reason)
        reasons.addWidget(self.bilingual_reason)
        self._body.addWidget(self.technical)

    def _reason(self) -> QLabel:
        label = QLabel("", self.identity_column)
        label.setObjectName("deliveryHint")
        label.setWordWrap(True)
        label.setVisible(False)
        return label

    def _connect_grid(self, grid: TileGrid) -> None:
        grid.openRequested.connect(self.openFileRequested)
        grid.revealRequested.connect(self.revealFileRequested)
        grid.saveCopyRequested.connect(self.saveFileCopyRequested)
        grid.copyPathRequested.connect(self.copyFilePathRequested)
        grid.infoRequested.connect(self.fileInfoRequested)

    def _build_supplements(self) -> None:
        self._supplement_job: str | None = None
        self._supplement_view: dict | None = None
        self._supplement_keys: list[str] = []
        self._research_output_keys: list[str] = []
        self.supplement_body = QWidget(self.identity_column)
        self._body.addWidget(self.supplement_body)
        body = QVBoxLayout(self.supplement_body)
        body.setContentsMargins(self._inset, theme_module.SPACE["md"], self._inset, 0)
        body.setSpacing(theme_module.SPACE["sm"])
        self.delivery_selector = DeliverySelector(DeliverySummaryRow(chevron=False))
        self.delivery_selector.changed.connect(self._sync_supplement_selection)
        body.addWidget(self.delivery_selector)
        self.supplement_button = style_module.ElideButton(i18n.tr('生成所选文件'))
        style_module.set_button(self.supplement_button, "secondary")
        self.supplement_button.setEnabled(False)
        self.supplement_button.clicked.connect(
            lambda: self.supplementRequested.emit(self._supplement_keys))
        body.addWidget(self.supplement_button, 0, Qt.AlignmentFlag.AlignTrailing)
        self.supplement_header.toggled.connect(self.supplement_body.setVisible)
        self.supplement_body.setVisible(False)

    def _build_footer(self, outer: QVBoxLayout) -> None:
        self.footer = DeliveryFooter(self)
        self.footer.download_button.clicked.connect(self.downloadZipRequested.emit)
        self.footer.zip_action.triggered.connect(self.downloadZipRequested.emit)
        self.footer.save_package_action.triggered.connect(self.savePackageRequested.emit)
        self.footer.open_folder_button.clicked.connect(self.openFolderRequested.emit)
        self.footer.deliver_button.clicked.connect(self.deliverRequested.emit)
        self.footer.risk_button.clicked.connect(self.deliverWithRiskRequested.emit)
        self.footer.fix_button.clicked.connect(self.fixBlockingRequested.emit)
        outer.addWidget(self.footer)

    def add_section(self, widget: QWidget) -> None:
        """在右栏末尾接一段页面自己的内容（例如已排除段落）。"""
        self._sections.addWidget(widget)

    # ---- 添加导出格式 ----
    def set_supplements(self, job_id: str | None, view: dict | None) -> None:
        if job_id != self._supplement_job:
            self._supplement_job = job_id
            self._supplement_view = None
            self.supplement_header.setChecked(False)
        # 还没交付过：要什么文件在「准备」页选，这里只给已有交付补格式。
        offered = view is not None and self._model.frozen
        self.supplement_header.setVisible(offered)
        if not offered:
            self.supplement_header.setChecked(False)
        if view is None or view == self._supplement_view:
            return  # A refresh must leave pending chip selections alone.
        self._supplement_view = view
        if not self.delivery_selector.has_choices():
            choices = adapter.delivery_output_choices()
            self._research_output_keys = [item["key"] for item in choices["research_items"]]
            self.delivery_selector.set_choices(choices)
        config = view["config"]
        offered_keys = {item["key"] for item in view["offered"]}
        unavailable = source_reasons(
            is_pdf=view["is_pdf"], is_docx=view["is_docx"],
            is_markdown=view.get("is_markdown"))
        locked = {}
        for key in self.delivery_selector.buttons:
            if key in offered_keys or key in unavailable:
                continue
            if config.get(key):
                locked[key] = i18n.tr('已包含在交付中。')
            else:
                unavailable[key] = i18n.tr('此文件需在翻译前选择。')
        self.delivery_selector.set_research_visible(
            any(config.get(key) for key in self._research_output_keys))
        self.delivery_selector.load(config, unavailable=unavailable, locked=locked, source=view)
        self._sync_supplement_selection()

    def _sync_supplement_selection(self) -> None:
        view = self._supplement_view
        if view is None:
            return
        chosen = self.delivery_selector.config()
        self._supplement_keys = [item["key"] for item in view["offered"] if chosen.get(item["key"])]
        count = len(self._supplement_keys)
        self.supplement_button.setEnabled(bool(count))
        self.supplement_button.setText(i18n.tr_n('生成所选的 {v0} 个文件', count, v0=count) if count
                                       else i18n.tr('生成所选文件'))

    # ---- CAT 交换 ----
    def set_any_xliff_availability(self, segments: int, reason: str = "") -> None:
        """Enable/explain the XLIFF 1.2 export for the current task (#526).

        The reason is a single readable line (never a vague "unavailable"): the
        button is disabled and the line says what is missing.
        """
        ready = int(segments or 0) > 0
        self.any_xliff_export.setEnabled(ready)
        self._set_reason(self.any_xliff_reason, "" if ready else (
            i18n.tr_dynamic(reason) if reason else i18n.tr('还没有可导出的译文段；完成翻译后再导出。')))

    def set_bilingual_dialect(self, dialect: str, *, roundtrip: bool | None = None) -> None:
        """Expose target write-back for XLIFF 1.2, 2.0 and verified SDLXLIFF/MQXLIFF.

        ``roundtrip`` must already be the strict flag: explicit ``True``, and for
        MQXLIFF also a confirmed real namespace declaration. Anything else stays
        read-only and must not look writable.
        """
        known = dialect in {"xliff12", "xliff20", "sdlxliff", "mqxliff"}
        self.bilingual_actions.setVisible(known)
        can_write = dialect == "xliff12" or (known and roundtrip is True)
        self.bilingual_targets.setVisible(can_write)
        if dialect == "sdlxliff" and can_write:
            reason = i18n.tr('经样本集验证的受限双向兼容，未经 Trados Studio 验证；锁定段与含批注段保持只读。')
        elif dialect == "mqxliff" and can_write:
            reason = i18n.tr('经样本验证的受限双向兼容，未经 memoQ 实机验证；锁定段保持只读。')
        elif dialect == "xliff20" and can_write:
            reason = i18n.tr('经合成样本验证的受限双向兼容，未经 Trados / memoQ 实机回读；锁定段与含注释段保持只读。')
        elif can_write or not known:
            reason = ""
        else:
            # #526: never silently hide write-back — say why the action is absent.
            reason = i18n.tr('此格式目前只支持原样导出')
        self._set_reason(self.bilingual_reason, reason)

    @staticmethod
    def _set_reason(label: QLabel, text: str) -> None:
        if label.text() != text:
            label.setText(text)
        label.setVisible(bool(text))

    # ---- 对外只读入口（窗口层、测试共用） ----
    def model(self) -> DeliveryModel:
        return self._model

    def version(self) -> int | None:
        return self._version

    def file_names(self) -> list[str]:
        return [item.name for item in self._model.all_files]

    def file_rows(self) -> list[FileTile]:
        """当前这次交付的全部文件（含收起的技术附件；「将会生成」的不算）。"""
        return [*self.grid.tiles, *self.technical.rows] if self._model.frozen else []

    def row_for(self, name: str) -> FileTile | None:
        return next((row for row in self.file_rows() if row.entry.name == name), None)

    # ---- 应用数据 ----
    def set_book(self, book: Book) -> None:
        if book != self._book:
            self._book = book
            self._apply()

    def set_planned(self, names) -> None:
        """还没交付时，下一次交付会生成哪些文件。"""
        planned = planned_files(names)
        if planned != self._planned:
            self._planned = planned
            self._apply()

    def set_model(self, model: DeliveryModel) -> None:
        """应用新模型；内容没变就只做必要的提示更新，不重建控件。"""
        self._model = model
        self._version = model.version
        signature = model.signature()
        if signature != self._model_signature:
            self._model_signature = signature
            self._sync_broken_notice(model)
            self._sync_original_layout_notice(model)
        self._apply()

    def set_checklist(self, *, active: bool, missing_text: str = "",
                      pending_review: int = 0, blocking_count: int = 0,
                      other_text: str = "") -> None:
        """Update the actionable pre-delivery checklist (untranslated / pending review / blockers)."""
        shown = self.checklist.set_items(
            active=active, missing_text=missing_text,
            pending_review=pending_review, blocking_count=blocking_count,
            other_text=other_text)
        self._checklist_shown = shown

    _checklist_shown = False

    def set_gate(self, *, frozen: bool, diverged: bool, status: str, tone: str,
                 detail: str, deliver_label: str, can_deliver: bool,
                 show_fix: bool, fix_label: str, show_risk: bool,
                 note_enabled: bool, show_gate: bool | None = None) -> None:
        self._gate = (not frozen or diverged) if show_gate is None else show_gate
        self._ready = can_deliver
        self._status = (status, tone, detail)
        self.note_edit.setEnabled(note_enabled)
        self.footer.deliver_button.setText(deliver_label)
        self.footer.deliver_button.setEnabled(can_deliver)
        if show_fix:
            self.footer.fix_button.setText(fix_label)
        self._show_fix, self._show_risk = show_fix, show_risk
        # 文件丢失或校验失败时，上面那条提示已经说了要重新生成，不再说成「又有修改」。
        changed = diverged and not self._model.missing and self._model.integrity
        self.diverged_notice.set_text(i18n.tr(
            '已交付的版本保持不变；工作版本之后又有修改，可以生成新的一版。') if changed else "")
        self._apply()

    _show_fix = _show_risk = False

    def _apply(self) -> None:
        """把书、文件和门禁状态合成页面上的样子。每个控件只在内容变了时才动。"""
        model, frozen = self._model, self._model.frozen
        title = self._book.title() if self._book.filename else (
            model.source_name or self._book.title())
        if self.title_label.fullText() != title:
            self.title_label.setText(title)
        # 书名常是拉丁字母，Qt 会按文字方向把它甩到另一边；这里跟着页面的方向走。
        self.title_label.setAlignment(
            Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
            | (Qt.AlignmentFlag.AlignRight if i18n.is_rtl() else Qt.AlignmentFlag.AlignLeft))
        self.cover_panel.set_book(self._book)
        self._sync_status()

        files = model.content_files if frozen else self._planned
        self.grid.set_entries(files)
        count = len(files)
        self.files_label.setText(
            i18n.tr_n('将生成 {v0} 个文件', count, v0=count) if not frozen
            else i18n.tr('v{v0} 的 {v1} 个文件', v0=model.version, v1=count)
            if self._gate and model.version is not None else count_label(count))
        self.files_label.setVisible(bool(count))
        self.grid.setVisible(bool(count))
        self.empty_state.setVisible(not count and not (frozen and model.technical))
        self.technical.set_group(model.technical)

        self.note_edit.setVisible(self._gate)
        self.export_button.setVisible(self._gate)
        self.footer.apply(frozen=frozen, gate=self._gate, show_fix=self._show_fix,
                          show_risk=self._show_risk)
        self.footer.set_download_blocked(
            bool(model.missing) or (frozen and not model.integrity))
        hint = self._footer_hint(model)
        if self.footer.hint.fullText() != hint:
            self.footer.hint.setText(hint)
        self._sync_tab_order()

    def _sync_status(self) -> None:
        model = self._model
        delivered = (i18n.tr('已交付 v{v0}', v0=model.version) if model.version is not None
                     else i18n.tr('已交付'))
        status, tone, detail = self._status
        if model.frozen and (model.broken_count or not model.integrity):
            # 文件有问题时不能还写着绿色的「已交付」。
            count = model.broken_count
            self.status_label.set_status(
                delivered, "attention", detail,
                facts=(moment_text(model.created_at),
                       i18n.tr_n('{v0} 个文件缺失或未通过校验', count, v0=count) if count
                       else i18n.tr('未通过校验')))
            return
        if model.frozen and not self._gate:
            tone = "attention" if model.skipped else "done"
            self.status_label.set_status(delivered, tone,
                                         facts=(moment_text(model.created_at), i18n.tr_dynamic(model.note)))
            return
        segments = i18n.tr("{v0} 段", v0=f"{self._book.segments:,}") if self._book.segments else ""
        clear = i18n.tr('必须处理的问题已清零') if self._ready and not self._show_fix else ""
        # 检查清单已分行列出未译、待审和阻断项时，状态行不再重复堆砌同一批文字。
        visible_detail = "" if (self._checklist_shown and self._gate) else detail
        self.status_label.set_status(status or "—", tone, visible_detail, facts=(segments, clear))

    def _footer_hint(self, model: DeliveryModel) -> str:
        if self._gate:
            following = (model.version or 0) + 2
            return i18n.tr('生成后这一版不再改动，以后的修改会存成 v{v0}。', v0=following)
        sizes = [item.size for item in model.content_files]
        total = shown_size(sum(sizes)) if sizes and None not in sizes else ""
        if not total:
            return count_label(len(sizes))
        if model.technical is not None:
            return i18n.tr('{v0} 个文件，共 {v1}；另有 {v2} 个技术附件',
                           v0=len(sizes), v1=total, v2=model.technical.count)
        return i18n.tr_n('{v0} 个文件，共 {v1}', len(sizes), v0=len(sizes), v1=total)

    def _sync_broken_notice(self, model: DeliveryModel) -> None:
        """缺失的和未通过校验的都点名；状态行的数字要能在这里对上。"""
        def names(files) -> str:
            shown = _list_separator().join(item.name for item in files[:3])
            return shown if len(files) <= 3 else shown + i18n.tr(" 等 {v0} 个", v0=len(files))

        missing, damaged = model.missing, model.damaged
        if missing and damaged:
            text = i18n.tr(
                '磁盘上找不到：{v0}；未通过校验：{v1}。交付后的版本不可修改，请重新生成交付或从备份恢复。',
                v0=names(missing), v1=names(damaged))
        elif missing:
            text = i18n.tr(
                '有 {v0} 个交付文件在磁盘上找不到（{v1}）：交付后的版本不可修改，请重新生成交付或从备份恢复。',
                v0=len(missing), v1=names(missing))
        elif damaged:
            text = i18n.tr(
                '有 {v0} 个交付文件未通过校验（{v1}）：内容和交付时的记录不一致，请重新生成交付或从备份恢复。',
                v0=len(damaged), v1=names(damaged))
        elif model.frozen and not model.integrity:
            text = i18n.tr('交付文件的完整性校验未通过：文件内容与记录不一致，请重新生成交付。')
        else:
            text = ""
        self.notice.set_text(text)

    def _sync_original_layout_notice(self, model: DeliveryModel) -> None:
        from ..tabular.pipeline import is_tabular_filename  # noqa: PLC0415

        lines = []
        if is_tabular_filename(model.source_name or self._book.filename):
            lines.append(i18n.tr('原格式文件请用命令行导出（folith export）。'))
        if model.skipped:
            lines.append(i18n.tr('这一版没有生成 {v0}，原因记在技术附件的交付清单里。',
                                 v0=_list_separator().join(model.skipped)))
        if model.original_layout_note:
            lines.append(model.original_layout_note)
        lines.extend(note for note in model.renderer_notes
                     if note.strip() and note not in lines)
        self.original_layout_notice.set_tone(
            "warn" if model.skipped or model.original_layout_status in {"empty", "skipped"} else "info")
        self.original_layout_notice.set_text("\n".join(lines))

    def _sync_tab_order(self) -> None:
        """键盘顺序 = 视觉顺序：检查清单 → 文件 → 说明 → 安静按钮 → 展开的内容 → 底栏。"""
        chain: list[QWidget] = [
            self.locate_missing, self.open_review_button, self.inspect_blocking_button,
        ]

        def add_tiles(grid: TileGrid) -> None:
            for tile in grid.tiles:
                chain.append(tile)
                chain.extend(button for button in (tile.open_button, tile.more_button) if button)

        add_tiles(self.grid)
        chain.extend((self.note_edit, self.export_button, self.supplement_header, self.any_xliff_export,
                      self.any_xliff_import, self.technical.header, self.bilingual_original,
                      self.bilingual_targets))
        add_tiles(self.technical.body)
        chain.extend((self.supplement_button, self.footer.risk_button, self.footer.open_folder_button,
                      self.footer.split.main, self.footer.split.arrow, self.footer.fix_button,
                      self.footer.deliver_button))
        signature = tuple(id(widget) for widget in chain)
        if signature == getattr(self, "_tab_signature", None):
            return  # 控件没变就不重排焦点链（每秒刷新时不制造无谓的链重建）
        self._tab_signature = signature
        for first, second in zip(chain, chain[1:]):
            QWidget.setTabOrder(first, second)

    def _sync_width(self) -> None:
        """内容列最宽 MAX_WIDTH，窄窗口下左右留边——不靠布局的 sizeHint 猜。"""
        available = max(360, self.width() - 2 * theme_module.SPACE["md"])
        width = min(self.MAX_WIDTH, available)
        if self._column.width() != width or self._column.minimumWidth() != width:
            self._column.setFixedWidth(width)
        # 折行文字的高度随宽度变，滚动区只认最小高度：不写明，提示条一出现下面就会叠在一起。
        needed = self._column.layout().totalHeightForWidth(width)
        if needed > 0 and self._column.minimumHeight() != needed:
            self._column.setMinimumHeight(needed)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if watched is self._column and event.type() == QEvent.Type.LayoutRequest:
            self._sync_width()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_width()

    # ---- 窗口层直接驱动的控件 ----
    @property
    def deliver_button(self) -> QPushButton:
        return self.footer.deliver_button

    @property
    def fix_button(self) -> QPushButton:
        return self.footer.fix_button

    @property
    def risk_button(self) -> QPushButton:
        return self.footer.risk_button

    @property
    def save_package_action(self):
        return self.footer.save_package_action

    @property
    def download_button(self) -> QPushButton:
        return self.footer.download_button

    @property
    def open_folder_button(self) -> QPushButton:
        return self.footer.open_folder_button

    @property
    def cover(self):
        return self.cover_panel.cover
