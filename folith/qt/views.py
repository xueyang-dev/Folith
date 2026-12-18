"""Home (task library) and workbench (multi-segment editing) views.

Design rules that come from the Beta acceptance list:

* the segment list is a *virtual* list: one editor exists for the current
  segment, so a 200-segment or 10,000-character document does not create
  hundreds of heavy edit widgets;
* a background refresh never rebuilds the editor that is being typed into, and
  never clears the selection, the cursor, the undo history or the uncommitted
  text;
* an uncommitted edit is written to the core's draft file (so a crash, a task
  switch or a quit cannot lose it) and is restored when the segment is reopened.
"""
from __future__ import annotations

import dataclasses
import time
from bisect import bisect_left
from collections import OrderedDict, defaultdict

from PySide6.QtCore import (QEvent, QItemSelection, QItemSelectionModel, QMargins,
                            QRect, QRectF, QSize, QTimer, Qt, Signal)
from PySide6.QtGui import (QAction, QFontMetrics, QPainter,
                           QTextLayout)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFrame,
    QGridLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMenu, QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QTableView, QTableWidget, QTableWidgetItem,
    QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from . import i18n, open_deferral, platform_ui, update_pill
from . import adapter, xliff_io, locate_guard, render_guard
from folith.engine import tm_snapshot
from folith.workbench_rows import DOMAINS as _DOMAIN_NAMES
from . import components
from . import motion
from . import icons
from . import preferences, qa_row_marker
from . import delivery_panel
from .activity_panel import ActivityPanel
from .cases_panel import CasesPanel
from .followup_panel import FollowupPanel
from .outline_panel import OutlinePanel, reason_text as outline_reason_text
from .pdf_panel import PdfPanel
from .qa_panel import QAPanel
from .report_panel import ReportPanel
from .concordance_panel import ConcordancePanel
from .review_panel import ReviewPanel
from .source_panel import SourcePanel
from .terms_panel import TermsPanel
from .setup_panel import TaskSetupPanel
from .task_details_panel import TaskDetailsPanel
from .stagebar import StageBar
from . import stage as stage_model
from . import status_voice
from folith.application.next_step import next_step_for_row
from . import style as style_module
from .status_text import stalled_minutes as _stalled_minutes
from .status_text import start_button_label
from .terminology_conflicts import (TERMINOLOGY_CONFLICT_KINDS,
                                    terminology_conflict_kind,
                                    terminology_conflict_label)
from . import theme as theme_module
from . import segment_assist, segment_lock_ui
from . import note_save
from . import segment_editor
from . import tm_propagation
from .segment_table import SegmentTableModel
from .style import Card, Chip

DRAFT_AUTOSAVE_MS = 1500

#: 核心运行视图里"正在占用管线"的状态（头部进度条与暂停/取消按钮只在这些状态出现）。
#: 可以请求暂停的运行状态（核心在当前操作结束后暂停）。
PAUSABLE_STATUSES = frozenset({"running", "waiting_external", "starting", "resume_requested"})
RUNNING_STATUSES = frozenset({"running", "pausing", "cancelling", "resume_requested",
                              "starting", "queued", "waiting_external", "waiting_manual"})
# Re-validating the whole delivery (every segment, every finding) costs ~240 ms
# on a 400-segment job.  It must not run on every background poll tick, so it is
# throttled; explicit actions and terminal state changes still force it.
DELIVERY_REFRESH_SECONDS = 5.0
#: Same state object as the last validation: only a slow safety re-check.
DELIVERY_IDLE_REFRESH_SECONDS = 60.0
# Even a forced refresh is rate-limited this much, so bursts collapse.
DELIVERY_FORCE_FLOOR_SECONDS = 1.0


# 当前主题由样式层持有（`folith.qt.style`）；这里保留同名入口，视图与测试
# 继续用 `views.current_theme()`，但只有一个真值。
def current_theme() -> str:
    return style_module.current_theme()


def set_current_theme(name: str) -> None:
    style_module.set_current_theme(name)


#: 任务表单元格对齐：文字列左对齐（与表头同一侧），计数与时间右对齐。
#: 值保持 `AlignmentFlag`（**不要** `int(...)`）：PySide6 里 `setTextAlignment(int)`
#: 是已弃用重载，会逐次调用打 DeprecationWarning。
ALIGN_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
ALIGN_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def _tone_color(tokens: dict, tone: str) -> str:
    key = {"ok": "success", "warn": "warning", "danger": "danger",
           "info": "accent", "brand": "brand-ink"}.get(tone, "text-secondary")
    return tokens.get(key, tokens["text-secondary"])


#: 界面标签 -> 核心 `translation_visible_indexes` 认识的取值。
#: 界面写 "待审校"，核心只认 "待审"；传错标签不会报错，只是**静默不过滤**。
STATUS_FILTER_VALUES = {"全部": "全部", "待审校": "待审", "已审校": "已审校", "已锁定": "已锁定"}


#: 状态措辞的唯一出口（2026-11-04 审校 F4）。两张表和判定都搬到了
#: `folith.qt.status_voice`；这里保留同名别名，因为既有测试与外部探针读的是
#: `views.TASK_STATUS_TONES` / `views.RUNTIME_STATUS_TONES`。
TASK_STATUS_TONES = status_voice.TASK_STATUS_TONES
RUNTIME_STATUS_TONES = status_voice.RUNTIME_STATUS_TONES
status_tone_for_label = status_voice.tone_for_label


def _status_tone(row) -> str:
    """任务状态 -> 旧词汇色调（供状态列与芯片共用）。

    运行状态**不再**在这里抢走任务语气：跑完一次翻译不等于任务做完（F4）。
    需要五种语气时用 :func:`status_voice.voice_for_row`。
    """
    return status_voice.voice_for_row(row).qss_state


def _elide(text: str, limit: int = 90) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _fit_lines(text: str, font, width: int, lines: int = 2) -> str:
    """把一段文字排成最多 ``lines`` 行，放不下的部分在最后一行尾省略。

    F8：卡片上的文件名原来在窄玻璃条里做中间省略，只剩头尾几个字符，相似文件分不清。
    现在文字在纸页下方、按 13–14px 排两行，第二行放不下的用「…」收尾。
    """
    metrics = QFontMetrics(font)
    flat = " ".join(str(text or "").split()) or "—"
    width = max(40, int(width))
    if metrics.horizontalAdvance(flat) <= width:
        return flat
    rows: list[tuple[int, int]] = []
    layout = QTextLayout(flat, font)
    layout.beginLayout()
    try:
        while len(rows) < max(1, lines):
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            rows.append((line.textStart(), line.textLength()))
    finally:
        layout.endLayout()
    if not rows:
        return metrics.elidedText(flat, Qt.TextElideMode.ElideRight, width)
    out: list[str] = []
    consumed = 0
    for index, (start, length) in enumerate(rows):
        chunk = flat[start:start + length]
        consumed = start + length
        last = index == len(rows) - 1
        if last and consumed < len(flat):
            chunk = metrics.elidedText(flat[start:], Qt.TextElideMode.ElideRight, width)
        out.append(chunk.strip())
    return "\n".join(out)


# ================= 交付资产清单 =================
# 交付文件的分类、大小换算与时间格式只有一份真值：:mod:`delivery_panel`（内容优先：
# 译文 / 双语对照 / 术语表 / 技术与追溯附件）。这里保留两个薄别名，旧调用点与既有
# 用例不必同时改；新代码请直接用 ``delivery_panel`` 里的函数。
_human_size = delivery_panel.human_size
_frozen_at_label = delivery_panel.local_stamp


def _row_percent(row) -> int | None:
    """从进度/状态文案里取出百分比（"正在翻译 · 63%"），没有就返回 None。"""
    import re

    runtime = getattr(row, "runtime", {}) or {}
    total = int(runtime.get("total_units") or 0)
    if total > 0:
        return max(0, min(100, round(100 * int(runtime.get("completed_units") or 0) / total)))
    saved = getattr(row, "progress_percent", None)
    if saved is not None:
        return max(0, min(100, int(saved)))
    for text in (getattr(row, "progress_label", ""), getattr(row, "status_label", "")):
        match = re.search(r"(\d{1,3})\s*%", str(text or ""))
        if match:
            return max(0, min(100, int(match.group(1))))
    return None


def library_run_view(row) -> tuple[str, str]:
    """Same runtime colour semantics as the workbench, from lightweight reads."""
    status = getattr(row, "runtime_status", "")
    note = i18n.tr_dynamic(row.status_label)
    if status == "stalled":
        note = i18n.tr('暂无运行信号')
    elif status == "failed":
        note = i18n.tr('步骤失败') + (" · " + row.error if row.error else "")
    elif status in ("paused", "interrupted", "cancelled", "idle_incomplete"):
        note = i18n.tr_dynamic({"paused": "已暂停", "interrupted": "上次运行已中断",
                                "cancelled": "任务已取消", "idle_incomplete": "未完成"}[status])
    tone, line = run_status_view(
        {"status": status, "runtime": getattr(row, "runtime", {})},
        note=note, running=row.active,
        completed=0, total=0, unit="",
        job_id=str(getattr(row, "job_id", "") or ""))
    return tone, line or i18n.tr_dynamic(row.status_label)


def translation_source_label(pair, *, human_edited: bool):
    """Describe where the current translation came from (#107).

    Returns ``(label, status_note)``.  A context-conflicted TM hit is never
    described as "matched and reused": it is a suggestion, and the note says
    whether the suggestion has already passed independent review or is still
    waiting for confirmation.
    """
    pair = pair if isinstance(pair, dict) else {}
    status = str(pair.get("review_status") or "")
    tm_conflict = bool(pair.get("tm_context_conflict")) \
        or status.startswith("reviewed_context_conflict") \
        or status == "tm_context_conflict"
    if human_edited:
        return i18n.tr("人工修改"), ""
    if tm_conflict:
        if pair.get("reviewed"):
            return (i18n.tr("翻译记忆（同原文，上下文不同，已独立审校）"),
                    i18n.tr('翻译记忆仅作建议，已独立审校'))
        return (i18n.tr("翻译记忆（同原文，上下文不同，待确认）"),
                i18n.tr('翻译记忆仅作建议，待确认'))
    if pair.get("from_tm"):
        return i18n.tr("翻译记忆（已匹配并复用）"), i18n.tr('来自翻译记忆')
    return i18n.tr("机器翻译"), ""


def _segment_status_tone(row) -> str:
    """一段的状态语气（theme.STATUS_TONES）：已审校 = 完成；草稿基于旧译文 = 需处理；
    待翻译 / 已排除 = 未开始；其余（待审校、人工修改）= 进行中。

    判定在 :func:`status_voice.voice_for_segment`，与任务卡片、项目页共用同一套语气。
    """
    return status_voice.voice_for_segment(row).tone


def _row_format(row) -> str:
    name = str(getattr(row, "filename", "") or "")
    suffix = name.rsplit(".", 1)[-1] if "." in name else ""
    return suffix.upper()[:4] if suffix else ""


#: 左栏（原页 / 术语）打开时，检查器让位的宽度阈值（F13，2026-11-04 审校）。
#: 原来的 1200 太窄：1440 宽的窗口里打开左栏，检查器仍占着约 350px，网格被挤到
#: 每段 5–7 行，而检查器下半部分是空的。宽于一屏时二选一：看原页就不看检查器。
INSPECTOR_YIELD_WIDTH = 1500


def _card_signature(row: adapter.JobRow) -> tuple:
    """Fields that change what a task card paints (#654 card-diff key).

    The current theme (light/dark) is part of it: card tint and night dim are baked
    in at construction, so a theme switch must rebuild the card instead of reusing
    the old brightness.  ``row.runtime`` feeds the run line, so it is folded in
    too (rendered as a stable string; the dict itself is not hashable).
    """
    return (
        row.job_id, row.filename, row.project_id, row.segment_count,
        row.updated_at, row.status_label, row.runtime_status, row.active,
        row.progress_label, row.progress_percent, row.attention_count,
        row.attention_tone, row.error, row.snapshot_version, row.diverged,
        row.target_lang, style_module.night_mode(),
        repr(sorted((row.runtime or {}).items())),
    )


class _TaskCard(QFrame):
    """封面、文件名和状态组成一张任务卡。悬停只抬起纸页，文字保持原位。

    卡片与表格共用选择状态，单击选中、双击打开。
    """

    clicked = Signal(str)
    activated = Signal(str)
    attentionRequested = Signal(str)
    #: 卡片宽度范围（px）：列数 = 可用宽度能放下几张；再宽只会让书面变成海报。
    MIN_WIDTH = 180
    #: 236 → 200：与 `ASPECT` 一起把卡片高度收回来（980×640 下第一张卡要完整可见）。
    MAX_WIDTH = 236
    #: 书面四周给投影与抬起留的空间。
    PAD = QMargins(8, 8, 8, 12)
    #: 书面的高 / 宽。F8 把文字移到纸页下方之后整卡变高，980×640 下第一张卡会掉出
    #: 首屏（qt_trial_feedback_test）；比例收到 1.14、上限 200 把高度还回去。
    ASPECT = 1.34
    LIFT = 6

    def __init__(self, row: adapter.JobRow, *, tone: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("coverTile")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.job_id = row.job_id
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(row.title or "")
        # 卡片视图是默认视图：纯键盘用户必须能用 Tab 进到卡片、方向键换卡、回车打开。
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(row.title or "")
        self._selected = False
        self._lift = 0.0
        self.setProperty("selected", "false")
        self._motion = motion.Motion(self)

        unreadable = bool(str(getattr(row, "error", "") or "").strip())
        self.paper = components.CoverArt(self, faded=unreadable)
        self.paper.set_document(row.filename, row.segment_count)
        # F9：文字已经移到纸页下方，底部那两层磨砂玻璃 / 暗色蒙层只会把纸染脏；
        # 夜间再把白纸压暗（全屏约 5.8% 的像素亮度 >200，看久了刺眼）。
        self.paper.set_glass_enabled(False)
        self.paper.set_night_dim(0.85 if style_module.night_mode() else 0.0)
        self.paper.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        # ---- 纸页**下**方的文字（F8） ---------------------------------------
        # 2026-11-04 审校 F8：文字压在模糊正文上，17px 的文件名被省略成
        # 「Why Lon…ce.docx」，相似文件根本分不清；F9 又指出夜间的白色蒙层把标题区染脏。
        # 现在纸页保持干净，文件名/元信息/状态排在纸页下方，像书架上一本书的标签；
        # 文字离开纸面后，那层磨砂玻璃与暗色蒙层都不再需要。
        self.text_panel = QWidget(self)
        self.text_panel.setObjectName("coverText")
        self.text_panel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text = QVBoxLayout(self.text_panel)
        text.setContentsMargins(2, 0, 2, 0)
        text.setSpacing(2)
        self._title_text = row.title or i18n.tr("未命名任务")
        self.title = QLabel()
        self.title.setObjectName("coverTitle")
        self.title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # 文件名最多两行，超出部分在第二行尾省略（13–14px，见 style 的 name 角色）。
        style_module.set_text_role(self.title, "name")
        self._apply_title_text()
        meta_parts = [part for part in (
            _row_format(row),
            i18n.tr("{v0} 段", v0=f"{row.segment_count:,}") if row.segment_count else "",
            components.relative_time(row.updated_at),
        ) if part]
        self.meta = style_module.ElideLabel(" · ".join(meta_parts) or "—",
                                            mode=Qt.TextElideMode.ElideRight)
        self.meta.setObjectName("coverMeta")
        self.meta.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        style_module.set_text_role(self.meta, "meta")

        run_tone, run_line = library_run_view(row)
        # 语气只看**任务**状态（F4）：运行跑完了不等于任务做完了。运行失败 / 停滞
        # 仍然把语气往上推，但 "completed" 不再把「待审校」染成绿色。
        voice = status_voice.voice_for_row(row, run_line=run_line, run_state=run_tone,
                                           progress=_row_percent(row))
        tone = voice.qss_state
        dot = components.StatusDot(theme_module.STATUS_TONES[voice.tone], hollow=False)
        percent = voice.progress
        status_text = voice.label
        if row.active and percent is not None and f"{percent}%" not in status_text:
            status_text = f"{status_text} · {percent}%"
        self.status_label = style_module.ElideLabel(status_text, mode=Qt.TextElideMode.ElideRight)
        self.status_label.setObjectName("coverStatus")
        self.status_label.setProperty("state", tone)
        status_row = QHBoxLayout()
        text.addLayout(status_row)
        status_row.setSpacing(6)
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self.status_label, 1)
        text.addWidget(self.title)
        text.addWidget(self.meta)
        text.addSpacing(2)
        self.progress = None
        if percent is not None:
            # 进度条的颜色跟"这次运行"走，但任务还没做完时不许是绿色的：满格绿条
            # 配一个「待审校」正是 F4 里"读起来像已经好了"的那一条。
            bar_state = run_tone
            if bar_state in ("done", "idle") and voice.tone != status_voice.DONE:
                bar_state = {"attention": "stalled", "error": "failed",
                             "active": "running"}.get(voice.tone, run_tone)
            self.progress = components.ProgressLine(percent, token=components.PROGRESS_TONES[bar_state])
            text.addSpacing(4)
            text.addWidget(self.progress)
        self._voice = voice

        # 问题数：浮在纸页右上角，单独可点。
        self._next_step = next_step_for_row(row)
        self.setProperty("nextTarget", self._next_step["target"])
        self.attention = CheckStatusButton(self)
        self.attention.set_count(row.attention_count, row.attention_tone or "warning")
        self.attention.setVisible(bool(row.attention_count))
        self.attention.clicked.connect(lambda: self.attentionRequested.emit(self.job_id))
        self.setAccessibleDescription(" · ".join(meta_parts + [status_text]) + (
            " · " + i18n.tr('需要处理 · {v0}', v0=row.attention_count) if row.attention_count else ""))
        # 兼容旧接口：状态芯片仍然存在（外部/测试会读它的文案），但不再显示。
        self.chip = Chip(_elide(i18n.tr_dynamic(row.status_label) or "—", 12), tone)
        self.chip.setParent(self)
        self.chip.setVisible(False)
        self.set_tile_width(self.MIN_WIDTH + 20)

    # ---- 尺寸与摆放 -------------------------------------------------------
    #: 纸页与下方文字之间的间距。
    TEXT_GAP = 10
    #: 文件名最多显示的行数（F8：两行折行，不再省略成头尾几个字符）。
    TITLE_LINES = 2
    #: 纸页下方文字块的估算高度（两行标题 + 元信息 + 状态行 + 两处间距）。
    #: 卡片按高度收窄时要把它算进去，否则"第一排整张看见"会被文字块顶掉。
    TEXT_BLOCK = 68

    @classmethod
    def _paper_height(cls, inner: int) -> int:
        return round(max(40, inner) * cls.ASPECT)

    def _text_height(self) -> int:
        layout = self.text_panel.layout()
        if layout is not None:
            layout.activate()
        return max(24, self.text_panel.sizeHint().height())

    def _apply_title_text(self) -> None:
        width = max(40, getattr(self, "_inner_width", self.MIN_WIDTH) - 4)
        text = _fit_lines(self._title_text, self.title.font(), width, self.TITLE_LINES)
        if self.title.text() != text:
            self.title.setText(text)
        # 始终占两行高：同类卡片高度一致，网格不会因为一个短名字参差。
        self.title.setFixedHeight(
            self.TITLE_LINES * max(12, self.title.fontMetrics().lineSpacing()))

    def set_tile_width(self, width: int) -> None:
        inner = max(60, width - self.PAD.left() - self.PAD.right())
        self._inner_width = inner
        self._apply_title_text()
        height = (self.PAD.top() + self._paper_height(inner) + self.TEXT_GAP
                  + self._text_height() + self.PAD.bottom())
        self.setFixedSize(width, height)
        self._place()

    def setFixedWidth(self, width: int) -> None:  # noqa: N802 - keeps HomeView's call sites
        self.set_tile_width(width)

    def _paper_rect(self) -> QRect:
        rise = round(self.LIFT * self._lift)
        inner = max(60, self.width() - self.PAD.left() - self.PAD.right())
        return QRect(self.PAD.left(), self.PAD.top() - rise, inner, self._paper_height(inner))

    def _cover_rect(self) -> QRect:
        """兼容旧名：投影与选中描边围绕纸页（文字在纸下方，不参与描边）。"""
        return self._paper_rect()

    def _place(self) -> None:
        rect = self._paper_rect()
        self.paper.setGeometry(rect)
        inner = max(60, self.width() - self.PAD.left() - self.PAD.right())
        self.text_panel.setGeometry(self.PAD.left(),
                                    self.PAD.top() + self._paper_height(inner) + self.TEXT_GAP,
                                    inner, self._text_height())
        if self.attention.isVisibleTo(self):
            hint = self.attention.sizeHint()
            # 右上角：纸页上方没有文字，角标不会压住文件名（试用反馈 41 号，整改 H3）。
            self.attention.move(rect.right() - hint.width() - 8, rect.top() + 8)
            self.attention.raise_()
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._place()

    def _set_lift(self, value: float) -> None:
        self._lift = float(value)
        self.paper.set_lift(self._lift)
        self._place()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        """投影（没有卡片外框，层次只靠文档自己的影子）与选中 / 焦点描边。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self._cover_rect())
        lift = max(0.0, self._lift)
        radius = self.paper.radius()
        style_module.paint_elevation(painter, rect.translated(0, 2 * lift), radius,
                                     "cover", strength=1.0 + 0.35 * lift)
        if self._selected or self.hasFocus():
            style_module.paint_selection_ring(painter, rect, radius)
        painter.end()

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().focusOutEvent(event)
        self.update()

    def set_selected(self, selected: bool) -> None:
        if selected == self._selected:
            return
        self._selected = selected
        self.setProperty("selected", "true" if selected else "false")
        self.update()

    # ---- 书面的手感：悬停抬起、按下略沉、松开回到悬停 -------------------------
    def _lift_to(self, value: float, kind: str = "select") -> None:
        self._motion.animate("paper-lift", self._lift, value, self._set_lift, kind=kind)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._lift_to(1.0, "local")
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._lift_to(0.0, "local")
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._lift_to(-0.3)
            self.clicked.emit(self.job_id)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._lift_to(1.0 if self.underMouse() else 0.0)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(self.job_id)
        super().mouseDoubleClickEvent(event)

    #: 方向键换卡：由 HomeView 接上（它知道卡片的顺序与列数）。
    navigate = Signal(str, int)

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 键盘焦点到了哪张卡，哪张卡就是选中项（与表格"当前行即选中行"同一条规则）。
        self.clicked.emit(self.job_id)
        super().focusInEvent(event)
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.activated.emit(self.job_id)
            event.accept()
            return
        if key == Qt.Key.Key_Space:
            self.clicked.emit(self.job_id)
            event.accept()
            return
        steps = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: -100,
                 Qt.Key.Key_Down: 100}
        if key in steps:
            self.navigate.emit(self.job_id, steps[key])
            event.accept()
            return
        super().keyPressEvent(event)


HOME_SORTS = (("最近更新", "updated"), ("最早更新", "oldest"),
              ("按名称", "name"), ("按状态", "status"))


def sort_job_rows(rows: list[adapter.JobRow], key: str) -> list[adapter.JobRow]:
    """首页排序。运行中的任务始终排在最前；同一键下保持原顺序（稳定排序）。"""
    rows = list(rows)
    if key == "oldest":
        rows.sort(key=lambda row: row.updated_at or "")
    elif key == "name":
        rows.sort(key=lambda row: (row.title or row.filename or "").casefold())
    elif key == "status":
        rows.sort(key=lambda row: row.status_label or "")
    else:
        rows.sort(key=lambda row: row.updated_at or "", reverse=True)
    rows.sort(key=lambda row: not row.active)
    return rows


class HomeView(QWidget):
    #: #654: below this many tasks every card is materialized (normal libraries);
    #: above it only the rows near the viewport are, and hidden pages release them.
    CARD_VIRTUALIZE_MIN = 48

    """任务库：品牌栏 + 指标芯片 + 状态化任务表 + 空状态。"""

    importRequested = Signal()
    openRequested = Signal(str)
    openStepRequested = Signal(str, str)
    checkRequested = Signal(str)
    deleteRequested = Signal(str)
    refreshRequested = Signal()
    #: 侧栏「任务库」：从项目页 / 术语页回到任务库。
    tasksRequested = Signal()
    manageProjectsRequested = Signal()
    moveToProjectRequested = Signal(list)
    privacyModeToggled = Signal(bool)
    privacyBadgeClicked = Signal()
    settingsRequested = Signal()
    connectionRequested = Signal()          # 侧栏连接状态芯片：打开逐项状态的浮窗
    #: 文档被拖进来、且至少有一个格式能导入（只带能导入的路径）。
    filesDropped = Signal(list)

    COLUMNS = ("文档", "状态", "目标语言", "段落", "更新时间")
    #: 侧栏品牌字标的逻辑高度（px）。Golden Gate 版式里它在侧栏左下角、设置按钮左侧。
    LOGO_HEIGHT = 48
    #: 侧栏宽度（px）。
    SIDEBAR_WIDTH = 240

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[adapter.JobRow] = []
        self._last_row_count = 0
        #: 脚注上的"覆盖消息"（读列表失败之类）。为空时脚注显示选中摘要。
        self._status_override = ""

        # ---- 品牌（Golden Gate：移到侧栏左下角，与设置按钮同一行） ---------------
        from . import branding  # noqa: F401 - _refresh_logo 用

        self._logo_label = QLabel()
        self._logo_theme = ""
        self._refresh_logo()

        # ---- 侧栏动作（全部是真实入口，不放没实现的导航） -------------------
        # 「导入文档」是侧栏顶部唯一的实心按钮：任务库的第一动作。
        self.import_button = style_module.ElideButton(i18n.tr('导入文档'))
        style_module.set_button(self.import_button, "primary")
        self.import_button.setIcon(icons.icon("upload", 16, "text-on-hero"))
        self.import_button.setIconSize(QSize(16, 16))
        # 40px 高、14/600：侧栏里最重的一块，但不压过字标（阶段 1 画布）。
        # 高度写在样式表里：QSS 的 min-height 会盖过 setFixedHeight（38 + 上下 1px 边 = 40）。
        self.import_button.setStyleSheet(
            "font-size: 14px; font-weight: 600; padding: 0 10px; min-height: 38px; max-height: 38px;")
        self.import_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_button.clicked.connect(self.importRequested.emit)
        style_module.fit_button(self.import_button, max_width=self.SIDEBAR_WIDTH - 24)

        def nav_button(label: str, icon_name: str, *, checkable: bool = False) -> QPushButton:
            button = components.nav_item(label, icon_name, checkable=checkable)
            # 侧栏是固定宽度：长语言（英/俄/阿）必须省略显示，否则按钮被截断
            style_module.fit_button(button, max_width=self.SIDEBAR_WIDTH - 24)
            return button

        # 侧栏是窗口级的导航：任务库 / 项目 / 项目两页共用（窗口通过
        # :meth:`take_sidebar` 把它放到页面栈左侧），当前页由 :meth:`set_current_nav` 点亮。
        self.tasks_button = nav_button(i18n.tr('任务库'), "projects", checkable=True)
        self.tasks_button.setChecked(True)
        self.tasks_button.clicked.connect(self.tasksRequested.emit)
        self.manage_projects_button = nav_button(i18n.tr('项目'), "folder", checkable=True)
        self.manage_projects_button.setToolTip(
            i18n.tr('项目：术语库、翻译记忆和待确认的候选术语都在项目里'))
        self.manage_projects_button.clicked.connect(self.manageProjectsRequested.emit)
        # 待审核的候选术语总数：角标挂在「项目」上（原来的「术语与翻译记忆」页并进了项目）。
        self.pending_badge = components.CountBadge("", "info", self.manage_projects_button)
        self.pending_badge.setVisible(False)
        self.manage_projects_button.installEventFilter(self)
        self._nav_buttons = {"tasks": self.tasks_button,
                             "projects": self.manage_projects_button}

        # 设置：侧栏左下角的圆形按钮（文案仍然是「设置…」，作为无障碍名称与提示）。
        self.settings_button = QToolButton()
        self.settings_button.setObjectName("roundButton")
        self.settings_button.setText(i18n.tr('设置…'))
        self.settings_button.setToolTip(i18n.tr('设置…'))
        self.settings_button.setAccessibleName(i18n.tr('设置…'))
        self.settings_button.setIcon(icons.icon("settings", 16, "text-secondary"))
        self.settings_button.setIconSize(QSize(16, 16))
        self.settings_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.clicked.connect(self.settingsRequested.emit)

        # 「最近项目」：真实的项目分组，点一下 = 只看这个项目的任务（与页头的项目筛选同源）。
        self.project_nav_label = QLabel(i18n.tr('最近项目'))
        self.project_nav_label.setObjectName("navSection")
        # 与导航文字左缘对齐（按钮左内边距 12 + 1px 透明边）。
        self.project_nav_label.setContentsMargins(theme_module.SPACE["md"] + 1, 0, 0, 0)
        self.project_nav_label.setVisible(False)
        self.project_nav_box = QVBoxLayout()
        self.project_nav_box.setContentsMargins(0, 0, 0, 0)
        self.project_nav_box.setSpacing(theme_module.SPACE["xxs"])
        self._project_nav_buttons: dict[str, QPushButton] = {}

        # ---- 侧栏底部：引擎状态条 + 品牌行（字标 + 设置） ---------------------
        self.engine_dot = QLabel()
        self.engine_dot.setObjectName("engineDot")
        self.engine_dot.setFixedSize(8, 8)
        # ⚠️ 属性名是 **state** 不是 tone：`QLabel[tone="…"]` 是 chip 的全局属性选择器，
        # 同名会让这个点套上 chip 的底色/描边/padding（详见 style.py 的说明）。
        self.engine_dot.setProperty("state", "warn")
        self.engine_label = style_module.ElideLabel(i18n.tr('未配置'), mode=Qt.TextElideMode.ElideRight)
        self.engine_label.setObjectName("engineState")
        self.engine_model = style_module.ElideLabel("", mode=Qt.TextElideMode.ElideRight)
        self.engine_model.setObjectName("engineModel")
        self.engine_model.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.engine_model.setVisible(False)
        engine_card = QFrame()
        engine_card.setObjectName("engineCard")
        # 连接状态芯片（12-B）：「已配置」不等于「能用」，点开逐项看翻译 / 审校 / 视觉。
        engine_card.setCursor(Qt.CursorShape.PointingHandCursor)
        engine_card.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        engine_card.setAccessibleName(i18n.tr('模型连接状态'))
        engine_card.installEventFilter(self)
        self.engine_card = engine_card
        engine_row = QHBoxLayout(engine_card)
        engine_row.setContentsMargins(theme_module.SPACE["sm"] + 2, theme_module.SPACE["sm"],
                                      theme_module.SPACE["sm"] + 2, theme_module.SPACE["sm"])
        engine_row.setSpacing(theme_module.SPACE["sm"])
        engine_row.addWidget(self.engine_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        # 状态在外语里会长出很多（"Translation model not set up"）：两段都可省略，不裁半个字。
        engine_row.addWidget(self.engine_label, 1, Qt.AlignmentFlag.AlignVCenter)
        engine_row.addWidget(self.engine_model, 1, Qt.AlignmentFlag.AlignVCenter)

        # 品牌字标在侧栏左上角（E 层次 v2）；底部只留连接状态 + 设置按钮同一行。
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        sidebar_footer = QFrame()
        sidebar_footer.setObjectName("sidebarFooterGG")
        footer_layout = QVBoxLayout(sidebar_footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(theme_module.SPACE["xs"])
        from .privacy_widgets import PrivacyBadge, SidebarPrivacyControl
        self.privacy_control = SidebarPrivacyControl()
        self.privacy_control.toggled.connect(self.privacyModeToggled.emit)
        footer_layout.addWidget(self.privacy_control)
        footer_row = QHBoxLayout()
        footer_layout.addLayout(footer_row)
        footer_row.setContentsMargins(0, 0, 0, 0)
        footer_row.setSpacing(theme_module.SPACE["sm"])
        footer_row.addWidget(engine_card, 1)
        footer_row.addWidget(self.settings_button, 0, Qt.AlignmentFlag.AlignVCenter)
        update_pill.install(self, footer_layout)
        sidebar = QWidget()
        self.sidebar = sidebar
        sidebar.setObjectName("sidebar")
        # Golden Gate：侧栏贴满窗口左侧（边到边），右侧一条发丝线。宽 240：底部的品牌行
        # 要放下 48px 高的字标（≈174px）和 30px 的圆形设置按钮。
        sidebar.setFixedWidth(self.SIDEBAR_WIDTH)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["lg"],
                                theme_module.SPACE["md"], theme_module.SPACE["md"])
        side.setSpacing(theme_module.SPACE["xs"])
        # 与导航图标左缘对齐（按钮左内边距 + 1px 透明边）。
        side.addSpacing(theme_module.SPACE["xs"])
        logo_row = QHBoxLayout()
        side.addLayout(logo_row)
        logo_row.setContentsMargins(theme_module.SPACE["md"] + 1, 0, 0, 0)
        self._brand_mark = QLabel()
        self._brand_mark.setPixmap(self._mark_pixmap())
        logo_row.addWidget(self._brand_mark, 0, Qt.AlignmentFlag.AlignVCenter)
        # 字标独占剩余宽度：再加一个弹簧会分走一半，副标题就提前折行。
        logo_row.addWidget(self._logo_label, 1)
        side.addSpacing(theme_module.SPACE["lg"])
        side.addWidget(self.import_button)
        # 分组之间 20px、组内 4px：只在"组"上写间距，行与行之间保持同一条节奏。
        side.addSpacing(theme_module.SPACE["lg"] + theme_module.SPACE["xs"])
        side.addWidget(self.tasks_button)
        side.addWidget(self.manage_projects_button)
        side.addSpacing(theme_module.SPACE["xl"])
        side.addWidget(self.project_nav_label)
        side.addSpacing(theme_module.SPACE["xs"])
        side.addLayout(self.project_nav_box)
        side.addStretch(1)
        side.addWidget(sidebar_footer)

        # ---- 页头：大标题 + 一句说明，右侧是搜索 ------------------------------------
        title = QLabel(i18n.tr('任务库'))
        title.setObjectName("displayTitle")
        self.subtitle = style_module.ElideLabel(
            i18n.tr('导入 PDF、DOCX、EPUB、TXT 或 Markdown，翻译、审校，然后交付。'))
        self.subtitle.setObjectName("subtitle")
        # 一行统计（数字加粗、其余是次要色）紧跟在标题右边（阶段 1 画布）；
        # 没有任务时标题下面是那句导入说明。
        self.stats_line = QLabel("")
        self.stats_line.setObjectName("statsLine")
        self.stats_line.setTextFormat(Qt.TextFormat.RichText)
        self.stats_line.setVisible(False)
        self.stats_line.linkActivated.connect(self._status_filter_changed)
        # ---- 主区组装：先把布局挂到画布上，再往里填（见 qt_layout_item_wrapper_test）----
        main = components.GradientCanvas()
        layout = QVBoxLayout(main)
        layout.setContentsMargins(theme_module.SPACE["xl"], theme_module.SPACE["lg"],
                                  theme_module.SPACE["xl"], theme_module.SPACE["lg"])
        layout.setSpacing(theme_module.SPACE["lg"])
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        page_header = QHBoxLayout()
        layout.addLayout(page_header)
        page_header.setSpacing(theme_module.SPACE["lg"])
        title_box = QVBoxLayout()
        page_header.addLayout(title_box, 1)
        title_box.setSpacing(theme_module.SPACE["xxs"])
        title_row = QHBoxLayout()
        title_box.addLayout(title_row)
        title_row.setSpacing(theme_module.SPACE["lg"])
        title_row.addWidget(title, 0, Qt.AlignmentFlag.AlignBaseline)
        self.privacy_badge = PrivacyBadge()
        self.privacy_badge.setVisible(False)
        self.privacy_badge.clicked.connect(self.privacyBadgeClicked.emit)
        title_row.addWidget(self.privacy_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(self.stats_line, 1, Qt.AlignmentFlag.AlignBaseline)
        title_box.addWidget(self.subtitle)

        self.refresh_icon_button = style_module.icon_button("refresh", i18n.tr('刷新任务'))
        self.refresh_icon_button.clicked.connect(self.refreshRequested.emit)

        # 表格 / 卡片：旧界面首页是"按项目分组的卡片"，表格适合几十个任务横着扫。
        # 两种视图共用同一份选中状态，切换不丢选择。
        self.view_switch = style_module.SegmentedControl(
            [("table", i18n.tr("表格")), ("cards", i18n.tr("卡片"))])
        # Golden Gate：默认是卡片（文档缩略图 + 状态），表格留给"几十个任务横着扫"。
        self.view_switch.set_value("cards")
        self._view_mode = "cards"
        self.view_switch.changed.connect(self._set_view_mode)

        # 状态筛选：与下方指标卡同一组词（运行中 / 已交付 / 有错误）。
        self._status_key = "all"
        self.status_filter = components.FilterChips([
            ("all", i18n.tr('全部')), ("active", i18n.tr('运行中')),
            ("delivered", i18n.tr('已交付')), ("errored", i18n.tr('有错误'))])
        self.status_filter.changed.connect(self._status_filter_changed)

        self.project_filter = style_module.ComboBox()
        self.project_filter.addItem(i18n.tr('全部项目'), "")
        self.project_filter.setMinimumWidth(150)
        self.project_filter.setMaximumWidth(220)
        self.project_filter.setToolTip(i18n.tr('按项目筛选任务'))
        self.project_filter.currentIndexChanged.connect(self._apply_filter)
        self.project_filter.currentIndexChanged.connect(self._sync_project_nav)
        # 下拉框只做数据模型（窗口、脚本、测试都读 currentData）；用户看到的是
        # 列表上方那一排项目标签（2026-10-16：下拉筛选「藏着」，看不出有哪些项目）。
        self.project_filter.setParent(self)
        self.project_filter.hide()
        self.project_tabs = components.ProjectTabs(i18n.tr('全部项目'))
        self.project_tabs.setToolTip(i18n.tr('按项目筛选任务'))
        self.project_tabs.changed.connect(self._pick_project_tab)
        self._projects: list[dict] = []

        self.search_edit = components.SearchBar(
            i18n.tr('搜索任务：文档名、状态、语言…'), shortcut_scope=self)
        self.search_edit.setMinimumWidth(300)
        self.search_edit.setMaximumWidth(340)
        self.search_edit.textChanged.connect(self._apply_filter)

        self.sort_box = style_module.ComboBox()
        for label, key in HOME_SORTS:
            self.sort_box.addItem(i18n.tr(label), key)
        self.sort_box.setToolTip(i18n.tr('任务排序'))
        self.sort_box.currentIndexChanged.connect(self._apply_filter)

        header_actions = QHBoxLayout()
        page_header.addLayout(header_actions, 0)
        header_actions.setSpacing(theme_module.SPACE["sm"])
        header_actions.addWidget(self.search_edit)
        header_actions.addWidget(self.refresh_icon_button)

        # ---- 首次运行提示（只有未配置模型时出现） --------------------------
        self.setup_banner = style_module.NoticeStrip(tone="warn")
        self.setup_banner.set_action(i18n.tr('配置模型连接…'), self.settingsRequested.emit)
        self.setup_banner.setVisible(False)

        # ---- 指标卡（接口与旧的内联指标条相同：set_value / value / cell） ---------
        # Golden Gate：四张指标卡并进了筛选芯片（"运行中 1"），不再单独占一行。
        # 对象保留（计数仍在这里维护，窗口/测试读它），但不显示。
        self.stats = components.GlanceStrip([
            ("total", i18n.tr('任务总数')),
            ("active", i18n.tr('运行中')),
            ("attention", i18n.tr('待处理问题')),
            ("delivered", i18n.tr('已交付')),
        ])
        self.stats.setVisible(False)
        self._status_labels = {"all": i18n.tr('全部'), "active": i18n.tr('运行中'),
                               "delivered": i18n.tr('已交付'), "errored": i18n.tr('有错误')}

        # ---- 继续上次的工作（最近一个还没交付、也没出错的任务） -----------------
        self.continue_card = self._build_continue_card()
        self._continue_job_id = ""
        self._continue_next_target = ""

        # ---- 任务表 --------------------------------------------------------
        self.table = QTableWidget(0, len(self.COLUMNS), self)
        self.table.setHorizontalHeaderLabels(
            [i18n.tr(column) for column in self.COLUMNS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        # 多选：任务多起来以后，逐个删除/改归属太慢（旧界面也支持批量）。
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(theme_module.CONTROL["row"])
        self.table.horizontalHeader().setFixedHeight(theme_module.CONTROL["header"])
        self.table.horizontalHeader().setHighlightSections(False)
        # 只有**文档名**伸展：旧版让"文档 + 状态"一起伸展，于是「待处理」这种四个字的
        # 状态拿到了 370px 的列宽，表格中间空出一大片、右边四列挤成一堆。状态/目标语言/
        # 段落/更新时间都按内容收窄，多出来的宽度全部留给文件名——它才是最长的那个。
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(self.COLUMNS)):
            self.table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents)
        # 表头是列名，不是内容：左对齐（跟随单元格），不要居中。
        for column in range(len(self.COLUMNS)):
            header_item = self.table.horizontalHeaderItem(column)
            if header_item is not None:
                header_item.setTextAlignment(ALIGN_LEFT)
        self.table.setItemDelegate(style_module.RowDelegate(self.table))
        self.table.itemSelectionChanged.connect(self._selection_changed)
        # Qt 在 FocusIn 之后才设置 currentIndex：这里补一次，保证"键盘进来就有选中行"
        self.table.currentCellChanged.connect(
            lambda *_args: self._select_current_row_for_keyboard())
        # 键盘用户进入表格时给它一个"当前行即选中行"的起点（否则按钮永远是灰的）
        self.table.installEventFilter(self)
        self.table.doubleClicked.connect(lambda _index: self._open_selected())

        # ---- 卡片视图（按项目分组） ------------------------------------------
        self.card_page = QWidget()
        # 卡片直接放在页面上（阶段 1）：画布透明，透出主区的渐变，不再铺一层灰。
        self.card_page.setObjectName("transparent")
        self.card_layout = QVBoxLayout(self.card_page)
        self.card_layout.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["md"],
                                            theme_module.SPACE["md"], theme_module.SPACE["md"])
        self.card_layout.setSpacing(theme_module.SPACE["lg"])
        self.card_scroll = QScrollArea()
        self.card_scroll.setWidgetResizable(True)
        self.card_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.card_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.card_scroll.viewport().setAutoFillBackground(False)
        self.card_scroll.setWidget(self.card_page)
        self.card_scroll.viewport().installEventFilter(self)
        self.card_scroll.verticalScrollBar().valueChanged.connect(
            lambda _value: self._schedule_materialize())
        self._cards: dict[str, _TaskCard] = {}
        # #654: virtualization — the layout only holds one fixed-size container per
        # task, and real card widgets exist for the rows near the viewport only.
        # One card per existing task was the last unbounded memory source (#654).
        self._card_slots: dict[str, dict] = {}
        self._card_rows: dict[str, adapter.JobRow] = {}
        self._card_order: list[str] = []
        self._project_names: dict[str, str] = {}
        self._card_columns_applied = 0
        #: True once the card page was actually shown; before that (tests, first
        #: layout pass) cards are materialized eagerly so callers can inspect them.
        self._card_page_shown = False
        self._materialize_timer = QTimer(self)
        self._materialize_timer.setSingleShot(True)
        self._materialize_timer.setInterval(0)
        self._materialize_timer.timeout.connect(self._materialize_cards)

        # ---- 空状态 --------------------------------------------------------
        # 一个任务都没有：整张「任务列表」卡（筛选、视图切换、排序、底部动作）让位给
        # 页面上的一个空状态（设计审校 40 号 1.3–1.5：不再是卡里的卡，也不再摆着
        # 三个禁用按钮）。它的按钮是次级的：主行动是侧栏顶部的「导入文档」。
        self.empty_state = style_module.EmptyState(
            icon="file-text", page=True, title=i18n.tr('还没有任务'),
            hint=i18n.tr('点击「导入文档」选择 PDF、DOCX、EPUB、TXT 或 Markdown，即可开始翻译。'),
            action=i18n.tr('导入文档'))
        self.empty_state.actionTriggered.connect(self.importRequested.emit)
        self.empty_state.setVisible(False)
        # 有任务、只是这个筛选下没有：列表位置上一句说明，不给动作。
        self.empty_page = style_module.EmptyState(
            icon="search", page=True, title=i18n.tr('这个筛选下没有任务'),
            hint=i18n.tr('换一个筛选，或清空搜索。'))

        # ---- 拖入文档格：卡片末尾的虚线格；整个页面都接收拖放 ---------------
        self.setAcceptDrops(True)
        # .md 和 .markdown 共用一个标记。分成两行，避免 MD 被单独挤到下一行。
        formats = list(dict.fromkeys(
            "MD" if suffix == ".markdown" else suffix.lstrip(".").upper()
            for suffix in adapter.SOURCE_SUFFIXES))
        self.drop_tile = components.DropTile(
            "\n".join(" · ".join(formats[i:i + 3]) for i in range(0, len(formats), 3)))
        self.drop_tile.clicked.connect(self.importRequested.emit)
        self.drop_tile.attentionNeeded.connect(self._reveal_drop_tile)
        # 虚线格装在一个与任务卡**外框一样大**的格子里，四周留出与卡片相同的投影留白：
        # 这样它的上沿、宽度、高度都和旁边的封面对齐（试用反馈：大小高度不一致）。
        self.drop_holder = QWidget(self)
        self.drop_holder.setObjectName("transparent")
        holder_layout = QVBoxLayout(self.drop_holder)
        holder_layout.setContentsMargins(_TaskCard.PAD)
        holder_layout.setSpacing(0)
        holder_layout.addWidget(self.drop_tile)
        self.drop_holder.hide()

        self.stack = QStackedWidget(self)
        # 全局 QSS 给页面栈铺 bg-page；任务列表直接放在页面上（阶段 1），这里透明。
        self.stack.setObjectName("transparent")
        self.stack.addWidget(self.empty_page)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.card_scroll)
        self._skeleton = components.SkeletonPanel(
            self.stack, components.HOME_LIST_SKELETON, self,
            accessible_name=i18n.tr('正在载入任务…'),
            accessible_description=i18n.tr('正在载入任务…'))

        # ---- 底部动作 + 状态 ------------------------------------------------
        self.open_button = QPushButton(i18n.tr('打开任务'))
        style_module.set_button(self.open_button, "primary")
        self.open_button.setIcon(icons.icon("arrow-right", 16, "text-on-accent"))
        self.open_button.setIconSize(QSize(16, 16))
        self.move_button = QPushButton(i18n.tr('移动到项目…'))
        self.move_button.setIcon(icons.icon("folder", 16, "text-secondary"))
        self.move_button.setIconSize(QSize(16, 16))
        self.delete_button = QPushButton(i18n.tr('删除任务'))
        style_module.set_button(self.delete_button, "danger")
        self.delete_button.setIcon(icons.icon("trash", 16, "danger"))
        self.delete_button.setIconSize(QSize(16, 16))
        self.open_button.clicked.connect(self._open_selected)
        self.move_button.clicked.connect(self._move_selected)
        self.delete_button.clicked.connect(self._delete_selected)
        self.status_label = style_module.ElideLabel("")
        self.status_label.setObjectName("hint")
        self.status_label.setMaximumWidth(340)

        # 列表脚注：贴着表格的底边（只隔一条 1px 发丝线），行高 36 而不是
        # "34px 控件 + 16px 空白"。右侧放**选中摘要**（"已选择 2 个任务"），
        # 不再是"共 107 个任务"——那是指标条已经在说的事。
        self.actions_frame = QFrame()
        self.actions_frame.setObjectName("listFooter")
        actions = QHBoxLayout(self.actions_frame)
        actions.setContentsMargins(0, theme_module.SPACE["sm"], 0, 0)
        actions.setSpacing(theme_module.SPACE["sm"])
        actions.addWidget(self.open_button)
        actions.addWidget(self.move_button)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        actions.addWidget(self.status_label)

        # 任务区块 = 一张容器卡：头部条（标题 + 状态筛选 + 视图/项目/排序） + 列表 + 脚注。
        self.list_card = components.SectionCard("")
        self.list_card.setObjectName("plainSection")
        self.list_card.title_label.hide()
        self.list_card.header_layout.takeAt(1)
        # 其他任务直接放在页面上（卡片里的卡片会多出一层无意义的面）：不画面也不画影。
        self.list_card.set_elevation("flat")
        self.list_card.set_fill("none")
        self.list_card.add_header_widget(self.status_filter)
        self.list_card.header_layout.addStretch(1)
        for control in (self.view_switch, self.sort_box):
            self.list_card.add_header_widget(control)
        actions.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["sm"],
                                   theme_module.SPACE["md"], theme_module.SPACE["sm"])
        # 项目标签：紧贴在「任务列表」头部条下面，是列表自己的一层筛选。
        self.project_tabs_row = QFrame()
        self.project_tabs_row.setObjectName("projectTabsRow")
        tabs_row = QHBoxLayout(self.project_tabs_row)
        tabs_row.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["md"],
                                    theme_module.SPACE["md"], theme_module.SPACE["xxs"])
        tabs_row.addWidget(self.project_tabs)
        self.project_tabs_row.setVisible(False)
        self.list_card.body_layout.addWidget(self.project_tabs_row)
        self.list_card.body_layout.addWidget(self.stack, 1)
        self.list_card.body_layout.addWidget(self.actions_frame)

        # ---- 主区组装：main/layout/page_header 已在前段创建并挂好 ----
        layout.addWidget(self.setup_banner)
        layout.addWidget(self.stats)
        layout.addWidget(self.continue_card)
        layout.addWidget(self.list_card, 1)
        layout.addWidget(self.empty_state, 1)

        shell = QHBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        shell.addWidget(sidebar)
        shell.addWidget(main, 1)
        self._shell = shell

        # 卡片缩略图：后台读源文件生成第一页 / 封面，好了以后换到对应卡片上。
        from . import thumbnails

        self._previews = thumbnails.loader()
        self._previews.ready.connect(self._preview_ready)

    # -- 侧栏（窗口级导航） --------------------------------------------------
    # -- 拖放：拖进来先告诉用户能不能放，放下后在虚线格里给结果 ------------------
    @staticmethod
    def _dropped_paths(event) -> list[str]:
        mime = event.mimeData()
        if not mime.hasUrls():
            return []
        return [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]

    @staticmethod
    def _importable(path: str) -> bool:
        from pathlib import Path

        return Path(path).suffix.lower() in (*adapter.SOURCE_SUFFIXES, *xliff_io.BILINGUAL_SUFFIXES)

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        paths = self._dropped_paths(event)
        if not paths:
            event.ignore()
            return
        good = [path for path in paths if self._importable(path)]
        if good:
            self.drop_tile.set_ready(len(good))
        else:
            self.drop_tile.set_reject(paths)
        event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.drop_tile.set_idle()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        from pathlib import Path

        paths = self._dropped_paths(event)
        good = [path for path in paths if self._importable(path)]
        skipped = [Path(path).name for path in paths if not self._importable(path)]
        event.acceptProposedAction()
        self._drop_skipped = skipped
        if not good:
            self.drop_tile.show_result([], [], skipped)
            return
        self.drop_tile.set_busy(len(good))
        self.filesDropped.emit(good)

    def _reveal_drop_tile(self) -> None:
        if self.drop_tile.isVisibleTo(self.card_page):
            self.card_scroll.ensureWidgetVisible(self.drop_tile, 0, 12)

    def show_drop_result(self, imported: list[str], failed: list[str]) -> None:
        self.drop_tile.show_result(imported, failed, getattr(self, "_drop_skipped", []))

    def take_sidebar(self) -> QWidget:
        """把侧栏交给窗口，放在整个页面栈左侧：任务库、项目、术语页都看得到它。"""
        self._shell.removeWidget(self.sidebar)
        return self.sidebar

    def set_pending_badge(self, count: int) -> None:
        """侧栏「项目」上的待审核总数；0 时不显示。"""
        self.pending_badge.setText(str(count) if count < 1000 else "999+")
        self.pending_badge.setVisible(count > 0)
        self.manage_projects_button.setToolTip(
            i18n.tr('项目：术语库、翻译记忆和待确认的候选术语都在项目里')
            + (" · " + i18n.tr('{v0} 条待确认', v0=count) if count else ""))
        self._place_badge()

    def _place_badge(self) -> None:
        """把角标放在按钮**末端**的空位里：LTR 靠右，RTL 靠左。

        按钮内容（图标 + 文字）跟着 layoutDirection 镜像，角标也必须镜像：
        阿语里文字从右边开始，角标仍停在右侧就会压住「المشاريع」。
        """
        button = self.manage_projects_button
        badge = self.pending_badge
        badge.adjustSize()
        y = (button.height() - badge.height()) // 2
        if button.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            badge.move(12, y)
        else:
            badge.move(button.width() - badge.width() - 12, y)

    def set_current_nav(self, name: str) -> None:
        """点亮当前页对应的侧栏项（``tasks`` / ``projects``）。"""
        for key, button in self._nav_buttons.items():
            button.setChecked(key == name)
        # 项目页自己就有项目列表：侧栏的「最近项目」在这一页是重复的，其它页照常显示。
        self._recent_hidden = name == "projects"
        self._sync_recent_projects()

    def _sync_recent_projects(self) -> None:
        hidden = getattr(self, "_recent_hidden", False)
        self.project_nav_label.setVisible(bool(self._project_nav_buttons) and not hidden)
        for button in self._project_nav_buttons.values():
            button.setVisible(not hidden)

    # -- 卡片缩略图 ---------------------------------------------------------
    def _request_preview(self, job_id: str, filename: str, paper) -> None:
        image = self._previews.request(job_id, adapter.source_path(job_id), filename)
        if image is not None:
            paper.set_image(image)

    def _preview_ready(self, job_id: str) -> None:
        row = next((item for item in self._rows if item.job_id == job_id), None)
        if row is None:
            return
        card = self._cards.get(job_id)
        if card is not None:
            self._request_preview(job_id, row.filename, card.paper)
        if getattr(self, "_continue_job_id", "") == job_id:
            self._request_preview(job_id, row.filename, self.continue_paper)

    # -- 继续上次的工作 ----------------------------------------------------
    def _build_continue_card(self) -> Card:
        """继续上次的工作：一行高（缩略图 · 名称 / 元信息 + 阶段 · 按钮），阶段 1 画布。"""
        card = Card()
        card.setObjectName("continueCard")
        card.set_elevation("flat")
        row = QHBoxLayout(card)
        row.setContentsMargins(theme_module.SPACE["md"] + 2, theme_module.SPACE["sm"] + 2,
                               theme_module.SPACE["lg"], theme_module.SPACE["sm"] + 2)
        row.setSpacing(theme_module.SPACE["lg"])
        self.continue_row = row
        self.continue_paper = components.DocThumb(40, 52)
        row.addWidget(self.continue_paper, 0, Qt.AlignmentFlag.AlignVCenter)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        text = QVBoxLayout()
        row.addLayout(text, 1)
        text.setSpacing(0)
        self.continue_title = style_module.ElideLabel("", mode=Qt.TextElideMode.ElideMiddle)
        self.continue_title.setObjectName("continueTitle")
        # 元信息很短（格式 · 语言 · 时间）：普通标签按文字宽度占位，阶段紧跟其后。
        self.continue_meta = QLabel("")
        self.continue_meta.setObjectName("subtitle")
        self.continue_status = style_module.ElideLabel("", mode=Qt.TextElideMode.ElideRight)
        self.continue_status.setObjectName("continueStatus")
        self.continue_status.hide()
        self.continue_stage = QLabel("")
        self.continue_stage.setObjectName("stageLine")
        self.continue_stage.setTextFormat(Qt.TextFormat.RichText)
        # 元信息与阶段同一行，中间一条短竖线（画布）；窄时元信息先省略。
        self.continue_divider = QFrame()
        self.continue_divider.setObjectName("statSeparator")
        self.continue_divider.setFixedSize(1, 12)
        text.addStretch(1)
        text.addWidget(self.continue_title)
        detail = QHBoxLayout()
        text.addLayout(detail)
        detail.setSpacing(theme_module.SPACE["md"])
        detail.addWidget(self.continue_meta, 0)
        detail.addWidget(self.continue_divider, 0, Qt.AlignmentFlag.AlignVCenter)
        detail.addWidget(self.continue_stage, 0)
        detail.addStretch(1)
        text.addStretch(1)
        self.continue_button = QPushButton(i18n.tr('打开任务'))
        style_module.set_button(self.continue_button, "primary")
        self.continue_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.continue_button.clicked.connect(self._open_continue)
        style_module.fit_button(self.continue_button, max_width=200)
        row.addWidget(self.continue_button, 0, Qt.AlignmentFlag.AlignVCenter)
        card.setVisible(False)
        return card

    def _open_continue(self) -> None:
        if not self._continue_job_id:
            return
        page = {"review": "review", "delivery": "deliver",
                "translation": "translate"}.get(self._continue_next_target, "")
        if page:
            self.openStepRequested.emit(self._continue_job_id, page)
        else:
            self.openRequested.emit(self._continue_job_id)

    #: 低于这个高度，"继续"卡收成一行（只留名称、阶段和按钮），把纵向空间留给封面；
    #: 它是最常用的入口，所以收窄而不是隐藏。
    CONTINUE_COMPACT_HEIGHT = 720

    def _sync_continue_density(self) -> None:
        compact = self.height() < self.CONTINUE_COMPACT_HEIGHT
        for widget in (self.continue_paper, self.continue_meta, self.continue_divider):
            widget.setVisible(not compact)

    def _continue_candidate(self) -> adapter.JobRow | None:
        """最近更新的、还没交付也没出错的任务（运行中的优先）。"""
        candidates = [row for row in self._rows
                      if not getattr(row, "snapshot_version", None)
                      and not str(getattr(row, "error", "") or "").strip()]
        if not candidates:
            return None
        return sort_job_rows(candidates, "updated")[0]

    def _refresh_continue(self) -> None:
        row = self._continue_candidate()
        # 搜索/筛选时它会和结果打架：只在"看全部"时出现。
        show = (row is not None and not self.search_edit.text().strip()
                and self._status_key == "all")
        self.continue_card.setVisible(show)
        self._sync_continue_density()
        if not show:
            self._continue_job_id = ""
            self._continue_next_target = ""
            return
        if self._continue_job_id != row.job_id:
            self.continue_paper.set_image(None)
            self.continue_paper.set_document(row.filename, row.segment_count)
        self._continue_job_id = row.job_id
        step = next_step_for_row(row)
        self._continue_next_target = step["target"]
        self.continue_card.setProperty("nextTarget", step["target"])
        labels = {"review": "继续审校", "delivery": "前往交付",
                  "translation": "继续翻译"}
        self.continue_button.setText(
            i18n.tr(labels.get(step["target"], "打开任务")))
        self.continue_button.setProperty("nextTarget", step["target"])
        self._request_preview(row.job_id, row.filename, self.continue_paper)
        self.continue_title.setText(row.title)
        self.continue_title.setToolTip(row.title)
        meta = [part for part in (
            _row_format(row),
            i18n.tr("{v0} 段", v0=row.segment_count) if row.segment_count else "",
            i18n.tr_dynamic(row.target_lang) if row.target_lang else "",
            components.relative_time(row.updated_at),
        ) if part]
        self.continue_meta.setText(" · ".join(meta))
        status = i18n.tr_dynamic(row.status_label) or ""
        progress = i18n.tr_dynamic(row.progress_label) if row.progress_label else ""
        parts = [part for part in (status, progress if progress != status else "") if part]
        self.continue_status.setText(" · ".join(parts))
        self.continue_stage.setText(stage_line(row, _row_percent(row)))

    # -- data --------------------------------------------------------------
    def set_rows(self, rows: list[adapter.JobRow]) -> None:
        self._rows = list(rows)
        self.list_card.setVisible(bool(self._rows))
        self.empty_state.setVisible(not self._rows)
        self._sync_project_tabs()
        self._apply_filter()
        self._skeleton.finish()

    def set_projects(self, projects: list[dict]) -> None:
        current = self.project_filter.currentData() or ""
        self._project_names = {
            str(project.get("project_id") or ""):
                (str(project.get("name") or i18n.tr("未命名项目"))
                 + (i18n.tr("（未分类）") if project.get("is_system") else ""))
            for project in projects
        }
        self.project_filter.blockSignals(True)
        self.project_filter.clear()
        self.project_filter.addItem(i18n.tr('全部项目'), "")
        for project in projects:
            self.project_filter.addItem(str(project.get("name") or "未命名项目"),
                                        project.get("project_id") or "")
        index = self.project_filter.findData(current)
        self.project_filter.setCurrentIndex(index if index >= 0 else 0)
        self.project_filter.blockSignals(False)
        self._projects = list(projects)
        self._sync_project_tabs()
        self._rebuild_project_nav(projects)

    def _sync_project_tabs(self) -> None:
        """项目标签：每个项目一枚（带任务数）；还没有自建项目时整排不显示。"""
        counts: dict[str, int] = {}
        for row in getattr(self, "_rows", []):
            counts[row.project_id or ""] = counts.get(row.project_id or "", 0) + 1
        tabs = []
        for project in self._projects:
            project_id = str(project.get("project_id") or "")
            if not project_id:
                continue
            count = counts.get(project_id, 0)
            if project.get("is_system") and not count:
                continue               # 空着的「未分类」不占位置
            tabs.append((project_id, str(project.get("name") or i18n.tr("未命名项目")), count))
        self.project_tabs.set_projects(tabs)
        # 「全部」数的是所有任务（含未归属），不只是各项目之和。
        self.project_tabs.tabs[components.ALL_PROJECTS].set_data(
            i18n.tr('全部项目'), len(getattr(self, "_rows", [])))
        self.project_tabs.set_value(self.project_filter.currentData() or "")
        self.project_tabs.setVisible(True)
        self.project_tabs_row.setVisible(any(not project.get("is_system")
                                             for project in self._projects
                                             if project.get("project_id")))

    def _pick_project_tab(self, project_id: str) -> None:
        index = self.project_filter.findData(project_id or "")
        self.project_filter.setCurrentIndex(max(index, 0))

    #: 侧栏「最近项目」最多列几个：它是快捷入口，不是项目管理（那是「项目…」）。
    PROJECT_NAV_LIMIT = 6

    def _rebuild_project_nav(self, projects: list[dict]) -> None:
        for button in self._project_nav_buttons.values():
            self.project_nav_box.removeWidget(button)
            button.hide()  # before detaching (see segment_assist._clear)
            button.setParent(None)
            button.deleteLater()
        self._project_nav_buttons = {}
        shown = [project for project in projects
                 if project.get("project_id") and not project.get("is_system")]
        for project in shown[:self.PROJECT_NAV_LIMIT]:
            project_id = str(project.get("project_id"))
            name = str(project.get("name") or i18n.tr("未命名项目"))
            button = QPushButton(name)
            button.setObjectName("navProject")
            button.setCheckable(True)
            button.setIcon(icons.icon("dot", 16, "text-muted", color_on="accent"))
            button.setIconSize(QSize(16, 16))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(name)
            style_module.fit_button(button, max_width=168, mode=Qt.TextElideMode.ElideMiddle)
            # 项目名中的 & 是正文，避免按钮把它当成助记键前缀。
            button.setText(button.text().replace("&", "&&"))
            components.glass_selection(button)
            button.clicked.connect(
                lambda _checked=False, pid=project_id: self._pick_project_from_nav(pid))
            self.project_nav_box.addWidget(button)
            self._project_nav_buttons[project_id] = button
        self._sync_recent_projects()
        self._sync_project_nav()

    def _pick_project_from_nav(self, project_id: str) -> None:
        # 再点一次已选中的项目 = 取消筛选，回到"全部项目"。
        current = self.project_filter.currentData() or ""
        target = "" if current == project_id else project_id
        index = self.project_filter.findData(target)
        self.project_filter.setCurrentIndex(max(index, 0))
        # 侧栏在项目页 / 术语页也可见：点项目 = 回到任务库看这个项目的任务。
        self.tasksRequested.emit()

    def _sync_project_nav(self, *_args) -> None:
        current = self.project_filter.currentData() or ""
        if self.project_tabs.value() != current:
            self.project_tabs.set_value(current)
        for project_id, button in self._project_nav_buttons.items():
            button.setChecked(project_id == current)

    def _status_filter_changed(self, key: str) -> None:
        self._status_key = key or "all"
        self.status_filter.set_value("" if self._status_key == "attention" else self._status_key)
        self._apply_filter()

    def _matches_status(self, row: adapter.JobRow) -> bool:
        key = self._status_key
        if key == "active":
            return bool(row.active)
        if key == "delivered":
            return bool(getattr(row, "snapshot_version", None))
        if key == "errored":
            return bool(str(getattr(row, "error", "") or "").strip())
        if key == "attention":
            return bool(row.attention_count)
        return True

    def begin_loading(self) -> None:
        """窗口开始后台读列表：只在还没有内容时显示骨架（首次加载）。"""
        if not self._rows:
            self._skeleton.begin()

    def set_status(self, text: str) -> None:
        """列表脚注：有消息时显示消息，否则显示选中摘要（"已选择 2 个任务"）。

        窗口用它报"读取任务列表失败"这类**真的要说**的情况；正常刷新时传空串，
        脚注不会退化成"共 107 个任务"——那是指标条已经在说的事。
        """
        self._status_override = str(text or "")
        self._sync_status_label()
        # 读取成功或失败都会走到这里：加载已结束，骨架不能继续呼吸。
        self._skeleton.finish()

    def _sync_status_label(self) -> None:
        if self._status_override:
            self.status_label.setText(self._status_override)
            return
        count = len(self.selected_job_ids())
        self.status_label.setText(
            i18n.tr("已选择 {v0} 个任务", v0=count) if count else "")

    def set_engine_problem(self, problem: str, model_label: str = "") -> None:
        """模型连接状态。

        三处状态的分工：顶部提示条只说**阻塞**（模型缺失，附配置入口），
        侧栏底部块说**当前引擎是什么**（常驻属性），底栏只说"刚刚发生了什么"。

        ⚠️ "配置模型连接…"只出现在顶部提示条里（它就在主工作区正上方，说的是同一
        件事）。侧栏底部是"状态 + 设置…"：设置是整个应用的入口（模型、默认值、外观），
        不是"更改模型"的别名，所以不再另挂一个同义按钮。
        """
        has_model = bool(model_label)
        if problem:
            self.setup_banner.set_text(
                i18n.tr("尚未配置可用的模型连接：{v0}。", v0=problem)
                + i18n.tr("配置并测试连接后即可开始翻译。"))
            self.setup_banner.setVisible(True)
            self.engine_label.setText(i18n.tr("未配置"))
            self.engine_dot.setProperty("state", "warn")
        else:
            self.setup_banner.setVisible(False)
            self.engine_label.setText(i18n.tr("已配置") if has_model
                                      else i18n.tr("未配置"))
            self.engine_dot.setProperty("state", "ok" if has_model else "muted")
        style_module.repolish(self.engine_dot)
        self.engine_model.setText(model_label or "")
        self.engine_model.setVisible(bool(model_label))

    def _visible_rows(self) -> list[adapter.JobRow]:
        rows = [row for row in self._filtered_rows() if self._matches_status(row)]
        return sort_job_rows(rows, self.sort_box.currentData() or "updated")

    def _filtered_rows(self) -> list[adapter.JobRow]:
        project = self.project_filter.currentData() or ""
        rows = self._rows if not project else [
            row for row in self._rows if (row.project_id or "") == project]
        query = self.search_edit.text().strip().casefold()
        if not query:
            return list(rows)
        # 任务多了以后靠滚动找不到：按文档名、状态、语言、任务号模糊匹配（所有词都要命中）。
        words = query.split()
        matched = []
        for row in rows:
            haystack = " ".join((
                row.title, row.filename or "", row.status_label or "",
                row.progress_label or "", row.target_lang or "", row.job_id,
                self.project_filter.itemText(
                    max(self.project_filter.findData(row.project_id or ""), 0)),
            )).casefold()
            if all(word in haystack for word in words):
                matched.append(row)
        return matched

    def _refresh_logo(self) -> None:
        from . import branding

        theme = current_theme()
        # 换主题色（不换主题）也要重画标记：键里带上主题色与屏幕像素比。
        key = (theme, theme_module.accent(), self.devicePixelRatioF())
        if key == self._logo_theme:
            return
        from html import escape
        name, tagline = branding.wordmark(i18n.language())
        # 名称 15/600，副标题 11 次要色：两行以内（阶段 1 画布）。
        self._logo_label.setText(
            f"<span style='font-size:15px;font-weight:600'>{escape(name)}</span><br>"
            f"<span style='font-size:11px;color:{style_module.html_color('text-secondary')}'>"
            f"{escape(tagline)}</span>")
        self._logo_label.setWordWrap(True)
        self._logo_label.setMinimumHeight(self.LOGO_HEIGHT)
        self._logo_label.setMaximumWidth(self.SIDEBAR_WIDTH - 78)
        if hasattr(self, "_brand_mark"):
            self._brand_mark.setPixmap(self._mark_pixmap())
        self._logo_theme = key

    def _mark_pixmap(self):
        from . import branding

        return branding.mark_pixmap(28, branding.mark_variant(current_theme(), theme_module.accent()),
                                    max(1.0, self.devicePixelRatioF()))

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """换主题时，自己写了颜色的富文本（字标副标题、统计行）跟着重画。"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange and not getattr(self, "_restyle_pending", False):
            # 样式表先换、当前主题名后改（window.apply_theme_preference）：下一轮再取颜色。
            self._restyle_pending = True
            QTimer.singleShot(0, self, self._restyle_rich_text)

    def _restyle_rich_text(self) -> None:
        self._restyle_pending = False
        if hasattr(self, "_logo_label"):
            self._refresh_logo()
        if getattr(self, "_stats_args", None):
            self._sync_stats_line(*self._stats_args)

    def _sync_stats_line(self, scope, active, delivered) -> None:
        """「12 个任务 · 3 个进行中 · 5 个已交付 · 2 个需要处理」：数字加粗，一眼读完。"""
        self._stats_args = (scope, active, delivered)
        if not scope:
            self.stats_line.setVisible(False)
            self.subtitle.setVisible(True)
            return
        attention = [row for row in scope if int(getattr(row, "attention_count", 0) or 0)]

        # 链接不会继承标签的颜色（富文本里 inherit 落回调色板的默认链接色，夜间几乎看不见）：
        # 显式写次要文字色。
        secondary = style_module.html_color('text-secondary')

        def part(template: str, value: int, key: str, colour: str = "") -> str:
            ink = colour or style_module.html_color('text-primary')
            number = f"<b style='color:{ink}'>{value:,}</b>"
            text = i18n.tr_n(template, value, v0="\x00").replace("\x00", number)
            return f'<a href="{key}" style="color:{colour or secondary};text-decoration:none">{text}</a>'

        parts = [part('{v0} 个任务', len(scope), 'all')]
        if active:
            parts.append(part('{v0} 个进行中', len(active), 'active'))
        if delivered:
            parts.append(part('{v0} 个已交付', len(delivered), 'delivered'))
        if attention:
            parts.append(part('{v0} 个需要处理', len(attention), 'attention',
                              style_module.html_color('warning')))
        self.stats_line.setText(" · ".join(parts))
        self.stats_line.setVisible(True)
        self.subtitle.setVisible(False)

    def _apply_filter(self) -> None:
        rows = self._visible_rows()
        self._refresh_logo()
        tokens = theme_module.tokens(current_theme())
        # 指标按"项目 + 搜索"的范围统计，**不受状态筛选影响**：点「有错误」芯片时，
        # 「任务总数」还应该是这个范围里的总数，而不是被筛成 3。
        scope = self._filtered_rows()
        active = [row for row in scope if row.active]
        # 指标的值只用行里**确实存在**的字段（不猜状态字符串）
        delivered = [row for row in scope if getattr(row, "snapshot_version", None)]
        errored = [row for row in scope if str(getattr(row, "error", "") or "").strip()]
        self._sync_stats_line(scope, active, delivered)
        # ---- 指标卡 --------------------------------------------------------
        rows_count = len(rows)
        issue_total = sum(int(getattr(row, "attention_count", 0) or 0) for row in scope)
        issue_jobs = len([row for row in scope if int(getattr(row, "attention_count", 0) or 0)])
        self.stats.set_value("total", len(scope),
                             hint=i18n.tr('{v0} 段', v0=f"{sum(r.segment_count or 0 for r in scope):,}"))
        self.stats.set_value("active", len(active), emphasis="accent" if active else "muted",
                             hint=_elide(active[0].title, 14) if active else i18n.tr('没有在跑的任务'))
        self.stats.set_value("attention", issue_total, emphasis="warn" if issue_total else "muted",
                             hint=i18n.tr('来自 {v0} 个任务', v0=issue_jobs) if issue_total else i18n.tr('一切正常'))
        self.stats.set_value("delivered", len(delivered), emphasis="default" if delivered else "muted",
                             hint=i18n.tr('有错误 {v0}', v0=len(errored)) if errored else "")
        self.stats.setVisible(False)
        for key, count in (("all", len(scope)), ("active", len(active)),
                           ("delivered", len(delivered)), ("errored", len(errored))):
            button = self.status_filter.button(key)
            if button is not None:
                label = self._status_labels[key]
                button.setText(label)
        self._refresh_continue()
        self.table.setRowCount(rows_count)
        for row_index, row in enumerate(rows):
            tone = _status_tone(row)
            values = (
                row.title,
                ("● " if row.active else "") + i18n.tr_dynamic(row.status_label),
                i18n.tr_dynamic(row.target_lang) if row.target_lang else "—",
                str(row.segment_count) if row.segment_count else "—",
                (row.updated_at or "").replace("T", " ")[:16] or "—",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row.job_id)
                    # 文档名是这一行的主信息：加粗一点，扫描时先看到它
                    font = item.font()
                    font.setWeight(font.Weight.DemiBold)
                    item.setFont(font)
                # 文字列左对齐（与表头同侧），计数与时间右对齐：
                # "223" 与 "8" 右对齐后才好比较大小，时间戳右对齐也成一条竖线。
                item.setTextAlignment(
                    ALIGN_RIGHT if column in (3, 4) else ALIGN_LEFT)
                if column == 4:
                    item.setForeground(style_module.qcolor(tokens["text-muted"]))
                if column == 3:
                    item.setForeground(style_module.qcolor(tokens["text-secondary"]))
                if column == 1:
                    item.setForeground(style_module.qcolor(_tone_color(tokens, tone)))
                self.table.setItem(row_index, column, item)
        self._fill_cards(rows)
        self._reflow_stack(rows)
        row_count_changed = len(rows) != self._last_row_count
        self._last_row_count = len(rows)
        if row_count_changed and self.table.hasFocus():
            self._select_current_row_for_keyboard()
        self._sync_card_selection()
        self._selection_changed()

    # -- 视图切换 / 卡片视图 ------------------------------------------------
    def _reflow_stack(self, rows: list[adapter.JobRow] | None = None) -> None:
        """按"有没有任务 + 当前视图"决定显示哪一页（空列表永远显示空状态）。"""
        rows = self._visible_rows() if rows is None else rows
        if not rows:
            self.stack.setCurrentWidget(self.empty_page)
        elif self._view_mode == "cards":
            self.stack.setCurrentWidget(self.card_scroll)
        else:
            self.stack.setCurrentWidget(self.table)

    def _set_view_mode(self, value: str) -> None:
        self._view_mode = value if value in ("table", "cards") else "table"
        self._reflow_stack()
        # 切到卡片视图时按**当前**宽度重算列数。首次填充（set_rows）时窗口往往还没
        # 被布局到最终尺寸，`_card_columns()` 会算出 1 列；此后没人再问一次，于是
        # 1180 宽的窗口里卡片以整幅宽度一张一行地堆着——正是要消掉的"松散"观感。
        if self._view_mode == "cards" and self._cards:
            if self._card_columns() != self._card_columns_applied:
                self._fill_cards(self._visible_rows())
        self._sync_card_selection()

    def set_view_mode(self, value: str) -> None:
        """给窗口/测试用：切换视图时同步分段控件的选中态。"""
        self._set_view_mode(value)
        self.view_switch.set_value(self._view_mode)

    def _cards_available(self) -> int:
        """卡片区可用的宽度。

        卡片区已经显示并布局好时，量它的视口（出现滚动条、首次布局落定都会改变它）；
        否则按整页宽度估算——侧栏还在这一页里（独立使用、没交给窗口）时要扣掉它。
        """
        viewport = self.card_scroll.viewport()
        if self.card_scroll.isVisible() and viewport.width() > 200:
            return viewport.width() - 2 * theme_module.SPACE["md"]
        sidebar = self.SIDEBAR_WIDTH if self.isAncestorOf(self.sidebar) else 0
        return self.width() - sidebar - 2 * theme_module.SPACE["xl"] - 2 * theme_module.SPACE["md"]

    def _card_width(self, columns: int) -> int:
        """一行里的卡片等宽铺开，但不超过 MAX_WIDTH（再宽就只是文档两侧的空白）。"""
        available = self._cards_available()
        gap = theme_module.SPACE["lg"]
        share = (available - gap * (columns - 1)) // max(1, columns)
        width = int(max(_TaskCard.MIN_WIDTH, min(_TaskCard.MAX_WIDTH, share)))
        # 也按高度收：第一排封面要整张看得见（矮窗口 + 顶部提示条时，封面曾被动作栏挡住）。
        # 视口里除了封面，还有分组标题一行和上下留白。
        viewport = self.card_scroll.viewport().height() if hasattr(self, "card_scroll") else 0
        if viewport > 0:
            pad = _TaskCard.PAD
            room = (viewport - self.CARD_HEADING_ROOM - pad.top() - pad.bottom()
                    - _TaskCard.TEXT_GAP - _TaskCard.TEXT_BLOCK)
            by_height = int(room / _TaskCard.ASPECT) + pad.left() + pad.right()
            width = min(width, max(self.CARD_MIN_SHORT_WIDTH, by_height))
        return width

    #: 卡片视口里封面以外占的高度：分组标题（约 22）+ 行距 + 卡片页上下内边距。
    CARD_HEADING_ROOM = 22 + 12 + 2 * 12
    #: 再矮也不把封面缩到比这更窄（宁可让第一排露出滚动）。
    CARD_MIN_SHORT_WIDTH = 132

    def _card_columns(self) -> int:
        """能并排放下几张 ≥ ``_TaskCard.MIN_WIDTH`` 的卡（Golden Gate 的缩略图网格）。

        先看视图自己的宽度（滚动区在首次填充时往往还没被布局到最终尺寸），再减去侧栏、
        主区左右留白与容器卡的内边距。
        """
        available = self._cards_available()
        gap = theme_module.SPACE["lg"]
        # 按卡片的最大宽度排：窗口越宽列越多，而不是每张卡越宽。
        return max(1, min(8, (available + gap) // (_TaskCard.MIN_WIDTH + gap + 20)))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._card_page_shown = True
        self._schedule_materialize()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """窗口宽度跨过断点时重排卡片：否则列数会和可用宽度脱节。"""
        super().resizeEvent(event)
        self._refresh_continue()
        self._relayout_cards()
        self._schedule_materialize()

    def _relayout_cards(self) -> None:
        """卡片区宽度变了：列数变了就重排，没变就只把现有卡片调到新的等宽。

        要看的是卡片滚动区视口的宽度（出现滚动条、首次布局落定都会改变它），
        不只是整页的宽度——否则卡片停在填充那一刻算出的宽度上，右侧留出一条空白。
        """
        if self._view_mode != "cards" or not self._cards:
            return
        columns = self._card_columns()
        if columns != self._card_columns_applied:
            self._fill_cards(self._visible_rows())
            self._sync_card_selection()
            return
        width = self._card_width(columns)
        height = self._card_tile_height(list(self._card_rows.values()), width) \
            if self._card_rows else 0
        for slot in self._card_slots.values():
            container = slot["container"]
            if container.width() != width or container.height() != height:
                container.setFixedSize(width, height)
        for card in self._cards.values():
            if card.width() != width:
                card.set_tile_width(width)
        self._size_drop_holder()
        self._schedule_materialize()

    def _size_drop_holder(self) -> None:
        """虚线格只对齐纸页，不把文件名、状态和可选进度条算进高度。"""
        slot = next(iter(self._card_slots.values()), None)
        if slot is not None:
            pad = _TaskCard.PAD
            width = slot["container"].width()
            height = _TaskCard._paper_height(width - pad.left() - pad.right())
            self.drop_holder.setFixedSize(width, height + pad.top() + pad.bottom())

    def _project_label(self, project_id: str) -> str:
        if not project_id:
            return i18n.tr('未归属项目')
        return self._project_names.get(project_id) or i18n.tr('未命名项目')

    def _fill_cards(self, rows: list[adapter.JobRow]) -> None:
        """按项目分组刷新卡片页：分组标题 + 网格任务卡（选中态与表格同步）。

        #654：卡片页**虚拟化**——布局里每个任务只放一个空容器，`_TaskCard` 只为
        视口内行创建，滚动时回收/复用；外观、焦点、选中、键盘顺序与原先一致。
        """
        # 卡片可以拿键盘焦点：重建前先记住焦点在哪张卡上，并把焦点移出卡片页。
        focused_job = next((job_id for job_id, card in self._cards.items()
                            if card.hasFocus()), "")
        if focused_job or (self.focusWidget() is not None
                           and self.card_page.isAncestorOf(self.focusWidget())):
            self.card_scroll.setFocus(Qt.FocusReason.OtherFocusReason)

        # Keep materialized cards alive across the refresh; unchanged summaries reuse
        # them, everything else is dropped now (the lazy layer recreates on demand).
        previous_cards = dict(self._cards)
        previous_signatures = dict(getattr(self, "_card_signatures", {}))
        for card in previous_cards.values():
            card.hide()  # before detaching (see segment_assist._clear)
            card.setParent(None)
        self._cards = {}
        self._card_signatures = {}
        self._card_slots = {}
        self._card_rows = {}
        self._card_order = []

        self.drop_holder.hide()
        self.drop_holder.setParent(self)      # 摘出卡片页，下面清空时不会跟着销毁
        while self.card_layout.count():
            item = self.card_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()  # before detaching (see segment_assist._clear)
                widget.setParent(None)
                widget.deleteLater()

        groups: dict[str, list[adapter.JobRow]] = {}
        for row in rows:
            groups.setdefault(row.project_id or "", []).append(row)

        columns = self._card_columns()
        self._card_columns_applied = columns
        card_width = self._card_width(columns)
        card_height = self._card_tile_height(rows, card_width) if rows else 0
        # #442: containers have no geometry until Qt lays the page out, so a
        # viewport test saw every task at (0, 0) and materialized a real card for
        # every task on each refresh.  Record the intended top from the known
        # grid metrics instead; visibility then never depends on layout timing.
        gap, y = theme_module.SPACE["lg"], theme_module.SPACE["md"]
        # 所有任务和导入格放得下一排时，让小项目并排，标题仍与自己的卡片对齐。
        compact = len(groups) > 1 and len(rows) + 1 <= columns
        if compact:
            strip = QWidget()
            strip_layout = QHBoxLayout(strip)
            strip_layout.setContentsMargins(0, 0, 0, 0)
            strip_layout.setSpacing(theme_module.SPACE["lg"])
            self.card_layout.addWidget(strip)
        for project_id, items in groups.items():
            section = QWidget()
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(0, 0, 0, 0)
            section_layout.setSpacing(theme_module.SPACE["sm"])
            # 已经选中了一个项目：上面的标签就是标题，分组标题不再重复一遍。
            if not (self.project_filter.currentData() or ""):
                heading_row = QHBoxLayout()
                section_layout.addLayout(heading_row)
                heading_row.setSpacing(theme_module.SPACE["sm"])
                heading_row.setContentsMargins(_TaskCard.PAD.left(), 0, 0, 0)
                heading = style_module.PreferredElideLabel(self._project_label(project_id))
                heading.setObjectName("groupHeading")
                heading_row.addWidget(heading)
                count = QLabel(i18n.tr_n('{v0} 个任务', len(items), v0=len(items)))
                count.setObjectName("hint")
                heading_row.addWidget(count, 0, Qt.AlignmentFlag.AlignBaseline)
                heading_row.addStretch(1)
                y += heading.sizeHint().height() + theme_module.SPACE["sm"]

            grid = QGridLayout()
            section_layout.addLayout(grid)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(theme_module.SPACE["lg"])
            grid.setVerticalSpacing(theme_module.SPACE["lg"])
            for position, row in enumerate(items):
                signature = _card_signature(row)
                container = QWidget(section)
                container.setFixedSize(card_width, card_height)
                grid.addWidget(container, position // columns, position % columns)
                self._card_slots[row.job_id] = {
                    "container": container, "row": row,
                    "top": y + (position // columns) * (card_height + gap),
                    "height": card_height}
                self._card_rows[row.job_id] = row
                self._card_order.append(row.job_id)
                self._card_signatures[row.job_id] = signature
                previous = previous_cards.pop(row.job_id, None)
                if previous is not None and previous_signatures.get(row.job_id) == signature:
                    # Unchanged: re-parent the existing card instead of rebuilding it.
                    self._adopt_card(row.job_id, previous, container, card_width)
                elif previous is not None:
                    previous.deleteLater()
            # 每个项目只结算一次：整组行高 + 组间距（与真实布局一致）。
            y += ((len(items) + columns - 1) // columns) * (card_height + gap)
            last_grid, last_count = grid, len(items)
            for column in range(columns):
                grid.setColumnStretch(column, 0)
            grid.setColumnStretch(columns, 1)     # 多出来的宽度留在右侧，卡片保持紧凑
            if compact:
                strip_layout.addWidget(section, 0, Qt.AlignmentFlag.AlignTop)
            else:
                self.card_layout.addWidget(section)
        if compact:
            strip_layout.addStretch(1)
        for stale in previous_cards.values():
            stale.deleteLater()
        if groups:
            # 虚线格排在最后一组的最后一张卡后面（与卡片同一套网格）。
            self.drop_holder.setParent(last_grid.parentWidget())
            last_grid.addWidget(self.drop_holder, last_count // columns, last_count % columns)
            last_grid.setAlignment(self.drop_holder,
                                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self._size_drop_holder()
            self.drop_tile.show()
            self.drop_holder.show()
        self.card_layout.addStretch(1)
        self._materialize_cards()
        if focused_job in self._cards:
            self._cards[focused_job].setFocus(Qt.FocusReason.OtherFocusReason)

    # -- 卡片虚拟化（#654） -------------------------------------------------
    def _card_tile_height(self, rows: list[adapter.JobRow], width: int) -> int:
        """卡片在给定宽度下的统一高度（带进度条的比不带的高 10 px，取较高者）。"""
        plain = next((row for row in rows if _row_percent(row) is None), None)
        with_bar = next((row for row in rows if _row_percent(row) is not None), None)
        height = 0
        for sample in (plain, with_bar):
            if sample is None:
                continue
            probe = _TaskCard(sample, tone=_status_tone(sample))
            probe.set_tile_width(width)
            height = max(height, probe.height())
            probe.deleteLater()
        if height <= 0 and rows:
            probe = _TaskCard(rows[0], tone=_status_tone(rows[0]))
            probe.set_tile_width(width)
            height = probe.height()
            probe.deleteLater()
        return height

    def _schedule_materialize(self) -> None:
        if self._materialize_timer is not None and not self._materialize_timer.isActive():
            self._materialize_timer.start()

    def _materialize_cards(self) -> None:
        """Create cards for rows near the viewport, drop cards far outside it."""
        if not self._card_slots:
            return
        if not self._card_page_shown or len(self._card_slots) <= self.CARD_VIRTUALIZE_MIN:
            # Normal-size libraries and the first layout pass keep every card: the
            # bound that matters is only for pages that would otherwise hold one card
            # per task (the endurance run's thousands of tasks).
            for job_id in list(self._card_slots):
                self._materialize_one(job_id)
            return
        viewport = self.card_scroll.viewport()
        if not self.card_scroll.isVisible():
            # Hidden page (the workbench is showing): release every card; they come
            # back on show.  This is what keeps an endurance run's memory flat.
            for job_id in list(self._cards):
                self._dematerialize(job_id)
            return
        offset = self.card_scroll.verticalScrollBar().value()
        margin = max(80, viewport.height())         # one extra screen above and below
        first, last = offset - margin, offset + viewport.height() + margin
        for job_id, slot in self._card_slots.items():
            top = slot.get("top", 0)
            if top + slot.get("height", 0) >= first and top <= last:
                self._materialize_one(job_id)
            else:
                self._dematerialize(job_id)

    def _materialize_one(self, job_id: str) -> None:
        if job_id in self._cards:
            return
        slot = self._card_slots.get(job_id)
        if slot is None:
            return
        container = slot["container"]
        row = slot["row"]
        card = self._build_card(row, container)
        card.set_tile_width(container.width())
        card.setGeometry(0, 0, container.width(), container.height())
        card.set_selected(job_id in set(self.selected_job_ids()))
        card.show()
        self._cards[job_id] = card
        # Deferred construction: ask for the cover only when the card appears.
        self._request_preview(job_id, row.filename, card.paper)

    def _adopt_card(self, job_id: str, card: "_TaskCard",
                    container: QWidget, width: int) -> None:
        card.setParent(container)
        card.set_tile_width(width)
        card.setGeometry(0, 0, container.width(), container.height())
        card.show()
        self._cards[job_id] = card

    def _dematerialize(self, job_id: str) -> None:
        card = self._cards.pop(job_id, None)
        if card is None:
            return
        card.hide()
        card.setParent(None)
        card.deleteLater()

    def _ensure_card_visible(self, job_id: str) -> "_TaskCard | None":
        slot = self._card_slots.get(job_id)
        if slot is None:
            return None
        self._materialize_one(job_id)
        card = self._cards.get(job_id)
        if card is not None:
            self.card_scroll.ensureWidgetVisible(slot["container"])
        return card

    def _build_card(self, row: adapter.JobRow, parent: QWidget) -> "_TaskCard":
        """Create one card and wire it directly (no bound-method signal forwarding)."""
        card = _TaskCard(row, tone=_status_tone(row), parent=parent)
        card.clicked.connect(self._select_job_from_card)
        card.activated.connect(self._open_job_from_card)
        # #654: `connect(self.checkRequested.emit)` stored a bound method per card,
        # which is retained for the card's lifetime; a signal-to-signal connection
        # delivers the same signal without the extra object (C-110/Codex finding).
        card.attentionRequested.connect(self.checkRequested)
        card.navigate.connect(self._navigate_cards)
        return card

    def _select_job_from_card(self, job_id: str) -> None:
        for row_index in range(self.table.rowCount()):
            item = self.table.item(row_index, 0)
            if item is not None and str(item.data(
                    Qt.ItemDataRole.UserRole) or "") == job_id:
                self.table.clearSelection()
                self.table.selectRow(row_index)
                return

    def _navigate_cards(self, job_id: str, step: int) -> None:
        """方向键：左右 = 前/后一张，上下 = 上/下一行（±100 表示"一行"）。

        #654：键盘顺序覆盖**全部**行（不只是已实体化的卡），目标卡按需实体化。
        """
        order = self._card_order or list(self._cards)
        if job_id not in order:
            return
        columns = max(1, self._card_columns_applied or 1)
        delta = step if abs(step) < 100 else (columns if step > 0 else -columns)
        target = order.index(job_id) + delta
        if 0 <= target < len(order):
            card = self._ensure_card_visible(order[target])
            if card is not None:
                card.setFocus(Qt.FocusReason.OtherFocusReason)

    def _open_job_from_card(self, job_id: str) -> None:
        self._select_job_from_card(job_id)
        self.openRequested.emit(job_id)

    def _sync_card_selection(self) -> None:
        selected = set(self.selected_job_ids())
        for job_id, card in self._cards.items():
            card.set_selected(job_id in selected)

    def selected_job_ids(self) -> list[str]:
        """当前选中的任务（按列表顺序，去重）。"""
        rows = sorted({item.row() for item in self.table.selectedItems()})
        ids: list[str] = []
        for row in rows:
            item = self.table.item(row, 0)
            if item is None:
                continue
            job_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if job_id and job_id not in ids:
                ids.append(job_id)
        return ids

    def selected_job_id(self) -> str:
        """兼容单选用途：返回第一个选中的任务。"""
        ids = self.selected_job_ids()
        return ids[0] if ids else ""

    def _select_current_row_for_keyboard(self) -> None:
        """键盘用户进入表格时，把"当前行"变成"选中行"。

        Qt 的行为（R63 实测）：`QTableWidget` 填完行以后 `currentRow()` 已经是 0，但**没有任何
        选中项**；只有一行（或已经停在第一行）时方向键不会改变 current，于是永远不触发
        `itemSelectionChanged`——三个动作按钮对纯键盘用户**永远是灰的**，而且 Tab 也到不了它们
        （禁用控件会被焦点链跳过）。这里在表格拿到键盘焦点（或行数变化且表格有焦点）时，
        只要还没有任何选中项就选中当前行。只在"没有选中"时动手，所以不会清掉鼠标多选
        （`selectRow` 会清空多选），也不会和用户的取消选择打架。
        """
        if self.selected_job_ids():
            return
        row = self.table.currentRow()
        if row < 0 and self.table.rowCount() > 0:
            # 焦点进入表格时 Qt 还没设置 current（FocusIn 先于 currentIndex 初始化），
            # 此时按"第一行"给一个起点，与 Qt 随后的行为一致。
            row = 0
        if 0 <= row < self.table.rowCount():
            self.table.selectRow(row)

    def eventFilter(self, watched, event):  # noqa: N802 - Qt 命名
        """表格拿到键盘焦点时给它一个"当前行即选中行"的起点（键盘可达性的前提）。"""
        if watched is getattr(self, "manage_projects_button", None) \
                and event.type() in (QEvent.Type.Resize, QEvent.Type.Show,
                                     QEvent.Type.LayoutDirectionChange):
            self._place_badge()
        if watched is getattr(self, "table", None) and event.type() == QEvent.Type.FocusIn:
            self._select_current_row_for_keyboard()
        if (event.type() == QEvent.Type.Resize and hasattr(self, "card_scroll")
                and watched is self.card_scroll.viewport()):
            QTimer.singleShot(0, self, self._relayout_cards)
        if watched is getattr(self, "engine_card", None) and (
                event.type() == QEvent.Type.MouseButtonRelease
                or (event.type() == QEvent.Type.KeyPress
                    and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space))):
            self.connectionRequested.emit()
            return True
        return super().eventFilter(watched, event)

    def set_connection_overview(self, overview: dict, title: str = "") -> None:
        """芯片显示最严重的那一条（● 连接正常 / ● 视觉模型未测试 / ● 翻译模型连接失败）。

        配置本身不完整时由 :meth:`set_engine_problem` 说「未配置」，这里不覆盖。
        """
        if self.setup_banner.isVisible():
            return
        from . import connection_status

        # 底部只写「连接名 · 模型」，状态交给圆点颜色和悬停提示（阶段 1 画布）。
        summary = connection_status.describe(overview)
        self.engine_label.setText(title or summary)
        self.engine_model.setVisible(False)
        self.engine_dot.setProperty("state", {"ok": "ok", "danger": "error",
                                              "warning": "warn"}.get(overview.get("tone"), "muted"))
        style_module.repolish(self.engine_dot)
        self.engine_card.setToolTip(summary)

    def _selection_changed(self) -> None:
        ids = self.selected_job_ids()
        # 作用于选中任务的动作：没选中就不出现（隐藏优于禁用；双击/回车也能打开）。
        for button, wanted in ((self.open_button, len(ids) == 1),
                               (self.move_button, bool(ids)), (self.delete_button, bool(ids))):
            button.setEnabled(wanted)
            button.setVisible(wanted)
        self.move_button.setText(
            i18n.tr("移动到项目…（{v0} 个）", v0=len(ids)) if len(ids) > 1
            else i18n.tr("移动到项目…"))
        self._sync_card_selection()
        self.delete_button.setText(
            i18n.tr("删除任务（{v0} 个）", v0=len(ids)) if len(ids) > 1
            else i18n.tr("删除任务"))
        self._sync_status_label()

    def _move_selected(self) -> None:
        ids = self.selected_job_ids()
        if ids:
            self.moveToProjectRequested.emit(ids)

    def _open_selected(self) -> None:
        job_id = self.selected_job_id()
        if job_id:
            self.openRequested.emit(job_id)

    def _delete_selected(self) -> None:
        for job_id in self.selected_job_ids():
            self.deleteRequested.emit(job_id)

    def select_job(self, job_id: str) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and str(item.data(Qt.ItemDataRole.UserRole)) == job_id:
                self.table.selectRow(row)
                return


#: Core stage id → short label for the run status line.
_RUN_STAGE_LABELS = {
    "document_processing": "读取原文", "segment_build": "切分段落",
    "terminology": "术语", "understanding": "全文理解", "translation": "翻译",
    "review": "审校", "annotation": "标注", "delivery": "交付", "report": "报告",
}
_STALL_AFTER_S = 120


def _parse_iso(value) -> float | None:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def _as_seconds(value) -> float | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds >= 0 else None


def _trace_active_seconds(job_id: str) -> float | None:
    """Active work seconds from the run tracker, when this build has #320.

    #320 exposes ``folith.trace.trace.active_seconds(job_id)`` for the run this
    process is still tracking.  Extracted so tests can drive the branch without a
    real run, and so builds before #320 degrade to ``None`` instead of raising.
    """
    try:
        from folith import trace as trace_module
    except Exception:  # pragma: no cover - trace is a core module; stay defensive
        return None
    manager = getattr(trace_module, "trace", None)
    accessor = getattr(manager, "active_seconds", None)
    if not callable(accessor):
        return None
    try:
        return _as_seconds(accessor(job_id))
    except Exception:
        return None


def _history_active_seconds(job_id: str, raw: dict) -> float | None:
    """``active_seconds`` of the finished run from the task's history.json (#320).

    The run record is written per task under ``<job>/.performance/history.json``.
    Match the finished run by ``run_id`` when the runtime record carries one, else by
    its finish time; an older segment of the same task must never stand in for the
    run being shown.
    """
    if not job_id:
        return None
    try:
        history_path = adapter.core.job_dir(job_id) / ".performance" / "history.json"
    except Exception:
        return None
    try:
        import json
        entries = json.loads(history_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(entries, list):
        return None
    candidates = [entry for entry in entries
                  if isinstance(entry, dict) and str(entry.get("task_id") or "") == job_id]
    if not candidates:
        return None

    run_id = str(raw.get("run_id") or "")
    if run_id:
        for entry in reversed(candidates):
            if str(entry.get("run_id") or "") == run_id:
                return _as_seconds(entry.get("active_seconds"))

    finished = _parse_iso(raw.get("finished_at"))
    if finished is not None:
        for entry in reversed(candidates):
            entry_finished = _parse_iso(entry.get("finished_at"))
            if entry_finished is not None and abs(entry_finished - finished) <= 2.0:
                return _as_seconds(entry.get("active_seconds"))
        # This run's history entry is not flushed yet; showing an older segment's
        # active time would be wrong, so let the caller keep the wall-clock wording.
        return None
    return _as_seconds(candidates[-1].get("active_seconds"))


def _active_run_minutes(job_id: str, raw: dict) -> int | None:
    """Minutes actually worked for the finished run, or ``None`` when not recorded.

    #320's heartbeat-based active time wins over the ``started_at`` → ``finished_at``
    difference, which counts a laptop sleeping or the process being frozen.  When
    neither the live accessor nor the history entry has the number (this tree before
    #320, or records from before it), the caller keeps the old wall-clock wording
    rather than showing nothing or zero.
    """
    if not job_id:
        return None
    seconds = _trace_active_seconds(job_id)
    if seconds is None:
        seconds = _history_active_seconds(job_id, raw)
    if seconds is None:
        return None
    return max(1, int(round(seconds / 60)))


def run_status_view(runtime: dict, *, note: str, running: bool, completed: int,
                    total: int, unit: str, now: float | None = None,
                    job_id: str = "", stage_title: str = "") -> tuple[str, str]:
    """(tone, line) for the run status group: colour and the words that say the same.

    Tones: running / waiting (model call in flight) / retrying / stalled / failed /
    paused / done / idle.  "Stalled" uses the core's own ``stalled`` status, or no
    progress for ``_STALL_AFTER_S`` seconds while running.

    ``job_id`` is optional: with it, a finished run's active work time (#320) is
    preferred over the ``started_at`` → ``finished_at`` difference; when no active
    record exists the old wall-clock wording is kept unchanged.

    ``stage_title`` (B-134): the phase label from :func:`stage.stage_headline`
    ("翻译进行中" / "译后检查进行中").  While a run is in flight the line starts
    with it so "翻译" and "译后检查 / 审校" are never conflated — that title, the
    step bar highlight and the footer percentage all come from the same source.
    """
    now = time.time() if now is None else now
    note = i18n.tr_dynamic(str(note or ""))
    status = str(runtime.get("status") or "")
    # The view's ``runtime`` is the raw runtime record (timestamps, stage, operation).
    raw = runtime.get("runtime") if isinstance(runtime.get("runtime"), dict) else runtime
    operation = str(raw.get("operation_id") or raw.get("operation")
                    or runtime.get("operation_id") or "")
    # 状态行只写最新一条状态消息（最新的用户可见事件 / 阶段说明），不再带「阶段 · N / M 页」
    # 前缀：进度已经由进度条和百分比说了。
    latest = i18n.tr_dynamic(str(raw.get("last_event") or "").strip())
    last_progress = _parse_iso(raw.get("last_progress_at"))
    waiting_since = _parse_iso(raw.get("model_wait_started_at"))
    if status == "completed":
        started = _parse_iso(raw.get("started_at"))
        # #320: prefer the heartbeat-based active work time.  It excludes laptop
        # sleep / a frozen process, which the wall-clock difference counts.
        active_minutes = _active_run_minutes(job_id, raw)
        if active_minutes is not None:
            return "done", i18n.tr('已完成 · {v0} 分钟', v0=max(1, active_minutes))
        finished = _parse_iso(raw.get("finished_at")) or now
        minutes = int(round((finished - started) / 60)) if started else 0
        return "done", (i18n.tr('已完成 · {v0} 分钟', v0=max(1, minutes)) if started
                        else i18n.tr('已完成'))
    if status == "failed":
        return "failed", note or i18n.tr('步骤失败')
    if status == "stalled":
        return "stalled", note or i18n.tr('暂无运行信号')
    if status in ("paused", "interrupted", "cancelled", "idle_incomplete"):
        error = raw.get("error")
        if status == "paused" and isinstance(error, dict) and error.get("type") == "PrivacyModeBlockedError":
            note = i18n.tr_dynamic(error.get("message") or "") or note
        return "paused", note or i18n.tr('已暂停')
    if not running:
        return "idle", note

    def _titled(message: str) -> str:
        """运行中的行：阶段标题在前，具体进展在后（B-134 口径唯一的标题来源）。"""
        title = stage_title  # already translated by stage_headline
        body = str(message or "").strip()
        if title and body and body != title:
            return f"{title} · {body}"
        return title or body

    # CX-85 阻断 3：等待 / 停滞必须先判，不能被翻译生成的「有最新事件」提前返回
    # 覆盖。基线的顺序就是 stalled → waiting → 普通 running。
    if "retry" in operation:
        return "retrying", _titled(latest or note)
    if last_progress and now - last_progress > _STALL_AFTER_S:
        minutes = _stalled_minutes(now - last_progress)
        stalled = i18n.tr('已有 {v0} 分钟没有进展，可以暂停后重试', v0=minutes)
        # 停滞提示可以与最新事件并列，但不被它盖住。
        return "stalled", " · ".join(p for p in (stalled, latest) if p)
    if waiting_since and (not last_progress or waiting_since >= last_progress):
        seconds = int(max(0, now - waiting_since))
        return "waiting", _titled(i18n.tr('正在等待模型响应 · {v0} 秒', v0=seconds))
    return "running", _titled(latest or note)


from .status_widgets import (CheckStatusButton, ClickableLabel,
                             RoundTab, RunStatusGroup, stage_line)

class WorkbenchView(QWidget):
    """多段工作台：就地编辑的双语网格 + 右侧操作栏 + 交付标签页。

    设计要点（对应验收项）：

    * **译文在网格里改**（docs/agent-inspector-workspace.md："一个内容只能有一个
      可写位置"）：当前行展开，译文格就是编辑框；右侧操作栏作用于选中的行，
      不重复原文与译文；
    * **网格是虚拟的**：只存在一个活动编辑器（浮在当前行上，见
      :mod:`folith.qt.segment_editor`），所以几千段的文档也不会创建大量重型
      编辑控件（§6.B）；
    * **后台刷新不重建正在输入的编辑器**：同一段落再次被选中时不触碰编辑器，
      列表重建按稳定段身份恢复选中（§6.B）；
    * **过滤复用核心语义**：搜索/状态筛选调用 `core.translation_visible_indexes`，
      界面不另写一套筛选规则（不制造第二套真值）；
    * **导航是阶段步骤条**：准备 → 翻译 → 审校 → 交付为主线，术语与"更多"
      （原页、检查与修复、运行记录，学术模式下还有报告/案例/合规）为旁路；
      `tabs` 只是页面容器，它的标签栏不显示（见 `show_page` / `stage.stage_view`）。
    """

    #: 检查器的默认宽度；双击它左侧的分割条回到这个宽度。
    #: 右栏（检查器 / 检查与修复）的默认宽度：两者共用一个宽度，切换时网格不跳（模板 B）。
    INSPECTOR_WIDTH = 360
    #: 文档结构面板上次是开还是关（客户端偏好，不写进任务目录）。
    OUTLINE_OPEN_KEY = "workspace/outline_open"

    backRequested = Signal()
    startRequested = Signal()
    pauseRequested = Signal()
    cancelRequested = Signal()
    retryRequested = Signal()
    reviewCurrentRequested = Signal(int)
    reviewAllRequested = Signal()
    reviewSelectedRequested = Signal(list)
    retranslateRequested = Signal(int)
    candidateAdoptRequested = Signal(str)      # candidate_id：采用候选（核心事务）
    candidateDiscardRequested = Signal(str)    # candidate_id：丢弃候选
    discardDraftRequested = Signal(int)
    excludeRequested = Signal(int)
    includeRequested = Signal(str)
    scopeRequested = Signal()                  # 译前按页/章/节选择翻译范围
    revealLogRequested = Signal(str)           # job_id
    followupRetryRequested = Signal(str)       # "understanding" | "annotation"
    followupResumeRequested = Signal()
    entityPreviewRequested = Signal(str, str)
    entityRepairRequested = Signal(str, str, list)
    entityAcceptRequested = Signal(str)
    rescanRequested = Signal(dict)
    reportRepairRequested = Signal(str, list)
    reportAnswerRequested = Signal(str, str)
    reportRebuildRequested = Signal()
    reportTemplateAddRequested = Signal()
    reportTemplateRemoveRequested = Signal()
    caseApproveRequested = Signal(str)
    caseExcludeRequested = Signal(str)
    caseReplaceRequested = Signal(str)
    caseBaselineSaveRequested = Signal(str, str)
    caseBaselineRejectRequested = Signal(str, str)
    qaRenderRequested = Signal()
    qaFactToggled = Signal(str, bool)
    restoreRequested = Signal(int)             # 恢复人工修改之前的译文
    structureRequested = Signal(str, int)     # 操作名（见 adapter.STRUCTURE_OPERATIONS / "undo"）, 段索引
    lockRequested = Signal(int)               # 锁定 / 解锁当前段（#151 AC3）
    deliverRequested = Signal()
    deliverWithRiskRequested = Signal()        # 接受剩余风险后交付
    privacyBadgeClicked = Signal()
    supplementRequested = Signal(list)         # 这次补生成的交付开关键
    exportRequested = Signal()
    saveSnapshotRequested = Signal(int)
    # 交付工作区的文件级/整包动作：版本号随信号一起走，窗口层不必再猜"当前是哪个版本"。
    downloadDeliveryZipRequested = Signal(int)
    openDeliveryFolderRequested = Signal(int)
    saveDeliveryAssetRequested = Signal(str, int)      # 资产名, 版本
    showDeliveryAssetInfoRequested = Signal(str, int)  # 资产名, 版本
    refreshRequested = Signal()
    termAddRequested = Signal(str, str)     # 从选中文字加入术语库：原文, 译文
    termEditRequested = Signal(object)      # 从术语建议卡编辑这条术语
    askAgentRequested = Signal(int, str)    # 询问 Agent：段索引, 问题
    suggestRequested = Signal(int, str)     # 按要求重译：段索引, 要求
    analyzeRequested = Signal(int)          # 进一步审视本段
    saveAllDraftsRequested = Signal()
    discardAllDraftsRequested = Signal()
    profileEditRequested = Signal()         # 修改文档画像
    promoteMemoryRequested = Signal()       # 把本任务确认过的知识提升到项目记忆
    styleRuleRequested = Signal(dict, str)  # 审校：保存为项目风格规则
    reportExportRequested = Signal(str)     # 报告导出："docx" | "md"
    findReplaceRequested = Signal()
    excludeFragmentsRequested = Signal(list)
    connectionSettingsRequested = Signal()
    draftSaved = Signal(str, str, str)      # job_id, segment_uid, text
    editSubmitted = Signal(int)
    revealRequested = Signal(str)
    openAssetRequested = Signal(str)
    copyPathRequested = Signal(str)
    setupStartRequested = Signal(dict)      # 译前准备的「开始翻译」载荷
    setupCreateProjectRequested = Signal()  # 译前准备里点「新建项目…」
    setupScopeRequested = Signal()          # 译前准备里的「翻译范围…」（#28）
    setupTermbaseAddRequested = Signal()
    setupStyleProfileRequested = Signal()
    setupTermbaseRemoveRequested = Signal()
    setupLiteratureAddRequested = Signal()
    setupLiteratureRemoveRequested = Signal()
    findingResolveRequested = Signal(list, str, str)    # finding_ids, action, note
    suggestionApplyRequested = Signal(dict, str)        # queue item, note
    sourceConfirmRequested = Signal(int, str)           # segment index, note
    reviewRevokeRequested = Signal(str)                 # triage record key
    reviewTriageToggleRequested = Signal(bool)          # 本任务的自动处理开关
    # 术语页（暂存修改 / 冻结 / 逐条修订）
    glossaryDraftRequested = Signal(list)
    glossaryFreezeRequested = Signal(list)
    glossaryUnfreezeRequested = Signal()
    glossaryBypassRequested = Signal()
    glossaryEntryUpdateRequested = Signal(str, dict)
    glossaryEntryAddRequested = Signal(dict)
    glossaryStatusRequested = Signal(list, str)   # entry ids, status
    glossaryEntryDeleteRequested = Signal(str)
    terminologyReplaceRequested = Signal(str, str, object)
    terminologyUndoRequested = Signal()
    terminologyMergeRequested = Signal(str, str, list)
    terminologyRevalidateRequested = Signal()

    COLUMNS = ("段", "原文", "译文")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = preferences.settings()
        self.job_id = ""
        self.config: adapter.EngineConfig | None = None
        self._all_rows: list[adapter.SegmentRow] = []
        self._rows_by_index: dict[int, adapter.SegmentRow] = {}
        self._rows_by_uid: dict[str, adapter.SegmentRow] = {}
        self._pos_by_index: dict[int, int] = {}
        self._pos_by_uid: dict[str, int] = {}
        self._selection_version = 0
        self._selected_key: tuple | None = None
        self._excluded_by_index: dict[int, dict] = {}
        self._findings_by_segment: dict[int, list[dict]] = {}
        self._source_flags_by_segment: dict[int, list[dict]] = {}
        self._review_items_by_segment: dict[int, list[dict]] = {}
        self._segment_glossary = None
        #: Submitted edits whose background save has not landed yet (index → text).
        self._pending_saved: dict[int, str] = {}
        self._rows: list[adapter.SegmentRow] = []
        self._syncing_segment_selection = False
        self._projections_loading = False
        self._pending_projection_page = ""
        self._restore_outline_on_load = False
        self._delivery_state: dict | None = None  # state object the preview was built from
        self._grid_source: tuple | None = None  # (rows, state, job_id, look) last rendered
        #: 本视图渲染的权威状态。**普通属性**：赋值本身没有副作用；换状态一律走
        #: ``_replace_state()``（它才让全部域版本前进，静态检查拦直接赋值）。
        #: 这里是初始化：还没有任何派生缓存，所以不需要（也没有东西可以）失效。
        self._state: dict = {}  # domain-cache: allow initial value, nothing cached yet
        # 译前准备视图（adapter.task_setup_view）。``None`` 表示"没有准备面"，
        # 此时一律按"已开始"处理，旧的调用路径（测试、恢复）不受影响。
        self._setup_view: dict | None = None
        self._current_index = -1
        self._loaded_uid = ""
        #: 上一次由程序装载进编辑框的文本。编辑框里还是它，就说明用户没动过，
        #: 后台可以安全改写；不一样就一律不碰（见 `_sync_inline_target`）。
        self._loaded_text = ""
        self._loading = False
        self._dirty = False
        self._last_runtime: dict = {}
        # 新提示替换旧提示，复用随工作台销毁的定时器。
        self._task_notice_timer = QTimer(self)
        self._task_notice_timer.setSingleShot(True)
        self._task_notice_timer.timeout.connect(self._render_runtime)
        self._snapshots: list[dict] = []
        #: The derived, read-only projections that arrive with the state (they
        #: are computed on a worker thread because each walks the document).
        self._models: dict = {}
        #: True while the worker thread owns the expensive projections.
        self._delivery_owned_by_background = False
        self._delivery_rendered = False
        self._delivery_preview: dict = {}
        self._delivery_preview_at = 0.0
        self._delivery_key: tuple = ()
        self._search = ""
        self._status_filter = "全部"
        self._only_edited = False
        self._only_issues = False
        self._excluded_signature: tuple | None = None
        self._review_key: tuple = ()
        self._review_items: list[dict] = []
        self._assist_index = -1
        self._terms_key: tuple = ()
        from .workers import TaskRunner
        self._terms_runner = TaskRunner(self, max_threads=1)
        self._term_count_runner = TaskRunner(self, max_threads=1)
        self._tm_runner = TaskRunner(self, max_threads=1)
        self._tm_request_key = None
        self._tm_pending = None
        self._tm_snapshot = tm_snapshot.shared_cache()
        self._term_count_pending = False
        self._terms_generation = 0
        self._terms_dialog = None
        self._followup_key: tuple = ()
        self._qa_key: tuple = ()
        self._cases_key: tuple = ()
        self._report_key: tuple = ()
        #: Explicit projection-domain revisions (issue #324 P3).  Cache keys use
        #: these instead of ``id(state)``: a delta bumps only the domains it
        #: touched, a whole-state *replacement* bumps all of them.  A stale
        #: object identity can no longer silently keep an old panel.
        self._domain_revs: dict[str, int] = {name: 0 for name in _DOMAIN_NAMES}
        #: 任务打开时读入的大纲负载（sidecar + 解析状态）；之后只在结构变化时重算映射。
        self._outline_payload: dict = {}
        self._outline_mapping: dict = {}
        self._outline_key: tuple | None = None

        self._autosave = QTimer(self)
        self._autosave.setSingleShot(True)
        self._autosave.setInterval(DRAFT_AUTOSAVE_MS)
        self._autosave.timeout.connect(self.flush_draft)

        # ---- 头部：两行 ------------------------------------------------------
        #   第一行 = 身份与运行：返回 / 文件名 / 状态 / 运行说明 / 进度 / 动作
        #   第二行 = 阶段步骤条（准备 → 翻译 → 审校 → 交付）
        # 原来第二行是三个事实芯片（进度 / 审校 / 必须处理），它们各自用不同口径回答
        # "现在怎么样"，互相对不上；这些事实现在是步骤条上每一步的一句状态，
        # 全部来自 `stage.stage_view` 这一个出处。
        # Golden Gate 统一工具栏：返回是一枚圆形按钮（文案作为提示与无障碍名称）。
        self.back_button = QToolButton()
        self.back_button.setObjectName("roundButton")
        self.back_button.setText(i18n.tr('任务列表'))
        self.back_button.setToolTip(i18n.tr('任务列表'))
        self.back_button.setAccessibleName(i18n.tr('任务列表'))
        self.back_button.setIcon(icons.icon("chevron-left", 16, "text-primary"))
        self.back_button.setIconSize(QSize(16, 16))
        self.back_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.clicked.connect(self.backRequested.emit)
        # 文件名与运行时说明都用**可省略**标签：长文件名不能再把进度条和运行控制
        # 挤出可视区（旧版是普通 QLabel，sizeHint 就是整串文字的宽度）。
        self.title_label = style_module.ElideLabel("—")
        self.title_label.setObjectName("workbenchTitle")
        # 只给下限、**不给上限**：ElideLabel 是 Ignored 宽度策略，若再加上限，
        # 布局把剩下的余量分不到它头上，就会回流给返回按钮和状态芯片（实测两者
        # 被撑到 281px，像两个巨大的空按钮）。
        self.title_label.setMinimumWidth(120)

        def _icon_button(button: QPushButton, name: str, token: str = "text-secondary"):
            button.setIcon(icons.icon(name, 16, token))
            button.setIconSize(QSize(16, 16))
            return button

        self.start_button = _icon_button(QPushButton(i18n.tr('开始翻译')), "play", "text-on-accent")
        style_module.set_button(self.start_button, "primary")
        self.pause_button = _icon_button(QPushButton(i18n.tr('暂停')), "pause")
        for button, signal in ((self.start_button, self.startRequested),
                               (self.pause_button, self.pauseRequested)):
            button.clicked.connect(signal.emit)
        # #763: 破坏性的「取消任务」不再和「暂停」同形并排（误触风险），低频的
        # 「重试当前步骤」一起收进顶栏的「更多」菜单；快捷键仍在「任务」菜单里。
        self.cancel_action = QAction(icons.icon("stop", 16, "danger"),
                                     i18n.tr('取消任务'), self)
        self.cancel_action.setToolTip(
            i18n.tr('停止当前任务；已完成的进度会保留，可以稍后继续'))
        self.cancel_action.triggered.connect(self.cancelRequested.emit)
        self.retry_action = QAction(icons.icon("refresh", 16, "text-secondary"),
                                    i18n.tr('重试当前步骤'), self)
        self.retry_action.setToolTip(i18n.tr('重新执行失败的步骤'))
        self.retry_action.triggered.connect(self.retryRequested.emit)

        # 审校动作：`review_selected_button` 跟当前选区绑定，留在筛选条；
        # "审校全部段落"不再是头部常驻按钮，而是审校阶段由步骤条推荐的下一步。
        self.review_selected_button = _icon_button(QPushButton(i18n.tr('审校所选段落')), "shield-check")
        self.review_selected_button.setEnabled(False)
        self.review_selected_button.clicked.connect(
            lambda: self.reviewSelectedRequested.emit(self.selected_indexes()))

        # 推荐的下一步：随阶段变化（重试失败的审校 / 处理问题 / 冻结并交付）。
        # ElideButton：外语文案放不下时省略（"…"）并把完整文字放进悬停提示，
        # 普通 QPushButton 只会把字裁掉（俄语实测少半句、数字看不见）。
        self.stage_action_button = _icon_button(style_module.ElideButton(""), "arrow-right",
                                                "text-on-accent")
        style_module.set_button(self.stage_action_button, "primary")
        # F1：这是顶栏里最宽的按钮，文案带数字（「继续处理 1 个必须处理的问题」），
        # 它的 minimumSizeHint 直接决定工作台——进而窗口——的最小宽度，会把首页
        # 也一起撑宽（俄语 1418px）。给一个上限，放不下时按钮自己省略（有完整提示）。
        self.stage_action_button.setMaximumWidth(240)
        self.stage_action_button.clicked.connect(self._run_stage_action)
        self.stage_action_button.setVisible(False)
        self._stage_action: dict | None = None

        # 运行状态组（进度 + 百分比 + 状态说明，点开运行记录）与「检查与修复」图标。
        # `progress` 仍指向那根进度条（QProgressBar 同名接口），`status_label`
        # 是状态组里那行说明：原先在左上角文件名下面，与进度隔着整个顶栏。
        self.run_status = RunStatusGroup()
        self.run_status.clicked.connect(self.open_activity)
        self.progress = self.run_status.track
        self.status_label = self.run_status.line
        # 正在进行的一次性操作（审校、交付、导出…），按任务记：顶栏状态组显示它，
        # 不再弹「请稍候」框。值是 {"message", "done", "total", "progress_text"}。
        self._operations: dict[str, dict] = {}
        self.check_button = CheckStatusButton()
        self.check_button.clicked.connect(self._toggle_followup_drawer)
        self.details_button = QToolButton()
        self.details_button.setObjectName("roundButton")
        self.details_button.setIcon(icons.icon("info", 16, "text-secondary"))
        self.details_button.setIconSize(QSize(16, 16))
        self.details_button.setToolTip(i18n.tr('任务详情'))
        self.details_button.setAccessibleName(i18n.tr('任务详情'))
        self.details_button.clicked.connect(self.open_details)
        # 任务详情：顶栏最右的 ⓘ（「更多」菜单撤掉了，2026-10-17 试用反馈）。任务开始后出现。
        self.details_button.setVisible(False)
        # 「检查与修复」图标：任务开始后常驻（有待处理项变色、带数字）。外面一圈留白，
        # 展开卡片时那一圈画成「凸」字上半截。
        self.check_tab = RoundTab(self.check_button)
        self.check_tab.setVisible(False)
        self.details_tab = RoundTab(self.details_button)
        self.details_tab.setVisible(False)

        # 运行控制单独放进一个零边距容器：全部隐藏时整组收掉，不留空槽位。
        #
        # F1（2026-11-04 审校）：顶栏这一组按钮是**整个窗口最小宽度的唯一成因**。
        # 四个按钮横排时俄语界面把窗口撑到 1451px（1920×1080@150% 只有 1280）。
        # 换成可折行的 FlowRow：放不下就折到第二行，最小宽度降到 874/1072/1123/1149，
        # 四种语言都 ≤1280。交付页的四个按钮早就是这么排的（F1 证据见
        # docs/ui-overhaul/10-f1-width-evidence.md）。
        self.header_actions_bar = QWidget()
        self.header_actions_bar.setContentsMargins(0, 0, 0, 0)
        run_controls = components.FlowRow(self.header_actions_bar,
                                          spacing=theme_module.SPACE["sm"], fill=False)
        run_controls.setContentsMargins(0, 0, 0, 0)
        for button in (self.start_button, self.pause_button, self.stage_action_button):
            run_controls.addWidget(button)

        # ---- Golden Gate 统一工具栏（一行，贴住窗口顶边，底部一条发丝线） ----------
        #   返回 · 文件名（下面一行是状态芯片 + 运行说明） · 阶段胶囊（居中）
        #   · 术语/更多 · 进度 · 运行动作
        # 文件名一行。任务状态不再在这里另起一枚芯片：步骤条已经说了每一步的状态，
        # 主按钮说下一步（设计审校 40 号第四节：一件事只在一处说）。
        identity = QVBoxLayout()
        identity.setContentsMargins(0, 0, 0, 0)
        identity.setSpacing(0)
        identity.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        identity_box = QWidget()
        identity_box.setLayout(identity)
        # The title elides; it must not keep the entire workbench above a
        # narrow desktop width after the stage hints and run status compact.
        identity_box.setMinimumWidth(120)
        identity_box.setMaximumWidth(360)

        self.stage_bar = StageBar()
        self.stage_bar.pageRequested.connect(self.show_page)
        self.stage_bar.artifactRequested.connect(self.revealRequested.emit)

        header_card = QFrame()
        header_card.setObjectName("unifiedToolbar")
        # 顶栏的空白处（文件名、按钮之间）也能拖动窗口，像 macOS 的统一工具栏。
        self._header_drag = components.WindowDragArea(header_card)
        header_layout = QHBoxLayout(header_card)
        header_layout.setContentsMargins(theme_module.SPACE["lg"], theme_module.SPACE["sm"],
                                         theme_module.SPACE["lg"], theme_module.SPACE["sm"])
        header_layout.setSpacing(theme_module.SPACE["md"])
        header_layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(identity_box, 1)
        header_layout.addWidget(self.stage_bar, 2)
        # 状态组带一个 stretch：顶栏宽度不够时 Qt 先压缩没有 stretch 的项，之前
        # 它会被一路压到最小宽度 144——"Noch 9 offene Probleme" 只剩一截。给它一份
        # 分配权重后，它与步骤条一起承担压缩，1440 宽下能拿到自己需要的宽度；
        # 真放不下时由 StatusLineLabel 用省略号收尾。
        header_layout.addWidget(self.run_status, 1, Qt.AlignmentFlag.AlignVCenter)
        from .privacy_widgets import PrivacyBadge
        self.privacy_badge = PrivacyBadge()
        self.privacy_badge.setVisible(False)
        self.privacy_badge.clicked.connect(self.privacyBadgeClicked.emit)
        header_layout.addWidget(self.privacy_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.check_tab, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.header_actions_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        self.header_more_button = QToolButton()
        self.header_more_button.setText(i18n.tr('更多'))
        # "更多 ⌄": the chevron is the affordance that this is a menu, not a
        # plain label (the text alone read like a link in the UI review).
        self.header_more_button.setIcon(
            icons.icon("chevron-down", 16, "text-secondary"))
        self.header_more_button.setIconSize(QSize(14, 14))
        self.header_more_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header_more_button.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        self.header_more_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header_more_button.setAccessibleName(i18n.tr('更多'))
        self.header_more_button.setToolTip(i18n.tr('更多任务操作'))
        style_module.set_button(self.header_more_button, "plain", small=True)
        self.header_more_menu = QMenu(self.header_more_button)
        self.header_more_menu.addAction(self.cancel_action)
        self.header_more_menu.addAction(self.retry_action)
        self.header_more_button.setMenu(self.header_more_menu)
        # W-84: Space opened this menu but Enter did not; open on both keys with
        # one shared implementation (macOS and Windows get the same contract).
        components.enable_menu_enter(self.header_more_button)
        self.header_more_button.setVisible(False)
        header_layout.addWidget(self.header_more_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.details_tab, 0, Qt.AlignmentFlag.AlignVCenter)

        # ---- 翻译标签页 ----------------------------------------------------
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(i18n.tr('搜索原文、译文或段号…'))
        # #765: the placeholder is short enough to fit 1280 px in every
        # language; the full wording stays reachable.
        self.search_edit.setToolTip(i18n.tr('搜索原文或译文，或输入段号'))
        self.search_edit.setAccessibleName(i18n.tr('搜索原文、译文或段号'))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._filters_changed)

        self.search_edit.addAction(
            icons.icon("search", 16, "text-muted"),
            QLineEdit.ActionPosition.LeadingPosition)
        self.search_edit.setObjectName("searchField")

        self.status_segments = style_module.SegmentedControl(
            [(name, i18n.tr(name)) for name in STATUS_FILTER_VALUES])
        self.status_segments.changed.connect(self.set_status_filter)
        self.status_buttons: dict[str, QPushButton] = {
            name: self.status_segments.button(name) for name in STATUS_FILTER_VALUES}

        # 筛选收进一个菜单：六个条件同时放在工具条上放不下，也读不过来。
        # 勾选多个时取交集（"含项目术语"且"原文质量问题"……）。
        self.filter_button = QToolButton()
        self.filter_button.setObjectName("toolbarButton")
        self.filter_button.setText(i18n.tr('筛选'))
        self.filter_button.setIcon(icons.icon("filter", 16, "text-secondary"))
        self.filter_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.filter_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.filter_menu = QMenu(self.filter_button)
        self.filter_actions: dict[str, QAction] = {}
        for key, label in (("edited", '只看人工修改'), ("issues", '只看必须处理'),
                           ("terms", '含项目术语'), ("tm", '使用了翻译记忆'),
                           ("source_quality", '原文质量问题'), ("term_issues", '术语问题'),
                           ("notes", '有批注')):
            action = self.filter_menu.addAction(i18n.tr(label))
            action.setCheckable(True)
            action.toggled.connect(self._filters_changed)
            self.filter_actions[key] = action
        self.filter_menu.addSeparator()
        clear = self.filter_menu.addAction(i18n.tr('清除全部筛选'))
        clear.triggered.connect(self.clear_filters)
        self.filter_button.setMenu(self.filter_menu)
        self.only_edited_box = self.filter_actions["edited"]
        self.only_issues_box = self.filter_actions["issues"]

        toolbar = QHBoxLayout()
        # 零边距：`QWidget()` 包装体的默认布局边距（macOS 上约 9–12px × 上下）
        # 会让这一条带子凭空高 24px —— 表格因此要往下挪一整行的距离。
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(theme_module.SPACE["sm"])
        # 搜索框给一个下限：窄窗时它是被压得最狠的控件，压到 164px 连"搜索原文或
        # 译文"的占位文字都读不全。余量先由右侧的弹性占位让，再由它自己收。
        # #765: the placeholder is now short enough to fit 184 px in every
        # language; keeping the field at 200 px leaves the filter chips on one row.
        self.search_edit.setMinimumWidth(200)
        toolbar.addWidget(self.search_edit, 1)
        toolbar.addWidget(self.status_segments)
        # 「筛选」是一组新的开关，与左侧的状态分段控件之间给一组间距离（12px），
        # 组内仍是 8px —— 三种控件挤在一起时，组边界是唯一的分组线索。
        toolbar.addSpacing(theme_module.SPACE["xs"])
        toolbar.addWidget(self.filter_button)
        self.find_replace_button = QToolButton()
        self.find_replace_button.setObjectName("toolbarButton")
        self.find_replace_button.setText(i18n.tr('查找替换…'))
        self.find_replace_button.setIcon(icons.icon("search", 16, "text-secondary"))
        self.find_replace_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.find_replace_button.clicked.connect(self._request_find_replace)
        toolbar.addWidget(self.find_replace_button)
        # 语料检索（#149）：绑定与提示同源 platform_ui，右侧左栏展开。
        self.concordance_button = QToolButton()
        self.concordance_button.setObjectName("toolbarButton")
        self.concordance_button.setCheckable(True)
        self.concordance_button.setText(i18n.tr('语料检索'))
        self.concordance_button.setIcon(icons.icon("search", 16, "text-secondary"))
        self.concordance_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.concordance_button.setAccessibleName(i18n.tr('语料检索'))
        self.concordance_button.setToolTip(
            i18n.tr('在项目 TM 与任务中检索双语语料（{v0}）',
                    v0=components.KeyHint.html("concordance")))
        self.concordance_button.clicked.connect(
            lambda checked: self.set_concordance_open(checked))
        toolbar.addWidget(self.concordance_button)
        # 术语：在左侧展开术语表（和 PDF 原页同一个位置、同样宽），不再是整页。
        # 原页不在这里另放按钮：检查器的「原位置」就是它的入口（⌘⌥P 照旧）。
        self.terms_button = QToolButton()
        self.terms_button.setObjectName("toolbarButton")
        self.terms_button.setCheckable(True)
        self.terms_button.setText(i18n.tr('术语'))
        self.terms_button.setIcon(icons.icon("file-sheet", 16, "text-secondary"))
        self.terms_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.terms_button.setToolTip(i18n.tr('在左侧展开本任务的术语表'))
        self.terms_button.clicked.connect(lambda checked: self.set_terms_open(checked))
        self.terms_button.setVisible(False)
        toolbar.addWidget(self.terms_button)
        # 文档结构：与术语同一个位置、同一种开关；任务有大纲结构时才出现。
        self.outline_button = QToolButton()
        self.outline_button.setObjectName("toolbarButton")
        self.outline_button.setCheckable(True)
        # #765: the segment panel already has 段落结构; naming this one
        # 结构 made two identical buttons on the same screen.
        self.outline_button.setText(i18n.tr('文档结构'))
        self.outline_button.setIcon(icons.icon("list", 16, "text-secondary"))
        self.outline_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.outline_button.setToolTip(i18n.tr(
            '在左侧展开文档结构（{v0}）', v0=components.KeyHint.html("outline")))
        self.outline_button.clicked.connect(lambda checked: self.set_outline_open(checked))
        self.outline_button.setVisible(False)
        toolbar.addWidget(self.outline_button)
        # 翻译范围：译前按页/章/节批量排除（issue #28）。它作用于整份文档，
        # 所以放在文档级工具条上，而不是作用于选中段的右侧操作栏。
        self.scope_button = QToolButton()
        self.scope_button.setObjectName("toolbarButton")
        self.scope_button.setText(i18n.tr('翻译范围…'))
        self.scope_button.setIcon(icons.icon("eye-off", 16, "text-secondary"))
        self.scope_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.scope_button.setToolTip(
            i18n.tr('按页、章或节排除不需要翻译的内容：排除不产生模型调用，原文保留、随时可恢复'))
        self.scope_button.clicked.connect(self.scopeRequested.emit)
        self.scope_button.setVisible(False)
        toolbar.addWidget(self.scope_button)
        toolbar.addStretch(1)
        # ⚠️ Qt 布局坑（macOS + QSS 主题实测）：QHBoxLayout 给 QLabel / QCheckBox
        # 分配的槽位比控件自身的 sizeHint **窄**（复选框 110→99、"筛选"标签 24→22），
        # 于是两颗复选框互相压住 3px —— "只看人工修改"的末字被下一颗的方框盖住。
        # WA_LayoutUsesWidgetRect 让布局按控件整框分配，实测 shortfall 11px → 0。
        # 只挂在这一条工具条上：设置页的复选框在竖排布局里，改全局会动那里已校准的高度。
        # 未提交修改必须看得见："切换段落 / 筛选 / 任务都不丢稿"的承诺在这里兑现。
        self.drafts_banner = QWidget()
        self.drafts_banner.setObjectName("draftsBanner")
        self.drafts_banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        banner = QHBoxLayout(self.drafts_banner)
        banner.setContentsMargins(theme_module.SPACE["md"], theme_module.SPACE["xs"],
                                  theme_module.SPACE["md"], theme_module.SPACE["xs"])
        self.drafts_label = QLabel("")
        self.save_all_drafts_button = QPushButton(i18n.tr('全部保存'))
        self.save_all_drafts_button.clicked.connect(self._save_all_drafts)
        self.discard_all_drafts_button = QPushButton(i18n.tr('全部丢弃'))
        style_module.set_button(self.discard_all_drafts_button, "plain")
        self.discard_all_drafts_button.clicked.connect(self._discard_all_drafts)
        banner.addWidget(self.drafts_label, 1)
        banner.addWidget(self.discard_all_drafts_button)
        banner.addWidget(self.save_all_drafts_button)
        self.drafts_banner.setVisible(False)
        self.toolbar_bar = QWidget()
        self.toolbar_bar.setContentsMargins(0, 0, 0, 0)
        self.toolbar_bar.setLayout(toolbar)

        self.segment_list = QTableView(self)
        self.segment_list.setObjectName("segmentGrid")
        self._segment_model = SegmentTableModel(self.COLUMNS, self.segment_list)
        self.segment_list.setModel(self._segment_model)
        self.segment_list.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self.segment_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.segment_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.segment_list.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self.segment_list.setShowGrid(False)
        # 全部展开、按原文 / 译文中较长的一方自适应行高（acceptance-feedback 第 20 条）。
        self.segment_list.setWordWrap(True)
        self.row_delegate = segment_editor.WorkbenchRowDelegate(self.segment_list)
        self.segment_list.setItemDelegate(self.row_delegate)
        self.segment_list.verticalHeader().setVisible(False)
        self.segment_list.verticalHeader().setDefaultSectionSize(26)
        self.segment_list.horizontalHeader().setHighlightSections(False)
        # #764: the 原文 / 译文 headers follow the reading edge — left in LTR,
        # right in RTL.  The segment-number column keeps its own centred look.
        self._apply_header_alignment()
        self.segment_list.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Fixed)
        self.segment_list.setColumnWidth(0, 64)
        self.segment_list.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch)
        self.segment_list.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch)
        # 译文就地编辑：唯一的编辑框浮在表格上，跟着当前行走（见 segment_editor）。
        self.inline_editor = segment_editor.InlineSegmentEditor(self.segment_list)
        self._active_position = -1
        segment_editor.install_repositioning(self.segment_list, self._on_grid_geometry)
        # #764: when the selected segment scrolls out of view, say where it is and
        # offer one click back.  A single label + one O(1) visualRect check per
        # scroll tick — no per-row widget, so the 10k-row table keeps its speed.
        # CX-96: parented to the grid's viewport, not the whole workbench, so it
        # lands inside the table and cannot overlap the step bar.
        self.offscreen_hint = QPushButton(self.segment_list.viewport())
        self.offscreen_hint.setObjectName("segmentOffscreenHint")
        self.offscreen_hint.setCursor(Qt.CursorShape.PointingHandCursor)
        self.offscreen_hint.setVisible(False)
        self.offscreen_hint.clicked.connect(self._scroll_to_current_segment)
        self.segment_list.verticalScrollBar().valueChanged.connect(
            self._update_offscreen_hint)
        selection = self.segment_list.selectionModel()
        selection.selectionChanged.connect(self._selection_changed)
        selection.currentRowChanged.connect(self._segment_current_changed)
        # A repeated click must still locate the current segment in the source.
        self.segment_list.clicked.connect(lambda index: self._row_reclicked(index.row()))
        self._height_cache: OrderedDict = OrderedDict()
        self._measured_rows: set[int] = set()
        self._height_font = ""
        self._heights_pending: list[int] = []
        self._applying_heights = False
        self._height_timer = QTimer(self)
        self._height_timer.setSingleShot(True)
        self._height_timer.setInterval(0)
        self._height_timer.timeout.connect(self._apply_row_height_chunk)
        self._height_resize = QTimer(self)
        self._height_resize.setSingleShot(True)
        self._height_resize.setInterval(120)
        self._height_resize.timeout.connect(lambda: self._schedule_row_heights(reset=True))
        self.segment_list.horizontalHeader().sectionResized.connect(self._columns_resized)

        # ---- 右侧检查器 ----------------------------------------------------
        # 检查器标题下的状态：圆点 + 同色文字（与任务卡、设置同一种状态样子）。
        self.segment_status = components.StatusLabel(i18n.tr('尚未选择段落'), "idle", wrap=True)
        self.fact_state = QLabel("—")
        self.fact_review = QLabel("—")
        self.fact_source = QLabel("—")
        self.fact_terms = QLabel("—")
        self.fact_excluded = QLabel("—")
        for label in (self.fact_state, self.fact_review, self.fact_source,
                      self.fact_terms, self.fact_excluded):
            label.setWordWrap(True)

        self.prev_button = _icon_button(QPushButton(i18n.tr('上一段')), "chevron-left")
        self.next_button = _icon_button(QPushButton(i18n.tr('下一段')), "chevron-right")
        self.prev_button.clicked.connect(lambda: self._step(-1))
        self.next_button.clicked.connect(lambda: self._step(1))
        # 保存条的三个按钮交给 FlowRow 折行（S3-01）：1280 逻辑 px 下英文
        # "Discard changes / Save and next" 各占一行，文字完整；极端窄窗里单颗
        # 按钮仍宽于整列时才会被裁，这类窗口已低于本任务的目标宽度。
        self.discard_draft_button = QPushButton(i18n.tr('放弃修改'))
        style_module.set_button(self.discard_draft_button, "plain")
        self.discard_draft_button.setToolTip(
            i18n.tr('删除这段未提交的草稿，编辑器回到当前已提交的译文'))
        self.discard_draft_button.clicked.connect(
            lambda: self.discardDraftRequested.emit(self._current_index))
        self.copy_source_button = _icon_button(QPushButton(i18n.tr('复制原文到译文')), "copy", "text-secondary")
        style_module.set_button(self.copy_source_button, "plain")
        self.copy_source_button.clicked.connect(self._copy_source_to_target)
        self.save_next_button = components.KeyHintButton(i18n.tr('保存并下一段'), "save_next")
        self.save_next_button.setToolTip(i18n.tr('保存这一段并进入下一个待处理的段（{v0}）', v0=components.KeyHint.html("save_next")))
        self.save_next_button.clicked.connect(self.save_and_next)
        self.submit_button = components.KeyHintButton(i18n.tr('保存'), "save")
        self.submit_button.setToolTip(i18n.tr('保存并提交这一段（{v0}）', v0=components.KeyHint.html("save")))
        style_module.set_button(self.submit_button, "primary")
        self.submit_button.clicked.connect(self._submit)
        self.retranslate_button = _icon_button(QPushButton(i18n.tr('重译本段')), "sparkles", "text-secondary")
        self.retranslate_button.setToolTip(i18n.tr('只重译这一段，并刷新它的审校状态'))
        self.retranslate_button.clicked.connect(
            lambda: self.retranslateRequested.emit(self._current_index))
        self.exclude_button = _icon_button(QPushButton(i18n.tr('排除本段')), "eye-off", "text-secondary")
        self.exclude_button.setToolTip(
            i18n.tr('排除后本段从工作台移出，不进入译文与交付；原文与当前译文完整保留，可在「交付」页的已排除清单里恢复'))
        self.exclude_button.clicked.connect(
            lambda: self.excludeRequested.emit(self._current_index))
        self.restore_button = _icon_button(QPushButton(i18n.tr('恢复原译')), "refresh", "text-secondary")
        self.restore_button.setToolTip(i18n.tr('撤销这一段的人工修改，回到修改之前的译文；该段需要重新审校'))
        self.restore_button.clicked.connect(
            lambda: self.restoreRequested.emit(self._current_index))
        self.restore_button.setVisible(False)
        self.structure_button = _icon_button(QPushButton(i18n.tr('段落结构…')), "list", "text-secondary")
        self.structure_button.setToolTip(
            i18n.tr('改正原文、拆分、合并、插入或删除空段；可撤销最近一次结构操作'))
        self.structure_menu = QMenu(self.structure_button)
        self._structure_actions: dict[str, QAction] = {}
        for key, label in (("source_edit", '修改原文…'), ("split", '拆分本段…'),
                           ("merge", '与下一段合并…'), ("insert", '在其后插入空段'),
                           ("delete", '删除空段')):
            action = self.structure_menu.addAction(i18n.tr(label))
            action.triggered.connect(
                lambda _checked=False, op=key:
                self.structureRequested.emit(op, self._current_index))
            self._structure_actions[key] = action
        self.structure_menu.addSeparator()
        self.undo_structure_action = self.structure_menu.addAction(i18n.tr('撤销上一次结构操作'))
        self.undo_structure_action.triggered.connect(
            lambda _checked=False: self.structureRequested.emit("undo", self._current_index))
        self.structure_button.setMenu(self.structure_menu)
        self.view_source_button = _icon_button(QPushButton(i18n.tr('查看原位置')), "eye", "text-secondary")
        self.view_source_button.setToolTip(i18n.tr('在 PDF 原页里定位并高亮这一段'))
        self.view_source_button.clicked.connect(
            lambda: self.show_source_location(self._current_index))
        self.view_source_button.setVisible(False)
        self.review_button = _icon_button(QPushButton(i18n.tr('审校本段')), "shield-check", "text-secondary")
        self.review_button.clicked.connect(
            lambda: self.reviewCurrentRequested.emit(self._current_index))


        # 编辑框下面那一条：只在改过之后出现（未保存 / 放弃 / 保存并下一段 / 保存）。
        self.target_edit = self.inline_editor.edit
        self.target_edit.textChanged.connect(self._text_changed)
        self.target_edit.commitAndNext.connect(self._commit_and_next)
        self.target_edit.escaped.connect(self.segment_list.setFocus)
        for button in (self.discard_draft_button, self.save_next_button, self.submit_button):
            self.inline_editor.add_footer_button(button)

        # 段落事实：与设置页同一套"标签在左、值在右"的小表（此前是右对齐标签列，
        # 中文两字标签会浮在中间，值列起点还随标签长度跳）。
        facts = QGridLayout()
        facts.setContentsMargins(0, 0, 0, 0)
        facts.setHorizontalSpacing(theme_module.SPACE["lg"])
        facts.setVerticalSpacing(theme_module.SPACE["xs"])
        for row_index, (name, value) in enumerate((
                (i18n.tr("状态"), self.fact_state), (i18n.tr("审校"), self.fact_review),
                (i18n.tr("来源"), self.fact_source), (i18n.tr("相关术语"), self.fact_terms))):
            facts.addWidget(style_module.field_label(name), row_index, 0,
                            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            facts.addWidget(value, row_index, 1)
        facts.setColumnStretch(1, 1)

        # ---- 右侧操作栏 ------------------------------------------------------
        # 译文只在中间改；右栏回答"对选中的段落能做什么、它现在怎么样"。按钮作用于
        # 表格里选中的行：选一行时是这一段的全部操作，选多行时只留能批量做的（审校）。
        for button in (self.review_button, self.review_selected_button, self.retranslate_button,
                       self.copy_source_button, self.restore_button, self.exclude_button,
                       self.structure_button, self.view_source_button):
            style_module.set_button(button, "secondary")
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        style_module.set_button(self.review_button, "secondary")
        self.review_button.setIcon(icons.icon("shield-check", 16, "accent"))
        style_module.set_button(self.exclude_button, "danger")
        self.exclude_button.setIcon(icons.icon("eye-off", 16, "danger"))
        # 「AI 点评」挨着「审校本段」，并用一句话说清两者的区别：审校会改变审校
        # 状态，点评只给建议（此前它是"需要注意"里一个蓝色链接，名字和审校分不清）。
        self.analyze_button = _icon_button(QPushButton(i18n.tr('AI 点评本段')), "sparkles", "text-secondary")
        style_module.set_button(self.analyze_button, "secondary")
        self.analyze_button.setToolTip(
            i18n.tr('让模型指出这一段值得注意的翻译取舍（最多 3 条，一次模型调用）；只给建议，不改变审校状态'))
        self.analyze_button.clicked.connect(self._request_analysis)
        self.review_hint = QLabel(i18n.tr('审校会更新这一段的审校状态；点评只给建议。'))
        self.review_hint.setObjectName("hint")
        self.review_hint.setWordWrap(True)
        self.analyze_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.selection_title = QLabel(i18n.tr('尚未选择段落'))
        self.selection_title.setObjectName("cardTitle")

        # 看 → 查 → 改 → 记：译者处理一段的顺序（见 segment_assist）。
        self.attention_list = segment_assist.AttentionList()
        self.attention_list.preserveRequested.connect(
            lambda item: self.findingResolveRequested.emit(
                [str(item.get("finding_id") or "")], adapter.RESOLVE_PRESERVED,
                "工作台：保留当前译文"))
        self.attention_list.acceptRequested.connect(
            lambda item: self.suggestionApplyRequested.emit(item, "工作台：采用建议译文"))
        self.attention_list.locateRequested.connect(self._locate_decision)
        self.attention_list.analyzeRequested.connect(self._request_analysis)
        self._analyzing_index = -1
        self.term_list = segment_assist.TermList()
        self.term_list.insertRequested.connect(self._insert_into_target)
        self.term_list.hovered.connect(self._hover_term)
        self.term_list.activated.connect(self.focus_term)
        self.term_list.editRequested.connect(self.termEditRequested.emit)
        self._hover = None
        self._decision_marks: dict = {}    # 决策痕迹的高亮（叠在术语标注之上）
        self._term_focus = None            # term_highlight.Occurrences
        self._term_counts: dict[str, int] = {}
        self._term_count_key: tuple = ()
        self.term_add_button = _icon_button(QPushButton(i18n.tr('加入术语库…')), "plus",
                                            "text-secondary")
        self.term_add_button.setToolTip(
            i18n.tr('先在原文或译文里选中词语，再点这里；也可以直接填写'))
        self.term_add_button.clicked.connect(self._request_term_add)
        self.context_view = segment_assist.ContextView()
        self.context_view.jumpRequested.connect(self.select_segment)
        self.note_box = segment_assist.NoteBox()
        self.note_box.saveRequested.connect(self._save_note)
        self._notes: dict[str, dict] = {}
        self._note_saver = note_save.NoteSaveController(self)
        self.tm_box = segment_assist.TMCandidateBox()
        self.tm_box.insertRequested.connect(self._insert_tm_candidate)
        self.candidate_box = segment_assist.CandidateBox()
        self.candidate_box.adoptRequested.connect(self.candidateAdoptRequested.emit)
        self.candidate_box.discardRequested.connect(self.candidateDiscardRequested.emit)
        self.ask_box = segment_assist.AskAgentBox()
        self.ask_box.askRequested.connect(
            lambda question: self.askAgentRequested.emit(self._current_index, question))
        for button in (self.term_add_button,):
            style_module.set_button(button, "secondary")
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        inspector = Card()
        inspector_layout = QVBoxLayout(inspector)
        inspector_layout.setContentsMargins(theme_module.SPACE["lg"], theme_module.SPACE["md"],
                                            theme_module.SPACE["lg"], theme_module.SPACE["md"])
        inspector_layout.setSpacing(theme_module.SPACE["sm"])
        # 标题 + 上一段 / 下一段：窄栏或长语言里按钮折到标题下面一行，而不是被挤出去。
        title_row = components.FlowRow(spacing=theme_module.SPACE["xs"])
        inspector_layout.addLayout(title_row)
        self.selection_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        nav_pair = QWidget()
        nav_pair.setObjectName("transparent")
        nav = QHBoxLayout(nav_pair)
        nav.setContentsMargins(0, 0, 0, 0)
        nav.setSpacing(theme_module.SPACE["xs"])
        nav.addWidget(self.prev_button, 1)
        nav.addWidget(self.next_button, 1)
        title_row.addWidget(self.selection_title)
        title_row.addWidget(nav_pair)  # 上一段 / 下一段 总是挨在一起，要折就一起折
        inspector_layout.addWidget(self.segment_status)
        self.segment_status.setWordWrap(True)
        self.segment_status.setMinimumHeight(self.segment_status.fontMetrics().lineSpacing() * 2)

        # 操作固定在上方；数量会变的注意事项、术语与前后文在下方有界滚动，
        # 切换段落不再把操作按钮推走（P4 验证切片；无问题时仍隐藏注意标题）。
        def tool(button: QPushButton, label: str, tip: str, kind: str = "secondary") -> QPushButton:
            button.setText(label)
            style_module.set_button(button, kind, small=True)
            button.setToolTip(tip)
            button.setAccessibleName(tip.split("：")[0].split("（")[0])
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            return button

        for button, tip in ((self.copy_source_button, i18n.tr('复制原文到译文')),
                            (self.restore_button, self.restore_button.toolTip()),
                            (self.structure_button, self.structure_button.toolTip()),
                            (self.view_source_button, self.view_source_button.toolTip()),
                            (self.exclude_button, self.exclude_button.toolTip())):
            label = {self.copy_source_button: i18n.tr('复制原文'),
                     self.restore_button: i18n.tr('恢复原译'),
                     # #765: the toolbar's structural button now reads 文档结构;
                     # this one must say what it structures.
                     self.structure_button: i18n.tr('段落结构'),
                     self.view_source_button: i18n.tr('原位置'),
                     self.exclude_button: i18n.tr('排除')}[button]
            full = {self.copy_source_button: i18n.tr('复制原文到译文'),
                    self.restore_button: i18n.tr('恢复原译'),
                    self.structure_button: i18n.tr('段落结构…'),
                    self.view_source_button: i18n.tr('查看原位置'),
                    self.exclude_button: i18n.tr('排除本段')}[button]
            tool(button, label, f"{full}：{tip}" if tip and tip != full else full,
                 "danger" if button is self.exclude_button else "secondary")
        tool(self.review_button, i18n.tr('审校'),
             i18n.tr('审校本段：正式审校这一段，会更新它的审校状态'))
        tool(self.review_selected_button, i18n.tr('审校所选'),
             i18n.tr('审校所选段落'))
        tool(self.analyze_button, i18n.tr('点评'), self.analyze_button.toolTip())
        tool(self.retranslate_button, i18n.tr('重译'),
             i18n.tr('重译本段：只重译这一段，并刷新它的审校状态'))

        # 一个共用输入框：写一句要求点「重译」，或者问一个问题点「提问」。
        self.assist_input = QLineEdit()
        # 空状态就是说明书：告诉用户可以先选中一句再直接打字（见 eventFilter）。
        self.assist_input.setPlaceholderText(i18n.tr('选中一句，直接输入问题或重译要求…'))
        self.assist_input.setToolTip(i18n.tr('选中一句后直接输入问题或重译要求'))
        self.assist_input.setAccessibleName(i18n.tr('AI 指令输入'))
        self.assist_retranslate = QPushButton(i18n.tr('按要求重译'))
        self.assist_ask = QPushButton(i18n.tr('提问'))
        for button in (self.assist_retranslate, self.assist_ask):
            style_module.set_button(button, "secondary", small=True)

        def send_suggestion() -> None:
            text = self.assist_input.text().strip()
            if text:
                # 生成的是一个持久化候选；预览与采用在右栏的候选卡片里完成。
                self.suggestRequested.emit(self._current_index, text)

        def send_question() -> None:
            text = self.assist_input.text().strip()
            if text:
                self.ask_box.input.setText(text)
                self.ask_box._ask()

        self.assist_retranslate.clicked.connect(send_suggestion)
        self.assist_ask.clicked.connect(send_question)
        self.assist_input.returnPressed.connect(send_suggestion)
        self.ask_box.input.setVisible(False)
        self.ask_box.button.setVisible(False)

        def add_button_row(layout, *widgets) -> None:
            # 放得下就一行等分铺满，放不下就折行：操作台永远不会把按钮挤出右边。
            row = components.FlowRow()
            layout.addLayout(row)
            for widget in widgets:
                widget.setSizePolicy(QSizePolicy.Policy.Expanding, widget.sizePolicy().verticalPolicy())
                row.addWidget(widget)

        # 只对单独一段有意义的部分：选多段时整组收起。
        self.single_segment_section = QWidget()
        single = QVBoxLayout(self.single_segment_section)
        single.setContentsMargins(0, 0, 0, 0)
        single.setSpacing(theme_module.SPACE["sm"])
        self.attention_label = style_module.SectionLabel(i18n.tr('需要注意'))
        self.attention_label.setObjectName("attentionHeading")
        self.segment_ops_section = QWidget()
        ops = QVBoxLayout(self.segment_ops_section)
        ops.setContentsMargins(0, 0, 0, 0)
        ops.setSpacing(theme_module.SPACE["xs"])
        ops.addWidget(style_module.SectionLabel(i18n.tr('段落操作')))
        # F12：常驻动作只留三四个。「排除」是不可逆操作里最重的一个，原来又常驻、
        # 又用危险色、窄窗时独占一整行；收进「更多」菜单（确认框仍然会拦一次）。
        self.segment_more_button = QToolButton()
        # #765: it used to be unstyled blue text next to three outlined capsules.
        self.segment_more_button.setObjectName("segmentMore")
        self.segment_more_button.setText(i18n.tr('更多'))
        self.segment_more_button.setIcon(icons.icon("chevron-down", 14, "text-secondary"))
        self.segment_more_button.setIconSize(QSize(14, 14))
        self.segment_more_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.segment_more_button.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        more_menu = QMenu(self.segment_more_button)
        exclude_action = more_menu.addAction(icons.icon("eye-off", 16, "danger"),
                                             i18n.tr('排除本段…'))
        exclude_action.setToolTip(self.exclude_button.toolTip())
        exclude_action.triggered.connect(self.exclude_button.click)
        # 旧的 exclude_button 只保留成"动作的宿主"（测试与既有调用点仍然点它），
        # 它不再挂在任何布局里：一旦被 show 就会变成顶层窗口，所以由菜单动作负责
        # 启用态与文案，按钮本身永远隐藏。
        self.exclude_action = exclude_action
        # 按钮本身挂到工作台上并永久隐藏：它不再属于任何布局，但必须有一个 QObject
        # 父级，否则会变成顶层窗口（既会被 conftest 的"无父窗口"守门抓，也会在
        # 销毁顺序上出问题）。
        self.exclude_button.setParent(self)
        self.exclude_button.setVisible(False)
        self.segment_more_button.setMenu(more_menu)
        segment_lock_ui.install(self)
        components.enable_menu_enter(self.segment_more_button)
        self.segment_more_button.setToolTip(i18n.tr('更多段落操作'))
        tm_propagation.install(self)
        add_button_row(ops, self.copy_source_button, self.restore_button,
                       self.structure_button, self.view_source_button,
                       self.segment_more_button)
        single.addWidget(self.segment_ops_section)
        inspector_layout.addWidget(self.single_segment_section)

        inspector_layout.addWidget(style_module.SectionLabel(i18n.tr('AI 操作')))
        add_button_row(inspector_layout, self.review_button, self.review_selected_button,
                       self.analyze_button, self.retranslate_button)
        # #765: the input owns a full row.  Sharing one FlowRow with the two
        # buttons left it ~150 px wide, so the placeholder and any real
        # instruction were both cut off.
        self.assist_row = QWidget()
        assist = QVBoxLayout(self.assist_row)
        assist.setContentsMargins(0, 0, 0, 0)
        assist.setSpacing(theme_module.SPACE["xs"])
        assist.addWidget(self.assist_input)
        assist_actions = QHBoxLayout()
        assist_actions.setContentsMargins(0, 0, 0, 0)
        assist.addLayout(assist_actions)          # attach before filling
        assist_actions.addStretch(1)               # right-aligned
        assist_actions.addWidget(self.assist_retranslate)
        assist_actions.addWidget(self.assist_ask)
        self.assist_input.setMinimumWidth(160)
        self.assist_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        inspector_layout.addWidget(self.assist_row)
        # The two result boxes share one zero-spacing holder: empty, they take no room.
        results = QWidget()
        results_layout = QVBoxLayout(results)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.setSpacing(0)
        results_layout.addWidget(self.candidate_box)
        results_layout.addWidget(self.ask_box)
        inspector_layout.addWidget(results)

        self.segment_extra_section = QScrollArea()
        self.segment_extra_section.setObjectName("segmentReferences")
        self.segment_extra_section.setWidgetResizable(True)
        self.segment_extra_section.setFrameShape(QScrollArea.Shape.NoFrame)
        self.segment_extra_section.viewport().setAutoFillBackground(False)
        self.segment_extra_section.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 填满操作按钮下方的剩余高度（随窗口伸缩），不再固定 360 px：大屏不浪费，
        # 外层滚动只在窗口矮到装不下最小高度时才出现，平时只有这一层滚动。
        self.segment_extra_section.setMinimumHeight(180)
        self.segment_extra_section.setSizePolicy(QSizePolicy.Policy.Preferred,
                                                 QSizePolicy.Policy.Expanding)
        self.segment_extra_section.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.segment_extra_section.setAccessibleName(" / ".join(
            i18n.tr(label) for label in ('需要注意', '术语', '翻译记忆', '前后文', '批注')))
        self.segment_extra_section.setAccessibleDescription(
            i18n.tr('滚动查看本段的注意事项、术语、翻译记忆、前后文和批注。'))
        references = QWidget()
        references.setObjectName("segmentReferencesBody")
        references.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # The scroll area must grow its content instead of squeezing reference
        # widgets below their natural heights (which clips term button text).
        for widget in (self.attention_list, self.term_list, self.context_view, self.note_box):
            widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        extra = QVBoxLayout(references)
        extra.setContentsMargins(0, 0, 0, 0)
        extra.setSpacing(theme_module.SPACE["sm"])
        extra.addWidget(self.attention_label)
        extra.addWidget(self.attention_list)
        self.term_heading = style_module.SectionLabel(i18n.tr('术语'))
        extra.addWidget(self.term_heading)
        extra.addWidget(self.term_list)
        extra.addWidget(self.term_add_button)
        extra.addWidget(self.tm_box)
        # 前后文：平时网格里相邻的行就是前后文（整段显示之后这一节是重复的）；
        # 只有筛选 / 搜索让相邻行不再相邻时才出现。
        self.context_heading = style_module.SectionLabel(i18n.tr('原文中的前后文'))
        extra.addWidget(self.context_heading)
        extra.addWidget(self.context_view)
        extra.addWidget(style_module.SectionLabel(i18n.tr('批注')))
        extra.addWidget(self.note_box)
        extra.addStretch(1)
        self.segment_extra_section.setWidget(references)
        # setWidget() enables autoFillBackground on its child. Its Base palette
        # stays light on macOS even in our dark theme, obscuring pale text.
        references.setAutoFillBackground(False)
        # 「段落事实」只是把顶上那行状态再说一遍：来源并进状态行，这一节不再单独占位。
        inspector_layout.addWidget(self.segment_extra_section, 1)
        self.review_hint.setVisible(False)
        self.multi_hint = QLabel(i18n.tr('按住 {v0} 或 {v1} 点选可以多选；批量操作会作用于所有选中的段落。', v0=platform_ui.modifier_text(Qt.KeyboardModifier.ShiftModifier), v1=platform_ui.modifier_text(Qt.KeyboardModifier.ControlModifier)))
        self.multi_hint.setObjectName("hint")
        self.multi_hint.setWordWrap(True)
        self.multi_hint.setVisible(False)
        inspector_layout.addWidget(self.multi_hint)
        # 多选时参考区隐藏，由这段弹性空白把内容顶到上方；单选时剩余高度都给参考区。
        inspector_layout.addStretch(0)

        # 检查器的内容比小屏更高（实测 minimumSizeHint ≈609pt）：直接塞进 splitter 会把主窗口的
        # 最小高度顶到 902pt——在 1440×900 的 Mac 上（可用高度约 875pt）窗口装不下，窗口底部的
        # 动作栏（打开任务/删除任务/提交）会被挤出屏幕，等于主流程不可用。套一层无边框滚动区后，
        # 窗口可以缩进屏幕内，检查器内部滚动，控件仍然全部可达（见 R63 证据）。
        inspector_scroll = QScrollArea()
        inspector_scroll.setWidgetResizable(True)
        inspector_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inspector_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inspector_scroll.viewport().setAutoFillBackground(False)
        inspector_scroll.setWidget(inspector)
        components.scroll_fade(inspector_scroll)

        # 拖拽有 4px 死区、Esc 撤销、双击把那一栏恢复默认宽度；原页拖得太窄就收起。
        translation_split = components.ResizeSplitter(Qt.Orientation.Horizontal, self)
        self.right_panel = components.SlidingPanel(inspector_scroll)
        self._inspector_width = self.INSPECTOR_WIDTH
        # 段落表放在一张卡片上（E 层次 v2）：表格本身透明，卡片给出圆角面和投影，
        # 与右侧检查器同一层级，不再是"一块带发丝线的白板 + 一块阴影卡"两种材质。
        self.grid_card = style_module.Surface(object_name="gridCard")
        grid_layout = QVBoxLayout(self.grid_card)
        grid_layout.setContentsMargins(0, theme_module.SPACE["xs"], 0, theme_module.SPACE["xs"])
        grid_layout.setSpacing(0)
        grid_layout.addWidget(self.segment_list)
        translation_split.addWidget(self.grid_card)
        translation_split.addWidget(self.right_panel)
        translation_split.setStretchFactor(0, 1)
        translation_split.setStretchFactor(1, 0)
        # 检查器 400（原 460）：它是**编辑当前一段**的面板，不该比段落列表还宽。
        # 旧值下窗口缩到 940 宽时 splitter 给出 [455, 460] —— 右侧比左侧还宽，
        # 而左侧正是用户要扫的段落表。列表给一个最小宽度，保证它先拿到空间。
        translation_split.setSizes([860, self.INSPECTOR_WIDTH])
        self.grid_card.setMinimumWidth(360)
        self.translation_split = translation_split
        self.inspector_scroll = inspector_scroll
        # 操作台（段落检查器）是核心位置：左右宽度永远完整显示，只上下滚动——
        # 宽度下限取它内容的最小宽度，拖分割条、缩窗口都只压段落表（第三轮试用反馈）。
        translation_split.setCollapsible(translation_split.indexOf(self.right_panel), False)
        self._sync_inspector_min()

        translation_page = QWidget()
        translation_layout = QVBoxLayout(translation_page)
        translation_layout.setContentsMargins(0, 8, 0, 0)
        translation_layout.setSpacing(8)
        translation_layout.addWidget(self.toolbar_bar)
        translation_layout.addWidget(self._build_term_focus_bar())
        translation_layout.addWidget(self.drafts_banner)
        translation_layout.addWidget(self.translation_split, 1)
        # 字数统计：底栏一行（整份进度 + 当前段 / 所选段），点「详情」看分项。
        self.word_bar = QWidget()
        word_layout = QHBoxLayout(self.word_bar)
        word_layout.setContentsMargins(theme_module.SPACE["xs"], 0, 0, 0)
        word_layout.setSpacing(theme_module.SPACE["md"])
        # 字数只有一处：底栏左边这一行本身可点，点开浮窗看分项与当前段 / 所选段
        # （acceptance-feedback 第 4 条：去掉右下角的「字数统计…」与右侧那行）。
        self.word_total_label = ClickableLabel("")
        self.word_total_label.setObjectName("wordTotal")
        self.word_total_label.setToolTip(i18n.tr('字数统计'))
        self.word_total_label.clicked.connect(self._show_word_count)
        self.word_selection_label = QLabel("")
        self.word_selection_label.setObjectName("hint")
        self.word_selection_label.setWordWrap(True)
        word_layout.addWidget(self.word_total_label)
        self.word_pending_label = QLabel()
        self.word_pending_label.setObjectName("hint")
        word_layout.addWidget(self.word_pending_label)
        word_layout.addStretch(1)
        translation_layout.addWidget(self.word_bar)
        self._word_count_key: tuple = ()
        self._word_count = None
        # 没有段落时正文只放一段说明：空表格 + 空检查器看起来像加载失败，
        # 而这个状态下用户真正要做的事只有 Header 上那一个动作。
        self.no_segments_card = Card()
        no_segments_layout = QVBoxLayout(self.no_segments_card)
        no_segments_layout.setContentsMargins(0, 0, 0, 0)
        no_segments_layout.setSpacing(0)
        self.no_segments_state = style_module.EmptyState(
            icon="file-text", title=i18n.tr('还没有可编辑的段落'),
            hint=i18n.tr('这份文档目前没有切分出的段落。点上方「开始翻译」会导入并切分正文；进度会自动保存，可以随时离开再回来。'))
        self.no_segments_state.setObjectName("emptyState")
        no_segments_layout.addWidget(self.no_segments_state)
        translation_layout.addWidget(self.no_segments_card, 1)

        # ---- 译前准备面板 --------------------------------------------------
        # 导入之后、开始翻译之前，正文区放的是「译前准备」：译者在这里选翻译策略
        # 与产出物。它是任务开始前的唯一决策面，因此**替代**了"还没有可编辑的段落"
        # 空状态——那个空状态用一句"点上方开始翻译"概括掉的，正是这一整步。
        # 面板比窗口高，套一层无边框滚动区，内容可达而不把窗口顶出屏幕。
        self.setup_panel = TaskSetupPanel()
        self.setup_panel.startRequested.connect(self.setupStartRequested.emit)
        # 建项目要弹输入框、写盘、刷新首页列表 —— 那些是 window 的职责，这里只转发。
        self.setup_panel.termbaseAddRequested.connect(self.setupTermbaseAddRequested.emit)
        self.setup_panel.styleProfileRequested.connect(self.setupStyleProfileRequested.emit)
        self.setup_panel.profileEditRequested.connect(self.profileEditRequested.emit)
        self.setup_panel.connectionSettingsRequested.connect(self.connectionSettingsRequested.emit)
        self.setup_panel.termbaseRemoveRequested.connect(self.setupTermbaseRemoveRequested.emit)
        self.setup_panel.literatureAddRequested.connect(self.setupLiteratureAddRequested.emit)
        self.setup_panel.literatureRemoveRequested.connect(
            self.setupLiteratureRemoveRequested.emit)
        self.setup_panel.createProjectRequested.connect(
            self.setupCreateProjectRequested.emit)
        self.setup_panel.scopeRequested.connect(self.setupScopeRequested.emit)
        setup_scroll = QScrollArea()
        setup_scroll.setWidgetResizable(True)
        setup_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        setup_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        setup_scroll.viewport().setAutoFillBackground(False)
        setup_scroll.setWidget(self.setup_panel)
        self.setup_scroll = setup_scroll
        # 「开始翻译」留在面板右栏、紧跟设置之后（交互路径最短）；两栏布局在常见窗口
        # 高度里一屏放得下，展开次要设置时它随内容一起滚动。
        self.setup_page = QWidget()
        setup_layout = QVBoxLayout(self.setup_page)
        setup_layout.setContentsMargins(0, 0, 0, 0)
        setup_layout.setSpacing(0)
        setup_layout.addWidget(self.setup_scroll, 1)
        self.setup_page.setVisible(False)
        translation_layout.addWidget(self.setup_page, 1)

        # ---- 交付标签页 ----------------------------------------------------
        # 交付页按"内容优先"重做：先看拿到哪些成果（译文 / 双语对照 / 术语表），
        # 格式只是组内的一行；技术证据与清单收在默认折叠的附件里。
        # 页面上的文件数、总大小、分组统计全部来自冻结快照的 manifest
        # （`delivery_panel.build_model`），界面不另算一份。
        self.delivery = delivery_panel.DeliveryWorkspace()
        panel = self.delivery
        self.delivery_panel = panel
        panel.deliverRequested.connect(self.deliverRequested.emit)
        panel.deliverWithRiskRequested.connect(self.deliverWithRiskRequested.emit)
        panel.fixBlockingRequested.connect(self._go_fix_blocking)
        panel.exportCopyRequested.connect(self.exportRequested.emit)
        panel.savePackageRequested.connect(self._save_snapshot)
        panel.downloadZipRequested.connect(self._download_snapshot)
        panel.openFolderRequested.connect(self._open_snapshot_folder)
        panel.openFileRequested.connect(self._open_asset)
        panel.revealFileRequested.connect(self._reveal_asset)
        panel.saveFileCopyRequested.connect(self._save_asset_copy)
        panel.copyFilePathRequested.connect(self._copy_asset_path)
        panel.fileInfoRequested.connect(self._show_asset_info)
        panel.supplementRequested.connect(self.supplementRequested.emit)

        # 旧调用点（窗口信号、既有用例）继续可用：这些控件现在由交付工作区持有。
        self.delivery_label = panel.status_label
        self.deliver_button = panel.deliver_button
        self.fix_button = panel.fix_button
        self.risk_button = panel.risk_button
        self.export_button = panel.export_button
        self.save_snapshot_button = panel.save_package_button
        self.delivery_note = panel.note_edit
        self.delivery_cover = panel.cover
        self.delivery_product = panel.title_label
        self.delivery_product_detail = panel.filename_label
        self.delivery_product_row = panel.header.identity_column
        self.asset_notice = panel.notice
        self.asset_empty = panel.empty_state

        # 已排除段落：它们已不在工作台里，恢复必须从这里进行。
        self.excluded_list = QListWidget()
        self.excluded_list.setMaximumHeight(140)
        self.restore_excluded_button = QPushButton(i18n.tr('恢复所选段落'))
        self.restore_excluded_button.clicked.connect(self._restore_excluded)
        self.excluded_hint = QLabel(
            i18n.tr('被排除的段落不进入译文与交付；原文与排除时的译文完整保留。交付包里会附上这份排除清单。'))
        self.excluded_hint.setObjectName("hint")
        self.excluded_hint.setWordWrap(True)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        excluded_card = Card()
        # F11：0 条时整张卡片不出现（原来一个空状态占满一张卡）。
        self.excluded_card = excluded_card
        excluded_card.setVisible(False)
        excluded_layout = QVBoxLayout(excluded_card)
        excluded_layout.setContentsMargins(16, 14, 16, 14)
        excluded_layout.setSpacing(8)
        self.excluded_title = QLabel(i18n.tr('已排除段落（0）'))
        self.excluded_title.setObjectName("cardTitle")
        excluded_layout.addWidget(self.excluded_title)
        excluded_layout.addWidget(self.excluded_hint)
        excluded_actions = QHBoxLayout()
        excluded_layout.addLayout(excluded_actions)
        excluded_actions.addWidget(self.excluded_list, 1)
        excluded_actions.addWidget(self.restore_excluded_button)
        self.excluded_empty = style_module.EmptyState(
            icon="check-circle", title=i18n.tr('没有被排除的段落'),
            hint=i18n.tr('排除的段落会出现在这里，并附在交付包中；恢复后段落回到工作台。'))
        excluded_layout.addWidget(self.excluded_empty)

        # 交付页内容随清单长度变化：套一层滚动区，窗口不高时整页滚动，
        # 而不是把最后一组文件挤成半行。
        delivery_content = QWidget()
        delivery_content.setObjectName("pageCanvas")
        delivery_column = QWidget()
        delivery_column.setMaximumWidth(panel.MAX_WIDTH)
        delivery_content_layout = QVBoxLayout(delivery_column)
        delivery_content_layout.setContentsMargins(0, theme_module.SPACE["lg"], 0, 0)
        delivery_content_layout.setSpacing(theme_module.SPACE["md"])
        delivery_content_layout.addWidget(panel)
        delivery_content_layout.addWidget(excluded_card)
        delivery_content_layout.addStretch(1)
        delivery_centre = QHBoxLayout(delivery_content)
        delivery_centre.setContentsMargins(0, 0, 0, 0)
        delivery_centre.addStretch(1)
        delivery_centre.addWidget(delivery_column, 100)
        delivery_centre.addStretch(1)
        delivery_scroll = QScrollArea()
        delivery_scroll.setWidgetResizable(True)
        delivery_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        delivery_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        delivery_scroll.viewport().setAutoFillBackground(False)
        delivery_scroll.setWidget(delivery_content)

        delivery_page = QWidget()
        delivery_page_layout = QVBoxLayout(delivery_page)
        delivery_page_layout.setContentsMargins(0, 0, 0, 0)
        delivery_page_layout.addWidget(delivery_scroll)

        # 页面容器：沿用 QTabWidget（页面增删、可见性、`setCurrentWidget` 都现成），
        # 但它自己的标签栏不显示——导航由头部的阶段步骤条承担（见 `show_page`）。
        self.tabs = QTabWidget()
        self.tabs.tabBar().setVisible(False)
        self.tabs.setIconSize(QSize(16, 16))
        # QTabWidget takes the widest hidden page's minimumSizeHint (the review
        # panel), even when that page is not active. Let the surrounding layout
        # control width; visible pages already own scrolling and elision.
        self.tabs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.tabs.addTab(translation_page,
                         icons.icon("translate", 16, "text-secondary"),
                         i18n.tr('翻译'))
        # 严格术语治理：核心在候选术语未冻结时拒绝开始翻译。没有这条提示，任务只会
        # 停在"待术语确认"，用户不知道该去哪里。
        self.terms_gate = style_module.NoticeStrip("", tone="warn")
        self.terms_gate.setVisible(False)
        self.terms_panel = TermsPanel()
        self.terms_panel.draftSaveRequested.connect(self.glossaryDraftRequested.emit)
        self.terms_panel.freezeRequested.connect(self.glossaryFreezeRequested.emit)
        self.terms_panel.unfreezeRequested.connect(self.glossaryUnfreezeRequested.emit)
        self.terms_panel.bypassRequested.connect(self.glossaryBypassRequested.emit)
        self.terms_panel.entryUpdateRequested.connect(self.glossaryEntryUpdateRequested.emit)
        self.terms_panel.entryAddRequested.connect(self.glossaryEntryAddRequested.emit)
        self.terms_panel.statusRequested.connect(self.glossaryStatusRequested.emit)
        self.terms_panel.entryDeleteRequested.connect(self.glossaryEntryDeleteRequested.emit)
        self.terms_panel.set_compact(True)
        # 术语表在翻译页左侧展开（与原页轮流占同一栏），带标题与收起按钮。
        self.terms_side = QWidget()
        terms_title = QLabel(i18n.tr('术语'))
        terms_title.setObjectName("sectionTitle")
        terms_close = QToolButton()
        terms_close.setObjectName("roundButton")
        terms_close.setIcon(icons.icon("x", 16, "text-secondary"))
        terms_close.setIconSize(QSize(16, 16))
        terms_close.setToolTip(i18n.tr('收起术语'))
        terms_close.setAccessibleName(i18n.tr('收起术语'))
        terms_close.clicked.connect(lambda: self.set_terms_open(False))
        self.terms_close_button = terms_close
        terms_layout = QVBoxLayout(self.terms_side)
        terms_layout.setContentsMargins(0, 8, theme_module.SPACE["sm"], 0)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        terms_head = QHBoxLayout()
        terms_layout.addLayout(terms_head)
        terms_head.setContentsMargins(0, 0, 0, 0)
        terms_head.addWidget(terms_title, 1)
        terms_head.addWidget(terms_close)
        # The compact panel can be taller than the available workspace in a
        # short window. Scroll the complete panel instead of compressing its
        # editor and navigation controls into overlapping rectangles.
        self.terms_side_scroll = QScrollArea()
        self.terms_side_scroll.setWidgetResizable(True)
        self.terms_side_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.terms_side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.terms_side_scroll.setWidget(self.terms_panel)
        terms_layout.addWidget(self.terms_side_scroll, 1)
        self._terms_side_layout = terms_layout
        self.terms_panel.workspaceRequested.connect(self._open_terms_workspace)
        self.terms_panel.locateRequested.connect(self._locate_panel_term)
        self.terms_panel.segmentRequested.connect(self._locate_panel_segment)
        self.terms_panel.replacementRequested.connect(self.terminologyReplaceRequested.emit)
        self.terms_panel.replacementUndoRequested.connect(self.terminologyUndoRequested.emit)
        self.terms_panel.conflictsRequested.connect(self._open_terminology_conflicts)
        self.terms_panel.mergeRequested.connect(self.terminologyMergeRequested.emit)
        self.review_panel = ReviewPanel()
        self.review_panel.selectionChanged.connect(self._sync_stage_action)
        self.review_panel.styleRuleRequested.connect(self.styleRuleRequested.emit)
        self.review_panel.resolveRequested.connect(self.findingResolveRequested.emit)
        self.review_panel.applySuggestionRequested.connect(self.suggestionApplyRequested.emit)
        self.review_panel.confirmSourceRequested.connect(self.sourceConfirmRequested.emit)
        self.review_panel.entityPreviewRequested.connect(self.entityPreviewRequested.emit)
        self.review_panel.entityRepairRequested.connect(self.entityRepairRequested.emit)
        self.review_panel.entityAcceptRequested.connect(self.entityAcceptRequested.emit)
        self.review_panel.reviewAllRequested.connect(self.reviewAllRequested.emit)
        self.review_panel.reviewRequested.connect(self.reviewSelectedRequested.emit)
        self.review_panel.retranslateRequested.connect(self.retranslateRequested.emit)
        self.review_panel.editRequested.connect(self.show_segment_for_edit)
        # #289: 撤销 → 窗口层 → 适配器 → 核心（revert 候选 / revoke）。
        self.review_panel.triageRevokeRequested.connect(self.reviewRevokeRequested.emit)
        self.review_panel.triageToggleRequested.connect(self.reviewTriageToggleRequested.emit)
        self.tabs.addTab(self.review_panel,
                         icons.icon("shield-check", 16, "text-secondary"),
                         i18n.tr('审校'))
        self.followup_panel = FollowupPanel()
        self.followup_panel.excludeFragmentsRequested.connect(self.excludeFragmentsRequested.emit)
        self.followup_panel.retryRequested.connect(self.followupRetryRequested.emit)
        self.followup_panel.resumeRequested.connect(self.followupResumeRequested.emit)
        self.followup_panel.previewRequested.connect(self.entityPreviewRequested.emit)
        self.followup_panel.repairRequested.connect(self.entityRepairRequested.emit)
        self.followup_panel.acceptRequested.connect(self.entityAcceptRequested.emit)
        self.followup_panel.rescanRequested.connect(self.rescanRequested.emit)
        self.followup_panel.locateRequested.connect(self._locate_segment)
        self.followup_panel.profileEditRequested.connect(self.profileEditRequested.emit)
        # 在下拉卡片里：「需要处理 · N」是重复信息（盾牌上已经有数字），不显示。
        self.followup_panel.set_show_overview(False)
        self.activity_panel = ActivityPanel()
        self.activity_panel.revealLogRequested.connect(
            lambda: self.revealLogRequested.emit(self.job_id))
        self.activity_panel.artifactRequested.connect(self.revealRequested.emit)
        self.tabs.addTab(delivery_page,
                         icons.icon("package", 16, "text-secondary"),
                         i18n.tr('交付'))
        # 学术专业模式的页：默认隐藏，设置里主动打开（或任务本身已带着学术产物）才出现。
        self.report_panel = ReportPanel()
        self.report_panel.exportRequested.connect(self.reportExportRequested.emit)
        self.report_panel.repairRequested.connect(self.reportRepairRequested.emit)
        self.report_panel.answerSubmitted.connect(self.reportAnswerRequested.emit)
        self.report_panel.rebuildRequested.connect(self.reportRebuildRequested.emit)
        self.report_panel.templateAddRequested.connect(self.reportTemplateAddRequested.emit)
        self.report_panel.templateRemoveRequested.connect(self.reportTemplateRemoveRequested.emit)
        self.report_panel.openReviewRequested.connect(
            lambda: self.tabs.setCurrentWidget(self.review_panel))
        self.report_panel.openCasesRequested.connect(
            lambda: self.tabs.setCurrentWidget(self.cases_panel))
        self.tabs.addTab(self.report_panel,
                         icons.icon("file-text", 16, "text-secondary"),
                         i18n.tr('报告'))
        self.cases_panel = CasesPanel()
        self.cases_panel.approveRequested.connect(self.caseApproveRequested.emit)
        self.cases_panel.excludeRequested.connect(self.caseExcludeRequested.emit)
        self.cases_panel.replaceRequested.connect(self.caseReplaceRequested.emit)
        self.cases_panel.baselineSaveRequested.connect(self.caseBaselineSaveRequested.emit)
        self.cases_panel.baselineRejectRequested.connect(self.caseBaselineRejectRequested.emit)
        self.cases_panel.editRequested.connect(self.show_segment_for_edit)
        self.tabs.addTab(self.cases_panel,
                         icons.icon("file-text", 16, "text-secondary"),
                         i18n.tr('案例'))
        self.qa_panel = QAPanel()
        self.qa_panel.renderRequested.connect(self.qaRenderRequested.emit)
        self.qa_panel.factToggled.connect(self.qaFactToggled.emit)
        self.tabs.addTab(self.qa_panel,
                         icons.icon("shield-check", 16, "text-secondary"),
                         i18n.tr('合规与 QA'))
        self._academic_widgets = [self.report_panel, self.cases_panel, self.qa_panel]
        self._academic_mode = False
        self.tabs.currentChanged.connect(self._tab_changed)
        # 原页：工作台左侧可展开的面板（acceptance-feedback D2），不再是一整页。
        self.pdf_panel = PdfPanel()
        self.pdf_panel.closeRequested.connect(lambda: self.set_source_open(False))
        # 流式源（DOCX / EPUB / TXT / Markdown）没有页码：同一个位置展开的是
        # 「原位置」上下文面板（#61），与原页共用入口、宽度和快捷键。
        self.source_panel = SourcePanel()
        self.source_panel.closeRequested.connect(lambda: self.set_source_open(False))
        # 文档结构（#187）：与 PDF 原页、术语共用左侧同一栏、同一个宽度动画。
        self.outline_panel = OutlinePanel()
        self.outline_panel.closeRequested.connect(lambda: self.set_outline_open(False))
        self.outline_panel.nodeActivated.connect(self._outline_node_activated)
        self.outline_panel.correctionRequested.connect(self._outline_correction)
        # 语料检索（#149）：与其它左栏面板共用同一个位置与宽度动画。
        self.concordance_panel = ConcordancePanel()
        self.concordance_panel.closeRequested.connect(
            lambda: self.set_concordance_open(False))
        self.concordance_panel.insertRequested.connect(self._insert_into_target)
        self.concordance_panel.navigateRequested.connect(
            lambda _job, segment: self.show_segment_for_edit(segment))
        self.concordance_side = QWidget()
        concordance_layout = QVBoxLayout(self.concordance_side)
        concordance_layout.setContentsMargins(0, theme_module.SPACE["sm"],
                                              theme_module.SPACE["sm"], 0)
        concordance_layout.addWidget(self.concordance_panel)
        # 左栏：原页与术语轮流占它（一个位置一个宽度）。`_source_open` 指左栏开着，
        # `_left_mode` 说开的是哪一个。
        self.left_stack = QStackedWidget()
        self.left_stack.addWidget(self.pdf_panel)
        self.left_stack.addWidget(self.source_panel)
        self.left_stack.addWidget(self.terms_side)
        self.left_stack.addWidget(self.outline_panel)
        self.left_stack.addWidget(self.concordance_side)
        self.source_clip = components.ClippedWidget(self.left_stack, 400)
        self._source_open = False
        self._left_mode = "source"
        self._source_locate_pending = False
        self.source_clip.hide()
        self.translation_split.insertWidget(0, self.source_clip)
        self.translation_split.setStretchFactor(0, 0)
        # 网格不能被拖成 0 宽（QSplitter 默认允许把子控件拖到折叠）。
        self.translation_split.setCollapsible(
            self.translation_split.indexOf(self.grid_card), False)
        self.translation_split.set_collapse_threshold(self.source_clip, 240)
        self.translation_split.collapseRequested.connect(self._split_collapse_requested)
        self.translation_split.resetRequested.connect(self._split_reset_requested)
        self._pdf_ok = False
        self._stream_ok = False
        self._source_available = False
        self._pdf_width = 0
        self._pdf_follow = QTimer(self)
        self._pdf_follow.setSingleShot(True)
        self._pdf_follow.setInterval(150)
        self._pdf_follow.timeout.connect(self._follow_source)
        self.translation_split.splitterMoved.connect(self._remember_source_width)
        self.source_shortcut = QAction(i18n.tr('原页'), self)
        self.source_shortcut.setShortcut(platform_ui.shortcut("source"))
        self.source_shortcut.triggered.connect(lambda: self.set_source_open(not self.source_open()))
        self.addAction(self.source_shortcut)
        # 文档结构（#187）：与按钮共用 platform_ui 的同一条快捷键定义。
        self.outline_shortcut = QAction(i18n.tr('文档结构'), self)
        self.outline_shortcut.setShortcut(platform_ui.shortcut("outline"))
        self.outline_shortcut.triggered.connect(
            lambda: self.set_outline_open(not self.outline_open()))
        self.addAction(self.outline_shortcut)
        # #276：Windows 上 Ctrl+Alt+<字母> 就是 AltGr，聚焦的文本框会把它当成输入
        # 字符（QEvent.ShortcutOverride），窗口级 QAction 因此收不到、界面毫无反应；
        # 点按钮走的是另一条路径，所以一直正常。给工作台里会拿到焦点的文本控件
        # 都装上同一个守卫：命中「原页 / 文档结构」这两条快捷键时不接受 override，
        # 让 Qt 改走快捷键分发（与 macOS 上 Command 抑制文本输入的效果一致）。
        self._source_shortcut_actions = (self.source_shortcut, self.outline_shortcut)
        self._install_source_shortcut_guards()
        # 语料检索（#149）：F3 在编辑框里也要能用——同一个守卫机制，键帽与
        # tooltip 都取 platform_ui 的唯一定义。
        self._concordance_shortcut = QAction(i18n.tr('语料检索'), self)
        self._concordance_shortcut.setShortcut(platform_ui.shortcut("concordance"))
        self._concordance_shortcut.triggered.connect(
            self._toggle_or_focus_concordance)
        self.addAction(self._concordance_shortcut)
        for field in (self.target_edit, self.inline_editor.source_view,
                      self.segment_list, self.search_edit):
            platform_ui.install_shortcut_guard(field, (self._concordance_shortcut,))
        # 检查与修复：从顶栏的盾牌图标下面展开的「凸」字下拉卡片（与运行记录同一种），
        # 不再挤占右栏、也不会自己弹出来挡住操作键（2026-10-16 第三轮试用反馈）。
        # 点外面或 Esc 收起；处理某一条（定位段落、预览）时卡片保持打开。
        self.followup_drawer = QFrame()
        self.followup_drawer.setObjectName("followupDrawer")
        self.followup_drawer.setAccessibleName(i18n.tr('检查与修复'))
        self.followup_drawer.setAccessibleDescription(i18n.tr('处理任务中需要注意的问题；按 {v0} 收起并返回编辑框。', v0=components.key_hint_text("escape")))
        self._drawer_open = False
        self._motion = motion.Motion(self)
        drawer_layout = QVBoxLayout(self.followup_drawer)
        drawer_layout.setContentsMargins(0, 0, 0, 0)
        drawer_layout.setSpacing(0)
        drawer_scroll = QScrollArea()
        drawer_scroll.setWidgetResizable(True)
        drawer_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        drawer_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        drawer_scroll.viewport().setAutoFillBackground(False)
        drawer_scroll.setWidget(self.followup_panel)
        drawer_layout.addWidget(drawer_scroll, 1)
        self._followup_popover = None  # 第一次打开时才建（见 followup_popover）
        drawer_escape = QAction(self)
        drawer_escape.setShortcut(platform_ui.shortcut("escape"))
        drawer_escape.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        drawer_escape.triggered.connect(self._escape_pressed)
        drawer_escape.setEnabled(False)
        self.addAction(drawer_escape)
        self.drawer_escape = drawer_escape
        # 运行记录从进度条下面展开（tether）：没有标题和关闭按钮，点外面或 Esc 收回。
        self.activity_popover = components.Popover(i18n.tr('运行记录'), self.activity_panel, self,
                                                   size=QSize(440, 320), header=False)
        self.details_panel = TaskDetailsPanel()
        self.details_panel.profileEditRequested.connect(self.profileEditRequested.emit)
        self.details_panel.promoteRequested.connect(self.promoteMemoryRequested.emit)
        # 任务详情：顶栏 ⓘ 打开的浮窗（任务开始后，准备阶段的选择、文档画像与用量都在
        # 这里；acceptance-feedback 第 12 条 E / D3）。
        details_scroll = QScrollArea()
        details_scroll.setWidgetResizable(True)
        details_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        details_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        details_scroll.viewport().setAutoFillBackground(False)
        details_scroll.setWidget(self.details_panel)
        components.scroll_fade(details_scroll)
        self.details_popover = components.Popover(i18n.tr('任务详情'), details_scroll, self,
                                                  size=QSize(520, 560), header=False)
        self.details_popover.closed.connect(
            lambda: setattr(self, "_details_closed_at", time.monotonic()))
        self._details_key: tuple = ()
        #: 页面 id → 页面。步骤条与代码里的跳转都用页面 id，不再依赖页签序号。
        self._pages: dict[str, QWidget] = {
            "translate": translation_page,
            "review": self.review_panel, "deliver": delivery_page,
            "report": self.report_panel, "cases": self.cases_panel,
            "qa": self.qa_panel,

        }
        self.tabs.currentChanged.connect(lambda _index: self._sync_stage_page())
        self._followup_count = 0
        self._terms_blocked = False
        self._sync_academic_tabs()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(header_card)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        body = QVBoxLayout()
        layout.addLayout(body, 1)
        body.setContentsMargins(20, 12, 20, 12)
        body.setSpacing(10)
        body.addWidget(self.terms_gate)
        body.addWidget(self.tabs, 1)

        # ⌘↩：编辑框里由编辑框自己接住（保存并进入下一段）；焦点在表格时是"下一段"。
        next_shortcut = QAction(i18n.tr('下一段'), self)
        next_shortcut.setShortcut(platform_ui.shortcut("save_next"))
        next_shortcut.triggered.connect(self._commit_and_next)
        self.addAction(next_shortcut)

        # The TM shortcut lives on the visible editor, not on the workbench
        # window: switching to Review must not let it edit a hidden draft.
        self.tm_insert_action = QAction(i18n.tr('插入 TM 建议'), self.target_edit)
        self.tm_insert_action.setShortcut(platform_ui.shortcut("tm_insert"))
        self.tm_insert_action.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.tm_insert_action.setToolTip(
            i18n.tr('插入 TM 建议（{v0}）', v0=components.KeyHint.html("tm_insert")))
        self.tm_insert_action.triggered.connect(self._insert_top_tm_candidate)
        self.target_edit.addAction(self.tm_insert_action)

    # ================= 数据 =================
    def _update_offscreen_hint(self, *_args) -> None:
        """Show the "back to the selected segment" hint when it scrolls away."""
        position = self.segment_list.currentIndex().row()
        if position < 0 or not self._rows:
            self.offscreen_hint.setVisible(False)
            return
        rect = self.segment_list.visualRect(
            self.segment_list.model().index(position, 0))
        visible = self.segment_list.viewport().rect().intersects(rect)
        if visible:
            self.offscreen_hint.setVisible(False)
            return
        number = self._rows[position].index + 1
        self.offscreen_hint.setText(
            i18n.tr("当前查看：第 {v0} 段 · 回到该段", v0=number))
        self.offscreen_hint.setAccessibleName(
            i18n.tr("当前查看：第 {v0} 段 · 回到该段", v0=number))
        self.offscreen_hint.adjustSize()
        margin = theme_module.SPACE["sm"]
        viewport = self.segment_list.viewport()
        # viewport-local coordinates now that the parent *is* the viewport
        self.offscreen_hint.move(
            max(margin, (viewport.width() - self.offscreen_hint.width()) // 2),
            margin)
        self.offscreen_hint.raise_()
        self.offscreen_hint.setVisible(True)

    def _scroll_to_current_segment(self) -> None:
        position = self.segment_list.currentIndex().row()
        if position >= 0:
            self.segment_list.scrollTo(
                self.segment_list.model().index(position, 0),
                QAbstractItemView.ScrollHint.EnsureVisible)
        self.offscreen_hint.setVisible(False)

    def _apply_header_alignment(self) -> None:
        """#764: header captions align to the content's starting edge."""
        from PySide6.QtCore import Qt as _Qt
        rtl = self.isRightToLeft()
        # CX-96: a bare AlignRight is *relative* to the widget direction, so in RTL
        # it flipped back to the visual left.  AlignAbsolute pins the visual edge.
        alignment = ((_Qt.AlignmentFlag.AlignRight if rtl
                      else _Qt.AlignmentFlag.AlignLeft)
                     | _Qt.AlignmentFlag.AlignAbsolute
                     | _Qt.AlignmentFlag.AlignVCenter)
        self.segment_list.horizontalHeader().setDefaultAlignment(alignment)
        model = self.segment_list.horizontalHeader().model()
        if model is not None:
            model.headerDataChanged.emit(_Qt.Orientation.Horizontal, 0,
                                         max(0, len(self.COLUMNS) - 1))

    def load(self, job_id: str, config: adapter.EngineConfig,
             state: dict, rows: list[adapter.SegmentRow],
             snapshots: list[dict], *, prepared: dict | None = None, defer_projections: bool = False) -> None:
        """Attach a job.  Only call this when switching jobs."""
        for saved_index in self.row_delegate.saved:
            self._motion.stop(f"saved:{saved_index}")
        self.row_delegate.saved.clear()
        if self.job_id and self.job_id != job_id:
            self.flush_draft()
            self._note_saver.flush()
        # 换任务总是从翻译页开始：上一个任务停在哪一页（交付、术语……）与这个任务
        # 无关，带过来只会让人以为"怎么直接是交付页"。下一步在头部的步骤条上。
        self._projections_loading = defer_projections
        self._pending_projection_page = ""
        self.show_page("translate")
        if defer_projections:
            self._restore_outline_on_load = self.settings.value(
                self.OUTLINE_OPEN_KEY, False, type=bool)
            self._review_items.clear()
            self._review_items_by_segment.clear()
            self._excluded_by_index.clear()
            self._delivery_preview = {}
            self._terms_blocked = False
            self.deliver_button.setEnabled(False)
            for popover in (self.details_popover, self.activity_popover):
                popover.hide()
            if self._left_mode != "source" and self._source_open:
                self._set_left_panel(self._left_mode, False, remember=False)
            self.set_followup_drawer_open(False)
        self.job_id = job_id
        self.config = config
        self._replace_state(state)
        open_deferral.mark_open(self)
        # 语料检索（#149）读的是这份快照；换任务会清掉上一任务的命中，避免
        # 「定位到段」跳到不对的段落。
        self.concordance_panel.set_context(
            state=state, project_id=state.get("project_id"))
        self.row_delegate.source_language = str(state.get("source_lang") or "")
        self.row_delegate.target_language = str(state.get("target_lang") or "")
        self._snapshots = snapshots
        self._pending_saved = {}
        self._selected_key = None
        self.title_label.setText(str(state.get("filename") or job_id))
        # 注意：这里**不**先 setRowCount(0)。清空再重建会让可访问性树经历
        # "全部行消失 → 重新出现"两次变更；macOS 27 上外部辅助功能客户端
        # （AI Computer Use / AX 扫描）正在遍历时，Qt 的 Cocoa 桥会踩到失效对象
        # 而崩溃（SIGSEGV/SIGBUS，栈顶为 libqcocoa + NSAccessibility…）。
        # 直接让 _render_segments() 一步把行数设成最终值；行数没变时它只重画内容，
        # 连一次结构变更都不产生。
        self._current_index = -1
        self._loaded_uid = ""
        self._excluded_signature = None      # 切换任务必须重建已排除列表
        self._load_pdf(job_id)
        self._set_editor_text("", "")
        # 搜索词只对上一个任务有意义：跟着切过去会让新任务的网格"看起来是空的"。
        # 状态筛选（待审校/已审校/只看人工修改）是"模式"，保留，且工具栏上看得见。
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self._search = ""
        # 切换任务时重置交付面板的渲染状态：节流键已含任务标识，这里再显式清一次，
        # 让"换了任务就一定会重画"成为显然的事实。
        self._delivery_rendered = False
        self._delivery_key = ()
        if prepared is not None:
            self._outline_payload = dict((prepared or {}).get("outline") or {})
            self._outline_mapping = dict((prepared or {}).get("outline_mapping") or {})
        else:
            # Direct call without a pre-fetched payload (e.g. tests, legacy
            # callers).  Read the warm sidecar synchronously; no_parse=True
            # means we never parse the source on the GUI thread.  A cold task
            # returns a pending payload; update_outline() fills it later.
            self._outline_payload = dict(
                adapter.task_outline(job_id, state, no_parse=True) or {})
            self._outline_mapping = {}
        outline = self._outline_payload.get("outline") or {}
        # Segment count is not part of the key: a cleanup can move every
        # position without changing it.  The structure signature can (#186).
        self._outline_key = (
            (str(outline.get("fingerprint") or ""),
             adapter.outline_revision(state),
             adapter.outline_structure_signature(state))
            if self._outline_mapping.get("nodes") else None)
        self.apply(job_id, state, rows, (prepared or {}).get("runtime", self._last_runtime), snapshots,
                   refresh_delivery=True, prepared=prepared,
                   defer_projections=defer_projections)
        if self.settings.value(self.OUTLINE_OPEN_KEY, False, type=bool) \
                and self._outline_available():
            self._set_left_panel("outline", True)

    # -- projection-domain revisions -------------------------------------
    def _replace_state(self, state: dict) -> None:
        """Replace the whole state; every derived cache becomes invalid.

        This is the **only** way to change ``_state`` (``_state`` itself is a
        plain attribute: assigning it has no side effect, and
        ``scripts/check_workbench_domain_cache.py`` rejects a direct
        ``self._state = ...`` outside this method).  Keeping the invalidation
        explicit instead of hidden in a property setter means the cost is
        visible at every call site -- which is exactly where the regression
        lived: the whole-state path also runs when *nothing* changed (the 1 s
        poll right after a save, the fallback for a task without a journal),
        and it hands back the very same state object.  Bumping every domain
        there made all panels rebuild the whole document for no new data.

        So: only a *different* state object invalidates the projections.  The
        incremental path never gets here (it bumps only the domains in
        ``DeltaBatch.domains``); a whole-state reload produces a new object and
        invalidates everything, exactly like the old ``id(state)`` key did.

        Besides the domain revisions this clears the whole-document blocking
        count, which is not a projection domain and would otherwise survive a
        task switch (``load``) with the previous document's findings.
        """
        if state is self._state:
            return                      # same object: nothing derived changed
        self._state = state
        self._selection_version += 1
        self._findings_by_segment = self._index_segment_records(state.get("findings")); self._segment_model.set_qa_marks(qa_row_marker.segment_qa_counts(state.get("findings")))

        self._source_flags_by_segment = self._index_segment_records(
            (state.get("source_quality_gate") or {}).get("flags"))
        self._segment_glossary = adapter.segment_glossary(state)
        revisions = getattr(self, "_domain_revs", None)
        if revisions is not None:
            for name in revisions:
                revisions[name] += 1
        self._blocking_cached = None
        self._blocking_items_cached = None

    @staticmethod
    def _index_segment_records(records) -> dict[int, list[dict]]:
        grouped = defaultdict(list)
        for record in records or ():
            if isinstance(record, dict) and isinstance(record.get("segment_index"), int):
                grouped[record["segment_index"]].append(record)
        return grouped

    def _reset_all_rows(self, rows: list[adapter.SegmentRow]) -> None:
        self._all_rows = rows
        self._rows_by_index = {row.index: row for row in rows}
        self._rows_by_uid = {row.segment_uid: row for row in rows}

    def _domain_version(self, name: str) -> int:
        """Monotonic revision of one projection domain."""
        return self._domain_revs.get(name, 0)

    def _bump_domains(self, names) -> None:
        for name in names or ():
            if name in self._domain_revs:
                self._domain_revs[name] += 1

    def domain_versions(self) -> dict[str, int]:
        """Snapshot of every domain revision (diagnostics and tests)."""
        return dict(self._domain_revs)

    def apply(self, job_id: str, state: dict, rows: list[adapter.SegmentRow],
              runtime: dict, snapshots: list[dict],
              *, refresh_delivery: bool = False, prepared: dict | None = None,
              models: dict | None = None, defer_projections: bool = False) -> None:
        """Refresh everything that is *not* the text the user is typing.

        ``models`` carries the derived, read-only projections (word count,
        follow-up facts, review queue, activity log, delivery gate).  They are
        computed on a worker thread because each of them walks the whole
        document; without them the GUI thread froze for up to 270 ms on every
        background batch commit.  When they are absent the view computes them
        itself, exactly as before.
        """
        self.job_id = job_id
        self._replace_state(state)
        self.concordance_panel.set_context(
            state=state, project_id=state.get("project_id"))
        self.row_delegate.source_language = str(state.get("source_lang") or "")
        self.row_delegate.target_language = str(state.get("target_lang") or "")
        self._last_runtime = runtime or {}
        self._snapshots = snapshots or []
        self._models = dict(models or {})
        if "blocking_items" in self._models and isinstance(self._models["blocking_items"], list):
            self._blocking_items_cached = list(self._models["blocking_items"])
            self._blocking_cached = len(self._blocking_items_cached)
        # True when the derived projections come from the worker thread: the
        # view then never computes an expensive projection itself.
        self._delivery_owned_by_background = models is not None
        self._prepared_review = (state, prepared["review"]) if prepared and "review" in prepared else None
        self._prepared_delivery = (state, prepared["delivery"]) if prepared and "delivery" in prepared else None
        # The window hands back the very same state and row objects while neither
        # the task state nor the drafts file changed (its 1 s poll).  The grid is
        # a pure function of those, so it must not be rebuilt, compared row by
        # row or re-measured: on a book that kept the GUI thread busy for good.
        grid_key = (current_theme(), i18n.language(), tuple(sorted(self._pending_saved.items())))
        grid_unchanged = (
            self._grid_source is not None and self._grid_source[0] is rows
            and self._grid_source[1] is state and self._grid_source[2] == job_id
            and self._grid_source[3] == grid_key)
        if not defer_projections:
            self._projections_loading = False
            self._render_excluded()
            self._render_review()
        if not grid_unchanged:
            updated_rows = ([self._with_pending_save(row) for row in rows]
                            if self._pending_saved else list(rows))
            self._reset_all_rows(updated_rows)
            if job_id != getattr(self, "_notes_job", None) \
                    or not self._notes_loaded_at_state(state):
                self._notes = adapter.segment_notes(job_id) if job_id else {}
                self._notes_job = job_id
                self._notes_state = self._domain_version("details")
            self._render_segments()
            self._grid_source = (rows, state, job_id, grid_key)
        # 翻译范围入口跟着工作列表走：只要段落已提取（译前或运行中）就可以
        # 选择范围；还没有段落时按钮隐藏，避免点开一个空对话框。
        self.scope_button.setVisible(bool(self._all_rows))
        if defer_projections:
            self._render_runtime()
            self._render_stage()
            return
        self._render_outline()
        # 交付预检先于运行区：头部状态芯片要用它给出的任务状态标签。
        open_deferral.render_or_defer_delivery(self, force=refresh_delivery)
        self._render_runtime()
        self._render_review()
        self._render_segment_detail()
        self._render_terms()
        self._render_followup()
        self._sync_academic_tabs()
        self._render_report()
        self._render_cases()
        self._render_qa()
        self._render_activity()
        self._render_details()
        self._render_stage()
        # CX-85 阻断 1：整投影刷新也刷新底栏阶段（与卡片/步骤条同一次运行态）。
        self._sync_stage_footer()
        self._finish_projection_navigation()

    # ================= 增量应用（A1 / #324 P2） =================
    def apply_delta(self, job_id: str, rows, positions, *, counts=None,
                    runtime: dict | None = None, domains=(),
                    counters=None) -> bool:
        """Apply one committed batch without rebuilding the grid.

        ``rows``/``positions`` are the read model's changed rows (absolute row
        positions).  Only those rows are replaced and repainted; the counters
        come from the incremental index.  Returns ``False`` when the delta does
        not line up with the rows on screen -- the caller must then fall back to
        the whole-state path (never guess).

        Deliberately **not** refreshed here: the whole-document projections
        (review queue, delivery gate, terms, follow-up, academic pages).  They
        keep their own slower cadence and are applied by
        :meth:`apply_projection`; doing them per batch was the freeze this
        change removes.
        """
        if job_id != self.job_id:
            return False
        positions = [int(position) for position in positions]
        rows = list(rows)
        # "Lines up with the rows on screen" includes the *number* of rows: the
        # grid is what the user sees, and a delta applied by position needs the
        # grid to have those positions.  The first feed of a run arrives before
        # the first render, so ``rowCount()`` is 0 while ``_rows`` already holds
        # the committed batch; painting then addressed cells that did not exist
        # (P1-5e).  Returning False is the documented contract, and the caller
        # reloads the authoritative state, so the batch is not dropped.
        if self._segment_model.rowCount() != len(self._rows):
            return False
        if positions and not self._apply_row_delta(rows, positions):
            return False
        if self._segment_model.rowCount() != len(self._rows):
            # The delta appended rows: growing the grid is a whole render, not a
            # paint.  Same fallback, same reason.
            return False
        self._bump_domains(set(domains or ()))
        if counters or positions or (set(domains or ()) & {"review", "followup", "delivery", "rows"}):
            self._blocking_cached = None
            self._blocking_items_cached = None
            self._models.pop("blocking_items", None)
        if positions:
            if self._filters_active():
                # A user filter is on: keeping the visible subset correct is a
                # whole-table recompute.  It is the documented exception -- it
                # only happens while the user has a filter enabled.
                self._render_segments()
            else:
                self._segment_model.update_rows(self._rows, positions)
                self._schedule_row_heights(positions=positions)
                self._sync_drafts_banner()
                self._sync_word_count(counts)
                changed = set(positions)
                if self._current_index in changed and not self.has_unsaved_editor_text():
                    self._render_segment_detail()
                if changed & set(self.selected_indexes() or [self._current_index]):
                    self._sync_selection_count()
        elif counts is not None:
            self._sync_word_count(counts)
        if runtime is not None:
            self._last_runtime = dict(runtime)
            self._render_runtime()
            # CX-89 阻断 1：批次增量入口也要在新运行态写入**之后**刷新底栏——上面
            # 的 ``_sync_word_count(counts)`` 用的是旧运行态，之后才换 _last_runtime，
            # 不补这一句底栏就会停在上一阶段，直到下次整投影刷新。
            self._sync_stage_footer()
        domain_set = set(domains or ())
        if "stage" in domain_set or counters:
            self._render_stage()
        self._render_activity()
        return True

    def _apply_row_delta(self, rows: list, positions: list[int]) -> bool:
        """Replace already-visible rows in place; no membership re-scan."""
        all_rows = self._all_rows
        visible = self._rows
        unfiltered = not self._filters_active()
        replacements = []
        for position, row in zip(positions, rows):
            overlaid = self._with_pending_save(row)
            if position < len(all_rows):
                before = all_rows[position]
                self._rows_by_index.pop(before.index, None)
                self._rows_by_uid.pop(before.segment_uid, None)
                all_rows[position] = overlaid
            elif position == len(all_rows):
                all_rows.append(overlaid)
            else:
                return False            # a gap: the caller must resync
            self._rows_by_index[overlaid.index] = overlaid
            self._rows_by_uid[overlaid.segment_uid] = overlaid
            replacements.append(overlaid)
        if replacements:
            self._selection_version += 1
        if unfiltered:
            for position, overlaid in zip(positions, replacements):
                if position < len(visible):
                    before = visible[position]
                    self._pos_by_index.pop(before.index, None)
                    self._pos_by_uid.pop(before.segment_uid, None)
                    visible[position] = overlaid
                elif position == len(visible):
                    visible.append(overlaid)
                else:
                    return False
                self._pos_by_index[overlaid.index] = position
                self._pos_by_uid[overlaid.segment_uid] = position
        return True

    def apply_projection(self, job_id: str, state: dict, runtime: dict, snapshots,
                         *, models: dict | None = None,
                         refresh_delivery: bool = False) -> None:
        """Refresh the slow, whole-document projections only.

        The grid keeps the rows the incremental path already applied; setting a
        fresh authoritative state object is what invalidates the panels' own
        caches (``_render_*`` keys), exactly as before.
        """
        self.job_id = job_id
        self._replace_state(state)
        self.row_delegate.source_language = str(state.get("source_lang") or "")
        self.row_delegate.target_language = str(state.get("target_lang") or "")
        self._last_runtime = runtime or {}
        self._snapshots = snapshots or []
        self._models = dict(models or {})
        if "blocking_items" in self._models and isinstance(self._models["blocking_items"], list):
            self._blocking_items_cached = list(self._models["blocking_items"])
            self._blocking_cached = len(self._blocking_items_cached)
        self._delivery_owned_by_background = models is not None
        opening = self._projections_loading
        self._projections_loading = False
        self._render_excluded()
        self._render_outline()
        open_deferral.render_or_defer_delivery(self, force=refresh_delivery)
        self._render_runtime()
        self._render_review()
        self._render_segment_detail()
        self._render_terms()
        self._render_followup()
        self._sync_academic_tabs()
        self._render_report()
        self._render_cases()
        self._render_qa()
        self._render_activity()
        self._render_details()
        self._render_stage()
        # The body is whichever of prepare / grid / empty card applies, and the
        # grid keeps the rows the incremental path applied: the segments are not
        # rebuilt here (that is O(n); ``_render_segments`` owns it).  But a start
        # that arrived on this path only changes ``started``, which is exactly the
        # flag this decides -- skipping it left the prepare sheet in front of a
        # running task until some unrelated forced refresh.
        self._sync_segment_placeholder()
        if opening:
            self._sync_word_count()
        else:
            # CX-85 阻断 1：非首次的整投影刷新也要把底栏阶段改到最新（词数可缓存，
            # 阶段必须跟着这次运行态走），否则底栏停在上一阶段。
            self._sync_stage_footer()
        self._finish_projection_navigation()

    def _finish_projection_navigation(self) -> None:
        page, self._pending_projection_page = self._pending_projection_page, ""
        if page:
            self.show_page(page)

    def apply_runtime(self, runtime: dict | None) -> None:
        """One cheap tick: progress/status only (used while no batch arrived)."""
        if runtime is None:
            return
        self._bump_domains(("runtime", "stage"))
        self._last_runtime = dict(runtime)
        self._render_runtime()
        self._render_stage()
        # CX-85 阻断 1：运行态 tick 也要刷新底栏阶段，否则底栏会停留在上一个阶段。
        self._sync_stage_footer()

    # ================= 阶段与页面导航 =================
    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        # QSS 的字号要等控件被 polish 过才生效，按钮的最小宽度这时才定下来：
        # 长语言（俄语）里操作台的宽度下限必须重新取一次，否则右栏会被挤窄、
        # 按钮被裁掉半句。
        self._sync_inspector_min()

    def show_page(self, page_id: str) -> None:
        """切到某一页（页面 id 见 `_pages`）。步骤条、跳转链接与测试都走这一个入口。

        ``followup`` 打开右侧的检查与修复面板，``activity`` 打开运行记录浮窗：
        它们不再是整页，但旧的跳转与菜单仍然用这两个 id。
        """
        if self._projections_loading:
            if page_id not in ("translate", "source"):
                self._pending_projection_page = page_id
                return
            self._pending_projection_page = ""
        if page_id == "followup":
            self.set_followup_drawer_open(True)
            return
        if page_id == "activity":
            self.open_activity()
            return
        if page_id == "source":
            self.set_source_open(True)
            return
        if page_id == "terms":
            self.set_terms_open(True)
            return
        if page_id == "details":
            self.open_details()
            return
        page = self._pages.get(page_id)
        if page is not None:
            self.tabs.setCurrentWidget(page)
        # 页面切换后按钮的可见性变了，操作台的宽度下限跟着变。
        self._sync_inspector_min()

    #: 运行状态行里一条操作结果停留多久（秒）：普通告知很快让位给运行状态，
    #: 错误多留一会儿；完整内容一直在运行记录里。
    TASK_NOTICE_SECONDS = {False: 8, True: 60}

    def set_task_notice(self, message: str, *, error=False):
        """一次操作的结果借用运行状态行显示一会儿，然后让位给任务本身的状态。

        P6 曾让它一直留到「运行状态变化」为止——已完成或暂停的任务永远不变，于是
        「已提交人工修改…」或一次小操作的失败会一直占着这一行，进度条也一直是红的。
        现在按时长过期；操作失败只把文字标红，不把进度条染成「任务失败」。
        """
        runtime = self._last_runtime
        self._task_notice = (self.job_id, message, error,
                             (runtime.get("status"), runtime.get("detail"),
                              runtime.get("current_operation")), time.monotonic())
        seconds = self.TASK_NOTICE_SECONDS[bool(error)]
        self._task_notice_timer.start(int(seconds * 1000) + 50)
        self.run_status.setVisible(True)
        self.run_status.set_state(tone=self.run_status.track.tone(), line=message,
                                  line_tone="failed" if error else None)
        self.run_status.track.setVisible(self.task_started())
        self.run_status.percent.setVisible(self.task_started())
        self._render_activity()

    def open_activity(self) -> None:
        """运行记录：从运行状态组（进度条）下面居中展开；它不可见时锚定在顶栏右端。"""
        if self._projections_loading:
            self._pending_projection_page = "activity"
            return
        anchor = self.run_status if self.run_status.isVisible() else self.details_button
        if not anchor.isVisible():
            anchor = self
        self._render_activity()
        if anchor is self.run_status:
            self.activity_popover.open_at(anchor, align="center", tether=True)
        else:
            self.activity_popover.open_at(anchor)

    def open_details(self) -> None:
        """任务详情浮窗：锚定在顶栏的 ⓘ 上。"""
        if self._projections_loading:
            self._pending_projection_page = "details"
            return
        # 卡片开着时再点 ⓘ：Qt 先因"点在外面"把它收起，这次点击就只是收起，不再重开。
        if time.monotonic() - getattr(self, "_details_closed_at", 0.0) < 0.3:
            return
        if self.details_tab.isVisible():
            # 与检查与修复同一种「凸」字卡片：从 ⓘ 下面长出来，约半个窗口高。
            self.details_popover.set_popup_size(QSize(520, self.popover_height()))
            # 固定成右侧对齐成一条直线的样式，不随右边有没有空间变来变去（试用反馈）。
            self.details_popover.open_at(self.details_tab, align="center", tether=True,
                                         flush="right")
        else:
            self.details_popover.open_at(self)
        self._details_key = ()
        self._render_details()

    def popover_height(self) -> int:
        """顶栏下拉卡片的高度：约半个窗口（试用反馈：太矮，内容看不全）。"""
        window = self.window()
        return max(360, (window.height() if window is not None else self.height()) // 2)

    @property
    def followup_popover(self) -> components.Popover:
        """检查与修复的下拉卡片：第一次打开时才建。"""
        if self._followup_popover is None:
            self._followup_popover = components.Popover(
                i18n.tr('检查与修复'), self.followup_drawer, self, size=QSize(440, 520),
                header=False)
            self._followup_popover.closed.connect(self._followup_closed)
        return self._followup_popover

    def followup_drawer_open(self) -> bool:
        return self._drawer_open

    def set_followup_drawer_open(self, open_: bool) -> None:
        """打开 = 从盾牌图标下面展开检查与修复卡片（并切回翻译页）；关闭 = 收起它。"""
        if open_ and self._projections_loading:
            self._pending_projection_page = "followup"
            return
        open_ = bool(open_)
        if open_:
            self.tabs.setCurrentWidget(self._pages["translate"])
        if open_ == self.followup_drawer_open():
            self.check_button.setChecked(open_)
            return
        self._drawer_open = open_
        self.check_button.setChecked(open_)
        self._sync_check_button()
        if open_:
            # apply() already refreshes this data when the task state changes.
            # Clearing its signature here re-scans a whole book on every click.
            self._render_followup()
            if self.check_tab.isVisible():
                # 图标可能刚刚因为打开而出现：先让顶栏排好版，浮层才对得准它。
                header = self.check_tab.parentWidget()
                if header is not None and header.layout() is not None:
                    header.layout().activate()
                # 卡片高度跟着内容走（只有一两条时不留一大片空白），最高 520。
                extra = self.followup_popover.body_margin(True)
                inner = 440 - extra.width()
                content = self.followup_panel
                wanted = content.heightForWidth(inner) if content.hasHeightForWidth() else -1
                wanted = wanted if wanted > 0 else content.sizeHint().height()
                # 有待处理项时约半个窗口高（一打开就看得到要处理的内容）；什么都没有时
                # 跟着内容走，不留一大片空白。
                tall = self.popover_height()
                height = tall if self._followup_count else min(tall, wanted + extra.height())
                self.followup_popover.set_popup_size(QSize(440, max(160, height)))
                self.followup_popover.open_at(self.check_tab, align="center", tether=True)
            else:
                self.followup_popover.open_at(self)
        elif self._followup_popover is not None:
            self._followup_popover.close()

    def _followup_closed(self) -> None:
        """卡片被收起（点外面、Esc 或再点一次图标）：图标复位，焦点回到编辑框。"""
        self._followup_closed_at = time.monotonic()
        if not self._drawer_open:
            return
        self._drawer_open = False
        self.check_button.setChecked(False)
        self._sync_check_button()
        self.focus_editor()

    def _transition_columns(self) -> None:
        """A single interruptible transition coordinates both side panels."""
        split = self.translation_split
        start_sizes = split.sizes()
        end_sizes = self._translation_column_sizes()
        start_fraction = self.right_panel.fraction
        self._motion.stop("translation-columns")
        side = split.indexOf(self.right_panel)
        source = split.indexOf(self.source_clip)
        self.followup_panel.set_preview_deferred(True)
        self.pdf_panel.set_render_deferred(True)
        self.source_clip.setVisible(bool(start_sizes[source] or end_sizes[source]))
        self.source_clip.freeze(max(1, end_sizes[source] or start_sizes[source]))
        self.right_panel.setVisible(bool(start_sizes[side] or end_sizes[side]))
        # Both sides are laid out at their own *final* widths even when this
        # transition interrupts another one halfway (P4 review item 7): the
        # current, intermediate split width would re-wrap the panel once.
        self.right_panel.begin(
            max(1, self._translation_column_sizes(drawer_open=False)[side]
                or self._inspector_width),
            max(1, self._translation_column_sizes(drawer_open=True)[side]))

        def frame(value: float) -> None:
            # Sizes share a curve. Text inside the clipped panel is laid out
            # once at its destination width, never at each intermediate width.
            split.setSizes([round(a + (b - a) * value)
                            for a, b in zip(start_sizes, end_sizes)])
            self.right_panel.set_fraction(start_fraction * (1.0 - value))
            self._place_inline_editor()

        def settled() -> None:
            self.source_clip.setVisible(self._source_open)
            self.source_clip.freeze(None)
            self.right_panel.settle(False)
            self.right_panel.setVisible(bool(end_sizes[side]))
            self.followup_panel.set_preview_deferred(False)
            self._resume_source_render()

        self._motion.animate("translation-columns", 0.0, 1.0, frame,
                             kind="source" if start_sizes[source] != end_sizes[source] else "panel",
                             finished=settled)

    def _escape_pressed(self) -> None:
        """侧栏打开时的 Esc：焦点在译文编辑框里，Esc 仍按编辑框的约定把焦点还给表格
        （一个键只做一件事，按最近的上下文）；其余位置的 Esc 收起检查与修复。"""
        focus = QApplication.focusWidget()
        if focus is not None and (focus is self.target_edit
                                  or self.inline_editor.isAncestorOf(focus)):
            self.target_edit.escaped.emit()
            return
        if self._term_focus is not None:
            self.clear_term_focus()
            return
        self.set_followup_drawer_open(False)

    def _sync_escape(self) -> None:
        # 检查与修复是 Qt.Popup：Esc 由它自己收起，这里只管术语聚焦。
        self.drawer_escape.setEnabled(self._term_focus is not None)

    # ================= 术语：本段标注、悬停高亮、全文定位 =================
    def _filters_active(self) -> bool:
        return bool(self.search_edit.text().strip()) or self._status_filter != "全部" or any(
            action.isChecked() for action in self.filter_actions.values())

    def _sync_context_visibility(self) -> None:
        shown = self._filters_active() and bool(self._rows)
        self.context_heading.setVisible(shown)
        self.context_view.setVisible(shown)

    def _document_term_counts(self, terms: list[dict]) -> dict[str, int]:
        """Show cached counts and calculate misses outside the selection path."""
        key = (self.job_id, self._domain_version("terms"), self._domain_version("rows"))
        if self._term_count_key != key:
            self._term_count_key = key
            self._term_counts.clear()
        missing = {str(term.get("source") or ""): tuple(term.get("source_aliases") or ())
                   for term in terms if str(term.get("source") or "") not in self._term_counts}
        if missing and not self._term_count_pending:
            # Each authoritative snapshot is replaced, never edited in place.
            pairs = self._state.get("pairs") or ()
            _, matcher = self._segment_glossary or adapter.segment_glossary(self._state)

            def count():
                texts = [str(pair.get("source") or "") for pair in pairs
                         if isinstance(pair, dict)]
                return {source: sum(
                    any(matcher.matches(form, text) for form in (source, *aliases))
                    for text in texts) for source, aliases in missing.items()}

            def finished(result):
                self._term_count_pending = False
                if self._term_count_key == key:
                    self._term_counts.update(result)
                # Only the currently displayed chips may receive late results.
                if result:
                    self.term_list.set_counts(self._document_term_counts(self.term_list.terms))

            self._term_count_pending = True
            self._term_count_runner.submit(count, on_done=finished,
                                           on_error=lambda *_: finished({}))
        return {source: self._term_counts[source] for term in terms
                if (source := str(term.get("source") or "")) in self._term_counts}

    def _hover_term(self, term) -> None:
        self._hover = dict(term) if term else None
        self._decorate_current_row()

    def _decorate_current_row(self) -> None:
        """当前行：原文里的术语、译文里的首选译名加虚线；悬停的那一对铺底色；
        禁用译名是红色波浪线。用 ExtraSelections，不改动文字本身。"""
        from PySide6.QtGui import QTextCharFormat, QTextCursor
        from PySide6.QtWidgets import QTextEdit

        from . import term_highlight

        tokens = theme_module.tokens(style_module.current_theme())
        accent = theme_module.qcolor(tokens["accent"])
        soft = theme_module.qcolor(tokens["accent"])
        soft.setAlphaF(0.22)
        danger = theme_module.qcolor(tokens["danger"])
        hover = self._hover or {}

        def selections(edit, pairs) -> list:
            result = []
            document_text = edit.toPlainText()
            for needle, kind in pairs:
                for start, end in term_highlight.spans(needle, document_text):
                    selection = QTextEdit.ExtraSelection()
                    cursor = QTextCursor(edit.document())
                    cursor.setPosition(start)
                    cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
                    fmt = QTextCharFormat()
                    if kind == "forbidden":
                        fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.WaveUnderline)
                        fmt.setUnderlineColor(danger)
                    else:
                        fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.DotLine)
                        fmt.setUnderlineColor(accent)
                        if kind == "hover":
                            fmt.setBackground(soft)
                    selection.cursor = cursor
                    selection.format = fmt
                    result.append(selection)
            return result

        terms = self.term_list.terms
        source_pairs, target_pairs = [], []
        for term in terms:
            hovered = hover.get("source") == term.get("source")
            source_pairs.extend((form, "hover" if hovered else "term") for form in
                                (term.get('source'), *(term.get('source_aliases') or [])))
            target_pairs.append((term.get("target"), "hover" if hovered else "term"))
            target_pairs.extend((word, "forbidden") for word in term.get("forbidden") or [])
        decisions = getattr(self, "_decision_marks", {})
        source_view = self.inline_editor.source_view
        source_view.setExtraSelections(selections(source_view, source_pairs)
                                       + decisions.get(id(source_view), []))
        self.target_edit.setExtraSelections(selections(self.target_edit, target_pairs)
                                            + decisions.get(id(self.target_edit), []))

    def _ask_about_selection(self, event) -> bool:
        """原文里选中了一句、直接开始打字：把这句引用进提问框，接着输入（不用先点提问框）。"""
        cursor = self.inline_editor.source_view.textCursor()
        text = event.text()
        if (not cursor.hasSelection() or not text or not text.isprintable()
                or event.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                        | Qt.KeyboardModifier.MetaModifier)
                or not self.assist_input.isVisibleTo(self)):
            return False
        quote = " ".join(cursor.selectedText().split())
        self.assist_input.setText(f"「{quote}」{text}")
        self.assist_input.setFocus()
        self.assist_input.end(False)
        return True

    def _source_tooltip(self, position) -> str:
        """原文浮层里鼠标下的那个术语 → 「首选译名 · 点击检查器里的术语在全文定位」。"""
        from . import term_highlight

        cursor = self.inline_editor.source_view.cursorForPosition(position)
        offset = cursor.position()
        text = self.inline_editor.source_view.toPlainText()
        for term in self.term_list.terms:
            for form in (term.get('source'), *(term.get('source_aliases') or [])):
                for start, end in term_highlight.spans(form, text):
                    if start <= offset <= end:
                        return i18n.tr('术语：{v0} → {v1}', v0=term.get("source"), v1=term.get("target"))
        return ""

    def _build_term_focus_bar(self) -> QWidget:
        from . import term_highlight

        bar = QFrame()
        bar.setObjectName("termFocusBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(theme_module.SPACE["sm"], 3, 3, 3)
        row.setSpacing(theme_module.SPACE["xs"])
        self.term_focus_label = QLabel("")
        self.term_focus_label.setTextFormat(Qt.TextFormat.PlainText)

        def tool(text: str, tip: str, slot, name: str = "") -> QToolButton:
            button = QToolButton()
            button.setObjectName("roundButton")
            button.setText(text)
            button.setToolTip(tip)
            button.setAccessibleName(name or tip)
            button.clicked.connect(slot)
            return button

        self.term_prev_button = tool("↑", i18n.tr('上一处'), lambda: self.step_term_focus(-1))
        self.term_next_button = tool("↓", i18n.tr('下一处'), lambda: self.step_term_focus(1))
        self.term_close_button = tool("✕", i18n.tr('结束定位（{v0}）', v0=components.KeyHint.html("escape")), self.clear_term_focus, name=i18n.tr('结束定位（{v0}）', v0=components.key_hint_text("escape")))
        row.addWidget(self.term_focus_label, 1)
        row.addWidget(self.term_prev_button)
        row.addWidget(self.term_next_button)
        row.addWidget(self.term_close_button)
        bar.setVisible(False)
        self.term_focus_bar = bar
        self.term_markers = term_highlight.ScrollMarkers(self.segment_list.verticalScrollBar())
        self._term_marker_refresh = QTimer(self)
        self._term_marker_refresh.setSingleShot(True)
        self._term_marker_refresh.setInterval(80)
        self._term_marker_refresh.timeout.connect(self._update_term_markers)
        self.inline_editor.source_view.viewport().setMouseTracking(True)
        self.inline_editor.source_view.viewport().installEventFilter(self)
        self.inline_editor.source_view.installEventFilter(self)
        self.target_edit.textChanged.connect(self._decorate_current_row)
        return bar

    def eventFilter(self, watched, event):  # noqa: N802 - Qt naming
        if (event.type() == QEvent.Type.KeyPress and watched is self.inline_editor.source_view
                and self._ask_about_selection(event)):
            return True
        if (event.type() == QEvent.Type.ToolTip
                and watched is self.inline_editor.source_view.viewport()):
            from PySide6.QtWidgets import QToolTip

            text = self._source_tooltip(event.pos())
            if text:
                QToolTip.showText(event.globalPos(), text, watched)
            else:
                QToolTip.hideText()
            return True
        return super().eventFilter(watched, event)

    def focus_term(self, term) -> None:
        """点击术语：网格里所有出现处高亮、滚动条标出位置，跳到当前段之后的第一处。"""
        from . import term_highlight

        if not term:
            return self.clear_term_focus()
        if self._term_focus is not None and self._term_focus.focus.source == term.get("source"):
            return self.step_term_focus(1)
        focus = term_highlight.Focus(str(term.get("source") or ""), str(term.get("target") or ""),
                                     tuple(term.get("forbidden") or ()),
                                     tuple(term.get('source_aliases') or ()))
        self._term_focus = term_highlight.occurrences(
            self._rows, focus, lambda row: row.draft_text if row.has_draft else row.target)
        self._apply_term_focus()
        current = self._active_position
        after = [pos for pos in self._term_focus.positions if pos > current]
        if after and current not in self._term_focus.positions:
            self._jump_occurrence(after[0])
        self._sync_term_focus_label()

    def _apply_term_focus(self) -> None:
        found = self._term_focus
        self.row_delegate.focus = found
        self.term_list.set_active(found.focus.source if found else "")
        was_visible = self.term_focus_bar.isVisible()
        self.term_focus_bar.setVisible(found is not None)
        if was_visible != (found is not None):
            # 定位条出现 / 消失会改变网格高度：当前编辑的行不能因此滑出视野。
            QTimer.singleShot(0, self, self._keep_active_row_visible)
        self._sync_escape()
        self._update_term_markers()
        self.segment_list.viewport().update()

    def _update_term_markers(self) -> None:
        found = self._term_focus
        if found is None:
            self.term_markers.set_marks([])
            return
        header = self.segment_list.verticalHeader()
        total = max(1, header.length())
        self.term_markers.set_marks([
            ((header.sectionPosition(pos) + header.sectionSize(pos) / 2) / total,
             "warning" if pos in found.inconsistent else "accent")
            for pos in found.positions])

    def _sync_term_focus_label(self) -> None:
        found = self._term_focus
        if found is None:
            return
        n = len(found)
        current = self._active_position
        index = bisect_left(found.positions, current)
        where = index + 1 if index < n and found.positions[index] == current else 0
        parts = [f"{found.focus.source} → {found.focus.target}"]
        parts.append(i18n.tr('第 {v0} / {v1} 处', v0=where, v1=n) if where
                     else i18n.tr('共 {v0} 处', v0=n))
        if found.inconsistent:
            parts.append(i18n.tr('{v0} 处没用首选译名', v0=len(found.inconsistent)))
        if self._filters_active():
            parts.append(i18n.tr('（只在当前筛选结果里）'))
        self.term_focus_label.setText(" · ".join(parts))
        self.term_prev_button.setEnabled(n > 0)
        self.term_next_button.setEnabled(n > 0)

    def step_term_focus(self, step: int) -> None:
        found = self._term_focus
        if not found or not found.positions:
            return
        current = self._active_position
        if step > 0:
            later = [pos for pos in found.positions if pos > current]
            target = later[0] if later else found.positions[0]
        else:
            earlier = [pos for pos in found.positions if pos < current]
            target = earlier[-1] if earlier else found.positions[-1]
        self._jump_occurrence(target)
        self._sync_term_focus_label()

    def _jump_occurrence(self, position: int) -> None:
        if 0 <= position < len(self._rows):
            self.select_segment(self._rows[position].index)

    def _keep_active_row_visible(self) -> None:
        position = self._active_position
        if 0 <= position < self._segment_model.rowCount():
            self.segment_list.scrollTo(self._segment_model.index(position, 0),
                                       QAbstractItemView.ScrollHint.EnsureVisible)
            self._place_inline_editor()

    def clear_term_focus(self) -> None:
        self._term_focus = None
        self._apply_term_focus()

    def _refresh_term_focus(self) -> None:
        """网格重画（筛选、保存、状态变化）之后按新的行重新找一遍。"""
        if self._term_focus is None:
            return
        term = {"source": self._term_focus.focus.source, "target": self._term_focus.focus.target,
                "forbidden": list(self._term_focus.focus.forbidden),
                'source_aliases': list(self._term_focus.focus.aliases)}
        entry = next((item for item in self._state.get('glossary') or []
                      if item.get('source') == term['source']), None)
        if entry is not None:
            term['target'] = str(entry.get('preferred') or entry.get('target') or '')
            term['forbidden'] = list(entry.get('forbidden') or [])
            term['source_aliases'] = list(entry.get('source_aliases') or [])
        from . import term_highlight

        focus = term_highlight.Focus(term["source"], term["target"], tuple(term["forbidden"]),
                                     tuple(term['source_aliases']))
        self._term_focus = term_highlight.occurrences(
            self._rows, focus, lambda row: row.draft_text if row.has_draft else row.target)
        self._apply_term_focus()
        self._sync_term_focus_label()

    def _sync_check_button(self) -> None:
        """「检查与修复」图标：任务开始后常驻（它是唯一入口，「更多」菜单撤掉了）；
        开始前只在有待处理项、或卡片正开着时出现。"""
        shown = bool(self.job_id) and (self._task_started() or self._followup_count > 0
                                       or self._drawer_open)
        self.check_tab.setVisible(shown)
        self.check_button.setVisible(shown)

    def _toggle_followup_drawer(self) -> None:
        # 卡片开着时点图标：Qt 先因"点在外面"把它收起，这次点击就只是收起，不再重开。
        if time.monotonic() - getattr(self, "_followup_closed_at", 0.0) < 0.3:
            self.check_button.setChecked(False)
            return
        self.set_followup_drawer_open(not self.followup_drawer_open())

    # ---- 翻译页的列：原页 | 段落网格 | 检查器 / 检查与修复 ---------------------
    def left_open(self) -> bool:
        """左栏（原页、术语或文档结构）开着。"""
        return self._source_open

    def source_open(self) -> bool:
        return self._source_open and self._left_mode == "source"

    def terms_open(self) -> bool:
        return self._source_open and self._left_mode == "terms"

    def outline_open(self) -> bool:
        return self._source_open and self._left_mode == "outline"

    def set_source_open(self, open_: bool) -> None:
        """原页 / 原位置在工作台左侧展开 / 收起；中间的网格随之收缩（D2、#61）。"""
        self._set_left_panel("source", bool(open_) and self._source_available)

    def set_terms_open(self, open_: bool) -> None:
        """术语表在工作台左侧展开 / 收起（与原页同一栏；2026-10-17 试用反馈）。"""
        self._set_left_panel("terms", bool(open_) and bool(self.job_id))

    def set_outline_open(self, open_: bool) -> None:
        """文档结构在工作台左侧展开 / 收起（#187）。"""
        self._set_left_panel("outline", bool(open_) and self._outline_available())

    def concordance_open(self) -> bool:
        return self._source_open and self._left_mode == "concordance"

    def set_concordance_open(self, open_: bool) -> None:
        """语料检索在工作台左侧展开 / 收起（#149）。"""
        self._set_left_panel("concordance", bool(open_))
        if open_:
            self.concordance_panel.focus_search()

    def _toggle_or_focus_concordance(self) -> None:
        """F3：有选中的词就拿去检索（译文里选中→译文方向），否则打开/聚焦。"""
        selected = ""
        target_focused = self.target_edit.hasFocus()
        if target_focused:
            selected = self.target_edit.textCursor().selectedText().strip()
        elif self.inline_editor.source_view.hasFocus():
            selected = self.inline_editor.source_view.textCursor().selectedText().strip()
        if not self.concordance_open():
            self.set_concordance_open(True)
        if selected:
            self.concordance_panel.set_query(
                selected, direction="target" if target_focused else "source")
            self.concordance_panel.search()
        else:
            self.concordance_panel.focus_search()

    def _install_source_shortcut_guards(self) -> None:
        """Let Ctrl+Alt+P / Ctrl+Alt+O survive a focused text widget (#276).

        Windows 的 AltGr 键盘布局会把 Ctrl+Alt+<字母> 当成输入字符，聚焦的文本框
        （译文编辑框、原文浮层、搜索框、页码框…）会通过 ShortcutOverride 抢走它，
        窗口级 QAction 就永远收不到。守卫只认这两条已绑定的动作，其它按键原样
        交还给控件。
        """
        for field in (self.target_edit, self.inline_editor.source_view,
                      self.segment_list, self.search_edit, self.assist_input,
                      self.pdf_panel.page_box):
            platform_ui.install_shortcut_guard(field, self._source_shortcut_actions)

    def _left_widget(self, mode: str) -> QWidget:
        if mode == "source":
            return self._source_widget()
        if mode == "outline":
            return self.outline_panel
        if mode == "concordance":
            return self.concordance_side
        return self.terms_side

    def _set_left_panel(self, mode: str, open_: bool, *, remember: bool = True) -> None:
        if open_ and self._projections_loading and mode == "terms":
            self._pending_projection_page = "terms"
            return
        if not open_ and self._left_mode != mode:
            # 收起一个本来就没开着的面板（左栏开的是另一个）：什么也不动。
            self._sync_left_buttons()
            return
        was_open = self._source_open
        if open_:
            self.tabs.setCurrentWidget(self._pages["translate"])
            self._left_mode = mode
            self.left_stack.setCurrentWidget(self._left_widget(mode))
        self._source_open = open_
        if remember:
            self._restore_outline_on_load = False
            self._save_outline_preference(self._source_open and self._left_mode == "outline")
        self._sync_left_buttons()
        if open_ and mode == "terms":
            self._render_terms()
        if open_ and mode == "outline":
            self._render_outline()
            self._sync_outline_highlight()
        if was_open == open_:
            # 左栏本来就开着、只是换了内容：不重排列宽；换到原页时定位当前段。
            if open_ and mode == "source":
                self._follow_source()
            return
        self._source_locate_pending = open_ and mode == "source" and self._current_index >= 0
        self._transition_columns()

    def _sync_left_buttons(self) -> None:
        self.terms_button.setChecked(self.terms_open())
        self.outline_button.setChecked(self.outline_open())
        self.concordance_button.setChecked(self.concordance_open())

    def _save_outline_preference(self, open_: bool) -> None:
        """Panel open/closed is a client preference, never task data (#187)."""
        if self.settings.value(self.OUTLINE_OPEN_KEY, False, type=bool) == bool(open_):
            return
        self.settings.setValue(self.OUTLINE_OPEN_KEY, bool(open_))
        self.settings.sync()

    def _outline_available(self) -> bool:
        outline = (self._outline_payload or {}).get("outline") or {}
        extracted = (self._outline_payload or {}).get("extracted_outline") or {}
        return bool(self.job_id and (outline.get("nodes") or extracted.get("nodes")))

    def update_outline(self, payload: dict, mapping: dict) -> None:
        """Apply a freshly-built outline payload (called by the window after a background parse).

        This is the path taken when the task was opened with a cold (pending)
        sidecar: the background parse finished, and the window hands the result
        back here so the workbench outline panel and button update without a
        full workbench reload.
        """
        if not self.job_id:
            return
        self._outline_payload = dict(payload or {})
        self._outline_mapping = dict(mapping or {})
        outline = self._outline_payload.get("outline") or {}
        self._outline_key = (
            (str(outline.get("fingerprint") or ""),
             adapter.outline_revision(self._state),
             adapter.outline_structure_signature(self._state))
            if self._outline_mapping.get("nodes") else None)
        self._render_outline()
        if self._restore_outline_on_load and self._outline_available():
            self._set_left_panel("outline", True)
        # Re-enable the workbench scope button if rows are present (#28).
        if self._all_rows:
            self.scope_button.setVisible(True)

    def _render_outline(self) -> None:
        """Refresh the outline panel from the persisted sidecar (#186/#187).

        The outline itself is read once per task open; a structural edit only
        re-resolves the mapping (uid first) and never re-parses the source.
        """
        if not self.job_id:
            return
        # Never parse on the GUI thread: if the payload is still pending the
        # background OutlineLoader hasn't finished yet.  The outline button
        # stays hidden until the loader calls update_outline().
        if not self._outline_payload or self._outline_payload.get("pending"):
            return
        outline = (self._outline_payload or {}).get("outline") or {}
        nodes = [node for node in outline.get("nodes") or [] if isinstance(node, dict)]
        if not nodes and not self._outline_available():
            self.outline_button.setVisible(False)
            self._outline_mapping = {}
            self._outline_key = None
            self.outline_panel.clear()
            if self.outline_open():
                self._set_left_panel("outline", False)
            return
        self.outline_button.setVisible(True)
        if not self.outline_open():
            # Hidden panels do no work: the mapping is resolved on first open
            # (or was precomputed by the task-open worker).
            return
        revision = adapter.outline_revision(self._state)
        signature = adapter.outline_structure_signature(self._state)
        key = (str(outline.get("fingerprint") or ""), revision, signature)
        if key != self._outline_key:
            self._outline_mapping = adapter.outline_mapping(
                self.job_id, self._state, self._outline_payload)
            self._outline_key = key
        # ``set_outline`` rebuilds only for a new fingerprint; calling it every
        # refresh keeps the panel populated when the mapping came precomputed
        # from the task-open worker.
        self.outline_panel.set_outline(
            outline, self._outline_mapping,
            invalidated=str((self._outline_payload or {}).get("invalidated") or ""),
            corrections_dropped=int((self._outline_payload or {}).get("corrections_dropped") or 0))
        self._sync_outline_highlight()

    def _outline_correction(self, operation: str, node_id: str) -> None:
        from . import outline_edit

        payload = self._outline_payload or {}
        if outline_edit.edit(self, self.job_id, payload.get("extracted_outline") or {},
                             payload.get("outline") or {}, operation, node_id):
            self._outline_payload = adapter.task_outline(self.job_id, self._state)
            self._outline_key = None
            self._render_outline()

    def _outline_node_activated(self, node_id: str) -> None:
        """Jump to a node's first segment through the one selection path."""
        entry = (self._outline_mapping.get("nodes") or {}).get(str(node_id)) or {}
        title = ""
        for node in (self._outline_payload or {}).get("outline", {}).get("nodes") or []:
            if str(node.get("id") or "") == str(node_id):
                title = str(node.get("title") or "")
                break
        first = entry.get("first_segment_index")
        if entry.get("state") not in ("resolved", "partial") \
                or not isinstance(first, int):
            suffix, _detail = outline_reason_text(entry.get("reason") or "")
            self.set_task_notice(i18n.tr(
                '「{v0}」不可跳转：{v1}', v0=title,
                v1=suffix or i18n.tr('未能定位')), error=True)
            return
        if self.select_segment(first):
            self._sync_outline_highlight()
            self.focus_editor()
            QTimer.singleShot(0, self, lambda: self._keep_active_row_visible()
                              if self._current_index == first else None)
            return
        if self._filters_active():
            # Never a silent False: remove the filter that hides the target and
            # say that we did, then retry once.
            self._clear_all_filters()
            self.set_task_notice(i18n.tr('已清除筛选，以显示「{v0}」', v0=title))
            if self.select_segment(first):
                self._sync_outline_highlight()
                self.focus_editor()
                QTimer.singleShot(0, self, lambda: self._keep_active_row_visible()
                                  if self._current_index == first else None)
                return
        self.set_task_notice(i18n.tr('「{v0}」当前无法定位', v0=title), error=True)

    def _clear_all_filters(self) -> None:
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self._search = ""
        self._status_filter = "全部"
        for key, button in self.status_buttons.items():
            button.setChecked(key == self._status_filter)
        for action in self.filter_actions.values():
            action.blockSignals(True)
            action.setChecked(False)
            action.blockSignals(False)
        self._filters_changed()

    def _sync_outline_highlight(self) -> None:
        """Select the node that owns the current segment; never touches the grid."""
        if not self.outline_open() or self._current_index < 0:
            return
        nodes = self._outline_mapping.get("nodes") or {}
        best: tuple[int, int, str] | None = None
        fallback: tuple[int, int, str] | None = None
        for node_id, entry in nodes.items():
            if not isinstance(entry, dict) or entry.get("state") not in ("resolved", "partial"):
                continue
            first = entry.get("first_segment_index")
            if not isinstance(first, int):
                continue
            last = entry.get("last_segment_index")
            last = last if isinstance(last, int) else first
            if first <= self._current_index:
                if fallback is None or first >= fallback[0]:
                    fallback = (first, last, str(node_id))
                if self._current_index <= last:
                    # Equal starts (a parent whose first child is its first
                    # segment) belong to the deeper node: the smaller span.
                    if best is None or first > best[0] \
                            or (first == best[0] and last < best[1]):
                        best = (first, last, str(node_id))
        chosen = best or fallback
        if chosen is not None:
            self.outline_panel.highlight_node(chosen[2])

    def _source_widget(self) -> QWidget:
        """左栏「source」位展示的面板：PDF 是原页，流式源是原文上下文（#61）。"""
        return self.pdf_panel if self._pdf_ok else self.source_panel

    def _follow_source(self) -> None:
        if self.source_open() and self._current_index >= 0:
            if self._motion.running("translation-columns"):
                self._source_locate_pending = True
                return
            self._source_locate_pending = False
            self._source_widget().locate(self._current_index, state=self._state or None)

    def _resume_source_render(self) -> None:
        if getattr(self, "_source_locate_pending", False):
            self._follow_source()
        self.pdf_panel.set_render_deferred(False)

    def _remember_source_width(self, *_args) -> None:
        self._motion.stop("translation-columns")
        self.source_clip.freeze(None)
        self.source_clip.setVisible(self._source_open)
        self.right_panel.settle(False)
        self.followup_panel.set_preview_deferred(False)
        self._resume_source_render()
        if self.right_panel.isVisibleTo(self):
            self._inspector_width = self.translation_split.sizes()[
                self.translation_split.indexOf(self.right_panel)]
        if self.left_open():
            self._pdf_width = self.translation_split.sizes()[
                self.translation_split.indexOf(self.source_clip)]

    def _split_collapse_requested(self, widget, width: int) -> None:
        """原页被拖到阈值以下松手：按原页开关收起，下次打开回到拖之前的宽度。"""
        if widget is self.source_clip and self.left_open():
            self._pdf_width = width
            self._set_left_panel(self._left_mode, False)

    def _split_reset_requested(self, handle: int) -> None:
        """双击分割条：把它两侧的侧栏（原页 / 检查器）恢复默认宽度。"""
        split = self.translation_split
        before, after = split.widget(handle - 1), split.widget(handle)
        changed = False
        if before is self.source_clip and self.left_open():
            self._pdf_width = 0  # 0 = 默认约 40%
            changed = True
        if after is self.right_panel:
            self._inspector_width = self.INSPECTOR_WIDTH
            changed = True
        if changed:
            self._transition_columns()

    def _layout_translation_columns(self) -> None:
        """按当前打开的面板分配宽度：原页约 40%（或用户拖过的宽度）、右栏（检查器
        或检查与修复）共用一个宽度；窗口太窄时，原页打开会让检查器让位。"""
        split = self.translation_split
        self._motion.stop("translation-columns")
        drawer_open = False  # 检查与修复是浮层，不占右栏
        source = self.left_open()
        narrow = self.width() and self.width() < INSPECTOR_YIELD_WIDTH
        self.source_clip.setVisible(source)
        self.source_clip.freeze(None)
        self.right_panel.settle(drawer_open)
        self.followup_panel.set_preview_deferred(False)
        self._resume_source_render()
        self.right_panel.setVisible(drawer_open or not (source and narrow))
        split.setSizes(self._translation_column_sizes())
        # The grid's columns are re-laid out after this returns; the inline
        # editor must follow them, or it hangs past the grid's new right edge.
        QTimer.singleShot(0, self, self._place_inline_editor)

    def inspector_min_width(self) -> int:
        """操作台完整显示所需的宽度：内容的最小宽度 + 纵向滚动条。"""
        inspector = self.inspector_scroll.widget()
        bar = self.inspector_scroll.verticalScrollBar().sizeHint().width()
        return inspector.minimumSizeHint().width() + bar + 2

    def _sync_inspector_min(self) -> int:
        width = self.inspector_min_width()
        if self.right_panel.minimumWidth() != width:
            self.right_panel.setMinimumWidth(width)
        self._inspector_width = max(self._inspector_width, width)
        return width

    def _translation_column_sizes(self, *, drawer_open: bool | None = None) -> list[int]:
        """Compute the destination without laying out and then undoing a frame.

        ``drawer_open`` asks for the layout with the drawer open / closed
        regardless of its current state (the widths each side is laid out at).
        """
        split = self.translation_split
        if drawer_open is None:
            drawer_open = False  # 检查与修复是浮层，不占右栏
        source = self.left_open()
        sizes = split.sizes()
        total = sum(sizes) or split.width() or max(self.width() - 40, 800)
        index = {widget: split.indexOf(widget) for widget in (
            self.grid_card, self.right_panel)}
        index[self.pdf_panel] = split.indexOf(self.source_clip)
        # 右栏是"一个位置一个宽度"：检查器和检查与修复轮流占它，宽度相同，
        # 打开抽屉时网格不重排（设计审校 40 号 3.8）。
        side = 0
        minimum = self._sync_inspector_min()
        if drawer_open or not (source and self.width() < INSPECTOR_YIELD_WIDTH):
            side = max(self._inspector_width, minimum)
        pdf = 0
        if source:
            # A term list needs less width than the source document preview.
            pdf = self._pdf_width or (340 if self.terms_open() else int(total * 0.4))
            pdf = max(320, min(pdf, total - side - 360))
        # 窗口不够时先压段落表、再压原页，操作台不低于完整宽度。
        side = max(minimum, min(side, total - pdf - 360)) if side else 0
        new = [0] * split.count()
        new[index[self.pdf_panel]] = pdf
        new[index[self.right_panel]] = side
        new[index[self.grid_card]] = max(360, total - pdf - side)
        return new

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        if self._motion.running("translation-columns"):
            self._layout_translation_columns()
        if self.left_open():
            narrow = self.width() < INSPECTOR_YIELD_WIDTH
            if self.inspector_scroll.isVisibleTo(self) == narrow:
                self._layout_translation_columns()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if self._motion.running("translation-columns"):
            self._layout_translation_columns()
        super().hideEvent(event)

    def current_page_id(self) -> str:
        widget = self.tabs.currentWidget()
        return next((key for key, page in self._pages.items() if page is widget), "")

    def _sync_stage_page(self) -> None:
        self.stage_bar.set_active_page(self.current_page_id())
        self._sync_stage_action()
        # CX-96: the hint belongs to the translate table only; the review page has
        # its own scroll position and must not inherit it.
        hint = getattr(self, "offscreen_hint", None)
        if hint is not None:
            if self.current_page_id() == "translate":
                self._update_offscreen_hint()
            else:
                hint.setVisible(False)

    def _sync_stage_action(self) -> None:
        """头部的"下一步"主按钮。交付页自己有「冻结交付」/「去处理」，
        在那一页头部就不再放一个做同一件事的主按钮——一屏只有一个主按钮。"""
        action = getattr(self, "_stage_action", None)
        on_deliver = self.current_page_id() == "deliver"
        on_its_page = bool(action) and action.get("kind") == "deliver" and on_deliver
        # 有阻断项时交付页的「去处理 N 个必须处理的问题」才是主位；头部再放一个
        # 「继续处理 N 个…」就是两个蓝色主按钮说同一件事（2026-11-04 复审）。
        if (action and action.get("kind") == "handle_finding"
                and self.current_page_id() == "review"
                and self.review_panel.selected_item().get("id") == action.get("item_id")):
            on_its_page = True
        if on_deliver and not self.fix_button.isHidden():
            on_its_page = True
        self.stage_action_button.setVisible(bool(action) and not on_its_page)
        if action:
            label = str(action.get("label") or "")
            self.stage_action_button.setText(label)
            # W-84: at 980 px the label elides ("Freeze and deliver" loses its
            # tail).  The full name must stay available to screen readers even
            # while the painted text is shortened; ElideButton keeps the full
            # text in its tooltip on its own.
            self.stage_action_button.setAccessibleName(label)
            # Keep the full label in the tooltip even when the layout happens to
            # fit it: UIA reads the tooltip as well as the painted text.
            self.stage_action_button.setToolTip(label)
        self._sync_header_actions()

    def _sync_more_pages(self) -> None:
        """"更多"菜单只剩学术模式的页（报告、案例、合规与 QA）；没开学术模式就不出现。

        其余入口各有各的位置（2026-10-17 试用反馈）：术语在翻译页工具栏、检查与修复
        是盾牌图标、运行记录点进度条、任务详情是 ⓘ。
        """
        pages: list[tuple[str, str]] = []
        if self.academic_visible():
            pages.extend((("report", i18n.tr('报告')), ("cases", i18n.tr('案例')),
                          ("qa", i18n.tr('合规与 QA'))))
        self.stage_bar.set_more_pages(pages)

    def blocking_count(self) -> int:
        """Number of unresolved blocking findings, cached between deltas."""
        return len(self.blocking_items())

    def blocking_items(self) -> list[dict]:
        """尚未解决的**阻断级**检查项——交付门禁、审校步骤、页头与交付页共用的那一份。

        2026-11-04 审校 F2：四个界面各自数了一遍，结果互相打架（审校页说完成、页头写
        「已完成」、交付页却拦 1 个必须处理的问题）。现在只在这里数一次。

        这份结果是 O(document) 的：``delivery.unresolved_findings`` 会对每一条 finding
        重算 ``finding_id``（两次 ``json.dumps`` + 两次 sha256）。打开一个 10,000 段任务
        时它有 **5 个调用者**（``blocking_items`` 三次、``filtered_indexes`` 一次、
        ``blocking_count`` 一次，见 P2-19 的 cProfile：一次打开 0.79 s，占打开总时长的
        61%），所以按 P2-19 的预算表缓存一份。

        失效语义与 ``_blocking_cached`` 完全一致：整状态替换（``apply`` → ``_replace_state``）
        以及可能改到阻断项的增量（``apply_delta`` 的计数、变更行，或 review/followup/delivery/rows
        域，即 findings、审校、交付、修改与 pairs）。两处都把两份缓存一起置空。
        调用方拿到的是副本，改它不会污染缓存。
        """
        if not self._state:
            return []
        cached = getattr(self, "_blocking_items_cached", None)
        if cached is not None:
            return list(cached)
        try:
            items = adapter.unresolved_blocking(self.job_id, self._state)
        except Exception:  # noqa: BLE001 - 只读投影，坏了不该拖垮整个界面
            return []
        self._blocking_items_cached = items
        return list(items)

    def _render_stage(self) -> None:
        """用审校投影、交付预检与运行视图重算阶段步骤条与"下一步"。"""
        loading = self._projections_loading
        blocking = None if loading else self.blocking_count()
        self.word_pending_label.setText(
            i18n.tr("还有 {v0} 个问题待处理", v0=blocking) if blocking else "")
        view = stage_model.stage_view(
            started=self._task_started(), runtime=self._last_runtime,
            state=self._state, review={} if loading else self.review_panel.view(),
            delivery=self._delivery_preview, terms_blocked=self._terms_blocked,
            blocking=blocking, role_events=self._models.get("role_events"))
        self.stage_bar.set_stages(view)
        # 术语、检查与修复、任务详情与"更多"里的页面只对已经开始的任务有意义：
        # 准备阶段没有术语表、没有记录。
        started = self._task_started()
        self.stage_bar.set_side_visible(started)
        self.details_button.setVisible(started)
        self.details_tab.setVisible(started)
        self.terms_button.setVisible(started)
        if not started and self.terms_open():
            self.set_terms_open(False)
        self._sync_check_button()
        self._stage_action = None if loading else view.get("action")
        self._sync_stage_page()

    def _run_stage_action(self) -> None:
        action = self._stage_action or {}
        kind = action.get("kind")
        if kind == "review_segments":
            self.reviewSelectedRequested.emit(list(action.get("segment_ids") or []))
        elif kind == "review_all":
            self.reviewAllRequested.emit()
        elif kind == "handle_finding":
            self.show_page("review")
            self.review_panel.select_item_id(str(action.get("item_id") or ""))
        elif kind == "deliver":
            self.deliverRequested.emit()

    # ================= 学术专业模式 =================
    def set_academic_mode(self, on: bool) -> None:
        self._academic_mode = bool(on)
        self._sync_academic_tabs()
        self._qa_key = ()
        self._cases_key = ()
        self._report_key = ()
        self._render_report()
        self._render_cases()
        self._render_qa()

    def academic_visible(self) -> bool:
        """打开了模式，或这个任务自己就带着学术产物（否则会被交付门禁卡住而无处下手）。"""
        return self._academic_mode or adapter.task_needs_academic(self._state or {})

    def _sync_academic_tabs(self) -> None:
        visible = self.academic_visible()
        for widget in self._academic_widgets:
            index = self.tabs.indexOf(widget)
            if index >= 0 and self.tabs.isTabVisible(index) != visible:
                self.tabs.setTabVisible(index, visible)
        self._sync_more_pages()

    def _render_report(self) -> None:
        if not self.job_id or not self.academic_visible():
            return
        # 报告页要读取运行视图与多份学术产物：随状态对象变化时才重算，
        # 并且只在它的页签可见时算（避免没有打开学术模式的人为它付出代价）。
        status = str((self._last_runtime or {}).get("status") or "")
        key = (self.job_id, self._domain_version("academic"), status)
        if key == self._report_key:
            return
        view = {}
        with render_guard.protect(
                self.report_panel, "report",
                remember=lambda: setattr(self, "_report_key", key)):
            view = adapter.report_view(self.job_id, self._state)
        self.report_panel.apply(
            view, busy=status in ("running", "starting", "queued"),
            connection_ok=not (self.config.connection_problem() if self.config else "connection"))

    def _render_cases(self) -> None:
        if not self.job_id or not self.academic_visible():
            return
        key = (self.job_id, self._domain_version("academic"))
        if key == self._cases_key:
            return
        views, truth = [], {}
        with render_guard.protect(
                self.cases_panel, "cases",
                remember=lambda: setattr(self, "_cases_key", key)):
            views = adapter.case_views(self.job_id, self._state)
            truth = adapter.translation_truth(self.job_id, self._state)
        self.cases_panel.apply(views, truth)

    def _render_qa(self) -> None:
        if not self.job_id or not self.academic_visible():
            return
        key = (self.job_id, self._domain_version("academic"))
        if key == self._qa_key:
            return
        view = {}
        with render_guard.protect(
                self.qa_panel, "qa",
                remember=lambda: setattr(self, "_qa_key", key)):
            view = adapter.qa_view(self.job_id, self._state)
        self.qa_panel.apply(view)

    def _tab_changed(self, index: int) -> None:
        """打开"合规与 QA"页时，把 DOCX 结构检查的最新结论记下（和旧界面一样，写入只发生在这里）。"""
        if self.tabs.widget(index) is self.details_panel:
            self._render_details()
        if self.tabs.widget(index) is not self.qa_panel or not self.job_id:
            return
        with render_guard.protect(self.qa_panel, "qa-sync"):
            view = adapter.qa_view(self.job_id, self._state)
            if view.get("sync_needed"):
                adapter.sync_structural_qa(self.job_id, view["structural_value"])

    def _render_followup(self) -> None:
        """收尾页只在 follow-up 域脏时重算（检查点/实体登记，不进每秒轮询）。"""
        key = (self.job_id, self._domain_version("followup"))
        if key == self._followup_key:
            return
        view = self._models.get("followup")
        with render_guard.protect(
                self.followup_panel, "followup",
                remember=lambda: setattr(self, "_followup_key", key)):
            if view is None:
                view = adapter.followup_view(self.job_id, self._state)
        if view is None:
            view = {}
        self.followup_panel.apply(view)
        # 顶栏图标与抽屉说同一件事：抽屉里有几张 ✕ / ⚠ 卡，角标就是几。
        count = self.followup_panel.issue_count()
        self._followup_count = count
        self.check_button.set_count(count, self.followup_panel.worst_tone() or "warning")
        self._sync_check_button()
        self._sync_more_pages()

    def set_entity_preview(self, source: str, target: str, preview: list) -> None:
        """名字统一的改动预览：抽屉与审校页各有一个部件，各取自己请求过的那份。"""
        self.followup_panel.set_preview(preview, source, target)
        self.review_panel.conflict.set_preview(preview, source, target)

    def _locate_segment(self, index: int) -> None:
        if not locate_guard.guard(self, index):
            return
        self.show_page("translate")
        if not self.select_segment(index):
            self.search_edit.clear()
            self.set_status_filter("全部")
            for widget in (self.only_edited_box, self.only_issues_box, *self.filter_actions.values()):
                widget.setChecked(False)
            self._filters_changed()
            if self.select_segment(index):
                self.set_task_notice(i18n.tr("已清除筛选，显示第 {v0} 段", v0=index + 1))
        self.segment_list.scrollTo(self.segment_list.model().index(max(0, self._position_of_loaded_segment() or 0), 0))
        self.focus_editor()

    def _render_details(self) -> None:
        """任务详情只在打开这一页、且状态对象换了时重算。

        翻译运行时状态每批都会换；这一页不在眼前就不算——它要读项目记忆、原文整理
        等好几样东西，放在每次刷新里会让整本书的工作台一卡一卡。
        """
        if not self.job_id or self.config is None:
            return
        if not self.details_popover.isVisible():
            return
        key = (self.job_id, self._domain_version("details"))
        if key == self._details_key:
            return
        groups: list = []
        with render_guard.protect(self.details_panel, "details") as details_guard:
            groups = adapter.task_details(self.config, self.job_id, self._state)
        profile = dict(self._state.get("document_profile") or {})
        self.details_panel.apply(groups, profile, adapter.profile_summary(profile))
        facts: dict = {}
        with render_guard.protect(self.details_panel, "details-facts") as facts_guard:
            facts = adapter.run_facts(self._state)
        if not details_guard.failed and not facts_guard.failed:
            self._details_key = key
        self.details_panel.apply_run_facts(facts)

    def _render_activity(self) -> None:
        """活动记录按事件日志的签名重读：日志没变就不碰（轮询每秒一次）。"""
        if not self.job_id:
            return
        revision = adapter.activity_signature(self.job_id)
        signature = f"{self.job_id}|{revision}"
        if signature == self.activity_panel.signature():
            return
        rows = self._models.get("activity") if self._models.get("activity_signature") == revision else None
        with render_guard.protect(self.activity_panel, "activity") as guard:
            if rows is None: rows = adapter.activity_events(self.job_id, state=self._state)
        if guard.failed:
            rows, signature = [], ""
        self.activity_panel.set_rows((rows or [])[-50:], signature=signature)

    def _render_terms(self, *, force: bool = False) -> None:
        key = (self.job_id, self._domain_version("terms"))
        if key == self._terms_key and not force:
            return
        # The full table counts every term's occurrences across the document
        # (~0.35 s on a book).  Off-page the panel gets the same view without
        # those counts (the start gate and layout stay current); the counts are
        # filled in when the page is shown (see _tab_changed).
        on_page = force or self.terms_open()
        view = self._models.get("terms")
        with render_guard.protect(
                self.terms_panel, "terms",
                remember=(lambda: setattr(self, "_terms_key", key)) if on_page else None,
        ) as guard:
            if view is None:
                view = adapter.glossary_view(self.job_id, self._state,
                                             count_occurrences=False)
        if guard.failed:
            view = {}
        self._terms_generation += 1
        generation = self._terms_generation
        self.terms_panel.set_pairs(self._state.get('pairs') or [])
        self.terms_panel.apply(self.job_id, view, force=force)
        self._sync_terms_gate(view)
        if on_page and not guard.failed:
            # The worker receives a snapshot of the fields used by the projection.
            snapshot = {key: self._state.get(key) for key in
                        ('glossary', 'auto_terms', 'entity_registry', 'paras',
                         'glossary_frozen', 'quality_bypass', 'quality_mode', 'p2_done')}
            snapshot['pairs'] = list(self.terms_panel._pairs)
            job_id = self.job_id
            self._terms_runner.submit(adapter.glossary_view, job_id, snapshot,
                                      on_done=lambda result: self._apply_terms_counts(
                                          generation, job_id, result))

    def _apply_terms_counts(self, generation: int, job_id: str, view: dict) -> None:
        if generation == self._terms_generation and job_id == self.job_id:
            self.terms_panel.apply_counts(view)

    def _sync_terms_gate(self, view: dict | None = None) -> None:
        view = view if view is not None else self.terms_panel._view
        blocked = bool((view or {}).get("blocks_start")) and self._task_started()
        self._terms_blocked = blocked
        if not blocked:
            self.terms_gate.set_action("", None)
            self.terms_gate.set_text("")
            return
        self.terms_gate.set_text(i18n.tr(
            '严格术语治理：还有 {v0} 个候选术语待确认，翻译不会开始。锁定术语表后才能继续。',
            v0=(view or {}).get("pending_count", 0)))
        self.terms_gate.set_action(i18n.tr('前往术语页'), self.show_terms)

    def _open_terms_workspace(self) -> None:
        dialog = QDialog(self)
        self._terms_dialog = dialog
        dialog.setWindowTitle(i18n.tr('术语管理'))
        layout = QVBoxLayout(dialog)
        self.terms_side_scroll.takeWidget()
        layout.addWidget(self.terms_panel)
        self.terms_panel.set_compact(False)
        dialog.resize(1000, 700)
        try:
            dialog.exec()
        finally:
            self._terms_dialog = None
            layout.removeWidget(self.terms_panel)
            self.terms_panel.set_compact(True)
            self.terms_side_scroll.setWidget(self.terms_panel)
            self.terms_panel.show()

    def _locate_panel_term(self, term: dict) -> None:
        if self._terms_dialog is not None:
            self._terms_dialog.accept()
        self.focus_term(term)

    def _locate_panel_segment(self, index: int) -> None:
        if self._terms_dialog is not None:
            self._terms_dialog.accept()
        self.show_segment_for_edit(index)

    def _open_terminology_conflicts(self) -> None:
        # Exactly the current review queue also used by the review page.
        items = [item for item in self._review_items if item.get('kind') == 'finding'
                 and item.get('category') == 'terminology_consistency']
        dialog = QDialog(self.terms_panel.window())
        dialog.setWindowTitle(i18n.tr('术语审校问题'))
        dialog.resize(1050, 680)
        layout = QVBoxLayout(dialog)
        header = QHBoxLayout()
        layout.addLayout(header)
        header.addWidget(QLabel(i18n.tr('当前审校队列中的术语问题：{v0}', v0=len(items))))
        header.addStretch(1)
        header.addWidget(QLabel(i18n.tr('问题类型')))
        kind_filter = QComboBox()
        counts = {code: sum(terminology_conflict_kind(item) == code for item in items)
                  for code, _ in TERMINOLOGY_CONFLICT_KINDS}
        counts['all'] = len(items)
        for code, label in TERMINOLOGY_CONFLICT_KINDS:
            kind_filter.addItem(f"{i18n.tr(label)} · {counts[code]}", code)
        header.addWidget(kind_filter)
        table = QTableWidget(0, 6)
        table.setHorizontalHeaderLabels([
            i18n.tr('类型'), i18n.tr('源术语'), i18n.tr('问题'),
            i18n.tr('当前译法 / 证据'), i18n.tr('段'), i18n.tr('严重程度')])
        table.verticalHeader().setVisible(False)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSortingEnabled(False)
        header_view = table.horizontalHeader()
        for column in (0, 1, 4, 5):
            header_view.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table, 1)
        layout.addWidget(QLabel(i18n.tr('证据与建议')))
        detail = QPlainTextEdit()
        detail.setReadOnly(True)
        detail.setMaximumHeight(180)
        layout.addWidget(detail)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        edit_term = QPushButton(i18n.tr('编辑相关术语'))
        locate = QPushButton(i18n.tr('定位段落'))
        review = QPushButton(i18n.tr('重新审校'))
        resolve = QPushButton(i18n.tr('确认已解决'))
        revalidate = QPushButton(i18n.tr('重新验证术语表'))
        for button in (edit_term, locate, review, resolve, revalidate):
            buttons.addWidget(button)
        action = []
        visible_items: list[dict] = []

        def selected():
            row = table.currentRow()
            return visible_items[row] if 0 <= row < len(visible_items) else None

        def evidence_text(item: dict) -> str:
            source = str(item.get('source_span') or item.get('source') or '').strip()
            current = str(item.get('target_span') or item.get('target') or '').strip()
            expected = str(item.get('preferred_target') or '').strip()
            rows = [
                (i18n.tr('原文'), source),
                (i18n.tr('当前译文'), current),
                (i18n.tr('期望译名'), expected),
                (i18n.tr('说明'), str(item.get('explanation') or item.get('reason') or '')),
                (i18n.tr('建议'), str(item.get('recommendation') or '')),
                (i18n.tr('检测器'), str(item.get('detector') or '')),
            ]
            return '\n'.join(f"{label}：{value}" for label, value in rows if value)

        def sync():
            item = selected() or {}
            detail.setPlainText(evidence_text(item))
            has_segment = isinstance(item.get('segment_index'), int)
            edit_term.setEnabled(bool(item.get('entry_id')))
            locate.setEnabled(has_segment)
            review.setEnabled(has_segment)
            resolve.setEnabled(bool(item.get('finding_id')) and bool(item.get('decidable')))

        def fill_table():
            nonlocal visible_items
            code = str(kind_filter.currentData() or 'all')
            visible_items = [item for item in items
                             if code == 'all' or terminology_conflict_kind(item) == code]
            table.setRowCount(len(visible_items))
            for row, item in enumerate(visible_items):
                index = item.get('segment_index')
                kind = terminology_conflict_kind(item)
                evidence = str(item.get('target_span') or item.get('detected_text')
                               or item.get('target') or item.get('reason') or '')
                values = (
                    terminology_conflict_label(kind),
                    str(item.get('source_span') or item.get('source') or ''),
                    str(item.get('summary') or item.get('reason') or ''),
                    evidence,
                    str(index + 1) if isinstance(index, int) else i18n.tr('全文'),
                    str(item.get('severity_label') or item.get('severity') or ''),
                )
                for column, value in enumerate(values):
                    table.setItem(row, column, QTableWidgetItem(value))
            if visible_items:
                table.selectRow(0)
                sync()
            else:
                sync()

        def choose(name):
            item = selected()
            if item:
                action.extend((name, item))
                dialog.accept()

        kind_filter.currentIndexChanged.connect(lambda _index: fill_table())
        table.itemSelectionChanged.connect(sync)
        table.cellDoubleClicked.connect(lambda *_: choose('locate'))
        edit_term.clicked.connect(lambda: choose('edit_term'))
        locate.clicked.connect(lambda: choose('locate'))
        review.clicked.connect(lambda: choose('review'))
        resolve.clicked.connect(lambda: choose('resolve'))
        revalidate.clicked.connect(lambda: (action.append('revalidate'), dialog.accept()))
        fill_table()
        if dialog.exec() != QDialog.DialogCode.Accepted or not action:
            return
        if action[0] == 'revalidate':
            self.terminologyRevalidateRequested.emit()
            return
        name, item = action
        if name == 'resolve':
            self.findingResolveRequested.emit([item['finding_id']], adapter.RESOLVE_CONFIRMED, '')
        elif name == 'edit_term':
            self.termEditRequested.emit({
                'id': str(item.get('entry_id') or ''),
                'source': str(item.get('source_span') or item.get('source') or ''),
                'target': str(item.get('preferred_target') or item.get('target_span')
                              or item.get('target') or ''),
            })
        else:
            if self._terms_dialog is not None:
                self._terms_dialog.accept()
            if name == 'review':
                self.reviewSelectedRequested.emit([item['segment_index']])
            else:
                self.show_segment_for_edit(item['segment_index'])

    def show_terms(self) -> None:
        self.show_page("terms")

    def refresh_terms(self) -> None:
        """显式动作（保存/冻结/修订）落盘之后：丢弃暂存并按磁盘重画。"""
        self._terms_key = ()
        self.terms_panel.mark_clean()
        self._render_terms(force=True)

    def _render_review(self) -> None:
        """审校页只在 review 域脏时重算（队列要过一遍原文质量门禁）。"""
        key = (self.job_id, self._domain_version("review"))
        if key == self._review_key:
            return
        view = None
        with render_guard.protect(
                self.review_panel, "review",
                remember=lambda: setattr(self, "_review_key", key)):
            prepared = getattr(self, "_prepared_review", None)
            self._prepared_review = None
            view = (prepared[1] if prepared is not None and prepared[0] is self._state
                    else self._models.get("review"))
            if view is None:
                view = adapter.review_queue(self.job_id, self._state)
        view = view or {}
        self._review_items = list(view.get("queue_items") or [])
        self._review_items_by_segment = self._index_segment_records(
            item for item in self._review_items if item.get("kind") == "finding")
        # 原文可能刚被改过（补读 / 重新扫描）：定位要按新的状态来。
        self.review_panel.set_source_state(self._state or {})
        self.terms_panel.set_review_items(self._review_items)
        self.review_panel.apply(view)

    def _load_pdf(self, job_id: str) -> None:
        """PDF 有「原页」，流式源有「原位置」上下文；切换任务时判断一次（#61）。

        ``self._state`` 是打开任务时后台线程刚读好的那份状态（``load`` 里
        ``_replace_state`` 已先执行），所以这里把它递给可用性判断：为了看一个
        ``filename`` 在 GUI 线程上再整份 ``load_job_state`` 一次，10,000 段任务
        就是约 1 s 的卡顿，而这条路径每次打开任务都会走（P2-13）。
        """
        state = self._state if isinstance(self._state, dict) else {}
        with render_guard.protect(self.pdf_panel, "pdf") as pdf:
            self._pdf_ok = adapter.pdf_available(job_id)
        if pdf.failed:
            self._pdf_ok = False
        with render_guard.protect(self.source_panel, "source") as source:
            self._stream_ok = adapter.source_context_available(job_id, state=state)
        if source.failed:
            self._stream_ok = False
        self._source_available = self._pdf_ok or self._stream_ok
        self.pdf_panel.load(job_id if self._pdf_ok else "")
        # 审校页内嵌的原页是另一份实例：同一个任务要喂给它，否则决策时看不到原页。
        self.review_panel.set_pdf_job(job_id if self._pdf_ok else "",
                                      state=self._state or None)
        self.source_panel.load(job_id if self._stream_ok else "")
        if not self._source_available:
            self.set_source_open(False)
        # 解释而非隐藏（#61）：只要任务是从源格式导入的，「查看原位置」就留在
        # 操作栏里；既没有原页也读不出上下文时禁用并说明边界，不再悄悄消失。
        # 文件名从已加载的 state 取：open 路径不允许在 GUI 线程再读一次状态。
        filename = str((self._state or {}).get("filename") or "").lower()
        known_format = any(filename.endswith(item) for item in adapter.SOURCE_SUFFIXES)
        self._source_format_known = known_format
        self.view_source_button.setVisible(self._source_available or known_format)
        self.view_source_button.setEnabled(self._source_available)
        if self._pdf_ok:
            tip = i18n.tr('在 PDF 原页里定位并高亮这一段')
        elif self._stream_ok:
            tip = i18n.tr('在源文件上下文里定位这一段（章节、标题路径或行号）')
        else:
            tip = i18n.tr('原位置目前支持 PDF 原文，以及 DOCX、EPUB、TXT、Markdown 源文件的原文上下文；这份源文件暂时没有可定位的内容')
        self.view_source_button.setToolTip(f"{i18n.tr('查看原位置')}：{tip}")
        self._sync_more_pages()

    def show_source_location(self, index: int) -> None:
        """切到原页（PDF）或原文上下文（流式源），并高亮第 ``index`` 段。"""
        if not self._source_available or index < 0:
            return
        self.set_source_open(True)
        if self._pdf_ok:
            self.pdf_panel.locate(int(index), state=self._state or None)
        else:
            self.source_panel.locate(int(index), state=self._state or None)

    def show_segment_for_edit(self, index: int) -> None:
        """从审校页跳到翻译页的某一段（用户要自己改译文）。"""
        self._locate_segment(int(index))

    # ================= 过滤（复用核心语义） =================
    def set_status_filter(self, name: str) -> None:
        self._status_filter = name if name in STATUS_FILTER_VALUES else "全部"
        for key, button in self.status_buttons.items():
            button.setChecked(key == self._status_filter)
        self._filters_changed()

    def set_search(self, text: str) -> None:
        self.search_edit.setText(text)

    def _filters_changed(self, *_args) -> None:
        QTimer.singleShot(0, self, self._sync_context_visibility)
        self._search = self.search_edit.text()
        self._only_edited = self.only_edited_box.isChecked()
        self._only_issues = self.only_issues_box.isChecked()
        active = sum(action.isChecked() for action in self.filter_actions.values())
        self.filter_button.setText(i18n.tr('筛选 · {v0}', v0=active) if active
                                   else i18n.tr('筛选'))
        # 筛过的列表一眼就能认出来：按钮整颗高亮，不只是菜单里打勾。
        self.filter_button.setProperty("active", "true" if active else "false")
        style_module.repolish(self.filter_button)
        self._render_segments()

    def clear_filters(self) -> None:
        for action in self.filter_actions.values():
            action.blockSignals(True)
            action.setChecked(False)
            action.blockSignals(False)
        self._filters_changed()

    def filtered_indexes(self) -> list[int]:
        """Visible segment indexes, filtered by the core's own rules."""
        pairs = self._state.get("pairs") or []
        if not pairs:
            # Before translation there is nothing to filter on: show the source.
            return [row.index for row in self._all_rows]
        # 与"必须处理"芯片**同一条规则**（未解决的阻断级检查项）：勾选这个筛选就是
        # 要找到"什么在挡住交付"。此前用的是"任何检查项"（含已解决的），于是芯片说
        # "必须处理 1"、筛选却列出 3 行，用户找不出到底是哪一行。
        issues = None
        if self._only_issues:
            issues = {
                int(item["segment_index"])
                for item in self.blocking_items()
                if item.get("segment_index") is not None}
        visible = list(adapter.core.translation_visible_indexes(
            self._state, self._search,
            STATUS_FILTER_VALUES.get(self._status_filter, "全部"),
            filter_edited=self._only_edited, filter_issues=self._only_issues,
            filter_terms=self.filter_actions["terms"].isChecked(),
            filter_tm=self.filter_actions["tm"].isChecked(),
            issue_indexes=issues))
        # 核心只有一个"问题段"集合；另外两类问题在这里取交集。
        if self.filter_actions["source_quality"].isChecked():
            flagged = adapter.source_quality_indexes(self._state)
            visible = [index for index in visible if index in flagged]
        if self.filter_actions["term_issues"].isChecked():
            flagged = adapter.term_issue_indexes(self._state)
            visible = [index for index in visible if index in flagged]
        if self.filter_actions["notes"].isChecked():
            noted = {row.index for row in self._all_rows if row.segment_uid in self._notes}
            visible = [index for index in visible if index in noted]
        return visible

    def _visible_rows(self) -> list[adapter.SegmentRow]:
        visible = set(self.filtered_indexes())
        return [row for row in self._all_rows if row.index in visible]

    # ================= 渲染 =================
    def _task_started(self) -> bool:
        """任务是否已经开始（有段落 / p1 / p2 / 管线配置）。

        判据来自准备视图（``adapter.task_setup_view`` 的 ``started``）。没有准备
        视图时按"已开始"处理：旧的调用路径（测试、直接恢复）不该突然看到准备面。
        """
        if self._setup_view is None:
            return True
        return bool(self._setup_view.get("started"))

    def task_started(self) -> bool:
        return self._task_started()

    def set_setup(self, view: dict | None) -> None:
        """设置「译前准备」的数据（``adapter.task_setup_view``），并填进面板。

        数据与上次完全相同时跳过 ``setup_panel.load()``，避免后台轮询在用户
        正在编辑准备面板时把控件重置回已保存的值。
        """
        new_view = dict(view) if view else None
        if new_view == self._setup_view:  # 数据无变化，保留面板现状
            return
        self._setup_view = new_view
        if self._setup_view is not None:
            self.setup_panel.load(self._setup_view)
            self._sync_setup_min_width()

    #: 准备页的两栏（封面 + 表单）在更窄时右栏会被切掉：语言下拉、模式卡和说明文字
    #: 都靠省略显示，横向又没有滚动条可救。中文/俄语实测 820 是能完整放下的下限。
    SETUP_MIN_WIDTH = 820

    def _sync_setup_min_width(self) -> None:
        """准备页的滚动区不能比面板的自然宽度更窄。

        ``QScrollArea`` 几乎不报最小宽度，横向滚动条又是关掉的：窗口被拖窄时内容
        会被直接切掉（复审实测中文 438、俄语 556）。把下限钉在面板算出来的宽度上。
        """
        needed = max(self.setup_panel.minimumSizeHint().width(), self.SETUP_MIN_WIDTH)
        if needed > 0 and self.setup_scroll.minimumWidth() != needed:
            self.setup_scroll.setMinimumWidth(needed)
            # 面板在折叠分割区里，光设滚动区的最小宽度传不到窗口（实测窗口仍能缩到
            # 438）。工作台自己也要有这个下限。
            self.setMinimumWidth(max(needed + 16, self.minimumWidth()))

    def set_setup_choices(self, choices: dict) -> None:
        """填准备面板的目录（``adapter.setup_choices``）；进程内只需一次。"""
        self.setup_panel.set_choices(choices or {})

    def set_setup_projects(self, projects: list[dict]) -> None:
        """项目变化后只刷新准备面板的「归入项目」下拉框（保留当前选中）。"""
        self.setup_panel.set_projects(projects)

    def add_setup_project(self, project_id: str, name: str) -> None:
        """把新建的项目填进准备面板的选择器并选中（见 ``TaskSetupPanel.add_project``）。"""
        self.setup_panel.add_project(project_id, name)

    def _recognition_progress(self) -> tuple[int, int] | None:
        """扫描书正在后台识别、还没有段落提交时的 (已识别页, 总页)；否则 None。

        识别进度由运行时状态逐页更新（``stage_progress`` 单位为「页」）。
        """
        runtime = self._last_runtime or {}
        if str(runtime.get("status") or "") not in RUNNING_STATUSES | {"paused"}:
            return None
        progress = runtime.get("stage_progress") or {}
        if str(progress.get("unit") or "") != "页":
            return None
        total = int(progress.get("total") or 0)
        if total <= 0:
            return None
        return min(int(progress.get("completed") or 0), total), total

    def _sync_segment_placeholder(self) -> None:
        """决定正文区放什么：译前准备 / 段落网格 / 空状态说明。

        三态互斥：
        * 任务未开始 → 「译前准备」面板（这是任务开始前唯一的决策面）；
        * 已开始且有段落 → 网格 + 检查器；
        * 已开始但没有段落（筛选为空、全被排除）→ 一段说明。

        判据用 `_all_rows` 判任务是否在翻译；表格可见性另看 `_visible_rows`：
        筛选结果为空时表格应让位给空态，而不是在它下面留一块空白。
        """
        started = self._task_started()
        has_rows = bool(self._all_rows)
        visible_rows = self._visible_rows()
        show_setup = not started
        was_setup = getattr(self, "_showing_setup", show_setup)
        self._showing_setup = show_setup
        self.setup_page.setVisible(show_setup)
        self.toolbar_bar.setVisible(started and has_rows)
        self.translation_split.setVisible(started and has_rows and bool(visible_rows))
        self.no_segments_card.setVisible(started and (not has_rows or not visible_rows))
        if was_setup and started and has_rows:
            self._motion.reveal("translation-body", self.translation_split, kind="body")
        if not visible_rows:
            self.selection_title.setText("")
        if show_setup or (has_rows and visible_rows):
            return
        state = self._state or {}
        recognising = self._recognition_progress()
        if recognising and not (state.get("paras") or state.get("pairs")):
            done, total = recognising
            from folith.streaming_ingest import FIRST_WINDOW_PAGES
            self.no_segments_state.set_text(
                i18n.tr('正在识别第 {v0}/{v1} 页', v0=done, v1=total),
                i18n.tr('满 {v0} 页后开始翻译；已识别的页会保存，暂停或重开后不会重读。',
                        v0=min(FIRST_WINDOW_PAGES, total)))
            return
        if state.get("excluded_segments"):
            title = i18n.tr('所有段落都被排除了')
            hint = i18n.tr('被排除的段落不进入译文与交付。可以在「交付」页的已排除清单里恢复，'
                           '原文与当前译文都完整保留。')
        elif state.get("paras") or state.get("pairs"):
            title = i18n.tr('没有匹配的段落')
            hint = i18n.tr('清空搜索词或把状态筛选切回「全部」，就能看到剩下的段落。')
        else:
            title = i18n.tr('还没有可编辑的段落')
            hint = i18n.tr('这份文档目前没有切分出的段落。点上方「开始翻译」会导入并切分正文；'
                           '进度会自动保存，可以随时离开再回来。')
        self.no_segments_state.set_text(title, hint)

    def _render_segments(self) -> None:
        """Publish row identities and restore the editor by stable segment UID."""
        previous_row = (self._rows[self._active_position]
                        if self._current_index >= 0 and 0 <= self._active_position < len(self._rows)
                        else None)
        self._rows = self._visible_rows()
        self._pos_by_index = {row.index: pos for pos, row in enumerate(self._rows)}
        self._pos_by_uid = {row.segment_uid: pos for pos, row in enumerate(self._rows)}
        self._sync_segment_placeholder()
        old_count = self._segment_model.rowCount()
        # W-80: a screen reader entering the table used to hear only 「表格」.
        self.segment_list.setAccessibleName(
            i18n.tr("段落表格，共 {v0} 段", v0=len(self._rows)))
        self._syncing_segment_selection = True
        try:
            moved, changed = self._segment_model.replace_rows(
                self.job_id, self._rows, self._notes, self._pending_saved)
        finally:
            self._syncing_segment_selection = False
        if moved:
            self._measured_rows.clear()
            self._heights_pending.clear()
            previous = self._active_position
            self._active_position = self.row_delegate.active_row = -1
            self._selected_key = None
            if 0 <= previous < len(self._rows):
                self.segment_list.setRowHeight(
                    previous, self.segment_list.verticalHeader().defaultSectionSize())
            target = self._position_of_loaded_segment()
            if (target is None and previous_row is not None
                    and old_count == len(self._rows)
                    and previous_row.segment_uid == str(previous_row.index)):
                # Legacy snapshots use the index until the first mutation
                # assigns durable UIDs. Preserve the row if its source agrees.
                position = self._pos_by_index.get(previous_row.index)
                if position is not None and self._rows[position].source == previous_row.source:
                    target = position
            if self._rows:
                self._select_only(0 if target is None else target)
            else:
                self._place_inline_editor()
        elif self._rows and self._current_index < 0:
            target = max(0, min(self.segment_list.currentIndex().row(), len(self._rows) - 1))
            self._select_only(target)
        self._place_inline_editor()
        if moved or old_count != len(self._rows):
            self._schedule_row_heights()
        elif changed:
            self._schedule_row_heights(positions=changed)
        self._sync_drafts_banner()
        self._sync_word_count()
        self._refresh_term_focus()

    def refresh_appearance(self) -> None:
        """Refresh lazy roles and layout without reloading the inline editor."""
        self._segment_model.refresh_appearance()
        self.row_delegate.clear_reading_layouts()
        self._schedule_row_heights(reset=True)

    def _sync_word_count(self, count=None) -> None:
        """整份文档的字数与进度（按原文计）。状态没换就不重算。

        ``count`` 是增量路径算好的 ``DocumentCount``（A1）：给出时直接采用，
        不再对全部行做一次 ``document_count``。
        """
        if self._projections_loading:
            self._word_count = None
            self.word_bar.hide()
            return
        key = (self.job_id, self._domain_version("counts"), len(self._all_rows))
        if count is not None:
            self._word_count = count
            self._word_count_key = key
        elif key != self._word_count_key:
            self._word_count_key = key
            count = self._models.get("word_count")
            if count is None:
                open_deferral.defer_word_count(self)   # #454-1
                return
            self._word_count = count
        # CX-85 阻断 1：词数可缓存，但**阶段前缀每次都刷新**——运行态 tick 与
        # 整投影刷新都要把底栏阶段改到最新，不能被词数缓存短路掉。
        self._sync_stage_footer(self._word_count)
        self._sync_selection_count()

    def _sync_stage_footer(self, count=None) -> None:
        """底栏阶段前缀 + 词数：阶段与百分比来自运行期唯一投影（``_running_progress``）。

        CX-85 阻断 1：以前这段只在词数刷新时算，运行态 tick（``apply_runtime``）
        不碰底栏，于是卡片/步骤条切到「译后检查」时底栏还停在「翻译进行中」。
        现在 ``_render_runtime``（每次运行态刷新都会走）也调用本函数，且分母/阶段
        与卡片完全一致。
        """
        if count is None:
            count = self._word_count
        progress = self._running_progress()
        prefix = ""
        if progress["running"] and progress["percent"] is not None:
            prefix = i18n.tr('{v0} · {v1}%', v0=progress["title"],
                             v1=progress["percent"]) + " · "
        if not count or not getattr(count, "total", None) or not count.total.segments:
            # 没有词数：底栏仍把当前阶段说清楚（运行期有意义），否则收起。
            self.word_total_label.setText(prefix.rstrip(" ·"))
            self.word_bar.setVisible(bool(prefix))
            return
        self.word_bar.setVisible(True)
        self.word_total_label.setText(prefix + i18n.tr(
            '原文 {v0} 词 · 已译 {v1}% · 已检查 {v2}%',
            v0=f"{count.total.words:,}", v1=count.percent(count.translated),
            v2=count.percent(count.reviewed)))

    def _sync_selection_count(self) -> None:
        """当前段（或所选多段）的词数：原文 → 译文。"""
        from folith import word_count

        if not hasattr(self, "word_selection_label"):
            return
        indexes = set(self.selected_indexes())
        if len(indexes) <= 1 and self._current_index >= 0:
            indexes = {self._current_index}
        rows = [self._rows_by_index[index] for index in sorted(indexes)
                if index in self._rows_by_index]
        if not rows:
            self.word_selection_label.setText("")
            return
        data = word_count.selection_count(rows)
        head = (i18n.tr('所选 {v0} 段', v0=data["segments"]) if data["segments"] > 1
                else i18n.tr('第 {v0} 段', v0=rows[0].index + 1))
        self.word_selection_label.setText(i18n.tr(
            '{v0}：原文 {v1} 词 / {v2} 字符 → 译文 {v3} 词 / {v4} 字符',
            v0=head, v1=data["source_words"], v2=data["source_chars"],
            v3=data["target_words"], v4=data["target_chars"]))

    def _show_word_count(self) -> None:
        """字数浮窗：当前段 / 所选段在最上面，下面是整份文档的分项。"""
        from .dialogs import WordCountView

        self._sync_word_count()
        if self._word_count is None:
            return
        rows = [row for row in self._all_rows if row.index in set(self.selected_indexes())]
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["sm"])
        current = QLabel(self.word_selection_label.text())
        current.setWordWrap(True)
        layout.addWidget(current)
        layout.addWidget(WordCountView(self._word_count, rows), 1)
        popover = components.Popover(i18n.tr('字数统计'), content, self, size=QSize(560, 400))
        popover.closed.connect(popover.deleteLater)
        self._word_popover = popover
        popover.open_at(self.word_total_label)

    def _sync_drafts_banner(self) -> None:
        count = sum(1 for row in self._all_rows if row.has_draft)
        stale = sum(1 for row in self._all_rows if row.has_draft and row.stale_draft)
        text = i18n.tr('有 {v0} 段未保存的修改。', v0=count)
        if stale:
            text += i18n.tr('其中 {v0} 段基于旧译文，「全部保存」会跳过它们。', v0=stale)
        self.drafts_label.setText(text)
        self.drafts_banner.setVisible(count > 0)

    def _save_all_drafts(self) -> None:
        self.flush_draft()
        self.saveAllDraftsRequested.emit()

    def _discard_all_drafts(self) -> None:
        self.discardAllDraftsRequested.emit()

    def _running_progress(self) -> dict:
        """B-134 / CX-85：运行期进度的**唯一投影**——步骤条、进度卡、底栏共用。

        返回 ``{"running": bool, "stage": id, "title": str, "percent": int|None,
        "completed": int, "total": int, "unit": str}``。分母的选择只在这里做一次：
        有单位进度（学术写作的 ``progress_completed/total``）就用它；否则用
        ``stage_progress`` 的批次。阶段与百分比来自 ``stage.stage_headline``，
        所以三处永远不会各算一套。运行态每 tick 与整投影刷新都走它。
        """
        runtime = self._last_runtime or {}
        running = str(runtime.get("status") or "") in RUNNING_STATUSES
        stage_progress = runtime.get("stage_progress") or {}
        headline = stage_model.stage_headline(
            runtime=runtime, state=self._state or {}, stage_progress=stage_progress)
        unit_total = int(runtime.get("progress_total") or 0)
        unit_completed = int(runtime.get("progress_completed") or 0)
        stage_total = int(stage_progress.get("total") or 0)
        stage_completed = int(stage_progress.get("completed") or 0)
        # 分母单一来源：单位进度优先（与既有契约一致），否则批次。
        if unit_total:
            total, completed, unit = unit_total, unit_completed, \
                str(stage_progress.get("unit") or "")
        else:
            total, completed = stage_total, stage_completed
            unit = str(stage_progress.get("unit") or "")
        # 百分比从**选定的分母**算一次，卡片与底栏都用它（CX-85：两处分母必须一致）。
        percent = None
        if total:
            percent = int(round(100 * min(completed, total) / total))
        elif headline.get("stage") == "translate" and bool((self._state or {}).get("p2_done")):
            percent = 100
        return {"running": running, "stage": headline.get("stage"),
                "title": str(headline.get("label_key") or ""),
                "percent": percent,
                "completed": completed, "total": total, "unit": unit}

    def _render_runtime(self) -> None:
        runtime = self._last_runtime or {}
        raw_status = str(runtime.get("status") or "")
        headline = str(runtime.get("headline_status") or "")
        label = str(runtime.get("headline") or "")
        detail = str(runtime.get("detail") or "")
        started = self._task_started()
        running = raw_status in RUNNING_STATUSES
        troubled = raw_status in ("failed", "stalled", "interrupted")
        # 运行异常时让运行时说明整行转红。旧代码是把一个**从未填过文字**的空标签
        # 换 objectName 变色（`phase_label`），用户看不到任何东西；现在颜色落在
        # 真正有文字的那一行上。属性名用 `error` 而不是 `tone`（tone 是 chip 的
        # 全局选择器，见 style.py 的说明）。
        self.status_label.setProperty("error", "true" if troubled else "false")
        style_module.repolish(self.status_label)

        # 运行说明不复述标题本身（"翻译中"之后再写"翻译中"）：只有运行区带来的
        # 信息**超出**标题时才显示（按原文比较，显示时再翻译——两边都翻译后比较会
        # 因为词表不同而漏判）。头部原来的状态芯片已经去掉，步骤条说任务状态。
        note = detail or label or ""
        if note == headline:
            note = ""
        note = i18n.tr_dynamic(note)

        if self._render_operation():
            return

        # 任务还没开始：运行说明、进度与运行控制整组收掉。"未完成 · 当前
        # 进度已保存"对一个还没开始的任务是错的；「开始翻译」由准备面板承担，
        # 两个"开始翻译"并存会让用户不确定哪个才带上刚选的策略（面板里那个会
        # 先把选择写回任务再启动）。
        # 每秒都会走到这里：可见性只在算出最终值之后设一次。先显示再隐藏会让顶栏
        # 每秒重排两次、整窗重绘（后台的 Folith 在台前调度里一直闪）。
        if not started:
            self.run_status.track.setVisible(False)
            self.run_status.percent.setVisible(False)
            notice = self._live_task_notice()
            self.run_status.setVisible(bool(notice))
            if notice:
                self.run_status.set_state(tone="idle", line=notice[1],
                                          line_tone="failed" if notice[2] else None)
            for button in (self.start_button, self.pause_button):
                button.setVisible(False)
            # #763: 取消 / 重试已经不在顶栏按钮行，而是「更多」菜单项。
            self.cancel_action.setVisible(False)
            self.retry_action.setVisible(False)
            self._sync_header_actions()
            return

        # B-134 / CX-85：进度条、标题、百分比、底栏都从**同一个投影**取值
        # （``_running_progress`` + ``stage.stage_headline``），三处不会再各算一套。
        self.progress.set_stage((self.job_id, (runtime.get("runtime") or {}).get("stage")))
        progress = self._running_progress()
        stage_title = progress["title"]
        completed, total, unit = progress["completed"], progress["total"], progress["unit"]
        if total:
            self.progress.setRange(0, total)
            self.progress.setValue(min(completed, total))
        elif running:
            # 这一步没有可数的进度（读取原文、识别画像、抽取术语、等模型回应）：
            # 用来回走动的忙碌条，而不是一根停在 0 的空条——后者看起来像卡死了。
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
        tone, line = run_status_view(runtime, note=note, running=running,
                                     completed=completed, total=total,
                                     unit=unit,
                                     job_id=str(getattr(self, "job_id", "") or ""),
                                     stage_title=stage_title)
        run_finished = tone == "done"
        if run_finished:
            # 工作台顶栏用实时校验与实时阻断数；任务卡只读摘要 attention 类别数。
            task_copy = status_voice.workbench_status_copy(
                self._state, self._delivery_preview,
                str(getattr(self, "job_id", "") or ""),
                blocking=self.blocking_count())
            tone, line = status_voice.finished_run_line(task_copy, tone, line)
        # 跑完了就不要进度条：没有阶段进度时它停在 0，和下面的"已完成"自相矛盾；
        # 有进度时它是一根满条，也只是把"已完成"再说一遍。文字行仍可点开运行记录。
        self.run_status.track.setVisible(tone != "done" and not run_finished)
        self.run_status.percent.setVisible(tone != "done" and not run_finished)
        # 运行头显示这条任务实际在用的连接（服务商 · 模型，以及哪些角色在用它），
        # 而不是设置里"现在选的是什么"：切换连接后用户能立刻看出是不是已经生效。
        connection = runtime.get("active_connection") or {}
        conn_label = str(connection.get("label") or "")
        if conn_label and (running or raw_status in ("paused", "pausing", "stalled")):
            extra = conn_label
            roles = [str(role) for role in (connection.get("roles") or []) if str(role)]
            if roles:
                extra += "（" + "、".join(i18n.tr(role) for role in roles) + "）"
            reviewer_label = str(connection.get("reviewer_label") or "")
            if reviewer_label and reviewer_label != conn_label:
                extra += "；" + i18n.tr('审校') + " " + reviewer_label
            line = line + " · " + i18n.tr('连接') + " " + extra
        # B-134 / CX-85 / CX-89：顶栏卡片放不下完整事件句。
        # * waiting / stalled：**可见行和可访问描述保留简短原因**（「正在等待模型
        #   响应 · 12 秒」「已有 5 分钟没有进展…」）——这正是用户要知道的告警，
        #   不能被阶段名覆盖；完整上下文放 tooltip。
        # * 普通 running / retrying：阶段标题足够，画标题（不与百分比冗余），完整
        #   进展（如「正在检查第 111 批译文」）放 tooltip，避免状态词被截断。
        if tone in ("waiting", "stalled"):
            self.run_status.set_state(tone=tone, line=line)
            self.run_status.line.setToolTip(line)
            self.run_status.setToolTip(line)
        elif running and stage_title:
            line_full = line
            self.run_status.set_state(tone=tone, line=stage_title)
            if line_full and line_full != stage_title:
                self.run_status.line.setToolTip(line_full)
            self.run_status.setToolTip(line_full or stage_title)
        else:
            self.run_status.set_state(tone=tone, line=line)
        # 任务开始后运行状态一直在：跑完了只剩「已完成 · N 分钟」一行（没有进度条），
        # 它也是运行记录唯一的入口（「更多」菜单撤掉了）。
        notice = self._live_task_notice(runtime)
        self.run_status.setVisible(True)

        # 按钮可见性一律跟随核心的运行视图契约，不再自己猜标签：
        # * `available_actions` 是核心给出的可执行动作（resume/retry/cancel/…）；
        # * 暂停是管线能力（pause_requested），只在真正运行时出现；
        # * 停滞任务核心也提供 cancel，因此取消按钮必须跟着动作走——否则用户
        #   在"暂无运行信号"时反而看不到取消入口。
        actions = set(runtime.get("available_actions") or [])
        self.start_button.setVisible("resume" in actions and not self._state.get("xliff"))
        self.start_button.setText(start_button_label(self._state))
        # 暂停只在"管线确实在跑"时出现，但不能只认 `running`：每次请求模型时状态会
        # 在 running ⇄ waiting_external 之间来回切换，按钮于是一闪一闪、时有时无。
        # 等待模型响应时请求暂停同样有效（当前请求结束后暂停）。已请求暂停时按钮
        # 留在原位、变成不可点的"正在暂停…"，而不是突然消失。
        pausing = raw_status == "pausing"
        self.pause_button.setVisible(raw_status in PAUSABLE_STATUSES or pausing)
        self.pause_button.setEnabled(not pausing)
        self.pause_button.setText(i18n.tr('正在暂停…') if pausing else i18n.tr('暂停'))
        self.cancel_action.setVisible(running or "cancel" in actions)
        self.cancel_action.setEnabled(running or "cancel" in actions)
        retry_visible = "retry" in actions and not self._state.get("xliff")
        self.retry_action.setVisible(retry_visible)
        self.retry_action.setEnabled(retry_visible)
        if notice:
            self.run_status.set_state(tone=tone, line=notice[1],
                                      line_tone="failed" if notice[2] else None)
        self._sync_header_actions()

    # ---- 一次性操作（审校、交付、导出…）显示在顶栏状态组里 ----
    def begin_operation(self, job_id: str, message: str, progress_text=None, *, quiet: bool = False) -> None:
        """``progress_text(done, total)`` 给出有进度时的那一行（没有就一直显示 ``message``）。"""
        self._operations[job_id] = {"message": message, "done": 0, "total": 0,
                                    "progress_text": progress_text, "quiet": quiet}
        if job_id == self.job_id:
            self._render_runtime()

    def set_operation_progress(self, job_id: str, done: int, total: int) -> None:
        operation = self._operations.get(job_id)
        if operation is None:
            return
        operation["done"], operation["total"] = int(done), int(total)
        if job_id == self.job_id:
            self._render_runtime()

    def end_operation(self, job_id: str) -> None:
        if self._operations.pop(job_id, None) is not None and job_id == self.job_id:
            self._render_runtime()

    def operation_active(self, job_id: str) -> bool:
        return job_id in self._operations

    def _render_operation(self) -> bool:
        """当前任务有一次性操作在进行：状态组只说它，运行控制让开。"""
        operation = self._operations.get(self.job_id)
        if operation is None:
            return False
        done, total = operation["done"], operation["total"]
        if total:
            self.progress.setRange(0, total)
            self.progress.setValue(min(done, total))
            text = operation["progress_text"]
            line = text(done, total) if text is not None else operation["message"]
        else:
            self.progress.setRange(0, 0)      # 没有可数的进度：忙碌条
            line = operation["message"]
        self.run_status.track.setVisible(True)
        self.run_status.percent.setVisible(True)
        self.run_status.setVisible(True)
        self.run_status.set_state(tone="running", line=line, quiet=bool(operation.get("quiet", False)))
        # 操作占着任务的执行锁：开始、暂停、取消、重试此刻都不可用。
        for button in (self.start_button, self.pause_button):
            button.setVisible(False)
        self.cancel_action.setVisible(False)
        self.retry_action.setVisible(False)
        self._sync_header_actions()
        return True

    def _live_task_notice(self, runtime: dict | None = None):
        """还在有效期内、属于当前任务、且运行状态没变过的那条操作结果；否则清掉。"""
        notice = getattr(self, "_task_notice", None)
        if not notice:
            return None
        job_id, _message, error, fingerprint, at = notice
        expired = time.monotonic() - at > self.TASK_NOTICE_SECONDS[bool(error)]
        moved = runtime is not None and fingerprint != (
            runtime.get("status"), runtime.get("detail"), runtime.get("current_operation"))
        if job_id != self.job_id or expired or moved:
            self._task_notice = None
            return None
        return notice

    def _sync_header_actions(self) -> None:
        """运行控制整组收掉：没有可执行动作时不留一条空槽位。

        #763：「取消任务 / 重试当前步骤」只在「更多」菜单里出现；菜单本身也只在
        至少有一项可用时出现，顶栏不会留一个空按钮。
        """
        controls = (self.start_button, self.pause_button, self.stage_action_button)
        self.header_actions_bar.setVisible(
            any(not button.isHidden() for button in controls))
        more_actions = (self.cancel_action, self.retry_action)
        self.header_more_button.setVisible(
            any(action.isVisible() for action in more_actions))

    def _render_delivery(self, *, force: bool = False) -> None:
        """刷新交付面板：有节流，但**绝不显示上一个任务的内容**。

        节流键必须包含任务标识：两个任务都是"已冻结交付 v1"时，只看"快照数 + 交付
        状态"会认为"没变化"，于是在切换任务后的 1 秒地板内继续显示**上一个任务**的
        资产清单（真实缺陷：A 声明了 PDF、B 没声明，切换后面板仍列着 `translation.pdf`）。
        """
        now = time.monotonic()
        prepared = getattr(self, "_prepared_delivery", None)
        self._prepared_delivery = None
        # 键只放"面板上看得见的内容"，不要放 `_domain_version("delivery")`：
        # `_replace_state()` 收到新的 state 对象时会给**全部 12 个域**各 +1，
        # 而完成后每一次编辑落盘都是一个新对象。域版本挂进这个键，`unchanged`
        # 就永远是 False，下面两道时间闸门（5 s 与 1 s 地板）同时失效，整个
        # 全文档交付校验退化成"每次编辑一次"（P0-5x：20 次驱动校验 20 次 vs
        # main 的 5 次；刷新均值 391.6 ms vs 288.2 ms）。后台
        # `_DeliveryPreviewCache` + `_maybe_slow_projection` 已经按自己的 5 s
        # 地板重算并回传 `models["delivery"]`，GUI 线程这次同步重算只是重复。
        key = (self.job_id, len(self._snapshots),
               str(self._state.get("delivery_status") or ""))
        unchanged = self._delivery_rendered and key == self._delivery_key
        same_job = bool(self._delivery_rendered and self._delivery_key
                        and self._delivery_key[0] == self.job_id)
        # A fresh preview from the worker thread is painted as it arrives: the
        # worker's own cadence (see ``_DeliveryPreviewCache``) is the throttle.
        fresh = self._models.get("delivery")
        if fresh is not None:
            prepared = (self._state, fresh)
        else:
            # Validating every pair is the expensive part (~0.2 s on a book): while
            # the state object is the one already validated only a slow safety
            # re-check (files changed outside the state) is worth the GUI thread.
            same_state = self._delivery_state is self._state
            interval = DELIVERY_IDLE_REFRESH_SECONDS if same_state else DELIVERY_REFRESH_SECONDS
            if unchanged and not force and (now - self._delivery_preview_at) < interval:
                return
            if unchanged and (now - self._delivery_preview_at) < DELIVERY_FORCE_FLOOR_SECONDS:
                return
        if (fresh is None and prepared is None
                and self._delivery_owned_by_background):
            # The worker owns the delivery preview and had nothing new for this
            # poll: keep showing the last one (never another task's).
            if not same_job:
                preview = {}
            else:
                if not force and (now - self._delivery_preview_at) < DELIVERY_REFRESH_SECONDS:
                    return
                if (now - self._delivery_preview_at) < DELIVERY_FORCE_FLOOR_SECONDS:
                    return
                preview = self._delivery_preview or {}
        else:
            preview = (prepared[1] if prepared is not None and prepared[0] is self._state
                       else adapter.delivery_preview(self.job_id, self.config, state=self._state)
                       if self.job_id else {})
        self._delivery_preview = preview
        self._delivery_rendered = True
        self._delivery_preview_at = now
        self._delivery_key = key
        self._delivery_state = self._state
        status = i18n.tr_dynamic(preview.get("status_label")) or "—"
        issues = preview.get("issues") or []
        detail = (i18n.tr("；还需处理：{v0}",
                          v0=_elide("；".join(i18n.tr_dynamic(str(i)) for i in issues), 200))
                  if issues
                  else i18n.tr("；交付文件按任务声明生成，冻结后不可修改。"))
        missing = [index for index, pair in enumerate(self._state.get("pairs") or [])
                   if not pair.get("excluded") and not str(pair.get("target") or "").strip()]
        if missing:
            numbers = "、".join(str(index + 1) for index in missing[:20])
            detail += i18n.tr("\n有 {v0} 段尚无译文：第 {v1}{v2} 段。", v0=len(missing), v1=numbers,
                              v2=i18n.tr(' 等') if len(missing) > 20 else "")
        if (preview.get("snapshot") or {}).get("current"):
            delivery_tone = "done"
        elif issues or missing:
            delivery_tone = "attention"
        elif preview.get("can_deliver"):
            delivery_tone = "active"
        else:
            delivery_tone = "idle"
        # F2/F3：阻断项只数一次（与页头、审校步骤条同一个数），门禁页的主位给「去处理」。
        blocking = self.blocking_items()
        snapshot = preview.get("snapshot") or {}
        already_frozen = bool(snapshot.get("current"))
        show_fix = bool(blocking) and not already_frozen
        fix_label = (i18n.tr('去处理 {v0} 个必须处理的问题', v0=len(blocking))
                     if blocking else i18n.tr('去处理必须处理的问题'))
        if snapshot.get("current"):
            deliver_label = i18n.tr(
                '已冻结交付 v{v0}',
                v0=(snapshot.get("latest") or {}).get("snapshot_version"))
        elif preview.get("can_deliver"):
            deliver_label = i18n.tr('冻结交付（生成 v{v0}）', v0=len(self._snapshots) + 1)
        else:
            deliver_label = i18n.tr('审校完成后冻结交付')
        # 有没有冻结版本：`current` 为假时也要看 `latest` 与已载入的快照——刷新被节流、
        # 或工作版本后来偏离时，成品仍然存在，不能因此把封面收起来（审查阻断项 4）。
        latest = (snapshot.get("latest")
                  or (self._snapshots[-1] if self._snapshots else None))
        frozen = bool(snapshot.get("current") or latest)
        version = (latest or {}).get("snapshot_version")
        model = delivery_panel.build_model(
            latest, resolve=self._snapshot_asset_resolver(version),
            source_name=str(self._state.get("filename") or ""),
            integrity=bool(snapshot.get("integrity", True)))
        panel = self.delivery
        panel.set_model(model)
        diverged = bool(snapshot.get("diverged")) or (
            frozen and bool(self._state.get("p2_done"))
            and not snapshot.get("current"))
        panel.set_gate(
            frozen=frozen, diverged=diverged,
            status=status, tone=delivery_tone,
            detail=detail.strip().lstrip("；;؛、 ").strip(),
            deliver_label=deliver_label,
            can_deliver=bool(preview.get("can_deliver")),
            show_fix=show_fix, fix_label=fix_label,
            show_risk=bool(preview.get("can_accept_risk")) or show_fix,
            note_enabled=bool(preview.get("can_deliver")
                              or preview.get("can_accept_risk")),
            show_gate=(not frozen) or diverged)
        self.export_button.setEnabled(bool(self._state.get("p2_done")))
        self.save_snapshot_button.setEnabled(latest is not None)
        if frozen:
            filename = str(self._state.get("filename") or "")
            # 键必须带任务标识：两个任务同名文件（都叫 report.docx）时，
            # 只看文件名会让 B 继续显示 A 的第一页封面。
            cover_key = (self.job_id, filename)
            if getattr(self, "_delivery_cover_name", None) != cover_key:
                self._delivery_cover_name = cover_key
                self.delivery_cover.set_document(
                    filename, len(self._state.get("pairs") or []))
                self._request_delivery_cover(filename)
        # 补生成只在"交付已是当前版本"或"现在就能冻结"时出现：其余时候点了也会被
        # 门禁拒绝，不如不给这个入口。
        offer = bool(snapshot.get("current") or preview.get("can_deliver"))
        panel.set_supplements(self.job_id,
                              adapter.delivery_supplement_view(self.job_id, self._state)
                              if offer and self.job_id else None)

    def _snapshot_asset_resolver(self, version):
        """快照资产名 -> 磁盘路径（找不到版本时不猜路径，让行显式报"文件缺失"）。"""
        if not self.job_id or not version:
            return None

        def resolve(name: str):
            return adapter.core.delivery_snapshot_asset_path(
                self.job_id, version, name)

        return resolve

    def _request_delivery_cover(self, filename: str) -> None:
        """交付页的成品封面：用文档真实的第一页（与首页卡片同一个预览缓存）。"""
        from . import thumbnails

        loader = thumbnails.loader()
        if not getattr(self, "_delivery_preview_connected", False):
            loader.ready.connect(self._delivery_cover_ready)
            self._delivery_preview_connected = True
        image = loader.request(self.job_id, adapter.source_path(self.job_id), filename)
        if image is not None and not image.isNull():
            self.delivery_cover.set_image(image)

    def _delivery_cover_ready(self, job_id: str) -> None:
        if job_id != self.job_id or not self.delivery.model().frozen:
            return
        filename = str(self._state.get("filename") or "")
        self._request_delivery_cover(filename)

    def _go_fix_blocking(self) -> None:
        """F3：从门禁页一步跳到第一处必须处理的段落（并留在审校/翻译页上处理）。"""
        items = self.blocking_items()
        if not items:
            return
        index = items[0].get("segment_index")
        if isinstance(index, int) and index >= 0:
            self._locate_segment(index)

    def _fill_delivery_assets(self, latest: dict | None, *, snapshot: dict | None = None) -> None:
        """把一份 manifest 交给交付工作区（旧调用点与用例继续走这里）。

        清单本身的分组/统计/缺失标记都在 :mod:`delivery_panel` 里，这里只负责把
        "快照资产名 -> 磁盘路径"的解析注入进去；任务未加载时不给解析器，行上就不会
        凭空报"缺失"。
        """
        latest = latest or {}
        version = latest.get("snapshot_version")
        model = delivery_panel.build_model(
            latest, resolve=self._snapshot_asset_resolver(version),
            source_name=str(self._state.get("filename") or ""),
            integrity=bool((snapshot or {}).get("integrity", True)))
        self.delivery.set_model(model)

    def _render_excluded(self) -> None:
        records = adapter.excluded_segments(self.job_id, self._state) \
            if self.job_id else []
        self._excluded_by_index = {index: items[0] for index, items in
                                   self._index_segment_records(records).items()}
        # 内容没变就**不动列表**：后台每 1 秒刷新一次，clear()+重建会让
        # ① 用户在这一栏里的选择被清掉（"恢复本段"随即失效），
        # ② 可访问性树的子元素每秒换一批身份——macOS 27 上外部 AX 扫描遍历时
        #    正是这类churn 把 Qt Cocoa 桥的失效窗口拉长（见 R61 记录）。
        signature = tuple(
            (record.get("excluded_id"), record.get("segment_index"),
             record.get("source"), record.get("target"), record.get("reason"),
             bool(record.get("restorable", True))) for record in records)
        unchanged = (signature == self._excluded_signature
                     and self.excluded_list.count() == len(records))
        self._excluded_signature = signature
        if not unchanged:
            self._rebuild_excluded(records)
        self.excluded_title.setText(i18n.tr('已排除段落（{v0}）', v0=len(records)))
        self.restore_excluded_button.setEnabled(
            any(record.get("restorable", True) for record in records))
        # 空清单不留一块空白列表：换成一句"没有被排除的段落"。只在状态变化时
        # 切换可见性，避免每次轮询都动一遍可见性与控件树。
        has_records = bool(records)
        if has_records != getattr(self, "_excluded_has_records", None):
            self._excluded_has_records = has_records
            self.excluded_list.setVisible(has_records)
            self.excluded_hint.setVisible(has_records)
            self.restore_excluded_button.setVisible(has_records)
            self.excluded_empty.setVisible(not has_records)
            # F11：0 条时整张卡片都不占地方（原先一个空状态占满一张卡）。
            card = getattr(self, "excluded_card", None)
            if card is not None:
                card.setVisible(has_records)

    def _rebuild_excluded(self, records: list[dict]) -> None:
        self.excluded_list.clear()
        for record in records:
            item = QListWidgetItem(i18n.tr(
                "第 {v0} 段 · {v1}{v2}",
                v0=(record.get("segment_index") or 0) + 1,
                v1=_elide(record.get("source"), 60),
                v2=(f" · {record['reason']}" if record.get("reason") else "")))
            item.setData(Qt.ItemDataRole.UserRole, record.get("excluded_id"))
            item.setToolTip(i18n.tr(
                "原文：{v0}\n排除时的译文：{v1}",
                v0=record.get("source") or "", v1=record.get("target") or ""))
            self.excluded_list.addItem(item)
        self.excluded_title.setText(i18n.tr('已排除段落（{v0}）', v0=len(records)))
        self.restore_excluded_button.setEnabled(
            any(record.get("restorable", True) for record in records))

    def _sync_exclude_action(self, *, enabled: bool, excluded: bool = False) -> None:
        """「更多」菜单里「排除/恢复本段」的启用态与文案（F12）。

        每次刷新都会调用（选中段变化、轮询），所以只在状态真的变化时才动 QAction：
        反复 setIcon 会在长会话里制造大量无谓的 QIcon 重建。
        """
        action = getattr(self, "exclude_action", None)
        if action is None:
            self.exclude_button.setEnabled(enabled)
            return
        state = (bool(enabled), bool(excluded))
        if getattr(self, "_exclude_action_state", None) == state:
            return
        self._exclude_action_state = state
        self.exclude_button.setEnabled(enabled)
        action.setEnabled(enabled)
        action.setText(i18n.tr('恢复本段…') if excluded else i18n.tr('排除本段…'))
        cache = getattr(self, "_exclude_action_icons", None)
        if cache is None:
            cache = {"exclude": icons.icon("eye-off", 16, "danger"),
                     "restore": icons.icon("refresh", 16, "text-secondary")}
            self._exclude_action_icons = cache
        action.setIcon(cache["restore" if excluded else "exclude"])

    def _sync_structure_menu(self, row) -> None:
        """结构菜单：哪些操作此刻可用，由这一段和最近一次操作决定。"""
        pairs = self._state.get("pairs") or []
        has_pair = 0 <= row.index < len(pairs)
        editable = has_pair and not row.excluded and not adapter.segment_is_readonly(self._state, row.index)
        empty = editable and not str(pairs[row.index].get("source") or "").strip() \
            and not str(pairs[row.index].get("target") or "").strip()
        has_next = has_pair and row.index + 1 < len(pairs)
        self._structure_actions["source_edit"].setEnabled(editable)
        self._structure_actions["split"].setEnabled(editable)
        self._structure_actions["merge"].setEnabled(
            editable and has_next and not adapter.segment_is_readonly(self._state, row.index + 1))
        self._structure_actions["insert"].setEnabled(has_pair)
        self._structure_actions["delete"].setEnabled(bool(empty))
        undo = adapter.structure_undo_info(self._state)
        self.undo_structure_action.setEnabled(bool(undo.get("available")))
        self.undo_structure_action.setText(
            i18n.tr('撤销上一次结构操作：{v0}', v0=i18n.tr_dynamic(str(undo.get("label") or "")))
            if undo.get("available") else i18n.tr('撤销上一次结构操作'))
        self.structure_button.setEnabled(has_pair or bool(undo.get("available")))

    def _restore_excluded(self) -> None:
        item = self.excluded_list.currentItem()
        if item is None:
            return
        self.includeRequested.emit(str(item.data(Qt.ItemDataRole.UserRole)))

    def _render_segment_detail(self) -> None:
        row = self._rows_by_index.get(self._current_index)
        if row is None or not self._rows:
            self.segment_status.set_status(i18n.tr('尚未选择段落'), "idle")
            self.attention_list.set_items([], [])
            self.attention_label.setVisible(False)
            self.attention_list.setVisible(False)
            self.term_list.set_terms([])
            self.tm_box.reset()
            self._tm_request_key = None
            self.candidate_box.reset()
            self.context_view.set_context({})
            self.submit_button.setEnabled(False)
            self.review_button.setEnabled(False)
            self.analyze_button.setEnabled(False)
            for label in (self.fact_state, self.fact_review, self.fact_source,
                          self.fact_terms, self.fact_excluded):
                label.setText("—")
            self.retranslate_button.setEnabled(False)
            self._sync_exclude_action(enabled=True)
            self.discard_draft_button.setVisible(False)
            self.restore_button.setVisible(False)
            self._activate_position(-1)
            self._sync_operation_panel()
            for action in self._structure_actions.values():
                action.setEnabled(False)
            undo = adapter.structure_undo_info(self._state)
            self.undo_structure_action.setEnabled(bool(undo.get("available")))
            self.structure_button.setEnabled(bool(undo.get("available")))
            return
        position = self._pos_by_index.get(row.index, -1)
        readonly = adapter.segment_is_readonly(self._state, row.index)
        segment_lock_ui.sync_action(self, row)
        editable = not row.excluded and not readonly
        self.target_edit.setReadOnly(readonly)
        self.submit_button.setEnabled(editable)
        self.copy_source_button.setEnabled(editable)
        self.review_button.setEnabled(not row.excluded)
        self.retranslate_button.setEnabled(editable)
        self.assist_retranslate.setEnabled(editable)
        self._sync_exclude_action(enabled=editable, excluded=bool(row.excluded))
        self._sync_structure_menu(row)
        self.pdf_panel.set_segment(row.index)
        self.source_panel.set_segment(row.index)
        if self.source_open():
            self._pdf_follow.start()  # follow the selection (debounced for key repeat)
        self.restore_button.setVisible(bool(row.human_edited) and not row.excluded)
        self._sync_inline_footer()
        self._sync_operation_panel()
        # 段号已经在操作栏标题里（"第 N 段"），这一行只说位置与状态。
        parts = [f"{position + 1}/{len(self._rows)}" if position >= 0 else "—",
                 row.status]
        if readonly:
            parts.append(i18n.tr("已锁定（只读）"))
        if row.human_edited and row.status != i18n.tr("人工修改"):
            parts.append(i18n.tr("人工修改"))
        if row.has_draft:
            parts.append(i18n.tr("⚠ 草稿基于旧译文，提交会覆盖较新的文本")
                         if row.stale_draft else i18n.tr("有未提交草稿"))
        self.segment_status.set_status(" · ".join(parts), _segment_status_tone(row))
        self.fact_state.setText(row.status)
        self.fact_review.setText(i18n.tr("已审校") if row.reviewed else i18n.tr("未审校"))
        pairs_now = self._state.get("pairs") or []
        pair_now = pairs_now[row.index] if 0 <= row.index < len(pairs_now) else {}
        from_tm = bool(pair_now.get("from_tm"))
        # #107：同一句原文在记忆里有、但前后文不同时，译文只是建议，不能
        # 说成"已匹配并复用"。界面必须把"为什么没复用"说出来。
        source_label, source_note = translation_source_label(
            pair_now, human_edited=row.human_edited)
        self.fact_source.setText(source_label)
        if source_note:
            self.segment_status.setText(self.segment_status.text() + " · " + source_note)
        elif from_tm and not row.human_edited:
            self.segment_status.setText(self.segment_status.text() + " · "
                                        + i18n.tr('来自翻译记忆'))
        record = self._excluded_by_index.get(row.index) or {}
        reason = str(record.get("reason") or "")
        self.fact_excluded.setText(i18n.tr("已排除") if row.excluded else i18n.tr("未排除"))
        if reason:
            self.fact_excluded.setText(i18n.tr('已排除（{v0}）', v0=reason))
        # `core.translation_terms_for_pair` 的契约是 [(source, target, kind), …]，
        # 不是字典列表：按字典取键会直接抛 AttributeError（真实运行中已出现过）。
        terms = (adapter.core.translation_terms_for_pair(self._state, pair_now)
                 if pair_now.get("glossary_entry_ids") else [])
        labels = []
        for item in terms[:6]:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                labels.append(f"{item[0]} → {item[1]}")
            elif isinstance(item, dict):
                labels.append(str(item.get("target") or item.get("source") or ""))
            else:
                labels.append(str(item))
        self.fact_terms.setText("、".join(label for label in labels if label) or "—")
        all_findings = self._findings_by_segment.get(row.index, [])
        open_count = sum(1 for item in all_findings if not item.get("resolved"))
        resolved_count = len(all_findings) - open_count
        # 可处置的检查项用审校队列里的同一份（带 finding_id / 建议译文 / 能否决定），
        # 这样「保留译文」「采用建议」与审校页走同一条路径。
        queue = self._review_items_by_segment.get(row.index, [])
        decisions = adapter.segment_decisions(
            self._state, row.index, findings=all_findings,
            source_quality_blocked=bool(self._source_flags_by_segment.get(row.index)))
        self.attention_list.set_items(queue, decisions, resolved_count)
        # 「需要注意」只在真的有项时出现：标题下写"没有需要注意的地方"是自相矛盾。
        attention = len(queue) + len(decisions)
        self.attention_label.setText(i18n.tr('需要注意 · {v0}', v0=attention) if attention
                                     else i18n.tr('需要注意'))
        self.attention_label.setVisible(bool(attention))
        self.attention_list.setVisible(bool(attention))
        can_analyze = bool(str(row.target or "").strip()) and not row.excluded
        analyzing = self._analyzing_index == row.index
        self.analyze_button.setEnabled(can_analyze and not analyzing)
        self.analyze_button.setText(i18n.tr('点评中…') if analyzing else i18n.tr('点评'))
        terms = adapter.segment_terms(self._state, row.index, glossary=self._segment_glossary)
        self.terms_panel.set_current_source(row.source)
        self.term_list.set_terms(terms, self._document_term_counts(terms),
                                  editable=self._task_started())
        self.term_list.set_active(self._term_focus.focus.source if self._term_focus else "")
        self.term_heading.setText(i18n.tr('术语 · {v0}', v0=len(terms)) if terms
                                  else i18n.tr('术语'))
        self.context_view.set_context(adapter.segment_context(self._state, row.index))
        self._sync_context_visibility()
        self._decorate_current_row()
        self._refresh_candidates(row.index)
        self._refresh_tm_candidates(row.index)
        if self._assist_index != row.index:
            self._assist_index = row.index
            self.note_box.set_note(self._notes.get(row.segment_uid))
            self._clear_highlights()
            self.ask_box.reset()

    # ================= 选择 / 编辑器 =================
    def _position_of_loaded_segment(self) -> int | None:
        return self._pos_by_uid.get(self._loaded_uid) if self._loaded_uid else None

    def _row_reclicked(self, position: int) -> None:
        """点在同一行上也要重新定位（#83）：选中没变，Qt 不会发 currentCellChanged。

        ``_pdf_follow`` 是 150ms 的单次定时器，重复 ``start()`` 只是把它推后，所以
        新行选择时这里和 ``_render_segment_detail`` 各 start 一次也不会定位两次。
        """
        if position < 0 or position >= len(self._rows):
            return
        if self.source_open():
            self._pdf_follow.start()

    def _row_selected(self, position: int, *, force: bool = False) -> None:
        if 0 <= position < len(self._rows):
            row = self._rows[position]
            key = (self.job_id, row.segment_uid or row.index, self._selection_version, position)
            if key == self._selected_key and not force:
                return
            self._selected_key = key
        else:
            self._selected_key = None
        # Restore the target's visible position after the previous editor row
        # regains its natural height AND the new editor loads its actual text.
        # Natural rows already show all text (P3b); animating their text layout
        # would add motion without helping the user locate the selection.
        table = self.segment_list
        anchor = table.visualRect(table.model().index(position, 1)).top() \
            if 0 <= position < table.model().rowCount() else -1
        try:
            self._load_selected_row(position)
        finally:
            if 0 <= anchor < table.viewport().height():
                after = table.visualRect(table.model().index(position, 1)).top()
                bar = table.verticalScrollBar()
                bar.setValue(bar.value() + after - anchor)
                self._place_inline_editor()
        self._sync_outline_highlight()

    def _load_selected_row(self, position: int) -> None:
        QTimer.singleShot(0, self, self._sync_term_focus_label)
        if position < 0 or position >= len(self._rows):
            self._activate_position(-1)
            return
        row = self._rows[position]
        self._activate_position(-1 if row.excluded else position)
        if row.segment_uid == self._loaded_uid:
            # Same segment: the editor owns the text.  Refreshing the grid or the
            # facts must not reload it (that would clear the cursor, the undo
            # history and any uncommitted edit).
            self._current_index = row.index
            self._render_segment_detail()
            return
        if row.excluded:
            self._current_index = row.index
            self.segment_status.set_status(i18n.tr('该段落已被排除，不参与翻译与交付。'), "idle")
            return
        if self._dirty and self._loaded_uid:
            self.flush_draft()
        self._current_index = row.index
        text = (row.draft_text if row.has_draft and not
                adapter.segment_is_readonly(self._state, row.index) else row.target)
        self._set_editor_text(row.source, text,
                              language=self._state.get("target_lang"))
        self._loaded_uid = row.segment_uid
        self._render_segment_detail()

    def _set_editor_text(self, source: str, target: str,
                         language: str | None = None) -> None:
        from folith.textual import text_direction

        self._loading = True
        try:
            if self.target_edit.toPlainText() != (target or ""):
                self.target_edit.setPlainText(target or "")
            segment_editor.set_text_direction(
                self.target_edit, Qt.LayoutDirection.RightToLeft
                if text_direction(target or "", language) == "rtl"
                else Qt.LayoutDirection.LeftToRight)
            self.target_edit.document().setModified(False)
        finally:
            self._loading = False
        self._dirty = False
        self._loaded_text = target or ""

    def _text_changed(self) -> None:
        if self._loading:
            return self._place_inline_editor()
        self._dirty = self.target_edit.toPlainText() != self._loaded_text
        if not self._dirty and self.job_id:
            segment_editor.clear_reverted_draft(self, adapter.clear_draft)
        if not self._sync_inline_footer():
            self._place_inline_editor()
        self._autosave.start() if self._dirty else self._autosave.stop()

    # ---- 就地编辑：当前行展开、编辑框跟随 ----------------------------------
    def _activate_position(self, position: int) -> None:
        """Collapse the old editor row and make room for the new one."""
        previous = self._active_position
        if previous != position:
            self._active_position = self.row_delegate.active_row = position
            if 0 <= previous < len(self._rows):
                self._measured_rows.discard(previous)
                table = self.segment_list
                height = (self._natural_height(previous) if previous in self._visible_grid_rows()
                          else table.verticalHeader().defaultSectionSize())
                table.setRowHeight(previous, height)
            self._schedule_row_heights()
        self._place_inline_editor()
        self.segment_list.viewport().update()

    # ---- 自适应行高：每行按原文 / 译文中较长的一方换行后的高度 ------------------
    def _natural_height(self, position: int) -> int:
        """第 ``position`` 行全部展开时需要的高度（按当前列宽，结果有缓存）。"""
        if not (0 <= position < len(self._rows)):
            return segment_editor.ROW_HEIGHT
        row = self._rows[position]
        table = self.segment_list
        source = str(row.source or "")
        target = str((row.draft_text if row.has_draft else row.target) or "") or i18n.tr('（未翻译）')
        widths = (table.columnWidth(1), table.columnWidth(2))
        key = (source, target, widths, table.font().key())
        cached = self._height_cache.get(key)
        if cached is not None:
            self._height_cache.move_to_end(key)
        else:
            # 网格行高按字体天然行距量（与网格绘制同口径）。展开那一行的编辑框
            # 自己用阅读行距（F6），高度由 _place_inline_editor 单独算。
            metrics = table.fontMetrics()
            tallest = 0
            for text, width in ((source, widths[0]), (target, widths[1])):
                inner = max(40, width - 2 * segment_editor.CELL_PAD - 10)
                rect = metrics.boundingRect(
                    QRect(0, 0, inner, 100000),
                    int(Qt.TextFlag.TextWordWrap), text or " ")
                # 与阅读行距那边同一口径：Linux 字体回退会把整段中文当长词只量一行。
                # 也只在"只量到一行"时复核，避免给几千行加逐字成本。
                height = rect.height()
                if height <= metrics.lineSpacing() and metrics.horizontalAdvance(text) > inner:
                    height = max(height, segment_editor._wrapped_height(
                        text or " ", metrics, inner,
                        segment_editor._font_pixels(table.font())))
                tallest = max(tallest, height)
            cached = max(segment_editor.ROW_HEIGHT, tallest + 2 * segment_editor.CELL_PAD + 4)
            self._height_cache[key] = cached
            if len(self._height_cache) > 512:
                self._height_cache.popitem(last=False)
        return cached

    def _on_grid_geometry(self) -> None:
        self._place_inline_editor(visible_only=True)
        self._schedule_row_heights()

    def _visible_grid_rows(self) -> range:
        table = self.segment_list
        count = len(self._rows)
        if not count:
            return range(0)
        first = min(count - 1, max(0, table.rowAt(0)))
        last = table.rowAt(max(0, table.viewport().height() - 1))
        if last < 0:
            last = min(count - 1, first + table.viewport().height()
                       // table.verticalHeader().defaultSectionSize())
        return range(max(0, first - 8), min(count, last + 9))

    def _schedule_row_heights(self, *, reset: bool = False,
                              positions: list[int] | None = None) -> None:
        """Measure only the viewport and eight rows of overscan on each side."""
        if self._applying_heights or not self._rows:
            return
        font = self.segment_list.font().key()
        if reset or font != self._height_font:
            self._height_cache.clear()
            self._measured_rows.clear()
            self._height_font = font
        if positions is not None:
            self._measured_rows.difference_update(positions)
        visible = self._visible_grid_rows()
        pending = visible if positions is None else sorted(
            (set(self._heights_pending) | set(positions)).intersection(visible))
        self._heights_pending = [position for position in pending
                                 if position != self._active_position
                                 and position not in self._measured_rows]
        if self._heights_pending and not self._height_timer.isActive():
            self._height_timer.start()

    def _apply_row_height_chunk(self) -> None:
        table = self.segment_list
        bar = table.verticalScrollBar()
        anchor = table.rowAt(0)
        active = self._active_position
        if 0 <= active < len(self._rows):
            y = table.rowViewportPosition(active)
            if y < table.viewport().height() and y + table.rowHeight(active) > 0:
                anchor = active
        original_y = table.rowViewportPosition(anchor) if anchor >= 0 else 0
        pending, self._heights_pending = self._heights_pending, []
        self._applying_heights = True
        resized = False
        try:
            started = time.perf_counter()
            for offset, position in enumerate(pending):
                if offset and time.perf_counter() - started >= .002:
                    self._heights_pending = pending[offset:]
                    break
                if position == active or position >= len(self._rows):
                    continue
                height = self._natural_height(position)
                self._measured_rows.add(position)
                if table.rowHeight(position) != height:
                    table.setRowHeight(position, height)
                    resized = True
            self._place_inline_editor(visible_only=True)
            if anchor >= 0:
                bar.setValue(bar.value() + table.rowViewportPosition(anchor) - original_y)
        finally:
            self._applying_heights = False
        if self._heights_pending:
            self._height_timer.start()
        if resized and self._term_focus is not None:
            self._term_marker_refresh.start()

    def _columns_resized(self, index: int, _old: int, _new: int) -> None:
        if index in (1, 2):
            self._height_resize.start()

    def _place_inline_editor(self, *, visible_only: bool = False) -> None:
        """按当前行的单元格位置摆放编辑框，并让这一行刚好容下原文与译文。"""
        editor = self.inline_editor
        position = self._active_position
        if not (0 <= position < self._segment_model.rowCount()) or position >= len(self._rows):
            open_deferral.hide_inline_editor(self)
            return
        table = self.segment_list
        if visible_only:
            y = table.rowViewportPosition(position)
            if y >= table.viewport().height() or y + table.rowHeight(position) <= 0:
                open_deferral.hide_inline_editor(self)
                return
        source_width = table.columnWidth(1)
        target_width = table.columnWidth(2)
        # 先让译文浮层跟上数据，再按它算高度：反过来行高会按旧文本定死，
        # 后台译进来的长段落就被截断（#166）。
        self._sync_inline_target(position)
        footer = (editor.footer_height(max(1, target_width - 8))
                  if editor.footer.isVisibleTo(editor) else 0)
        cap = max(160, int(table.viewport().height() * 0.6))
        # 再把编辑框自己的文档高度算进来：它是 Qt 真实排版出来的结果，不受字体回退
        # 与逐字量宽的影响（Linux 上曾出现译文变长、行高不动：60 > 60）。
        document = editor.edit.document()
        document_height = int(document.documentLayout().documentSize().height() or 0)
        wanted = max(segment_editor.source_height(table, self._rows[position].source,
                                                  source_width),
                     editor.editor_height(target_width - 8) + footer + 8,
                     document_height + footer + 8,
                     # 编辑态的高度不能低于该行非编辑态的自然高度，否则展开行反而
                     # 比其它行矮、长译文的最后几行被裁掉（Linux CI 的 60 > 60）。
                     self._natural_height(position),
                     segment_editor.ROW_HEIGHT)
        height = min(wanted, cap)
        if table.rowHeight(position) != height:
            table.setRowHeight(position, height)
        rect = table.visualRect(table.model().index(position, 2))
        if not rect.isValid() or rect.bottom() < 0 or rect.top() > table.viewport().height():
            open_deferral.hide_inline_editor(self)
            return
        editor.setGeometry(rect.adjusted(4, 4, -4, -4))
        source_rect = table.visualRect(table.model().index(position, 1))
        if editor.source_view.toPlainText() != (self._rows[position].source or ""):
            editor.set_source(self._rows[position].source)
            self._decorate_current_row()   # 浮层换了原文：术语标注跟着重排
        editor.source_view.setGeometry(source_rect.adjusted(
            segment_editor.CELL_PAD + 1, 2, -2, -2))
        from folith.textual import text_direction

        segment_editor.set_text_direction(
            editor.source_view, Qt.LayoutDirection.RightToLeft
            if text_direction(self._rows[position].source,
                              self._state.get("source_lang")) == "rtl"
            else Qt.LayoutDirection.LeftToRight)
        if not editor.source_view.isVisible():
            editor.source_view.show()
            editor.source_view.raise_()
        if not editor.isVisible():
            editor.show()
            editor.raise_()

    def _sync_inline_target(self, position: int) -> None:
        """译文浮层跟着数据走：同一段在后台拿到新译文，不用换行也能看到。

        ``_load_selected_row()`` 在段身份不变时早退（那里要保护光标、撤销栈和
        未提交编辑），而轮询刷新根本不经过它——``apply() → _render_segments()``
        只重画单元格，展开行的那一格又正好被这个浮层盖住。于是后台先译好的段落
        一直显示占位符，直到用户点了别的段落（#166）。原文浮层在
        ``_place_inline_editor()`` 里早就这样同步，这里补上译文那一半。

        三条保护一律不碰，宁可晚一步刷新也不能吃掉用户的字：编辑框里的文本已经
        不是 ``_loaded_text``（用户改过；这条不依赖 ``_dirty``，因为
        ``_text_changed()`` 先摆放浮层、之后才置 ``_dirty``）、``_dirty``、
        ``document().isModified()``（``flush_draft()`` 会把 ``_dirty`` 清掉、草稿
        已经落盘，但框里仍是用户写的字）。正在程序化装载（``_loading``）时也不碰。
        有草稿的段落以草稿为准。
        """
        row = self._rows[position]
        if row.segment_uid != self._loaded_uid:
            return      # 浮层还承载着上一段，换段交给 _load_selected_row()
        expected = (row.draft_text if row.has_draft and not
                    adapter.segment_is_readonly(self._state, row.index) else row.target) or ""
        text = self.target_edit.toPlainText()
        if text == expected:
            return
        if text != self._loaded_text:
            return      # 用户动过编辑框：连清空、连撤销都算
        if self._dirty or self._loading or self.target_edit.document().isModified():
            return
        keep = self.target_edit.textCursor().position()
        was_blank = not text
        self._set_editor_text(row.source, expected,
                              language=self._state.get("target_lang"))
        from PySide6.QtGui import QTextCursor

        cursor = self.target_edit.textCursor()
        if was_blank:
            # 译文刚回来、用户还没动过：光标落到末尾，免得他接着打字插到句首。
            cursor.movePosition(QTextCursor.MoveOperation.End)
        else:
            limit = max(0, self.target_edit.document().characterCount() - 1)
            cursor.setPosition(min(keep, limit))
        self.target_edit.setTextCursor(cursor)

    def _sync_inline_footer(self) -> bool:
        """改过（或有草稿）才出现保存条；没改时编辑框下面什么都没有。"""
        row = self._rows_by_index.get(self._current_index)
        has_draft = bool(row and row.has_draft)
        stale = bool(row and row.stale_draft)
        visible = bool(self._dirty or has_draft)
        text = i18n.tr('⚠ 草稿基于旧译文') if stale else i18n.tr('● 未保存') if visible else ""
        self.inline_editor.state_label.setText(text)
        self.inline_editor.state_label.setProperty("error", "true" if stale else "false")
        style_module.repolish(self.inline_editor.state_label)
        self.discard_draft_button.setVisible(has_draft)
        was = self.inline_editor.footer.isVisibleTo(self.inline_editor)
        self.inline_editor.set_footer_visible(visible)
        if was != visible:
            self._place_inline_editor()
        return was != visible

    def _commit_and_next(self) -> None:
        """⌘↩：改过就保存并进入下一段，没改就只是下一段。"""
        if self.has_uncommitted_editor_change():
            self.save_and_next()
        else:
            self._step(1)
        if self._active_position >= 0:
            self.target_edit.setFocus()

    def flush_draft(self) -> bool:
        """Persist the uncommitted editor text through the core's draft file."""
        if not self._dirty or not self._loaded_uid or not self.job_id:
            return True
        text = self.target_edit.toPlainText()
        row = self._rows_by_uid.get(self._loaded_uid)
        committed = row.target if row is not None else ""
        try:
            self.draftSaved.emit(self.job_id, self._loaded_uid, text)
            adapter.save_draft(self.job_id, self._loaded_uid, text, committed,
                               state=self._state)
        except Exception as exc:  # noqa: BLE001 - never lose the text silently
            self.segment_status.set_status(i18n.tr('草稿保存失败：{v0}', v0=exc), "error")
            return False
        self._dirty = False
        self._autosave.stop()
        marker = i18n.tr(" · 已保存草稿")
        self.segment_status.setText(
            self.segment_status.text().split(marker)[0] + marker)
        return True

    def draft_text(self) -> str:
        return self.target_edit.toPlainText()

    def show_saved_locally(self, index: int, text: str) -> None:
        """Show a submitted edit in the grid before the background save lands.

        The window writes the edit off the GUI thread and refreshes from disk
        when it is done; until then the row shows what the user committed, so
        "save and next" moves on immediately instead of freezing on the write.
        The overlay survives the 1 s background refresh (which still reads the
        pre-save state) until :meth:`settle_saved` drops it.
        """
        self._pending_saved[index] = text
        row = self._rows_by_index.get(index)
        if row is None:
            return
        overlaid = self._with_pending_save(row)
        self._rows_by_index[index] = overlaid
        self._rows_by_uid[overlaid.segment_uid] = overlaid
        if 0 <= index < len(self._all_rows) and self._all_rows[index].index == index:
            self._all_rows[index] = overlaid
        else:
            self._reset_all_rows([overlaid if item.index == index else item
                                  for item in self._all_rows])
        position = self._pos_by_index.get(index)
        if position is not None:
            self._rows[position] = overlaid
            self._segment_model.update_rows(self._rows, [position])
            self._schedule_row_heights(positions=[position])

    def apply_saved_edit(self, index: int, state: dict) -> None:
        """Adopt one persisted edit in the grid without rebuilding the document.

        The save worker returns the authoritative state; only this row and the
        delivery gate's validity change immediately.  The whole-document review
        and delivery projections are refreshed by the background projection
        worker and applied through :meth:`apply_projection`.
        """
        pairs = state.get("pairs") or []
        if not (0 <= index < len(pairs)) or not isinstance(pairs[index], dict):
            return
        pair = pairs[index]
        row = self._rows_by_index.get(index)
        if row is not None:
            updated = dataclasses.replace(
                row,
                target=str(pair.get("target") or ""),
                status=adapter._pair_status(pair),
                reviewed=bool(pair.get("reviewed")),
                human_edited=bool(pair.get("human_edited")),
                has_draft=False,
                draft_text="",
                stale_draft=False,
            )
            if index in self._pending_saved:
                updated = self._with_pending_save(updated)
            position = self._pos_by_index.get(index)
            if self._filters_active():
                for offset, current in enumerate(self._all_rows):
                    if current.index == index:
                        self._all_rows[offset] = updated
                        break
                self._rows_by_index[index] = updated
                self._rows_by_uid[updated.segment_uid] = updated
                self._render_segments()
            elif position is not None and self._apply_row_delta([updated], [position]):
                self._segment_model.update_rows(self._rows, [position])
                self._schedule_row_heights(positions=[position])
                self._sync_drafts_banner()
                self._sync_selection_count()
                if self._current_index == index and not self.has_unsaved_editor_text():
                    self._render_segment_detail()
        self._mark_delivery_stale()

    def _mark_delivery_stale(self) -> None:
        """Invalidate the visible delivery verdict until the worker recomputes it."""
        self._blocking_cached = None
        self._blocking_items_cached = None
        self._delivery_preview = {
            "status_label": i18n.tr("正在检查…"),
            "delivery_status": str(self._state.get("delivery_status") or "draft"),
            "blocking_count": 0,
            "can_deliver": False,
            "can_accept_risk": False,
            "validation_status": "",
            "review_required": False,
            "review_gate_required": False,
            "review_gate_ready": False,
            "issues": [],
            "snapshot": {"latest_version": None, "current": False,
                         "diverged": False, "integrity": False},
        }
        self._delivery_rendered = False
        self._delivery_key = ()
        self._delivery_state = None
        self._delivery_preview_at = time.monotonic()
        self._delivery_owned_by_background = True
        self._stage_action = None
        self.stage_action_button.setVisible(False)
        self.deliver_button.setEnabled(False)
        self.risk_button.setEnabled(False)
        self.delivery_label.set_status(i18n.tr("正在检查…"), "idle", "")

    def settle_saved(self, index: int) -> None:
        """The background save for ``index`` finished or failed: disk is the truth again."""
        self._pending_saved.pop(index, None)

    def confirm_saved(self, index: int) -> None:
        """Acknowledge persistence in the row, without changing editor text."""
        position = self._pos_by_index.get(index)
        if position is not None:
            self._segment_model.notify_rows([position])

        def tint(value):
            self.row_delegate.saved[index] = value
            self.segment_list.viewport().update()

        def finished():
            self.row_delegate.saved.pop(index, None)
            self.segment_list.viewport().update()

        self._motion.animate(f"saved:{index}", 1.0, 0.0, tint, kind="save", finished=finished)

    def _with_pending_save(self, row: adapter.SegmentRow) -> adapter.SegmentRow:
        text = self._pending_saved.get(row.index)
        if text is None:
            return row
        return dataclasses.replace(
            row, target=text, human_edited=True, has_draft=False, draft_text="",
            stale_draft=False, status=row.status if row.excluded else "人工修改")

    def current_uid(self) -> str:
        return self._loaded_uid

    def current_index(self) -> int:
        return self._current_index

    def has_unsaved_editor_text(self) -> bool:
        """编辑器里还有没落盘的文字（只看内存里的输入状态）。"""
        return bool(self._dirty)

    def has_uncommitted_editor_change(self) -> bool:
        """这一段还有用户没提交的内容：内存里的输入，或已落盘的草稿。

        草稿自动保存（``DRAFT_AUTOSAVE_MS``）会把编辑器文字写成草稿并清掉
        ``_dirty``，所以"还有没有未提交的内容"不能只看 ``_dirty``：草稿同样是
        没写进正文的文字。任何会覆盖编辑器的动作（例如采用候选）都该按这个
        更宽的条件判断，否则自动保存一触发，用户正在写的稿子就会被悄悄换掉。
        """
        if self._dirty:
            return True
        if not self._loaded_uid:
            return False
        row = self._rows_by_uid.get(self._loaded_uid)
        # 自动保存已经清掉 _dirty，行快照却可能还没有草稿标记。
        return bool(row and (row.has_draft or self.draft_text() not in (self._loaded_text, row.target)))

    def selected_indexes(self) -> list[int]:
        """Segment indexes currently selected in the grid, in grid order."""
        positions = sorted(index.row() for index in
                           self.segment_list.selectionModel().selectedRows())
        return [self._rows[position].index for position in positions
                if 0 <= position < len(self._rows)]

    def _segment_current_changed(self, index, _previous) -> None:
        if not self._syncing_segment_selection:
            self._row_selected(index.row())

    def _selection_changed(self) -> None:
        if self._syncing_segment_selection:
            return
        indexes = self.selected_indexes()
        multiple = len(indexes) > 1
        self._sync_selection_count()
        self.review_selected_button.setEnabled(multiple)
        self.review_selected_button.setText(
            i18n.tr('审校所选 {v0} 段', v0=len(indexes)) if multiple
            else i18n.tr('审校所选段落'))
        self._sync_operation_panel()

    def _sync_operation_panel(self) -> None:
        """右侧操作栏跟着选区走：选一段 = 这一段的全部操作；选多段 = 只留批量审校。"""
        indexes = self.selected_indexes()
        multiple = len(indexes) > 1
        self.review_selected_button.setVisible(multiple)
        self.review_button.setVisible(not multiple)
        self.analyze_button.setVisible(not multiple)
        self.single_segment_section.setVisible(not multiple)
        self.segment_ops_section.setVisible(not multiple)
        self.segment_extra_section.setVisible(not multiple)
        self.assist_row.setVisible(not multiple)
        self.ask_box.setVisible(not multiple)
        self.candidate_box.setVisible(not multiple and bool(self.candidate_box._candidate_id))
        self.segment_status.setVisible(not multiple)
        self.multi_hint.setVisible(multiple)
        for button in (self.retranslate_button, self.copy_source_button,
                       self.structure_button):
            button.setVisible(not multiple)
        if multiple:
            self.selection_title.setText(i18n.tr('已选 {v0} 段', v0=len(indexes)))
            self._sync_exclude_action(enabled=False)
            self.restore_button.setVisible(False)
            self.view_source_button.setVisible(False)
        elif 0 <= self._current_index:
            self.selection_title.setText(i18n.tr('第 {v0} 段', v0=self._current_index + 1))
            row = self._rows_by_index.get(self._current_index)
            if row is not None:
                editable = not row.excluded and not adapter.segment_is_readonly(self._state, row.index)
                self._sync_exclude_action(enabled=editable, excluded=bool(row.excluded))
                self.restore_button.setVisible(bool(row.human_edited) and editable)
            self.view_source_button.setVisible(
                bool(getattr(self, "_source_available", False))
                or bool(getattr(self, "_source_format_known", False)))
        else:
            self.selection_title.setText(i18n.tr('尚未选择段落'))

    def _copy_source_to_target(self) -> None:
        """把原文放进编辑器（只改未提交内容，不写业务真值）。"""
        if self._current_index < 0 or adapter.segment_is_readonly(self._state, self._current_index):
            return
        row = self._rows_by_index.get(self._current_index)
        if row is None:
            return
        self.target_edit.setPlainText(row.source)
        self._dirty = True
        self._autosave.start()

    def reload_current_segment(self, *, force: bool = False) -> None:
        """把当前段落的**已提交**译文重新读进编辑器。

        后台刷新绝不能碰编辑器（会清掉光标、撤销历史与未提交文本）。但显式动作
        （放弃草稿、定点重译）之后必须重新读：否则编辑器还留着旧文本，用户一按
        "保存并提交"就把较新的译文覆盖回去了。

        编辑器里有未提交内容时**默认不重载**（那是用户的工作），此时该段会以
        "草稿基于旧译文"的警示呈现，由用户决定保留还是放弃。
        """
        if self._dirty and not force:
            return
        position = self._pos_by_index.get(self._current_index, -1)
        if position < 0:
            return
        self._loaded_uid = ""
        self._dirty = False
        self._row_selected(position, force=True)

    def _step(self, delta: int) -> None:
        if not self._rows:
            return
        position = self._pos_by_index.get(self._current_index, -1)
        target = position + delta
        if 0 <= target < len(self._rows):
            self._select_only(target)

    def insert_editor_text(self, text: str, *, replace: bool = False) -> None:
        """Insert into the target editor without touching the saved state.

        Only the editor that is actually visible on the current page may be
        changed.  The same guard keeps the window-level shortcut from editing
        the hidden translate draft while the user is on the review page.
        """
        if not text or self._active_position < 0:
            return
        if self.current_page_id() != "translate":
            return
        if adapter.segment_is_readonly(self._state, self._current_index):
            return
        if replace:
            self.target_edit.selectAll()
        self.target_edit.insertPlainText(text)
        self.target_edit.setFocus()

    def _insert_into_target(self, text: str) -> None:
        """把术语译名插到译文光标处（只改编辑框，保存仍由用户决定）。"""
        self.insert_editor_text(text, replace=False)

    def _insert_tm_candidate(self, text: str) -> None:
        """把 TM 候选替换进编辑框；保存仍由用户决定，⌘Z 可撤销。"""
        self.insert_editor_text(text, replace=True)

    def _insert_top_tm_candidate(self) -> None:
        """Insert the highest-scoring TM candidate for the current segment."""
        top = self.tm_box.top_candidate_target()
        if top:
            self._insert_tm_candidate(top)

    def _refresh_tm_candidates(self, index: int) -> None:
        """Fetch this segment's TM cards off the GUI thread (one request at a time)."""
        if not self.job_id or index < 0:
            self._tm_request_key = None
            self._tm_pending = None
            self.tm_box.reset()
            return
        pairs = self._state.get("pairs") or []
        if not (0 <= index < len(pairs)) or not isinstance(pairs[index], dict):
            self._tm_request_key = None
            self._tm_pending = None
            self.tm_box.reset()
            return
        pair = pairs[index]
        source = str(pair.get("source") or "")
        language = adapter.core.state_target_lang(self._state)
        if not source.strip() or not language:
            self._tm_request_key = None
            self._tm_pending = None
            self.tm_box.reset()
            return
        previous = (str(pairs[index - 1].get("source") or "")
                    if index > 0 and isinstance(pairs[index - 1], dict) else None)
        following = (str(pairs[index + 1].get("source") or "")
                     if index + 1 < len(pairs) and isinstance(pairs[index + 1], dict) else None)
        project = adapter.core.tm_project_id(self._state)
        reviewed = (self._state.get("review_stats") or {}).get("reviewed_segments")
        key = (self.job_id, pair.get("segment_uid"), index, source, previous,
               following, project, language, reviewed)
        if key == self._tm_request_key:
            return
        self._tm_request_key = key
        self._tm_pending = (key, source, previous, following, project, language)
        self.tm_box.reset()
        self._start_tm_request()

    def _start_tm_request(self) -> None:
        if self._tm_runner.busy or self._tm_pending is None:
            return
        key, source, previous, following, project, language = self._tm_pending
        self._tm_pending = None

        def read():
            return self._tm_snapshot.candidates(
                project, language, source,
                previous_source=previous, next_source=following, limit=5)

        def finish(items=None, error=False):
            if key == self._tm_request_key:
                self.tm_box.set_candidates(
                    list(items or []), error=error,
                    truncated=bool(getattr(items, "scan_truncated", False)))
            self._start_tm_request()

        self._tm_runner.submit(
            read, on_done=finish,
            on_error=lambda *_args: finish([], True), label="tm_candidates")

    def _request_term_add(self) -> None:
        """加入术语库：原文取原文里选中的词，译文取编辑框里选中的词（可留空再填）。"""
        source = self.inline_editor.source_view.textCursor().selectedText().strip()
        target = self.target_edit.textCursor().selectedText().strip()
        self.termAddRequested.emit(source, target)

    def _request_analysis(self) -> None:
        if self._current_index < 0:
            return
        self._analyzing_index = self._current_index
        self._render_segment_detail()
        self.analyzeRequested.emit(self._current_index)

    def analysis_finished(self, index: int, error: str = "") -> None:
        """窗口通知「进一步审视」结束；结果已写进状态，随刷新出现在需要注意里。"""
        if self._analyzing_index == index:
            self._analyzing_index = -1
        if index == self._current_index:
            self._render_segment_detail()
            if error:
                self.segment_status.set_status(error, "error")

    def _locate_decision(self, decision: dict) -> None:
        """把决策痕迹对应的原文 / 译文片段标出来（只是高亮，不改文字、不动光标）。"""
        from PySide6.QtGui import QTextCharFormat, QTextCursor
        from PySide6.QtWidgets import QTextEdit

        tokens = theme_module.tokens(current_theme())
        fmt = QTextCharFormat()
        fmt.setBackground(style_module.qcolor(tokens["accent-soft"]))
        for widget, span in ((self.inline_editor.source_view, decision.get("source_span")),
                             (self.target_edit, decision.get("target_span"))):
            selections = []
            text = widget.toPlainText()
            start = text.find(str(span)) if span else -1
            if start >= 0:
                cursor = QTextCursor(widget.document())
                cursor.setPosition(start)
                cursor.setPosition(start + len(str(span)), QTextCursor.MoveMode.KeepAnchor)
                selection = QTextEdit.ExtraSelection()
                selection.cursor = cursor
                selection.format = fmt
                selections.append(selection)
            self._decision_marks[id(widget)] = selections
        self._decorate_current_row()

    def _clear_highlights(self) -> None:
        """清掉决策痕迹的高亮；术语标注是这一段的常驻标注，保留。"""
        self._decision_marks = {}
        self._decorate_current_row()

    def _request_find_replace(self) -> None:
        self.flush_draft()
        self.findReplaceRequested.emit()

    def _notes_loaded_at_state(self, state: dict) -> bool:
        return getattr(self, "_notes_state", None) == self._domain_version("details")

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._note_saver.flush()
        super().closeEvent(event)

    def _save_note(self, text: str) -> None:
        self._note_saver.save(self.job_id, self._loaded_uid, text)

    def _refresh_candidates(self, index: int, *, fresh: bool = False) -> None:
        """把这一段的待采用候选交给右栏卡片（读状态，不调用模型）。

        ``fresh`` 用于"刚刚生成/采用过"的刷新：界面里缓存的 state 还是写入之前
        的那一份，只有重新读盘才看得到新候选。普通换段仍然复用缓存，避免每次
        选中都反序列化整份状态。
        """
        if not self.job_id or index < 0:
            self.candidate_box.reset()
            return
        try:
            items = adapter.segment_candidates(
                self.job_id, index, None if fresh else self._state)
        except Exception:  # noqa: BLE001 - 候选只是提示，坏数据不能拖垮工作台
            items = []
        self.candidate_box.set_candidates(items)

    def show_candidate(self, index: int, error: str = "") -> None:
        """窗口把生成/采用/丢弃的结果交回来；用户已经换段时丢掉。"""
        if index != self._current_index:
            return
        self._refresh_candidates(index, fresh=True)
        if error:
            self.candidate_box.set_status(error, error=True)

    def candidate_adopted(self, index: int, message: str = "") -> None:
        """采用成功/失败后刷新卡片；正文变化由窗口负责重载编辑器。"""
        if index == self._current_index:
            self._refresh_candidates(index, fresh=True)
            if message:
                self.candidate_box.set_status(message)

    def set_agent_answer(self, index: int, text: str) -> None:
        """窗口把「询问 Agent」的回答交回来；用户已经换段时丢掉。"""
        if index == self._current_index:
            self.ask_box.set_answer(text)

    def _select_only(self, position: int) -> None:
        """选中这一行、且只选它。

        扩展多选模式下 ``selectRow`` 会**追加**到现有选区：逐段前进时选区越滚越大，
        右侧操作栏就会误以为用户多选了几段。
        """
        flags = QItemSelectionModel.SelectionFlag
        index = self._segment_model.index(position, 0)
        self._syncing_segment_selection = True
        try:
            self.segment_list.selectionModel().setCurrentIndex(index, flags.ClearAndSelect | flags.Rows)
            self.segment_list.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)
        finally:
            self._syncing_segment_selection = False
        self._row_selected(position)
        self._selection_changed()

    def _submit(self) -> None:
        if self._current_index < 0 or adapter.segment_is_readonly(self._state, self._current_index):
            return
        self.flush_draft()
        self.editSubmitted.emit(self._current_index)

    def save_and_next(self) -> None:
        """保存并进入下一个**还没确认**的段（没有就进入下一段）。

        连续校对要消灭的是未完成项，不是顺序推进：已审校、已人工确认的段直接跳过。
        """
        self._submit()
        target = self._next_unconfirmed_position()
        if target is None:
            self._step(1)
        else:
            self._select_only(target)

    def _next_unconfirmed_position(self) -> int | None:
        """当前段之后（到底再从头）第一个未确认的可见段：没有译文、待翻译 / 待审校，
        或仍有未解决的检查项。"""
        if not self._rows:
            return None
        position = self._pos_by_index.get(self._current_index, -1)
        open_issues = {int(item["segment_index"])
                       for item in self._state.get("findings") or []
                       if isinstance(item, dict) and not item.get("resolved")
                       and item.get("segment_index") is not None
                       and item.get("severity") in ("blocking", "actionable")}
        order = list(range(position + 1, len(self._rows))) + list(range(0, max(position, 0)))
        for candidate in order:
            row = self._rows[candidate]
            if row.excluded:
                continue
            if (not str(row.target or "").strip() or row.status in ("待翻译", "待审校")
                    or row.index in open_issues):
                return candidate
        return None

    def focus_editor(self) -> None:
        self.target_edit.setFocus()

    # ---- 供测试与探针使用的稳定接口（不依赖具体控件类型） ----
    def visible_segment_count(self) -> int:
        return len(self._rows)

    def select_segment(self, index: int) -> bool:
        position = self._pos_by_index.get(index, -1)
        if not 0 <= position < len(self._rows) or self._rows[position].index != index:
            return False
        self._select_only(position)
        return True

    def select_segments(self, indexes: list[int]) -> None:
        selection = QItemSelection()
        for index in set(indexes):
            position = self._pos_by_index.get(index)
            if position is not None:
                cell = self._segment_model.index(position, 0)
                selection.select(cell, cell)
        flags = QItemSelectionModel.SelectionFlag
        self.segment_list.selectionModel().select(selection, flags.ClearAndSelect | flags.Rows)

    def segment_row_text(self, row: int, column: int = 1) -> str:
        return self._segment_model.index(row, column).data() or ""

    def set_editor_text_for_test(self, text: str) -> None:
        """Used by automation to simulate typing (never by production code)."""
        self.target_edit.setPlainText(text)

    # ---- 交付资产 ----
    def _current_delivery_version(self) -> int:
        """当前展示的交付版本：工作区模型优先（它才是用户看到的那个版本）。"""
        version = self.delivery.version()
        if version is not None:
            return int(version)
        if self._snapshots:
            return int(self._snapshots[-1].get("snapshot_version") or 1)
        return 0

    def _asset_path(self, name: str) -> str:
        """资产名 -> 冻结快照里的真实路径；不属于当前交付就给空串（不猜）。"""
        version = self._current_delivery_version()
        if not self.job_id or not version:
            return ""
        row = self.delivery.row_for(name)
        if row is None:
            return ""
        return str(adapter.core.delivery_snapshot_asset_path(self.job_id, version, name))

    def _open_asset(self, name: str = "") -> None:
        path = self._asset_path(name or "")
        if path:
            self.openAssetRequested.emit(path)

    def _reveal_asset(self, name: str = "") -> None:
        path = self._asset_path(name or "")
        if path:
            self.revealRequested.emit(path)

    def _download_snapshot(self) -> None:
        version = self._current_delivery_version()
        if not version:
            return
        self.downloadDeliveryZipRequested.emit(int(version))

    def _open_snapshot_folder(self) -> None:
        version = self._current_delivery_version()
        if not version:
            return
        self.openDeliveryFolderRequested.emit(int(version))

    def _save_asset_copy(self, name: str) -> None:
        version = self._current_delivery_version()
        if not version or not name:
            return
        self.saveDeliveryAssetRequested.emit(str(name), int(version))

    def _copy_asset_path(self, name: str) -> None:
        path = self._asset_path(name)
        if path:
            self.copyPathRequested.emit(path)

    def _show_asset_info(self, name: str) -> None:
        version = self._current_delivery_version()
        if not version or not name:
            return
        self.showDeliveryAssetInfoRequested.emit(str(name), int(version))

    def _save_snapshot(self) -> None:
        """另存交付文件：复制**当前展示的冻结版本**（不是工作版本）。"""
        version = self._current_delivery_version()
        if not version:
            return
        self.saveSnapshotRequested.emit(int(version))
