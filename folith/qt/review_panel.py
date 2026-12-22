"""审校页：队列 + 详情 + 人工处置。

旧界面里审校发现项可以由人逐条处理（应用建议、确认已解决、保留当前译文、
回看原页后确认原文）；Qt 工作台原来只在检查器里只读地列出它们，于是一条
误报就能永远挡住交付。这个面板把处置放回界面。

"确认问题存在"与"确认已解决"是两件事：前者只记录人的判断，发现项保持待处理、
仍挡住交付；后者才结束它。两个按钮不能合并成一个含混的动作。

右栏详情里内嵌一份 ``PdfPanel``（与翻译页同一个部件）：选中的项变了，原页就跟着翻到
那一段并高亮。人工判断"这段到底该不该改"时，原文的位置与它在整页里的上下文就在旁边，
不用先跳到翻译页去看。没有 PDF 原文的任务不显示这一列。

只做展示与发出信号：队列由 :func:`adapter.review_queue` 给出（复用
``folith.workbench_view``，不另写一套规则），真正写状态的是窗口层调用的适配器。
"""
from __future__ import annotations

import hashlib
import json
import threading

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QShortcut
try:  # Qt 6.8+ has the live-region event; older PySide6 keeps the text-only path.
    from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
except ImportError:  # pragma: no cover - selected by the installed PySide6
    QAccessible = None
    QAccessibleAnnouncementEvent = None
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
    QTabWidget, QTextBrowser, QTextEdit, QVBoxLayout, QWidget,
)

from . import adapter
from . import components
from . import i18n
from . import platform_ui
from folith import review_queues
from . import icons
from . import pdf_panel as pdf_panel_module
from . import style as style_module
# #289: 复用仓库里唯一已有的可展开行原语 IssueCard（「检查与修复」抽屉同款）。
# followup_panel 不 import 本模块，无循环依赖；本模块也不改它。
from .followup_panel import IssueCard
from .name_conflict import NameConflictWidget
from .style import Card
from folith import segment_risk as _segment_risk

#: 左栏分组（xueyang-dev/Folith#102）：必须处理展开，其余默认收起。
#: #289 新增「自动处理（审计）」组：只在 QA triage 开关打开且有项时出现，
#: 默认收起；它是同一个复核页里的一组，不是新页面、不是新窗口，
#: 也不按操作系统分叉。
GROUP_ORDER = ("must", "suggested", "reference", "auto")
#: Which shortcuts actually do something for the selected item (#767).
#:
#: The bindings and their visible text come from
#: :data:`folith.qt.platform_ui.REVIEW_ACTIONS` — the single definition — so this
#: table only decides *visibility*, never the key or the wording.  A 译名冲突 item
#: is answered by its own 「确认」 inside the conflict widget; A/O/C/K/E act on a
#: finding's review decision and do nothing there.
_HINT_ACTION_SCOPES: dict[str, tuple[str, ...]] = {
    "review_next": ("finding", "conflict", "audit"),
    "review_apply": ("finding",),
    "review_open": ("finding",),
    "review_confirm": ("finding",),
    "review_keep": ("finding",),
    "review_edit": ("finding",),
}

GROUP_LABELS = {
    "must": "必须处理",
    "suggested": "建议",
    "reference": "已处理 / 仅供参考",
    "auto": "自动处理（审计）",
}
GROUP_EXPANDED_BY_DEFAULT = {"must": True, "suggested": False, "reference": False,
                             "auto": False}

#: When only automatic-handling records exist, open the audit group so the pane
#: is not blank — but only up to this many; a large audit-only task keeps the
#: group collapsed (header count still visible) instead of building hundreds of
#: card widgets on open.
AUDIT_AUTO_EXPAND_LIMIT = 50

#: #289: 界面显示 actor_type（谁产出的结论），不显示 actor 字符串——
#: "qa_triage" 绝不能看起来像人工决定。
_ACTOR_TYPE_LABELS = {"rule": "规则", "model": "模型", "human": "人工"}

#: #289: disposition 的界面措辞；查不到的（旧式人工处置动作）原样显示代码名。
_DISPOSITION_LABELS = {
    "verified_safe": "证据核验安全",
    "auto_resolvable": "确定性自动修复",
    "needs_investigation": "需要调查",
    "human_required": "需人工决定",
    "blocking": "阻断",
    "human_fixed": "确认已解决",
    "preserved": "保留当前译文",
    "accepted_risk": "接受风险",
    "confirmed_open": "确认问题存在",
    "resolved": "已解决",
    "dismissed": "已驳回",
}

_SEVERITY_TONE = {"blocking": "danger", "actionable": "warn",
                  "informational": "info"}

#: 队列项里「需要重新审校」的几种合成项。
_REVIEW_TASK_KINDS = {"failed", "stale", "missing", "skipped"}

#: Core ``finding_groups`` labels are Chinese view constants (not model text):
#: map the stable group type to an i18n source key before rendering, so audit
#: cards and evidence do not leak Chinese into the other six UI languages.
_FINDING_GROUP_LABELS = {
    "number": "数字",
    "unit": "单位",
    "tag": "标记",
    "placeholder": "占位符",
    "structural": "结构项",
}
_FINDING_GROUP_LABEL_TEXTS = frozenset(_FINDING_GROUP_LABELS.values())

#: 术语卡详情里最多并排列出的段落数；再多就只报数。
TERM_ROWS_SHOWN = 40


def _escape(text: object) -> str:
    return (str(text or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _stable_digest(value: object) -> str:
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), default=repr)
    except (TypeError, ValueError):
        raw = repr(value)
    return hashlib.blake2s(raw.encode("utf-8"), digest_size=16).hexdigest()


def view_content_digest(view: dict) -> str:
    """Digest of the visible review-view content (off-GUI-thread friendly)."""
    content = {key: value for key, value in (view or {}).items()
               if not str(key).startswith("_")}
    return _stable_digest(content)


def _view_signature(view: dict, *, busy: bool = False) -> tuple:
    # A worker-computed digest avoids hashing the whole review queue (thousands
    # of items) on the GUI thread on every saved edit (#1009, Windows >1 s gap).
    digest = (view or {}).get("_view_digest")
    if not isinstance(digest, str) or not digest:
        digest = view_content_digest(view)
    return (i18n.language(), style_module.current_theme(), bool(busy),
            digest)


def _term_card_title(item: dict) -> str:
    """术语卡的标题：术语、锁定译法、影响段数——不写某一处的段号。"""
    source = str(item.get("term_source") or "").strip()
    target = str(item.get("term_target") or "").strip()
    count = int(item.get("term_segment_total") or 0)
    if source and target:
        return i18n.tr('{v0} → {v1} · 影响 {v2} 段',
                       v0=source, v1=target, v2=count)
    if source:
        return i18n.tr('术语「{v0}」· 影响 {v1} 段', v0=source, v1=count)
    return i18n.tr_dynamic(str(item.get("title") or ""))


def _decision_reference_html(frozen: str, previous: str, total: int) -> str:
    """两类术语卡共用的决定参考行：锁定译法、旧译法、影响段落（#277）。

    过期译法卡（#102）与概念决策卡都走这里，避免各写一套。缺值不占位：
    没有锁定译法、或旧译法与锁定译法一致时就不画那一行——不留一个空字段
    冒充有值。
    """
    sep = _colon()
    parts = []
    if frozen:
        parts.append(f"<p><b>{_escape(i18n.tr('锁定译法'))}{sep}</b>{_escape(frozen)}</p>")
    if previous and previous != frozen:
        parts.append(f"<p><b>{_escape(i18n.tr('旧译法'))}{sep}</b>{_escape(previous)}</p>")
    parts.append(f"<p><b>{_escape(i18n.tr('影响段落'))}{sep}</b>"
                 f"{_escape(i18n.tr('{v0} 段', v0=total))}</p>")
    return "".join(parts)


def _trim(text: object, limit: int = 90) -> str:
    """表格单元格只放一行摘要：太长就把中间略掉，保留首尾。"""
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    head = limit // 2
    tail = limit - head
    return f"{value[:head]}…{value[-tail:]}"


def _colon() -> str:
    """字段名后的冒号：中文用全角，其他语言用半角 + 空格。"""
    return "：" if i18n.language().startswith(("zh", "ja", "ko")) else ": "


def _list_separator() -> str:
    """并列短句的分隔符：中日韩用全角分号，其余语言用半角 + 空格。"""
    return "；" if i18n.language().startswith(("zh", "ja", "ko")) else "; "


def _localized_reason_breakdown(reasons) -> str:
    """把核心给出的跳过原因码按当前语言重排成「原因 N 段」列表。

    核心只交出原因码与段数（见 ``workbench_view.coverage_copy_parts``），
    这里的每个词都走目录，所以英文界面不会漏出「无确定性风险信号 10 段」。
    """
    from folith import workbench_view as _workbench_view

    parts: list[str] = []
    for entry in reasons or []:
        if not isinstance(entry, dict):
            continue
        count = int(entry.get("count") or 0)
        if count <= 0:
            continue
        code = str(entry.get("reason") or "")
        label = i18n.tr(_workbench_view.skip_reason_label(code))
        parts.append(i18n.tr("{v0} {v1} 段", v0=label, v1=count))
    return _list_separator().join(parts)


def _coverage_texts(view: dict) -> tuple[str, str]:
    """审校就绪的标题与说明：覆盖被整段/部分跳过时按当前语言重排。

    其它就绪状态的标题已在目录里，仍走 ``tr_dynamic``；只有核心拼好、带跳过
    原因明细的句子需要在这里用结构化部件重新拼，否则英文界面会显示中文。
    """
    readiness = view.get("readiness") or {}
    label = i18n.tr_dynamic(str(readiness.get("label") or ""))
    detail = i18n.tr_dynamic(str(readiness.get("detail") or ""))
    coverage = view.get("coverage") or {}
    kind = str(coverage.get("kind") or "")
    breakdown = _localized_reason_breakdown(coverage.get("reasons"))
    if kind == "skipped":
        label = i18n.tr("{v0} 段未送审（只把有风险信号的批次送独立审校）",
                        v0=int(coverage.get("skipped") or 0))
        detail = i18n.tr(
            "只把有风险信号的批次送独立审校：{v0}。其余段落没有独立审校结论，"
            "不等于审校通过；现有交付门禁保持不变。", v0=breakdown)
    elif kind == "partial":
        label = i18n.tr("部分译文未执行独立语义审校")
        detail = i18n.tr(
            "{v0} / {v1} 段已完成独立审校，{v2} 段未送审"
            "（只把有风险信号的批次送独立审校：{v3}）。",
            v0=int(coverage.get("reviewed") or 0),
            v1=int(coverage.get("total") or 0),
            v2=int(coverage.get("skipped") or 0),
            v3=breakdown)
    return label, detail


def _risk_reason_line(reason: dict) -> str:
    """Localized "signal (weight)" line from the stable risk code."""
    code = str(reason.get("code") or "")
    label = i18n.tr(_segment_risk.signal_label(code))
    try:
        weight = float(reason.get("weight") or 0.0)
    except (TypeError, ValueError):
        weight = 0.0
    return i18n.tr("「{v0}」触发审校风险（权重 {v1}）",
                   v0=label, v1=f"{weight:.2f}")


def _risk_summary_text(view: dict) -> str:
    """Top-N risk lines for the review page header; empty without a signal."""
    flagged = list((view.get("segment_risk") or {}).get("flagged") or [])
    if not flagged:
        return ""
    lines = [i18n.tr("审校风险提示：{v0} 段带有风险信号", v0=len(flagged))]
    for item in flagged[:3]:
        number = int(item.get("segment_index") or 0) + 1
        reasons = _list_separator().join(
            _risk_reason_line(reason)
            for reason in list(item.get("reasons") or [])[:3])
        lines.append(f"{i18n.tr('第 {v0} 段', v0=number)} · {reasons}")
    if len(flagged) > 3:
        lines.append(i18n.tr("另有 {v0} 段", v0=len(flagged) - 3))
    return "\n".join(lines)


def _risk_tooltip(view: dict) -> str:
    flagged = list((view.get("segment_risk") or {}).get("flagged") or [])
    if not flagged:
        return ""
    lines = []
    for item in flagged[:20]:
        number = int(item.get("segment_index") or 0) + 1
        reasons = _list_separator().join(
            _risk_reason_line(reason) for reason in item.get("reasons") or [])
        lines.append(f"{i18n.tr('第 {v0} 段', v0=number)} · {reasons}")
    if len(flagged) > 20:
        lines.append(i18n.tr("另有 {v0} 段", v0=len(flagged) - 20))
    return "\n".join(lines)


def _localized_finding_copy(item: dict, key: str) -> str:
    """发现项里的一行文案，按当前界面语言取词。

    发现项的 ``summary`` / ``explanation`` / ``recommendation`` 多数是模型写的
    自由文本，**不能改写**；但交付完整性、确定性检查这类固定措辞在非中文界面
    里必须能看懂。``i18n.tr_dynamic`` 只做目录精确匹配（含少量 ``{v0}`` 模板），
    命中不了就原样返回——模型文案不会进目录，所以这是安全边界而不是"顺手翻译"。
    目录里没有的句子保持中文原文，宁可露中文也不改内容。
    """
    value = str(item.get(key) or "").strip()
    if not value:
        return ""
    if str(item.get("kind") or "") in _REVIEW_TASK_KINDS:
        # 合成项（待审/需重审/失败/跳过）的句子是核心拼好的界面文案。
        return _localized_task_copy(item).get(key) or i18n.tr_dynamic(value)
    return i18n.tr_dynamic(value)


def _localized_task_copy(item: dict) -> dict:
    """合成审校项（待审 / 需重审 / 失败 / 跳过）的界面文案。

    发现项的摘要、说明与建议是模型产出，必须保持原样；只有这几类**合成项**
    的句子是核心拼好的界面文案，需要按当前语言重排。返回需要覆盖的字段；
    未覆盖的字段由调用方回落到 ``tr_dynamic`` / 原文。
    """
    kind = str(item.get("kind") or "")
    if kind not in _REVIEW_TASK_KINDS:
        return {}
    if kind == "skipped":
        from folith import workbench_view as _workbench_view

        overrides: dict[str, str] = {}
        code = str(item.get("skip_reason") or "")
        reason = i18n.tr(_workbench_view.skip_reason_label(code)) if code else ""
        if reason:
            summary = i18n.tr(
                "按策略跳过：{v0}。没有独立语义审校结果，不等于审校通过。",
                v0=reason)
            overrides["summary"] = summary
            overrides["reason"] = summary
            overrides["explanation"] = summary
        overrides["recommendation"] = i18n.tr(
            "如需覆盖本段，请重新运行独立审校。")
        return overrides
    return {"recommendation": i18n.tr(
        "重新运行此段审校，生成与当前译文一致的新结果。")}


class ReadingTextBrowser(QTextBrowser):
    """A bounded, content-sized reading column using the current Qt font metrics."""

    def __init__(self) -> None:
        super().__init__()
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._fit_document)
        # The page owns the scrolling (#766): this browser never scrolls on its
        # own, so it shows the whole body and grows inside the outer scroll area.
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().documentLayout().documentSizeChanged.connect(self._schedule_fit)
        self.textChanged.connect(self._schedule_fit)
        self._set_reading_width()

    def _set_reading_width(self) -> None:
        self.setMaximumWidth(max(1, self.fontMetrics().horizontalAdvance("n" * 82)))

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        from PySide6.QtCore import QEvent
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange):
            self._set_reading_width()
            self._schedule_fit()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._schedule_fit()

    def _schedule_fit(self, *_args) -> None:
        if not self._fit_timer.isActive():
            self._fit_timer.start(0)

    def _fit_document(self) -> None:
        """Match the document height exactly; the outer scroll area does the rest.

        It used to cap itself at 420px and fix its height, which both hid long
        bodies behind an inner scrollbar and pushed the whole page's
        ``minimumSizeHint`` up (#766).
        """
        height = int(self.document().size().height() + 2 * self.frameWidth() + 12)
        height = max(self.fontMetrics().lineSpacing() * 2, height)
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)


class ReviewPanel(QWidget):
    """审校队列与详情。"""

    selectionChanged = Signal()
    resolveRequested = Signal(list, str, str)       # finding_ids, action, note
    applySuggestionRequested = Signal(dict, str)    # item, note
    editRequested = Signal(int)                     # segment index
    reviewRequested = Signal(list)                  # segment indexes
    retranslateRequested = Signal(int)
    confirmSourceRequested = Signal(int, str)       # segment index, note
    reviewAllRequested = Signal()
    styleRuleRequested = Signal(dict, str)          # item, note（保存为项目风格规则）
    entityPreviewRequested = Signal(str, str)       # source, target
    entityRepairRequested = Signal(str, str, list)  # source, target, preview
    entityAcceptRequested = Signal(str)             # source
    conceptRequested = Signal()
    batchUnifyRequested = Signal()
    consistencyRepairRequested = Signal()
    #: #289: 审计列表的撤销——面板只发信号（triage 记录键），写状态的是
    #: 窗口层经适配器调用既有核心函数；面板自己不写状态。
    triageRevokeRequested = Signal(str)             # triage record key
    triageToggleRequested = Signal(bool)            # 本任务的自动处理开关
    explainRequested = Signal(dict)                 # #525: 当前条目的只读解读请求
    #: Internal: worker thread -> GUI thread.  Carries ``(ticket, result)`` so a
    #: late answer for a previous selection can be dropped (never touch widgets
    #: from the worker: that is the QPainter lesson from A-129).
    _explainFinished = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._view: dict = {}
        self._items: list[dict] = []
        self._visible: list[dict] = []
        self._row_records: list[dict] = []
        self._list_built = False
        self._list_dirty = False
        self._applied_signature = None
        self._standalone_active = True
        self._page_active_override: bool | None = None
        self._bound_tab: QTabWidget | None = None
        self._selected_id = ""
        self._handled: list[dict] = []
        # #289: 自动处理审计列表（开关关闭时永远是空的，页面与今天一致）。
        self._auto: list[dict] = []
        self._triage_on = False
        # 审计检查器：选择一条自动处理记录只用于「查看/撤销」，不进入人工决定循环。
        self._selected_audit_key = ""
        self._auto_by_key: dict[str, dict] = {}
        self._group_summaries: dict[str, dict] = {}
        self._expanded = dict(GROUP_EXPANDED_BY_DEFAULT)
        # #524/B1: which filter chip is active ("" = cleared: every group open).
        self._filter_key = "must"
        self._initialised = False
        self._group_buttons: dict[str, QPushButton] = {}
        self._busy = False
        # 内嵌原页：另一份 PdfPanel 实例（翻译页那份挂在它自己的分栏里，带不动）。
        self._pdf_ok = False
        self._pdf_closed = False
        self._pdf_index = -1        # 最近定位过的段；不变就不重新渲染一页
        self._pdf_stale = False     # 收起再打开：重新定位一次
        self._state: dict = {}      # 任务状态：定位原文位置用（不每次重读）
        self._advance_hint = ""         # 处置成功后要去的下一项（窗口层消费）

        def button(text: str, icon_name: str, token: str = "text-secondary",
                   name: str = "", *, action: str = "", hint_label: str = "") -> QPushButton:
            # 可省略按钮：审校页的动作按钮在长语言里比窗口的一半还宽（西语
            # "Confirmar y volver a traducir"），用它的 sizeHint 当最小宽度会
            # 把这页的布局最小宽度撑到 1000+（S3-04）。放得下全句、放不下省略
            # 并保留完整悬停提示；排版仍按 sizeHint 折行（FlowRow）。
            if action:
                widget = components.KeyHintButton(text, action, label=hint_label or text)
            else:
                widget = style_module.ElideButton(text)
            widget.setIcon(icons.icon(icon_name, 16, token))
            widget.setIconSize(QSize(16, 16))
            if name:
                style_module.set_button(widget, name)
            return widget

        # ---- 顶部：就绪状态 + 筛选 ------------------------------------------
        self.headline = QLabel("")
        self.headline.setObjectName("reviewHeadline")
        self.headline.setWordWrap(True)
        self.headline.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setProperty("role", "muted")
        self.risk_hint = QLabel("")
        self.risk_hint.setObjectName("reviewRiskHint")
        self.risk_hint.setWordWrap(True)
        self.risk_hint.setProperty("role", "muted")
        self.risk_hint.setVisible(False)
        self.review_all_button = button(i18n.tr('审校全部段落'), "shield-check")
        self.review_all_button.clicked.connect(self.reviewAllRequested.emit)
        self.concept_button = button(i18n.tr('概念决策'), "list")
        self.concept_button.clicked.connect(self.conceptRequested.emit)
        # clicked 只在用户操作时发出；apply() 同步勾选状态不会反过来写任务。
        # #523：模式开关放进右上控制区，状态用文字写明，说明常驻可见。
        from .triage_mode import TriageModeRow
        self.triage_toggle = TriageModeRow()
        self.triage_toggle.setObjectName("reviewTriageToggle")
        self.triage_toggle.toggled.connect(
            lambda checked: self.triageToggleRequested.emit(bool(checked)))
        self.batch_unify_button = button(i18n.tr('批量统一译名（{v0}）', v0=0), "check-circle")
        self.batch_unify_button.clicked.connect(self.batchUnifyRequested.emit)
        batch_guidance = i18n.tr('一次预览并统一多条相同专名的译法；确认前不会改写译文。')
        self.batch_unify_button.setToolTip(batch_guidance)
        self.batch_unify_button.setAccessibleDescription(batch_guidance)
        self.batch_unify_button.setVisible(False)
        self.consistency_repair_button = button(
            i18n.tr('一致性回修…'), "wrench")
        self.consistency_repair_button.clicked.connect(
            self.consistencyRepairRequested.emit)
        repair_guidance = i18n.tr(
            '逐段查看一致性回修建议；确认所选段落后才会改写译文。')
        self.consistency_repair_button.setToolTip(repair_guidance)
        self.consistency_repair_button.setAccessibleDescription(repair_guidance)
        # 窄窗（<1000px）下证据检查器单独做成可切换面板，避免三栏把窗口撑出横向溢出。
        self.evidence_toggle = button(i18n.tr('证据'), "info")
        self.evidence_toggle.setCheckable(True)
        self.evidence_toggle.setChecked(True)
        self._inspector_collapsed = False
        # #767: ``None`` = follow the content (a柱 holding only the same segment
        # count the title already states folds away); True/False = the user has
        # decided and that decision survives item changes and refreshes.
        self._evidence_user_choice: bool | None = None
        self._evidence_rich = False
        self.evidence_toggle.clicked.connect(self._toggle_evidence)
        # 标签复用左栏分组已有的、已翻译的词条，避免引入新 key 后在非中文界面
        # 回落成中文。
        self.overview = style_module.StatStrip([
            ("must", i18n.tr(GROUP_LABELS["must"])),
            ("suggested", i18n.tr(GROUP_LABELS["suggested"])),
            ("auto", i18n.tr("自动处理")),
            ("reference", i18n.tr(GROUP_LABELS["reference"])),
        ])
        self.toolbar = QFrame()
        self.toolbar.setObjectName("qaToolbar")
        top = QVBoxLayout(self.toolbar)
        # #767: two control rows at 10/6 padding cost ~18px of reading height for
        # nothing; the strip and the controls are one block, not two sections.
        top.setContentsMargins(16, 8, 16, 6)
        top.setSpacing(4)
        top.addWidget(self.overview, 0)
        # Readiness is independent of QA counts. Keep the secondary actions on
        # the same row while allowing the status copy to wrap in long languages.
        # 布局一律"先挂空、后填控件"：先填后挂会让 PySide 给每个条目留下
        # QWidgetItem 包装器，面板销毁后残留（tests/qt_layout_item_wrapper_test.py）。
        controls_row = QHBoxLayout()
        controls_row.setSpacing(8)
        top.addLayout(controls_row)
        text_column = QVBoxLayout()
        text_column.setSpacing(2)
        controls_row.addLayout(text_column, 1)
        text_column.addWidget(self.headline)
        text_column.addWidget(self.detail)
        text_column.addWidget(self.risk_hint)
        # 顶栏那排按钮改成可折行的 FlowRow：四颗按钮在长语言里横排会把这页的
        # 最小宽度撑到 1000+，窗口因此拒绝缩到 980 逻辑 px（S3-04）。折行后
        # 最小宽度只取决于最宽的那一颗，按钮文字仍然完整。
        controls_flow = components.FlowRow(spacing=8, fill=False)
        controls_row.addLayout(controls_flow, 0)
        for widget in (self.evidence_toggle, self.review_all_button,
                       self.batch_unify_button, self.consistency_repair_button,
                       self.concept_button):
            controls_flow.addWidget(widget)
        controls_row.addWidget(self.triage_toggle, 0)

        # ---- 左：队列 --------------------------------------------------------
        self.list = QListWidget()
        self.list.setObjectName("reviewQueue")
        self.list.setMinimumWidth(240)
        # 队列项是两行纯文本，超出列宽就省略；开横向滚动条会让 RTL（阿拉伯语）
        # 下的长行把列表撑出可视区，文字贴到窗口边缘。
        self.list.setWordWrap(False)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setAccessibleName(i18n.tr('审校队列'))
        self.list.currentItemChanged.connect(self._current_changed)
        self.empty_label = QLabel("")
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setProperty("role", "muted")

        # ---- 区域 A：决策队列 -------------------------------------------------
        # 用紧凑的分组筛选片 + 行式列表取代手风琴式大按钮；片可点，点某组就把
        # 该组展开、其余收起（仍是同一个 self.list，行为与既有键盘导航一致）。
        self.queue_heading = style_module.SectionLabel(i18n.tr('审校队列'))
        self._filter_chips: dict[str, QPushButton] = {}
        self.queue_area = QFrame()
        self.queue_area.setObjectName("qaQueue")
        queue_layout = QVBoxLayout(self.queue_area)
        queue_layout.setContentsMargins(8, 0, 8, 8)
        queue_layout.setSpacing(8)
        queue_header = QFrame()
        queue_header.setObjectName("qaPanelHeader")
        queue_header.setMinimumHeight(48)
        queue_header_layout = QHBoxLayout(queue_header)
        queue_header_layout.setContentsMargins(8, 10, 8, 10)
        queue_header_layout.addWidget(self.queue_heading)
        queue_layout.addWidget(queue_header)
        # #524: one row, inline counts, elided rather than wrapped.  A FlowRow
        # here made four long translations stack into two rows and pushed the
        # queue list down; FilterChipButton keeps every group visible on one line.
        chip_row = QHBoxLayout()
        chip_row.setContentsMargins(0, 0, 0, 0)
        chip_row.setSpacing(4)
        queue_layout.addLayout(chip_row)
        for key in GROUP_ORDER:
            chip = components.FilterChipButton()
            chip.setSizePolicy(QSizePolicy.Policy.Expanding,
                               QSizePolicy.Policy.Fixed)
            chip.clicked.connect(
                lambda checked=False, name=key: self._filter_clicked(name, checked))
            chip_row.addWidget(chip, 0)
            self._filter_chips[key] = chip
        self._queue_filter = "all"
        self.queue_filter = components.FilterChips([
            ("all", i18n.tr("全部")),
            (review_queues.MUST_REVIEW, i18n.tr("必审")),
            (review_queues.SPOT_CHECK, i18n.tr("抽查")),
            (review_queues.LOW_RISK, i18n.tr("低风险")),
        ])
        self.queue_filter.changed.connect(self._queue_filter_changed)
        self.queue_filter.setAccessibleName(i18n.tr('审校队列筛选'))
        self._queue_shortcuts: dict[str, QShortcut] = {}
        for action, label in platform_ui.REVIEW_QUEUE_ACTIONS:
            key = action.removeprefix("review_queue_")
            key = "all" if key == "all" else (
                review_queues.MUST_REVIEW if key == "must" else
                review_queues.SPOT_CHECK if key == "spot" else review_queues.LOW_RISK)
            chip_button = self.queue_filter.button(key)
            hint = components.KeyHint.html(action)
            if chip_button is not None:
                chip_button.setAccessibleName(i18n.tr(label))
                chip_button.setAccessibleDescription(
                    i18n.tr('切换到{v0}队列', v0=i18n.tr(label)))
                chip_button.setToolTip(
                    i18n.tr('{v0}（{v1}）', v0=i18n.tr(label), v1=hint))
            shortcut = QShortcut(platform_ui.shortcut(action), self)
            shortcut.activated.connect(lambda k=key: self._select_queue(k))
            self._queue_shortcuts[key] = shortcut
        queue_layout.addWidget(self.queue_filter)
        queue_layout.addWidget(self.list, 1)
        queue_layout.addWidget(self.empty_label)
        self.queue_area.setMinimumWidth(250)
        self.queue_area.setMaximumWidth(600)

        # ---- 右：详情 + 动作 -------------------------------------------------
        self.item_title = QLabel("")
        self.item_title.setObjectName("reviewItemTitle")
        self.item_title.setWordWrap(True)
        # Long unbroken titles (identifiers, URLs, long source tokens) must not
        # become the page's minimum width: label layouts ignore a QLabel's
        # unbreakable line when its horizontal policy is Ignored. Full text stays
        # in the tooltip and accessible name.
        self.item_title.setSizePolicy(QSizePolicy.Policy.Ignored,
                                      QSizePolicy.Policy.Preferred)
        self.item_chip = style_module.Chip("", "info")
        self.item_body = ReadingTextBrowser()
        self.item_body.setObjectName("reviewDetail")
        self.item_body.setOpenExternalLinks(False)
        self.item_body.setOpenLinks(False)
        self.item_body.anchorClicked.connect(self._reading_link)
        self.item_body.setSizePolicy(QSizePolicy.Policy.Preferred,
                                     QSizePolicy.Policy.Maximum)
        self.item_body.setAccessibleName(i18n.tr('审校详情'))
        # 区域 C：证据检查器（独立只读面，不与工作区共用一张大卡片）。
        self.evidence_body = QTextBrowser()
        self.evidence_body.setObjectName("reviewEvidence")
        self.evidence_body.setOpenExternalLinks(False)
        self.evidence_body.setAccessibleName(i18n.tr('证据'))
        self.audit_hint = QLabel("")
        self.audit_hint.setWordWrap(True)
        self.audit_hint.setProperty("role", "muted")

        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText(i18n.tr('处理说明（可选）：这次决定的依据'))
        self.note_edit.setAccessibleName(i18n.tr('处理说明'))

        self.source_confirm_box = style_module.CheckBox(
            i18n.tr('我已回看 PDF 原页，确认这段是有效正文'))
        self.source_confirm_box.toggled.connect(self._sync_buttons)
        self.source_note_edit = QLineEdit()
        self.source_note_edit.setPlaceholderText(
            i18n.tr('原文核对依据，例如：原页正文清晰可读，且与前后句连续。'))
        self.source_note_edit.setAccessibleName(i18n.tr('原文核对依据'))
        self.source_note_edit.textChanged.connect(self._sync_buttons)
        self.confirm_source_button = button(
            i18n.tr('确认原文并重新翻译'), "check-circle", "text-on-accent", "primary")
        self.confirm_source_button.clicked.connect(self._emit_confirm_source)

        labels = dict(platform_ui.REVIEW_ACTIONS)
        self.apply_button = button(
            i18n.tr('暂存为候选'), "sliders", "text-on-accent", "primary",
            action="review_apply", hint_label=i18n.tr(labels["review_apply"]))
        self.apply_button.setToolTip(
            i18n.tr('把建议译文暂存为候选并显示差异；采用后才会写入译文'))
        self.apply_button.clicked.connect(self._emit_apply)
        self.open_button = button(
            i18n.tr('确认问题存在'), "alert",
            action="review_open", hint_label=i18n.tr(labels["review_open"]))
        self.open_button.setToolTip(
            i18n.tr('问题是真的，但译文还没改：这一项保持待处理，仍会挡住交付'))
        self.open_button.clicked.connect(
            lambda: self._emit_resolve("confirmed_open"))
        self.confirm_button = button(
            i18n.tr('确认已解决'), "check", "text-on-accent", "primary",
            action="review_confirm", hint_label=i18n.tr(labels["review_confirm"]))
        self.confirm_button.setToolTip(
            i18n.tr('当前译文已经满足这一项要求（不修改译文）'))
        self.confirm_button.clicked.connect(
            lambda: self._emit_resolve("human_fixed"))
        # #897: 「确认已解决」不修改译文，却会结束一项阻断；单击即生效太容易误触。
        # 用内联二次确认（4 秒）而不是撤销：确认会直接写入核心人工记录，撤销需要
        # 反向撤销一条已提交的审计记录，容易让门禁与记录不一致；二次确认在提交前
        # 拦住误触，也不打断键盘连续处理。
        self._confirm_armed_id: str | None = None
        self._confirm_hint_before: str | None = None
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setSingleShot(True)
        self._confirm_timer.setInterval(4000)
        self._confirm_timer.timeout.connect(self._reset_confirm_arm)
        self.preserve_button = button(
            i18n.tr('保留当前译文'), "shield-check",
            action="review_keep", hint_label=i18n.tr(labels["review_keep"]))
        self.preserve_button.setToolTip(
            i18n.tr('这次不改：驳回这一项或接受它的风险，并记录理由'))
        self.preserve_button.clicked.connect(
            lambda: self._emit_resolve("preserved"))
        self.edit_button = button(
            i18n.tr('修改译文'), "translate",
            action="review_edit", hint_label=i18n.tr(labels["review_edit"]))
        self.edit_button.clicked.connect(self._emit_edit)
        self.next_button = button(
            i18n.tr('下一项'), "chevron-right",
            action="review_next", hint_label=i18n.tr(labels["review_next"]))
        self.next_button.clicked.connect(lambda: self._advance_to_next_item())
        self.review_button = button(i18n.tr('审校本段'), "shield-check")
        self.review_button.clicked.connect(self._emit_review)
        self.retranslate_button = button(i18n.tr('重译本段'), "refresh")
        self.retranslate_button.clicked.connect(self._emit_retranslate)
        # 风格类问题：把这条建议确认成项目风格规则，以后的任务也按它译。
        # 这是人的决定，不是 AI 动作，所以不用星芒（F17）。
        self.style_rule_button = button(i18n.tr('保存为项目风格规则…'), "sliders")
        self.style_rule_button.clicked.connect(
            lambda: self.styleRuleRequested.emit(self.selected_item() or {},
                                                 self.note_edit.text().strip()))
        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setProperty("role", "muted")
        # #524: keycaps live next to their own action buttons (single source:
        # platform_ui.REVIEW_ACTIONS). ``shortcut_hint`` is kept as the action
        # bar alias for compatibility with existing introspection/tests.
        self._hint_cells: dict[str, components.KeyHint] = {
            action: button.key_hint for action, button in (
                ("review_next", self.next_button),
                ("review_apply", self.apply_button),
                ("review_open", self.open_button),
                ("review_confirm", self.confirm_button),
                ("review_keep", self.preserve_button),
                ("review_edit", self.edit_button),
            )
        }

        # 动作按钮会折行：俄语/西语/阿拉伯语的按钮文字比中文长得多，固定一行会把
        # 整页撑到 2600px 宽（默认窗口只有 1180px），右半列被裁掉。
        self.audit_revoke_button = button(i18n.tr('撤销自动处理'), "refresh")
        self.audit_revoke_button.setToolTip(i18n.tr(
            '撤销这条自动处理结论；撤销会暂存撤回候选，仍需采用才会改正文。'))
        self.audit_revoke_button.clicked.connect(self._emit_audit_revoke)
        self.audit_revoke_button.setVisible(False)
        # 名字译法不一：同一个部件（与「检查与修复」抽屉共用），代替逐段的动作行。
        self.conflict = NameConflictWidget()
        self.conflict.previewRequested.connect(self.entityPreviewRequested.emit)
        self.conflict.repairRequested.connect(self.entityRepairRequested.emit)
        self.conflict.acceptRequested.connect(self.entityAcceptRequested.emit)
        self.conflict.locateRequested.connect(self._locate_segment)
        self.conflict.setVisible(False)

        # 原页：与翻译页同一个部件，收起后可用标题行里的「原页」再打开。
        self.pdf = pdf_panel_module.PdfPanel()
        self.pdf.setMinimumWidth(280)
        self.pdf.closeRequested.connect(self._close_source)
        self.pdf.setVisible(False)
        self.source_button = button(i18n.tr('原页'), "eye")
        self.source_button.setVisible(False)
        self.source_button.clicked.connect(self._open_source)

        workspace_header = QFrame()
        workspace_header.setObjectName("qaPanelHeader")
        workspace_header.setMinimumHeight(48)
        title_row = QHBoxLayout(workspace_header)
        title_row.setContentsMargins(0, 10, 0, 10)
        title_row.addWidget(self.item_title, 1)
        title_row.addWidget(self.source_button, 0, Qt.AlignmentFlag.AlignTop)
        title_row.addWidget(self.item_chip, 0, Qt.AlignmentFlag.AlignTop)

        self.action_bar = QFrame()
        self.action_bar.setObjectName("qaActionBar")
        action_layout = QVBoxLayout(self.action_bar)
        action_layout.setContentsMargins(0, 12, 0, 12)
        action_layout.setSpacing(8)
        action_layout.addWidget(self.note_edit)
        action_row = components.FlowRow(spacing=6, fill=False)
        action_layout.addLayout(action_row)
        for widget in (self.next_button, self.apply_button, self.edit_button,
                       self.confirm_button, self.confirm_source_button,
                       self.review_button, self.audit_revoke_button):
            action_row.addWidget(widget)
        alternative_row = components.FlowRow(spacing=6, fill=False)
        action_layout.addLayout(alternative_row)
        for widget in (self.open_button, self.preserve_button,
                       self.retranslate_button, self.style_rule_button):
            alternative_row.addWidget(widget)
        action_layout.addWidget(self.hint)
        self.shortcut_hint = self.action_bar
        self.shortcut_hint.setAccessibleName(i18n.tr('键盘快捷键：{v0}', v0=' · '.join(
            f"{i18n.tr(label)} ({self._hint_cells[action].text()})"
            for action, label in platform_ui.REVIEW_ACTIONS)))

        # ---- 区域 B：译文工作区（中间，视觉中心；右侧可并排原页）---------------
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        self.workspace_area = QFrame()
        self.workspace_area.setObjectName("qaWorkspace")
        workspace = QVBoxLayout(self.workspace_area)
        workspace.setContentsMargins(16, 0, 16, 0)
        workspace.setSpacing(0)
        workspace.addWidget(workspace_header)
        work_split = QHBoxLayout()
        workspace.addLayout(work_split, 1)
        work_split.setContentsMargins(0, 12, 0, 12)
        work_split.setSpacing(14)
        # 详情区纵向滚动（#766）：候选项与改动预览可以有任意长，都不再抬高整页
        # 的最小高度——否则主窗口会被锁在笔记本屏幕之上，「确认」被顶出屏外。
        # 动作栏在滚动区之外（见下面的 workspace.addWidget(self.action_bar)），
        # 所以无论内容多长，「确认」都停在可视区底部。
        content = QWidget()
        content.setObjectName("qaReviewContent")
        content_column = QVBoxLayout(content)
        content_column.setContentsMargins(0, 0, 0, 0)
        content_column.setSpacing(10)
        content_column.addWidget(self.item_body, 0)
        # 术语决定控件紧跟在文本之后：决定与它所影响的译文保持就近。
        content_column.addWidget(self.conflict)
        content_column.addWidget(self.source_confirm_box)
        content_column.addWidget(self.source_note_edit)
        content_column.addStretch(1)
        self.content_scroll = QScrollArea()
        self.content_scroll.setObjectName("qaReviewScroll")
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # The themed content canvas paints the space outside the reading column.
        self.content_scroll.viewport().setAutoFillBackground(False)
        self.content_scroll.setWidget(content)
        work_split.addWidget(self.content_scroll, 2)
        work_split.addWidget(self.pdf, 1)
        workspace.addWidget(self.action_bar)

        # ---- 区域 C：证据检查器（右侧，独立只读面）------------------------------
        self.evidence_title = style_module.SectionLabel(i18n.tr('证据'))
        self.evidence_area = QFrame()
        self.evidence_area.setObjectName("qaEvidence")
        evidence_layout = QVBoxLayout(self.evidence_area)
        evidence_layout.setContentsMargins(12, 0, 12, 12)
        evidence_layout.setSpacing(8)
        evidence_header = QFrame()
        evidence_header.setObjectName("qaPanelHeader")
        evidence_header.setMinimumHeight(48)
        evidence_header_layout = QHBoxLayout(evidence_header)
        evidence_header_layout.setContentsMargins(4, 10, 4, 10)
        evidence_header_layout.addWidget(self.evidence_title)
        # #525：只在用户点击时才跑，绝不自动、绝不批量；结果只读展示。
        # #594/CX-09: the full click->provider->result chain is not wired yet.
        # Keep the core module and tests, but hide the入口 until it is complete.
        self.ai_explain_button = button(i18n.tr('AI 解读'), "sparkles")
        self.ai_explain_button.clicked.connect(self._explain_selected)
        # #525: the entry is live again now that the click -> provider -> result
        # chain exists (the panel still never calls a model itself: it asks the
        # injected explainer, which the view layer wires to the review connection).
        self.ai_explain_button.setToolTip(i18n.tr("只解释当前选中的问题，不改动译文"))
        evidence_header_layout.addStretch(1)
        evidence_header_layout.addWidget(self.ai_explain_button)
        self._ai_explain_cache = None
        self._explainer = None
        self._explain_ticket = 0
        self._explain_finished = self._explainFinished
        self._explain_finished.connect(self._apply_explanation)
        evidence_layout.addWidget(evidence_header)
        evidence_layout.addWidget(self.evidence_body, 1)

        # #525：只读解读结果。默认隐藏，点击后出现；失败时给原因与「重试」，
        # 成功时可复制。它不写任务状态、不产生任何决定。
        self.explain_area = QFrame()
        self.explain_area.setObjectName("qaExplain")
        explain_layout = QVBoxLayout(self.explain_area)
        explain_layout.setContentsMargins(12, 8, 12, 8)
        explain_layout.setSpacing(6)
        self.explain_status = QLabel("")
        self.explain_status.setWordWrap(True)
        explain_layout.addWidget(self.explain_status)
        self.explain_text = QTextBrowser()
        self.explain_text.setOpenExternalLinks(False)
        self.explain_text.setVisible(False)
        explain_layout.addWidget(self.explain_text, 1)
        explain_actions = QHBoxLayout()
        explain_actions.setContentsMargins(0, 0, 0, 0)
        # Attach before filling: a sub-layout that is added after its widgets
        # produces parentless (stale) wrappers on some Qt versions.
        explain_layout.addLayout(explain_actions)
        self.explain_retry = button(i18n.tr('重试'), "refresh")
        self.explain_retry.clicked.connect(lambda: self._explain_selected(force=True))
        self.explain_retry.setVisible(False)
        self.explain_copy = button(i18n.tr('复制'), "copy")
        self.explain_copy.clicked.connect(self._copy_explanation)
        self.explain_copy.setVisible(False)
        explain_actions.addStretch(1)
        explain_actions.addWidget(self.explain_copy)
        explain_actions.addWidget(self.explain_retry)
        self.explain_area.setVisible(False)
        evidence_layout.addWidget(self.explain_area)
        evidence_layout.addWidget(self.audit_hint)
        self.evidence_area.setMinimumWidth(180)
        self.evidence_area.setMaximumWidth(320)

        # 队列与详情装在一个容器里：审校队列整个是空的时，它整体让位给一个空状态
        # （设计审校 40 号 4.1：不再画五个 0 计数的筛选、一个空列表和一块空白详情）。
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        self.content = QWidget()
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(12)
        content_layout.addWidget(self.toolbar)
        body = QHBoxLayout()
        content_layout.addLayout(body, 1)
        body.setSpacing(12)
        body.addWidget(self.queue_area, 0)
        body.addWidget(self.workspace_area, 2)
        body.addWidget(self.evidence_area, 0)
        self.empty_state = style_module.EmptyState(icon="shield-check", page=True,
                                                   action=i18n.tr('审校全部段落'))
        self.empty_state.actionTriggered.connect(self.reviewAllRequested.emit)
        self.empty_state.setVisible(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(self.content, 1)
        layout.addWidget(self.empty_state, 1)

        # 键盘连续处理（issue #98）：看 → 决定 → 下一项不离开键盘。守卫只挂
        # 在快捷键上：焦点在文本输入里（正在写备注）时不触发；按钮点击不走
        # 这个守卫——全局焦点在段编辑器里时点按钮必须照常生效。
        self._shortcut_buttons = {
            "apply": self.apply_button, "open": self.open_button,
            "confirm": self.confirm_button, "keep": self.preserve_button,
            "edit": self.edit_button,
        }

        def handler(button):
            def run():
                if not self._typing() and not button.isHidden():
                    button.click()
            return run

        self._shortcut_handlers = {"next": self._goto_next_item}
        self._shortcut_handlers.update({key: handler(button)
                                        for key, button in self._shortcut_buttons.items()})
        self._shortcuts = {}
        # C-59: bind by action ID, never by tuple order.
        handler_by_action = {
            "review_next": "next", "review_apply": "apply", "review_open": "open",
            "review_confirm": "confirm", "review_keep": "keep", "review_edit": "edit",
        }
        for action in (a for a, _ in platform_ui.REVIEW_ACTIONS):
            shortcut = QShortcut(platform_ui.shortcut(action), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(self._shortcut_handlers[handler_by_action[action]])
            self._shortcuts[handler_by_action[action]] = shortcut
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._sync_shortcut_focus)
        self._sync_shortcut_focus()

        self._render_detail()
        self._sync_accessibility()

    def _bind_tab_widget(self) -> None:
        if self._bound_tab is not None:
            return
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QTabWidget):
                self._bound_tab = parent
                try:
                    parent.currentChanged.connect(self._on_tab_current_changed)
                except RuntimeError:
                    self._bound_tab = None
                return
            parent = parent.parentWidget()

    def _on_tab_current_changed(self, _index: int) -> None:
        if self._is_page_active():
            self._flush_pending_list()

    def _is_page_active(self) -> bool:
        override = self._page_active_override
        if override is not None:
            return override
        self._bind_tab_widget()
        if self._bound_tab is not None:
            current = self._bound_tab.currentWidget()
            if current is self:
                return True
            return bool(current is not None and current.isAncestorOf(self))
        return self._standalone_active

    def set_page_active(self, active: bool) -> None:
        """Explicitly mark the review page active/inactive (used by hosts/tests)."""
        self._page_active_override = bool(active)
        if active:
            self._flush_pending_list()

    def follow_host_page(self) -> None:
        """Drop the explicit page-active override and follow the host tab again."""
        self._page_active_override = None

    def _flush_pending_list(self) -> None:
        if not self._is_page_active() or not self._list_dirty:
            return
        signature = _view_signature(self._view, busy=self._busy)
        if self._list_built and signature == self._applied_signature:
            self._list_dirty = False
            return
        self._applied_signature = signature
        self._rebuild_list()
        self._list_built = True
        self._list_dirty = False

    def event(self, event) -> bool:  # noqa: N802 - Qt override
        etype = event.type()
        if etype == QEvent.Type.ParentChange:
            result = super().event(event)
            self._bind_tab_widget()
            return result
        if etype == QEvent.Type.Show:
            self._standalone_active = True
            result = super().event(event)
            self._bind_tab_widget()
            if self._is_page_active():
                self._flush_pending_list()
            return result
        if etype == QEvent.Type.Hide:
            if self._bound_tab is None:
                self._standalone_active = False
            return super().event(event)
        return super().event(event)

    def hide(self) -> None:  # noqa: N802 - Qt override
        if getattr(self, "_bound_tab", None) is None:
            self._standalone_active = False
        super().hide()

    def _sync_accessibility(self) -> None:
        """把工具提示里的语义补成辅助描述，并固定详情区的 Tab 顺序。

        Qt 的默认顺序是**创建顺序**（备注框建于来源核对字段之前），键盘用户从
        处理说明按 Tab 会跳回上方的勾选框。这里按界面从上到下的阅读顺序重排；
        隐藏的控件由 Qt 自动跳过。
        """
        for widget, action in ((self.apply_button, "review_apply"),
                               (self.open_button, "review_open"),
                               (self.confirm_button, "review_confirm"),
                               (self.preserve_button, "review_keep"),
                               (self.edit_button, "review_edit"),
                               (self.next_button, "review_next")):
            detail = widget.toolTip() or widget.text()
            widget.setAccessibleDescription(
                f"{detail} ({self._hint_cells[action].text()})")
        self.list.setAccessibleDescription(self.shortcut_hint.accessibleName())
        self.setAccessibleName(i18n.tr('审校工作台'))
        chain = (self.list, self.source_confirm_box, self.source_note_edit,
                 self.note_edit, self.apply_button, self.open_button,
                 self.confirm_button, self.preserve_button,
                 self.confirm_source_button, self.review_button,
                 self.edit_button, self.retranslate_button,
                 self.style_rule_button)
        for current, following in zip(chain, chain[1:]):
            QWidget.setTabOrder(current, following)

    # ================= 数据 =================
    def view(self) -> dict:
        """最近一次 `apply` 收到的视图（阶段步骤条与它共用同一份审校投影）。"""
        return self._view

    def bind_job(self, job_id: str) -> None:
        """Clear the one-shot triage feedback when the task changes (C-46)."""
        current = getattr(self, "_feedback_job", "")
        if current and job_id != current:
            self.triage_toggle.clear_feedback()
            self._triage_feedback_state = None
        self._feedback_job = job_id

    def apply(self, view: dict, *, busy: bool = False) -> None:
        """用新的视图模型重画队列；保持当前选中项（按稳定标识）。"""
        # A refresh must not leave a first click armed while the prompt is redrawn
        # (R5-4 B3): re-arm after the refresh if the user still wants to confirm.
        self._reset_confirm_arm()
        previous_item = self.selected_item()
        self._view = view or {}
        self._reset_explanation()
        if self._view.get("job_id"):
            self.bind_job(str(self._view["job_id"]))
        self._busy = busy
        self.concept_button.setEnabled(not busy)
        # 批量统一按钮：有 ≥2 条符合默认勾选条件的未处理 entity_conflict 才显示。
        from .batch_unify_dialog import should_default_check
        entities = list(self._view.get("entities") or [])
        eligible_count = sum(1 for e in entities if should_default_check(e)[0])
        self.batch_unify_button.setText(
            i18n.tr('批量统一译名（{v0}）', v0=eligible_count))
        self.batch_unify_button.setVisible(eligible_count >= 2)
        self.batch_unify_button.setEnabled(not busy)
        self.consistency_repair_button.setEnabled(not busy)
        self._items = list(self._view.get("queue_items") or [])
        self._handled = list(self._view.get("handled_items") or [])
        # #289: 审计列表。开关关闭时视图里没有 `auto_handled_items` 这个键，
        # 下面的列表就是空的，页面渲染与今天完全一致。
        self._triage_on = bool(self._view.get("qa_triage_enabled"))
        previous = getattr(self, "_triage_feedback_state", None)
        self.triage_toggle.setChecked(self._triage_on)
        self.triage_toggle.setEnabled(not busy)
        # #523：切换后当次刷新给出可见结果；同一状态的后续轮询不重复刷提示。
        if previous is not None and previous != self._triage_on and not busy:
            if self._triage_on:
                self.triage_toggle.show_result(int(
                    (self._view.get("group_counts") or {}).get("auto") or 0))
            else:
                self.triage_toggle.show_disabled_notice()
        self._triage_feedback_state = self._triage_on
        self._auto = [item for item in (self._view.get("auto_handled_items") or [])]
        self._auto_by_key = {
            str(item.get("triage_record_key")): item for item in self._auto
            if item.get("triage_record_key")}
        # 程序自己拥有、但可能被选中的审计记录在刷新后要重新解析：键还在就沿用。
        if self._selected_audit_key not in self._auto_by_key:
            self._selected_audit_key = ""
        # RTL：整块面板按界面语言镜像（三栏的顺序、对齐、阅读方向都跟着走）。
        _rtl = i18n.language().startswith("ar")
        if bool(self.list.property("rtl")) != _rtl:
            self.list.setProperty("rtl", _rtl)
            style_module.repolish(self.list)
        self.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if _rtl else Qt.LayoutDirection.LeftToRight)
        self._group_summaries = {
            str(group.get("group_id") or ""): dict(group)
            for group in (self._view.get("finding_groups") or [])}
        readiness = self._view.get("readiness") or {}
        headline, detail = _coverage_texts(self._view)
        # 投影里的中文来自 folith/workbench_view.py（业务层，不走 Qt 的 tr）：
        # 显示前过一遍 tr_dynamic，外语界面才不会露中文。
        self.headline.setText(i18n.tr_dynamic(headline))
        self.detail.setText(detail)
        risk_text = _risk_summary_text(self._view)
        self.risk_hint.setText(risk_text)
        self.risk_hint.setToolTip(_risk_tooltip(self._view))
        self.risk_hint.setAccessibleName(risk_text)
        self.risk_hint.setVisible(bool(risk_text))
        counts = self._group_counts()
        self._sync_overview(counts)
        self._sync_filter_chips(counts)
        if not self._initialised:
            # 第一次打开：有「必须处理」就只展开它；没有就把第一个非空组展开，
            # 免得左栏看起来是空的。审计组永远不参与这个回退——它默认收起，
            # 收起不等于看不见：组头计数与页脚的总数守恒都在。
            self._initialised = True
            if not counts.get("must"):
                first = next((key for key in GROUP_ORDER
                              if key != "auto" and counts.get(key)), "")
                if first:
                    self._expanded = {key: key == first for key in GROUP_ORDER}
                elif 0 < int(counts.get("auto") or 0) <= AUDIT_AUTO_EXPAND_LIMIT:
                    # 只有审计项时别让详情区空着：展开「已自动处理」，让这些记录
                    # 仍然一眼可达（默认收起只为让步于人工队列，不是要把它们藏起来）。
                    # 数量很大时仍保持收起，避免一打开就构建几百张卡片。
                    self._expanded = {key: key == "auto" for key in GROUP_ORDER}
        # 最后一项转入记录后保留其上下文，可以直接回到译文纠正误判。
        if (previous_item and not previous_item.get("handled") and not counts.get("must")
                and any(row.get("id") == self._selected_id for row in self._handled)):
            if counts.get("suggested"):
                self._expanded["suggested"] = True
            else:
                self._expanded["reference"] = True
        active = [key for key in GROUP_ORDER if self._expanded.get(key)]
        self._filter_key = active[0] if len(active) == 1 else ""
        if self._is_page_active():
            signature = _view_signature(self._view, busy=busy)
            if self._list_built and signature == self._applied_signature:
                self._list_dirty = False
            else:
                self._applied_signature = signature
                self._rebuild_list()
                self._list_built = True
                self._list_dirty = False
        else:
            self._list_dirty = True
        self._sync_review_queues()
        self._sync_empty(readiness)
        self._sync_shortcut_hint()

    def _item_kind(self, item: dict) -> str:
        """Which shortcut family applies to this item (#767)."""
        if not item:
            return ""
        if item.get("triage_record_key"):
            return "audit"
        return "conflict" if self._entity_for(item) else "finding"

    def _sync_shortcut_hint(self) -> None:
        """Show only the keycaps that act on the selected item (#767)."""
        kind = self._item_kind(self.selected_item())
        buttons = {
            "review_next": self.next_button,
            "review_apply": self.apply_button,
            "review_open": self.open_button,
            "review_confirm": self.confirm_button,
            "review_keep": self.preserve_button,
            "review_edit": self.edit_button,
        }
        next_available = (kind in _HINT_ACTION_SCOPES.get("review_next", ())
                          and bool(self._next_item_id()))
        self.next_button.setVisible(next_available)
        hints = []
        for action, cap in self._hint_cells.items():
            button = buttons[action]
            available = (next_available if action == "review_next" else
                         (not button.isHidden() and button.isEnabled()))
            visible = available and kind in _HINT_ACTION_SCOPES.get(action, ())
            cap.setVisible(visible)
            if visible:
                hints.append(cap.text() + " " + button.text())
        self.action_bar.setVisible(bool(hints) or not self.audit_revoke_button.isHidden())
        self.list.setAccessibleDescription(" · ".join(hints))
        self._sync_shortcut_focus()

    def _sync_empty(self, readiness: dict) -> None:
        """队列整个是空的：整页换成一个空状态，最多一个动作。

        #289: 人工队列空但审计列表非空时**不算空**——审计项必须仍然可达，
        不能整页换成空状态把它们藏起来。
        """
        empty = not self._items and not self._handled and not self._auto
        self.content.setVisible(not empty)
        if not empty:
            self.empty_state.setVisible(False)
            return
        status = str(readiness.get("status") or "")
        title, hint = _coverage_texts(self._view)
        title = title or i18n.tr('尚未审校')
        # 审校已完成：没有要做的事，就不给按钮。
        self.empty_state.set_text(title, hint)
        coverage_complete = readiness.get("coverage_complete")
        if coverage_complete is None:
            coverage_complete = status == "current" and not readiness.get("skipped_count")
        done = status == "not_required" or (
            bool(readiness.get("ready")) and bool(coverage_complete))
        self.empty_state.set_action("" if done else i18n.tr('审校全部段落'))
        self.empty_state.setEnabled(not self._busy)

    def _group_counts(self) -> dict:
        counts = self._view.get("group_counts") or {}
        if counts:
            return {key: int(counts.get(key) or 0) for key in GROUP_ORDER}
        rows = list(self._items) + list(self._handled)
        result = {key: sum(self._group_of(item) == key for item in rows)
                  for key in GROUP_ORDER}
        result["auto"] = len(self._auto)
        return result

    def _sync_overview(self, counts: dict) -> None:
        """把分组计数投到顶部指标条。数字全部来自投影；分诊关闭时「已自动处理」
        写「未启用」，不把停用的能力显示成 0。需要处理的非零值用危险色挑出来。"""
        self.overview.set_value(
            "must", int(counts.get("must") or 0),
            emphasis="danger" if counts.get("must") else "default")
        self.overview.set_value("suggested", int(counts.get("suggested") or 0))
        # #767: with the feature off, "自动处理（审计） 未启用" said the same thing
        # as the switch's own 「自动处理（实验）：关」 two rows below.  The cell (and
        # its hairline separator) folds away instead of repeating it.
        self._set_overview_cell_visible("auto", self._triage_on)
        if self._triage_on:
            self.overview.set_value("auto", int(counts.get("auto") or 0))
        self.overview.set_value("reference", int(counts.get("reference") or 0))

    def _set_overview_cell_visible(self, key: str, visible: bool) -> None:
        """Hide one stat cell together with the separator in front of it."""
        cell = self.overview.cell(key)
        if cell is None:
            return
        layout = self.overview.layout()
        if layout is None:
            cell.setVisible(visible)
            return
        index = layout.indexOf(cell)
        if index > 0:
            item = layout.itemAt(index - 1)
            separator = item.widget() if item is not None else None
            if separator is not None and separator.objectName() == "statSeparator":
                separator.setVisible(visible)
        cell.setVisible(visible)

    def _sync_review_queues(self) -> None:
        routes = self._view.get("review_queues") or {}
        counts = routes.get("counts") or {}
        for key, label in (("all", "全部"), (review_queues.MUST_REVIEW, "必审"),
                           (review_queues.SPOT_CHECK, "抽查"),
                           (review_queues.LOW_RISK, "低风险")):
            button = self.queue_filter.button(key)
            if button is not None:
                button.setText(f"{i18n.tr(label)} {int(counts.get(key) or 0)}")

    def _queue_filter_changed(self, key: str) -> None:
        self._queue_filter = key or "all"
        self._rebuild_list()

    def _select_queue(self, key: str) -> None:
        button = self.queue_filter.button(key)
        if button is not None:
            button.click()

    def _group_of(self, item: dict) -> str:
        group = str(item.get("list_group") or "")
        if group in GROUP_ORDER:
            return group
        if item.get("handled"):
            return "reference"
        if item.get("kind") == "skipped":
            return "reference"
        if item.get("kind") in _REVIEW_TASK_KINDS:
            return "must"
        return {"pending": "must", "rereview": "must",
                "suggested": "suggested"}.get(str(item.get("filter_group") or ""),
                                              "reference")

    @staticmethod
    def _sorted(rows: list[dict]) -> list[dict]:
        return sorted(rows, key=lambda item: (
            item.get("priority", 9),
            item.get("segment_index") if isinstance(item.get("segment_index"), int) else 10**9,
            str(item.get("id") or "")))

    def _list_specs(self) -> list[dict]:
        queue_filter = getattr(self, "_queue_filter", "all")
        items = [item for item in self._items
                 if queue_filter == "all"
                 or item.get("review_queue") == queue_filter]
        handled = [] if queue_filter != "all" else self._handled
        audit = [] if queue_filter != "all" else self._auto
        buckets: dict[str, list[dict]] = {key: [] for key in GROUP_ORDER}
        for item in items:
            buckets[self._group_of(item)].append(item)
        for item in handled:
            buckets["reference"].append(item)
        buckets["auto"] = list(audit)
        for key, rows in buckets.items():
            if key != "auto":
                buckets[key] = self._sorted(rows)
        specs: list[dict] = []
        occurrences: dict[tuple[str, str], int] = {}

        def add_spec(kind: str, base_key: str, fingerprint: object, *,
                     item: dict | None = None, group: str = "",
                     count: int = 0, visible: bool = False,
                     audit_key: str = "",
                     payload: tuple[str, str] | None = None) -> None:
            occurrence = occurrences.get((kind, base_key), 0)
            occurrences[(kind, base_key)] = occurrence + 1
            specs.append({
                "kind": kind, "key": (kind, base_key, occurrence),
                "fingerprint": fingerprint, "item": item, "group": group,
                "count": count, "visible": visible, "audit_key": audit_key,
                "payload": payload,
            })

        for key in GROUP_ORDER:
            rows = buckets[key]
            if not rows:
                continue
            header_fp = _stable_digest((
                key, len(rows), bool(self._expanded[key]), i18n.language(),
                self._view.get("triage_stats") if key == "auto" else None))
            add_spec("header", key, header_fp, group=key, count=len(rows))
            if not self._expanded[key]:
                continue
            for item in rows:
                if key == "auto":
                    record_key = str(item.get("triage_record_key") or "")
                    add_spec("audit", record_key,
                             _stable_digest((i18n.language(), item)),
                             item=item, group=key, audit_key=record_key)
                else:
                    item_id = str(item.get("id") or "")
                    text, accessible = self._card_payload(item)
                    add_spec("card", item_id,
                             (item_id, text, accessible),
                             item=item, group=key, visible=True,
                             payload=(text, accessible))
        return specs

    def _insert_spec_row(self, row: int, spec: dict) -> None:
        if spec["kind"] == "header":
            entry, button = self._add_group_header(
                spec["group"], spec["count"], row=row)
            record = {
                "key": spec["key"], "kind": "header", "group": spec["group"],
                "fingerprint": spec["fingerprint"], "item": entry,
                "widget": button,
            }
        elif spec["kind"] == "audit":
            entry, card = self._add_audit_card(spec["item"], row=row)
            record = {
                "key": spec["key"], "kind": "audit",
                "audit_key": spec["audit_key"],
                "fingerprint": spec["fingerprint"], "item": entry,
                "widget": card,
            }
        else:
            entry = self._add_card(
                spec["item"], row=row, payload=spec.get("payload"))
            record = {
                "key": spec["key"], "kind": "card",
                "fingerprint": spec["fingerprint"], "item": entry,
                "widget": None,
            }
        self._row_records.insert(row, record)

    def _remove_row(self, row: int) -> None:
        record = self._row_records.pop(row)
        item = record.get("item")
        widget = record.get("widget")
        if widget is not None:
            try:
                self.list.removeItemWidget(item)
            except RuntimeError:
                pass
        self.list.takeItem(row)
        if record.get("kind") == "header" \
                and self._group_buttons.get(record.get("group")) is widget:
            self._group_buttons.pop(record.get("group"), None)

    def _update_group_header(self, record: dict, spec: dict) -> None:
        button = record.get("widget")
        if button is not None:
            self._configure_group_header(button, spec["group"], spec["count"])
            self._group_buttons[spec["group"]] = button
        record["fingerprint"] = spec["fingerprint"]

    def _update_card(self, record: dict, spec: dict) -> None:
        text, accessible = spec["payload"]
        entry = record["item"]
        entry.setText(text)
        entry.setToolTip(text)
        entry.setData(Qt.ItemDataRole.UserRole, spec["item"].get("id"))
        entry.setData(Qt.ItemDataRole.AccessibleTextRole, accessible)
        record["fingerprint"] = spec["fingerprint"]

    def _rebuild_list(self) -> None:
        specs = self._list_specs()
        previous_selected = getattr(self, "_selected_id", "")
        previous_audit = getattr(self, "_selected_audit_key", "")
        was_blocked = self.list.signalsBlocked()
        self.list.blockSignals(True)
        try:
            consistent = len(self._row_records) == self.list.count()
            if consistent:
                for position, record in enumerate(self._row_records):
                    if record.get("item") is not self.list.item(position):
                        consistent = False
                        break
            if not consistent:
                self.list.clear()
                self._group_buttons.clear()
                self._row_records = []
                for spec in specs:
                    self._insert_spec_row(len(self._row_records), spec)
            else:
                wanted_keys = {spec["key"] for spec in specs}
                for position in range(len(self._row_records) - 1, -1, -1):
                    if self._row_records[position]["key"] not in wanted_keys:
                        self._remove_row(position)
                for position, spec in enumerate(specs):
                    if position < len(self._row_records) \
                            and self._row_records[position]["key"] == spec["key"]:
                        record = self._row_records[position]
                        if record["fingerprint"] != spec["fingerprint"]:
                            if spec["kind"] == "header":
                                self._update_group_header(record, spec)
                            elif spec["kind"] == "card":
                                self._update_card(record, spec)
                            else:
                                self._remove_row(position)
                                self._insert_spec_row(position, spec)
                        continue
                    found = next(
                        (candidate for candidate in range(
                            position + 1, len(self._row_records))
                         if self._row_records[candidate]["key"] == spec["key"]),
                        None)
                    if found is not None:
                        self._remove_row(found)
                    self._insert_spec_row(position, spec)
                while len(self._row_records) > len(specs):
                    self._remove_row(len(self._row_records) - 1)
            self._visible = [spec["item"] for spec in specs if spec["visible"]]
            wanted = previous_selected
            row = next((position for position, item in enumerate(self._visible)
                        if item.get("id") == wanted),
                       0 if self._visible else -1)
            audit_row = None
            if previous_audit:
                audit_row = next(
                    (position for position, record in enumerate(self._row_records)
                     if record.get("kind") == "audit"
                     and record.get("audit_key") == previous_audit), None)
            if audit_row is not None:
                self.list.setCurrentRow(audit_row)
                new_selected = ""
                new_audit = previous_audit
            else:
                if self._visible:
                    self.list.setCurrentRow(self._list_row(row))
                else:
                    self.list.setCurrentRow(-1)
                new_selected = (str(self._visible[row].get("id"))
                                if 0 <= row < len(self._visible) else "")
                new_audit = ""
            if new_selected != previous_selected or new_audit != previous_audit:
                self._reset_explanation()
            self._selected_id = new_selected
            self._selected_audit_key = new_audit
        finally:
            self.list.blockSignals(was_blocked)
        self.empty_label.setVisible(not self._visible and not (
            self._expanded["auto"] and self._auto
            and getattr(self, "_queue_filter", "all") == "all"))
        self.empty_label.setText(
            i18n.tr('这一队没有项目。')
            if getattr(self, "_queue_filter", "all") != "all"
            else i18n.tr('展开分组查看其中的项目。')
            if self._items or self._handled or self._auto
            else i18n.tr('审校队列是空的：没有需要人工处理的项目。'))
        self._sync_filter_chips(self._group_counts())
        self._render_detail()
        self._sync_shortcut_hint()

    def _configure_group_header(self, button: QPushButton, key: str, count: int) -> None:
        expanded = self._expanded[key]
        label = i18n.tr(GROUP_LABELS[key])
        text = f"{label} · {count}"
        button.setText(text)
        button.setAccessibleName(text)
        button.setAccessibleDescription(
            i18n.tr("已展开，按空格或回车收起") if expanded
            else i18n.tr("已收起，按空格或回车展开"))
        button.setChecked(expanded)
        button.setIcon(icons.icon("chevron-down" if expanded else "chevron-right",
                                  13, "text-muted"))
        if key == "auto":
            stats = self._view.get("triage_stats") or {}
            buckets = stats.get("buckets") or {}
            button.setAccessibleDescription(i18n.tr(
                '必须处理 {v0} · 建议处理 {v1} · 参考 {v2} · 自动处理 {v3}，'
                '合计等于本次投影的 {v4} 条发现。',
                v0=int(buckets.get("must") or 0), v1=int(buckets.get("suggested") or 0),
                v2=int(buckets.get("reference") or 0), v3=int(buckets.get("auto") or 0),
                v4=int(stats.get("total_findings") or 0)))

    def _add_group_header(self, key: str, count: int, *,
                          row: int | None = None):
        entry = QListWidgetItem()
        entry.setFlags(Qt.ItemFlag.NoItemFlags)
        entry.setSizeHint(QSize(0, 30))
        button = QPushButton()
        button.setObjectName("reviewGroupHeader")
        button.setCheckable(True)
        button.setIconSize(QSize(13, 13))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        # Group headers are disclosure controls, not decoration: keyboard users
        # must be able to collapse/expand them with Space/Enter (#102).
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.clicked.connect(lambda _checked=False, name=key: self._toggle_group(name))
        self._configure_group_header(button, key, count)
        if row is None:
            self.list.addItem(entry)
        else:
            self.list.insertItem(row, entry)
        self.list.setItemWidget(entry, button)
        self._group_buttons[key] = button
        return entry, button

    @staticmethod
    def _item_status(item: dict) -> str:
        if item.get("handled"):
            # 旧记录的 resolved 也可能来自保留译文或接受风险，不据此推断已修正。
            action = item.get("triage_disposition")
            if action in ("preserved", "accepted_risk", "human_fixed"):
                return i18n.tr(_DISPOSITION_LABELS[action])
            return i18n.tr("已驳回") if item.get("status") == "dismissed" else i18n.tr("已处理")
        return i18n.tr_dynamic(str(item.get("severity_label") or ""))

    def _card_payload(self, item: dict) -> tuple[str, str]:
        title = self._item_title(item)
        label = self._item_status(item)
        decision = i18n.tr_dynamic(str(item.get("decision_label") or ""))
        summary = _localized_finding_copy(item, "summary")
        # 标题已经写了"审校未完成"，第二行就不再重复一遍同一个词。
        tags = [value for value in (decision, label)
                if value and value not in title]
        # #767: 在「必须处理 / 建议 / 已处理」这三组里，分组本身就是严重度，
        # 每条副标题再以「建议检查 · 」开头只是把真正有用的说明挤到右边界截断。
        # 严重度在详情标题的芯片里仍然写着，不丢信息；审计组的标签是"谁按什么
        # 依据处理的"，保留。
        if self._group_of(item) in ("must", "suggested", "reference"):
            tags = [value for value in tags if value != label]
        if self._triage_on and item.get("handled") and item.get("triage_actor_type"):
            # #289 D13: 人工决定与机器消解从此不同形——显示 actor_type，
            # 不显示 actor 字符串（"qa_triage" 不是人工决定）。
            who = i18n.tr(_ACTOR_TYPE_LABELS.get(
                str(item.get("triage_actor_type")),
                str(item.get("triage_actor_type"))))
            decided = i18n.tr_dynamic(str(_DISPOSITION_LABELS.get(
                str(item.get("triage_disposition") or ""),
                str(item.get("triage_disposition") or ""))))
            tags.insert(0, f"{who} · {decided}" if decided else who)
        if summary:
            tags.append(summary)
        if self._triage_on:
            group_copy = self._finding_group_copy(item)
            if group_copy:
                # #289 D12: 已有的 finding_groups 分组结果第一次被渲染出来
                # （只渲染，不改分组算法）——重复的数字/单位/标记问题不再是 N 行孤岛。
                tags.append(group_copy)
        second = " · ".join(dict.fromkeys(tags))
        text = f"{title}\n{second}" if second else title
        return text, f"{title}. {second}".strip()

    def _add_card(self, item: dict, *, row: int | None = None,
                  payload: tuple[str, str] | None = None):
        text, accessible = (payload if payload is not None
                            else self._card_payload(item))
        entry = QListWidgetItem(text)
        entry.setData(Qt.ItemDataRole.UserRole, item.get("id"))
        # 统一紧凑行高：两行摘要固定到 46px，队列看起来是整齐的一列而不是高度参差的卡片。
        entry.setSizeHint(QSize(0, 46))
        # 队列只有两行；完整问题放进悬停提示，读屏读同一份文本，不再显示
        # 截断到 60 字却没有省略号的半句话。
        entry.setToolTip(text)
        entry.setData(Qt.ItemDataRole.AccessibleTextRole, accessible)
        if row is None:
            self.list.addItem(entry)
        else:
            self.list.insertItem(row, entry)
        return entry

    def _finding_group_copy(self, item: dict) -> str:
        """一行分组摘要：类型 · token · 出现次数 · 影响段落数（数据来自 #101）。"""
        group_id = str(item.get("finding_group_id") or "")
        if not group_id:
            return ""
        group = self._group_summaries.get(group_id) or {}
        token = str(item.get("finding_group_token") or group.get("token") or "")
        if not token:
            return ""
        group_type = str(item.get("finding_group_type")
                         or group.get("group_type") or "")
        raw_label = str(item.get("finding_group_label")
                        or group.get("label") or "")
        label_key = _FINDING_GROUP_LABELS.get(group_type)
        if not label_key and raw_label in _FINDING_GROUP_LABEL_TEXTS:
            label_key = raw_label
        kind_label = i18n.tr(label_key) if label_key else i18n.tr_dynamic(raw_label)
        return i18n.tr('{v0}组 {v1} · 出现 {v2} 次 · 影响 {v3} 段',
                       v0=kind_label, v1=token,
                       v2=int(group.get("occurrence_count") or 0),
                       v3=int(group.get("segment_count") or 0))

    def _add_audit_card(self, item: dict, *, row: int | None = None):
        """#289: 审计列表里的一行——可展开看证据与快照，可撤销回人工队列。

        复用仓库已有的可展开行原语 ``IssueCard``（「检查与修复」抽屉同款）。
        这一行**不在** ``_visible`` 里：它不参与 N/A/C/K 键盘处置循环，
        人工决定按钮也不会作用在它身上。撤销只发信号，面板不写状态。
        """
        record_key = str(item.get("triage_record_key") or "")
        entry = QListWidgetItem()
        # 没有 UserRole：导航（_list_row/_visible_index）仍会跳过这一行，
        # 它不属于人工处置循环；但允许被选中，用于在右侧检查器里查看/撤销。
        entry.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        entry.setData(Qt.ItemDataRole.UserRole + 1, record_key)
        card = IssueCard("info", collapsible=True, expanded=False)
        card.setObjectName("qaAuditItem")
        who = i18n.tr(_ACTOR_TYPE_LABELS.get(
            str(item.get("triage_actor_type") or ""),
            str(item.get("triage_actor_type") or "")))
        disposition = i18n.tr_dynamic(str(_DISPOSITION_LABELS.get(
            str(item.get("triage_disposition") or ""),
            str(item.get("triage_disposition") or ""))))
        card.set_title(self._item_title(item))
        head = " · ".join(value for value in (who, disposition) if value)
        detail_bits = []
        if item.get("triage_candidate_id"):
            detail_bits.append(i18n.tr('候选 {v0}', v0=str(item["triage_candidate_id"])))
            detail_bits.append(i18n.tr('已提交') if item.get("triage_committed")
                               else i18n.tr('未提交'))
        card.set_summary(" · ".join([value for value in (head, " ".join(detail_bits))
                                    if value]) or head)

        sep = _colon()
        for evidence in item.get("triage_evidence") or []:
            line = QLabel(f"<b>{_escape(i18n.tr('证据'))}{sep}</b>"
                          f"{_escape(str(evidence.get('kind') or ''))}"
                          f" · {_escape(str(evidence.get('ref') or ''))}"
                          f" · {_escape(str(evidence.get('detail') or ''))}")
            line.setObjectName("qaAuditEvidence")
            line.setWordWrap(True)
            line.setProperty("role", "muted")
            card.details_layout.addWidget(line)
        snapshot = item.get("triage_snapshot") or {}
        for label_key, text_key in (("当时原文", "source"), ("当时译文", "target")):
            value = str(snapshot.get(text_key) or "")
            if not value:
                continue
            line = QLabel(f"<b>{_escape(i18n.tr(label_key))}{sep}</b>"
                          f"{_escape(value)}")
            line.setObjectName("qaAuditSnapshot")
            line.setWordWrap(True)
            card.details_layout.addWidget(line)
        summary_text = i18n.tr_dynamic(str(snapshot.get("summary") or ""))
        if summary_text:
            line = QLabel(f"<b>{_escape(i18n.tr('问题'))}{sep}</b>{_escape(summary_text)}")
            line.setObjectName("qaAuditSnapshot")
            line.setWordWrap(True)
            line.setProperty("role", "muted")
            card.details_layout.addWidget(line)

        revoke = QPushButton(i18n.tr('撤销'))
        style_module.set_button(revoke, "secondary", small=True)
        revoke.setToolTip(i18n.tr('撤销这条自动处理结论；这一项回到人工队列。'))
        revoke.clicked.connect(
            lambda _checked=False, key=record_key: self.triageRevokeRequested.emit(key))
        card.add_action(revoke)
        card.finish_actions()

        entry.setSizeHint(card.sizeHint())
        card.toggle.toggled.connect(
            lambda checked=False, c=card, e=entry: e.setSizeHint(c.sizeHint()))
        accessible = " · ".join(value for value in
                                (card.title.text(), head,
                                 i18n.tr('自动处理（审计）')) if value)
        entry.setData(Qt.ItemDataRole.AccessibleTextRole, accessible)
        if row is None:
            self.list.addItem(entry)
        else:
            self.list.insertItem(row, entry)
        self.list.setItemWidget(entry, card)
        return entry, card

    def _list_row(self, visible_index: int) -> int:
        """``_visible`` 里的位置 → 列表行（跳过组标题）。"""
        seen = -1
        for row in range(self.list.count()):
            entry = self.list.item(row)
            if entry.data(Qt.ItemDataRole.UserRole):
                seen += 1
                if seen == visible_index:
                    return row
        return max(0, self.list.count() - 1)

    def _toggle_group(self, key: str) -> None:
        self._expanded[key] = not self._expanded[key]
        active = [name for name in GROUP_ORDER if self._expanded.get(name)]
        self._filter_key = active[0] if len(active) == 1 else ""
        self._rebuild_list()

    def _current_changed(self, current, _previous) -> None:
        # 人工处置项带 UserRole；审计行带 UserRole+1（record key）。两者分开：
        # 选中审计记录只更新检查器，绝不进入人工决定循环。
        self._reset_confirm_arm()
        action_id = str(current.data(Qt.ItemDataRole.UserRole) or "") if current else ""
        audit_key = str(current.data(Qt.ItemDataRole.UserRole + 1) or "") if current else ""
        self._selected_id = action_id
        self._selected_audit_key = "" if action_id else audit_key
        self.note_edit.clear()
        self.source_note_edit.clear()
        self.source_confirm_box.setChecked(False)
        # A different finding is a different explanation: drop the old text and
        # invalidate any in-flight request so a late reply cannot land here.
        self._reset_explanation()
        self._render_detail()
        self._sync_shortcut_hint()

    def selected_item(self) -> dict:
        return next((item for item in self._visible
                     if item.get("id") == self._selected_id), {})

    # ================= 渲染 =================
    def _is_source_item(self, item: dict) -> bool:
        return item.get("finding_type") == "source_quality_gate"

    @staticmethod
    def _highlight(text: str, span: str) -> str:
        """只高亮**有证据**的 span：span 确实出现在文本里才标，否则原样返回。

        陈旧/错误的 span 不高亮——宁可没有标记，也不假装指到了问题。"""
        text, span = str(text or ""), str(span or "")
        if span and span in text:
            before, after = text.split(span, 1)
            return f"{_escape(before)}<mark>{_escape(span)}</mark>{_escape(after)}"
        return _escape(text)

    @staticmethod
    def _item_title(item: dict) -> str:
        """名字译法不一按名字列一行，不写第一处出现的段号。"""
        if item.get("term_card"):
            return _term_card_title(item)
        source = str(item.get("entity_source") or "")
        if source:
            count = len(item.get("segment_indexes") or [])
            title = i18n.tr('译名不一致 · {v0}', v0=source)
            return title + (i18n.tr('（{v0} 处）', v0=count) if count > 1 else "")
        number = item.get("segment_number")
        detail = str(item.get("identity_detail") or "")
        if isinstance(number, int) and detail:
            return f"{i18n.tr('第 {v0} 段', v0=number)} · {i18n.tr_dynamic(detail)}"
        return i18n.tr_dynamic(str(item.get("title") or ""))

    def _entity_for(self, item: dict) -> dict:
        """名字译法不一的发现项对应的实体（抽屉里的同一份数据）；找不到就是空。"""
        source = str(item.get("entity_source") or "")
        return next((entity for entity in self._view.get("entities") or []
                     if entity.get("source") == source), {}) if source else {}

    def _term_html(self, item: dict) -> str:
        """Bounded, navigable occurrences using only the projected term state."""
        source = str(item.get("term_source") or "").strip()
        target = str(item.get("term_target") or "").strip()
        previous = str(item.get("term_previous_target") or "").strip()
        rows = list(item.get("term_segments") or [])
        total = int(item.get("term_segment_total") or len(rows))
        sep = _colon()
        parts = []
        if source:
            parts.append(f"<p><b>{_escape(i18n.tr('术语'))}{sep}</b>{_escape(source)}</p>")
        parts.append(_decision_reference_html(target, previous, total))
        status = i18n.tr_dynamic(str(item.get("decision_label") or item.get("status_label") or ""))
        if status:
            parts.append(f"<p><b>{_escape(i18n.tr('状态'))}{sep}</b>{_escape(status)}</p>")
        shown = rows[:TERM_ROWS_SHOWN]
        if shown:
            parts.append(f"<p><b>{_escape(i18n.tr('影响段落'))}</b></p>")
            for row in shown:
                index = row.get("index")
                title = _escape(i18n.tr('第 {v0} 段', v0=row.get('number')))
                if isinstance(index, int) and not isinstance(index, bool):
                    title = f'<a href="segment:{index}">{title}</a>'
                current = str(row.get("target") or "").strip()
                mark = (i18n.tr('（未翻译）') if not current else
                        i18n.tr('符合锁定译法') if target and row.get("uses_frozen") else
                        i18n.tr('未用锁定译法') if target else "")
                parts.append(f"<p><b>{title}</b> · {_escape(mark)}<br>"
                             f"{_escape(i18n.tr('原文'))}{sep}{_escape(_trim(row.get('source')))}<br>"
                             f"{_escape(i18n.tr('当前译文'))}{sep}{_escape(_trim(current) or i18n.tr('（未翻译）'))}</p>")
        if total > len(shown):
            parts.append(f"<p>{_escape(i18n.tr('另有 {v0} 段未列出', v0=total - len(shown)))}</p>")
        return "".join(parts)

    def _reading_link(self, url) -> None:
        if url.scheme() != "segment":
            return
        try:
            index = int(url.path())
        except ValueError:
            return
        indexes = {row.get("index") for row in self.selected_item().get("term_segments", [])}
        if index in indexes:
            self._locate_segment(index)

    def _translation_html(self, item: dict) -> str:
        """工作区里把原文、当前译文、建议译文各画成独立区块（不是一整块灰）。"""
        from folith.textual import text_direction
        muted = style_module.html_color("text-secondary", over="bg-surface")
        rule = style_module.html_color("border-subtle", over="bg-surface")
        blocks: list[str] = []
        for label, key, span_key in (("原文", "source", "source_span"),
                                     ("当前译文", "target", "target_span"),
                                     ("建议译文", "suggested_target", None)):
            value = str(item.get(key) or "").strip()
            if not value:
                if key != "target":
                    continue
                value = i18n.tr('（未翻译）')
            rtl = text_direction(value, None) == "rtl"
            block = ' dir="rtl"' if rtl else ""
            # The empty-target label is UI copy, not document text or evidence.
            span = str(item.get(span_key) or "") if span_key and item.get(key) else ""
            if blocks:
                blocks.append(f'<hr style="color:{rule}; background-color:{rule}"/>')
            blocks.append(
                f"<p style=\"font-size:12px;font-weight:700;color:{muted};"
                f"margin-bottom:2px\">{_escape(i18n.tr(label))}</p>"
                f"<p{block} style=\"margin-top:0;line-height:145%\">"
                f"{self._highlight(value, span)}</p>")
        return "".join(blocks)

    def _evidence_html(self, item: dict, sep: str) -> tuple[str, bool]:
        """证据检查器的内容：术语参考、已记录决定、分组摘要。空字符串表示没有。

        第二个返回值是「这栏有实质内容吗」（#767）：只有一行「影响段落：N 段」时，
        标题里的「（N 处）」已经说过了，那栏就该收起来。
        """
        parts: list[str] = []
        rich = False
        total = 0
        if item.get("entity_source"):
            total = int(item.get("term_segment_total") or 0)
            if total > 0:
                parts.append(_decision_reference_html(
                    str(item.get("term_frozen_target") or "").strip(),
                    str(item.get("term_previous_target") or "").strip(), total))
        decision = i18n.tr_dynamic(str(item.get("decision_label") or ""))
        if decision:
            parts.append(f"<p><b>{_escape(i18n.tr('已记录的决定'))}{sep}</b>"
                         f"{_escape(decision)}</p>")
            rich = True
        group_copy = self._finding_group_copy(item)
        if group_copy:
            parts.append(f"<p>{_escape(group_copy)}</p>")
            rich = True
        if len(parts) > 1:
            rich = True
        return "".join(parts), bool(rich or (parts and not total))

    def _focus_group(self, key: str) -> None:
        """点分组筛选片：只展开该组（其余收起），即按组过滤队列。"""
        self._filter_key = key
        self._expanded = {name: name == key for name in GROUP_ORDER}
        self._rebuild_list()

    def _filter_clicked(self, key: str, checked: bool) -> None:
        """Filter chip click: selecting a group filters; clicking it again clears."""
        if checked:
            self._focus_group(key)
        else:
            self._clear_filter()

    def _clear_filter(self) -> None:
        """清除分组筛选：展开全部分组、复位 checked、队列回到全部 (#524/B1)."""
        self._filter_key = ""
        self._expanded = {name: True for name in GROUP_ORDER}
        self._rebuild_list()

    def _sync_filter_chips(self, counts: dict) -> None:
        for key, chip in self._filter_chips.items():
            chip.set_data(i18n.tr(GROUP_LABELS[key]), int(counts.get(key) or 0))
            # 分诊关闭时没有「自动处理」这种能力：不显示这一片，避免出现一个
            # 会误导的 0。其余分组始终显示。
            chip.setVisible(not (key == "auto" and not self._triage_on))
            active = self._filter_key == key
            chip.setChecked(active)
            if active:
                hint = i18n.tr("再次点击清除筛选，显示全部分组")
                chip.setToolTip(f"{chip.full_text()} · {hint}")
                chip.setAccessibleDescription(hint)
            else:
                chip.setAccessibleDescription("")

    def _reset_explanation(self) -> None:
        """Forget the current explanation and invalidate anything in flight."""
        self._explain_ticket = getattr(self, "_explain_ticket", 0) + 1
        area = getattr(self, "explain_area", None)
        if area is not None:
            area.setVisible(False)
        text = getattr(self, "explain_text", None)
        if text is not None:
            text.setPlainText("")
            text.setVisible(False)
        for name in ("explain_retry", "explain_copy", "explain_status"):
            widget = getattr(self, name, None)
            if widget is not None and name != "explain_status":
                widget.setVisible(False)
        if getattr(self, "explain_status", None) is not None:
            self.explain_status.setText("")
        button = getattr(self, "ai_explain_button", None)
        if button is not None:
            button.setEnabled(True)

    def set_explainer(self, explainer) -> None:
        """Wire the read-only explainer (#525).

        ``explainer(item) -> dict`` runs on a worker thread and must return
        ``{"ok": bool, "text": str, "error": str, "cached": bool}``.  The view
        layer supplies it so this panel keeps owning no job state and no model
        configuration.
        """
        self._explainer = explainer

    def _explain_selected(self, *, force: bool = False) -> None:
        """#525：只在点击时请求只读解读；面板不调用模型、不写状态。"""
        item = self.selected_item()
        if not item:
            return
        self.explainRequested.emit(dict(item))
        if self._explainer is None:
            self._show_explain_message(i18n.tr("当前没有可用的审校连接，先到设置里配置审校模型。"),
                                       retry=False)
            return
        self._explain_ticket += 1
        ticket = self._explain_ticket
        payload = dict(item)
        self._show_explain_loading()

        def work() -> None:
            try:
                result = self._explainer(payload, force=force)
            except Exception as exc:  # noqa: BLE001 - shown as a failure state
                result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            try:
                self._explain_finished.emit((ticket, result))
            except RuntimeError:
                # The panel was destroyed while the request was in flight; the
                # answer has nowhere to go and must not crash the worker.
                pass

        threading.Thread(target=work, name="folith-explain", daemon=True).start()

    def _show_explain_loading(self) -> None:
        self.explain_area.setVisible(True)
        self.explain_status.setText(i18n.tr("正在请求解读…"))
        self.explain_text.setVisible(False)
        self.explain_text.setPlainText("")
        self.explain_retry.setVisible(False)
        self.explain_copy.setVisible(False)
        self.ai_explain_button.setEnabled(False)

    def _show_explain_message(self, message: str, *, retry: bool) -> None:
        self.explain_area.setVisible(True)
        self.explain_status.setText(message)
        self.explain_text.setVisible(False)
        self.explain_retry.setVisible(bool(retry))
        self.explain_copy.setVisible(False)
        self.ai_explain_button.setEnabled(True)

    def _apply_explanation(self, payload) -> None:
        """GUI thread only: show the result unless a newer request superseded it."""
        ticket, result = payload
        if ticket != self._explain_ticket:
            return
        self.ai_explain_button.setEnabled(True)
        result = result or {}
        if result.get("ok"):
            text = str(result.get("text") or "").strip()
            if not text:
                self._show_explain_message(i18n.tr(
                    "模型没有返回内容。请重试；若仍为空，换一个模型或调高最大输出。"),
                    retry=True)
                return
            self.explain_area.setVisible(True)
            base_status = (
                i18n.tr("已缓存") if result.get("cached")
                else i18n.tr("解读完成。只读，未改动译文。")
            )
            total_tokens = int((result.get("tokens") or {}).get("total") or 0)
            if total_tokens > 0 and not result.get("cached"):
                base_status = f"{base_status} (~{total_tokens} tokens)"
            self.explain_status.setText(base_status)
            self.explain_text.setPlainText(text)
            self.explain_text.setVisible(True)
            self.explain_retry.setVisible(True)
            self.explain_copy.setVisible(True)
            return
        if result.get("blocked_by_privacy_mode"):
            self._show_explain_message(i18n.tr("隐私模式下，AI 解读只允许连接本机模型。"),
                                       retry=True)
            return
        failure_messages = {
            "empty_content": i18n.tr(
                "模型没有返回内容。请重试；若仍为空，换一个模型或调高最大输出。"),
            "reasoning_only": i18n.tr(
                "模型只返回了推理过程，没有最终解读。请重试；若仍为空，换一个模型或调高最大输出。"),
            "length": i18n.tr(
                "模型输出达到长度上限，解读被截断。请重试；若仍为空，换一个输出上限更高的模型，或在设置里调高最大输出。"),
            "filtered": i18n.tr(
                "模型服务过滤了这次解读。请重试；若仍被过滤，换一个模型。"),
        }
        failure = str(result.get("failure") or "")
        if failure in failure_messages:
            self._show_explain_message(failure_messages[failure], retry=True)
            return
        message = str(result.get("error") or "").strip()
        self._show_explain_message(
            i18n.tr("解读失败：{v0}", v0=message) if message
            else i18n.tr("解读失败，可以重试。"), retry=True)

    def _copy_explanation(self) -> None:
        text = self.explain_text.toPlainText()
        if not text:
            return
        QApplication.clipboard().setText(text)

    def _toggle_evidence(self) -> None:
        # #767: the switch always means "show me the inspector", and once the user
        # has said so that choice is remembered across items and refreshes.
        if self.width() >= 1000:
            self._evidence_user_choice = not self._evidence_should_show()
            self._inspector_collapsed = not bool(self._evidence_user_choice)
            self._apply_narrow_evidence(getattr(self, "_narrow_evidence", False))
        else:
            self._apply_narrow_evidence(not getattr(self, "_narrow_evidence", False))

    def _apply_narrow_evidence(self, show_evidence: bool) -> None:
        """窄窗下证据检查器与译文工作区互斥显示，避免三栏把窗口撑出横向溢出。"""
        self._narrow_evidence = bool(show_evidence)
        if self.width() >= 1000:
            self.workspace_area.setVisible(True)
            self._apply_evidence_visibility()
            return
        self.workspace_area.setVisible(not show_evidence)
        self.evidence_area.setVisible(show_evidence)
        self.evidence_toggle.setChecked(show_evidence)
        self.evidence_toggle.setText(
            i18n.tr('证据'))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        if not hasattr(self, "workspace_area"):
            return
        self._apply_narrow_evidence(getattr(self, "_narrow_evidence", False))

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        """证据栏不参与整页的最小宽度（S3-04）。

        180/280 px 是证据栏的**显示**宽度。把它算进布局最小宽度时，西语/俄语的
        审校页最小宽度到 1229/1331，窗口永远缩不到 980 逻辑 px。证据栏在窄窗下
        本来就可折叠/与译文工作区互斥切换（``_apply_narrow_evidence``），因此
        这里把它从最小宽度里扣掉：窗口先缩到 980，随之而来的 resizeEvent 再把
        它收成可切换面板；宽窗下它仍按 sizeHint/最大宽度拿到 200–320 px。
        """
        hint = super().minimumSizeHint()
        area = getattr(self, "evidence_area", None)
        if area is not None and area.isVisibleTo(self):
            hint.setWidth(max(0, hint.width() - area.minimumSizeHint().width()))
        return hint

    def _block(self, label: str, value: str) -> str:
        """Work-area 里一个独立文本块（标签 + 正文），原文/译文各自成块。"""
        from folith.textual import text_direction
        muted = style_module.html_color("text-secondary", over="bg-surface")
        rtl = text_direction(value, None) == "rtl"
        attr = ' dir="rtl"' if rtl else ""
        return (f"<p style=\"font-size:11px;font-weight:700;color:{muted};"
                f"margin-bottom:2px\">{_escape(i18n.tr(label))}</p>"
                f"<p{attr} style=\"margin-top:0\">{_escape(value)}</p>")

    def _set_item_title(self, text: str) -> None:
        """Set the detail title without letting an unbroken token widen the page."""
        title = str(text or "")
        self.item_title.setText(title)
        self.item_title.setToolTip(title)
        self.item_title.setAccessibleName(title)

    def _render_audit(self) -> None:
        """审计检查器：选中一条自动处理记录，填充译文工作区与证据检查器。

        只读：绝不显示也不触发任何人工决定动作；唯一可用的是「撤销自动处理」，
        它仍走既有核心路径（提交过的修复只暂存撤回候选，不改正文）。
        """
        key = self._selected_audit_key
        item = self._auto_by_key.get(key, {})
        if not item:
            self._render_detail_empty()
            return
        self._selected_id = ""
        self.evidence_area.setMinimumWidth(280)
        self.evidence_area.setMaximumWidth(320)
        self._set_item_title(self._item_title(item) or i18n.tr('自动处理'))
        disposition_name = i18n.tr_dynamic(str(_DISPOSITION_LABELS.get(
            str(item.get("triage_disposition") or ""),
            str(item.get("triage_disposition") or ""))))
        self.item_chip.setText(disposition_name or i18n.tr('自动处理'))
        self.item_chip.set_tone("info")
        self.item_chip.setVisible(True)
        for widget in (self.item_title, self.item_chip, self.item_body,
                       self.evidence_body):
            widget.setVisible(True)
        # 审计记录不是人工决定项：隐藏全部人工处置按钮，只留撤销。
        self._set_actions(source=False, task=False, decision=False,
                          suggestion=False, edit=False)
        self.audit_revoke_button.setVisible(not self._busy)
        self._sync_shortcut_hint()
        self.hint.setText(i18n.tr(
            '这是自动处理记录，仅供查看与撤销；不会作为人工决定项。'))
        self.conflict.setVisible(False)
        sep = _colon()
        snap = item.get("triage_snapshot") or {}
        committed = bool(item.get("triage_committed"))
        disposition = str(item.get("triage_disposition") or "")
        before = str(item.get("triage_before_target") or snap.get("target") or "")
        after = str(item.get("triage_after_target") or "")
        current = str(item.get("target") or "")
        candidate_status = str(item.get("triage_candidate_status") or "")
        parts = [f"<p><b>{_escape(i18n.tr('自动处理'))}{sep}</b>"
                 f"{_escape(disposition_name)}</p>"]
        if disposition == "verified_safe":
            # 证据核验安全：没有改动译文，也不该假装有 before/after。
            parts.append(f"<p>{_escape(i18n.tr('未修改译文（证据核验安全）'))}</p>")
        else:
            if candidate_status in ("discarded", "stale"):
                status = i18n.tr('已撤销或已回退')
            elif not committed:
                status = i18n.tr('仅暂存未采用')
            elif not after:
                status = i18n.tr('原修复结果已无法重新构造')
            elif current and current.strip() == after.strip():
                status = i18n.tr('已提交且仍为当前')
            else:
                status = i18n.tr('已提交但已被修改')
            # 状态紧跟在处置之后、置于最上方：它是审计最关键的一句，不能被
            # 正文滚动区裁到下面看不见。
            parts.append(f"<p><b>{_escape(i18n.tr('状态'))}{sep}</b>"
                         f"{_escape(status)}</p>")
        source = str(snap.get("source") or "")
        if source:
            parts.append(self._block("原文", source))
        if disposition != "verified_safe":
            if before:
                parts.append(self._block("处理前译文", before))
            if after:
                parts.append(self._block("处理后译文", after))
            if current:
                parts.append(self._block("当前译文", current))
        self.item_body.setHtml("".join(parts))
        # 审计要完整展示前/后/当前/状态：给正文更大的最小高度（普通短内容仍是自适应）。
        evidence_lines = []
        for entry in item.get("triage_evidence") or []:
            if not isinstance(entry, dict):
                continue
            detail = str(entry.get("detail") or "")
            line = (f"<p><b>{_escape(i18n.tr('证据'))}{sep}</b>"
                    f"{_escape(str(entry.get('kind') or ''))} · "
                    f"{_escape(str(entry.get('ref') or ''))}")
            if detail:
                line += f" · {_escape(detail)}"
            evidence_lines.append(line + "</p>")
        who = i18n.tr(_ACTOR_TYPE_LABELS.get(
            str(item.get("triage_actor_type") or ""),
            str(item.get("triage_actor_type") or "")))
        evidence_lines.append(f"<p><b>{_escape(i18n.tr('处置'))}{sep}</b>"
                              f"{_escape(disposition_name)} · {_escape(who)}</p>")
        if item.get("triage_candidate_id"):
            state = i18n.tr('已提交') if committed else i18n.tr('未提交')
            evidence_lines.append(f"<p><b>{_escape(i18n.tr('候选'))}{sep}</b>"
                                  f"{_escape(str(item['triage_candidate_id']))} · "
                                  f"{_escape(state)}</p>")
        if snap.get("summary"):
            evidence_lines.append(f"<p><b>{_escape(i18n.tr('问题'))}{sep}</b>"
                                  f"{_escape(str(snap['summary']))}</p>")
        self._set_evidence("".join(evidence_lines))
        self.audit_hint.setText("")
        # 审计记录没有对应的可定位原文面板。
        self._sync_source()

    def _emit_audit_revoke(self) -> None:
        if self._busy or not self._selected_audit_key:
            return
        self.triageRevokeRequested.emit(self._selected_audit_key)

    def _render_detail_empty(self) -> None:
        self._set_item_title("")
        self.item_body.setHtml("")
        self._set_evidence("")
        self.audit_hint.setText("")
        self._selected_id = ""
        self._selected_audit_key = ""
        self.audit_revoke_button.setVisible(False)
        self._set_actions(source=False, task=False, decision=False,
                          suggestion=False, edit=False)
        self.hint.setText("")
        self.conflict.setVisible(False)
        self._sync_source()

    def _render_detail(self) -> None:
        self.selectionChanged.emit()
        if self._selected_audit_key:
            self._render_audit()
            return
        self.audit_revoke_button.setVisible(False)
        item = self.selected_item()
        has = bool(item)
        for widget in (self.item_title, self.item_chip, self.item_body,
                       self.evidence_body):
            widget.setVisible(has)
        if not has:
            self._set_item_title("")
            self.item_body.setHtml("")
            self._set_evidence("")
            self.audit_hint.setText("")
            self._set_actions(source=False, task=False, decision=False,
                              suggestion=False, edit=False)
            self.hint.setText("")
            self.conflict.setVisible(False)
            self._sync_source()
            return
        self._set_item_title(self._item_title(item))
        chip_text = self._item_status(item)
        self.item_chip.setText(chip_text)
        tone = _SEVERITY_TONE.get(str(item.get("severity")), "info")
        self.item_chip.set_tone("muted" if item.get("handled") else tone)
        # 没有严重度文字的项不留一个只有颜色、没有字的芯片（颜色不是唯一信号）。
        self.item_chip.setVisible(bool(chip_text))
        if item.get("term_card"):
            # 术语卡的重点是「哪些段还在用旧译法」，不是某一段的问题描述。
            self.item_body.setHtml(self._term_html(item))
            _evidence, _rich = self._evidence_html(item, _colon())
            self._set_evidence(_evidence, rich=_rich)
            self.audit_hint.setText("")
            self._sync_source()
            self._sync_buttons()
            return
        sep = _colon()
        task_item = str(item.get("kind") or "") in _REVIEW_TASK_KINDS
        task_copy = _localized_task_copy(item) if task_item else {}
        # 工作区：问题 → 原文 / 当前译文 / 建议译文（各自独立的区块）。
        problem_parts: list[str] = []
        for label, key in (("问题", "summary"), ("原因", "reason"),
                           ("说明", "explanation"), ("建议", "recommendation")):
            value = str(item.get(key) or "").strip()
            if value:
                # 程序自有的确定性文案以中文为 i18n key，走 tr_dynamic 命中即本地化；
                # 模型/文档文本查不到 key，原样保留（不会被改写）。
                override = task_copy.get(key) if task_item else ""
                value = override or i18n.tr_dynamic(value)
            if value and not any(value in part for part in problem_parts):
                muted = style_module.html_color("text-secondary", over="bg-surface")
                problem_parts.append(
                    f'<p style="font-size:12px;color:{muted};margin:4px 0;line-height:140%">'
                    f"<b>{_escape(i18n.tr(label))}{sep}</b>{_escape(value)}</p>")
        item_risk = item.get("risk") or {}
        risk_reasons = list(item_risk.get("reasons") or [])
        if risk_reasons:
            muted = style_module.html_color("text-secondary", over="bg-surface")
            reason_lines = "<br/>".join(
                _escape(_risk_reason_line(reason)) for reason in risk_reasons)
            problem_parts.append(
                f'<p style="font-size:12px;color:{muted};margin:4px 0;line-height:140%">'
                f"<b>{_escape(i18n.tr('风险原因'))}{sep}</b>{reason_lines}</p>")
        # Keep the concise finding first, then prioritize bilingual reading;
        # the complete explanation remains available below it in the same view.
        summary = problem_parts[:1]
        details = problem_parts[1:]
        staged = (item.get("triage_candidate_id") and not item.get("triage_committed")
                  and item.get("triage_candidate_status") == "pending")
        if staged:
            summary.append(self._block("状态", i18n.tr('仅暂存未采用')))
        self.item_body.setHtml("".join(summary) + self._translation_html(item)
                               + "".join(details))
        # 证据检查器：术语参考 / 已记录决定 / 分组摘要；空则给说明，不留白。
        _evidence, _rich = self._evidence_html(item, sep)
        self._set_evidence(_evidence, rich=_rich)
        self.audit_hint.setText("")
        summary_a11y = _localized_finding_copy(item, "summary")
        self.item_body.setAccessibleDescription(
            " · ".join(value for value in (self._item_title(item), chip_text,
                                          summary_a11y)
                       if value))
        entity = self._entity_for(item)
        if entity:
            self.conflict.set_entity(entity, busy=self._busy)
        self.conflict.setVisible(bool(entity))
        self._sync_buttons()
        self._sync_source()

    def _set_evidence(self, html: str, *, rich: bool = True) -> None:
        """An empty inspector remains discoverable but gives reading space back.

        ``rich`` is False when the only content is the same short segment count
        the item title already shows: then the rail costs ~25% of the window to
        repeat one line (#767), so it folds away until the user opens it.
        """
        populated = bool(html.strip())
        self.evidence_area.setMinimumWidth(280 if populated else 180)
        self.evidence_area.setMaximumWidth(320 if populated else 200)
        self.evidence_body.setHtml(html or f"<p>{_escape(i18n.tr('此项目没有额外证据。'))}</p>")
        self._evidence_rich = bool(rich and populated)
        self._apply_evidence_visibility()

    def _evidence_should_show(self) -> bool:
        """The user's own choice wins; otherwise follow the content."""
        if self._evidence_user_choice is not None:
            return bool(self._evidence_user_choice)
        return bool(self._evidence_rich or (self._pdf_ok and not self._pdf_closed))

    def _apply_evidence_visibility(self) -> None:
        if not hasattr(self, "evidence_area") or self.width() < 1000:
            return  # 窄窗由 _apply_narrow_evidence 的互斥逻辑负责
        show = self._evidence_should_show()
        self.evidence_area.setVisible(show)
        self.evidence_toggle.setChecked(show)
        self.evidence_toggle.setText(i18n.tr('证据'))

    # ================= 原页 =================
    def set_pdf_job(self, job_id: str, state: dict | None = None) -> None:
        """PDF 任务才在右栏显示原页（``job_id`` 为空：没有原页可用）。

        ``state`` 是任务状态：给了它，定位就不必每次都把整份状态再读一遍
        （翻译页那一份原页也是这么做的）。
        """
        self._pdf_ok = bool(job_id)
        self._pdf_closed = False
        self._pdf_index = -1
        self._pdf_stale = False
        self._state = dict(state or {})
        self.pdf.load(job_id)
        self._sync_source()

    def set_source_state(self, state: dict) -> None:
        """任务状态换了（又跑了一轮翻译/审校）：定位按新的原文来。"""
        self._state = dict(state or {})

    def _segment_for_source(self) -> int:
        """选中项对应的段：普通发现项取自己的段，译名项取第一次出现。"""
        item = self.selected_item()
        index = item.get("segment_index")
        if isinstance(index, int):
            return index
        indexes = [int(value) for value in item.get("segment_indexes") or []
                   if isinstance(value, int)]
        return indexes[0] if indexes else -1

    def _sync_source(self, index: int | None = None) -> None:
        """让内嵌原页跟着选中项：翻到那一段并高亮；段号没变就不重渲染。

        给了 ``index``（段号链接）就按它定位，不再看选中项是第几段。
        """
        forced = index is not None
        if index is None:
            index = self._segment_for_source()
        has = self._pdf_ok and index >= 0
        self.source_button.setVisible(has)
        self.pdf.setVisible(has and not self._pdf_closed)
        if not has or self._pdf_closed:
            self._pdf_index = -1
            return
        if not forced and index == self._pdf_index and not self._pdf_stale:
            return
        self._pdf_index = index
        self._pdf_stale = False
        self.pdf.locate(index, state=self._state or None)

    def _open_source(self) -> None:
        """「原页」按钮：把收起的原页重新打开，并回到当前选中项。"""
        self._pdf_closed = False
        self._pdf_index = -1
        self._sync_source()

    def _close_source(self) -> None:
        self._pdf_closed = True
        self._sync_source()

    def _locate_segment(self, index: int) -> None:
        """段号链接：有原页就在原页里定位；没有原页才退回"跳过去改译文"。"""
        if not self._pdf_ok:
            self.editRequested.emit(int(index))
            return
        self._pdf_closed = False
        self._sync_source(int(index))

    def _set_actions(self, *, source: bool, task: bool, decision: bool,
                     suggestion: bool, edit: bool) -> None:
        self.source_confirm_box.setVisible(source)
        self.source_note_edit.setVisible(source)
        self.confirm_source_button.setVisible(source)
        self.apply_button.setVisible(suggestion)
        self.open_button.setVisible(decision)
        self.confirm_button.setVisible(decision)
        self.preserve_button.setVisible(decision)
        self.review_button.setVisible(task)
        self.edit_button.setVisible(edit)
        self.retranslate_button.setVisible(edit)
        self.note_edit.setVisible(decision or suggestion)
        item = self.selected_item() or {}
        self.style_rule_button.setVisible(str(item.get("category") or "") == "style")
        if not (decision or suggestion or edit or task):
            self._sync_shortcut_hint()

    def _set_button_kind(self, button, kind: str, cache: str) -> None:
        """只在层级真的变了时重新 polish（备注框每次输入都会走一遍这里）。"""
        if getattr(self, cache, "") == kind:
            return
        style_module.set_button(button, kind)
        icon_name = {"_apply_kind": "sparkles", "_edit_kind": "translate",
                     "_confirm_kind": "check", "_review_kind": "shield-check",
                     "_source_kind": "check-circle"}.get(cache)
        if icon_name:
            button.setIcon(icons.icon(icon_name, 16,
                                     "text-on-accent" if kind == "primary"
                                     else "text-secondary"))
        setattr(self, cache, kind)

    def _sync_buttons(self, *_args) -> None:
        item = self.selected_item()
        if not item:
            return
        if self._entity_for(item):
            self._set_actions(source=False, task=False, decision=False,
                              suggestion=False, edit=False)
            self.style_rule_button.setVisible(False)
            self.hint.setText("")
            return
        kind = str(item.get("kind") or "")
        index = item.get("segment_index")
        has_segment = isinstance(index, int)
        if item.get("handled"):
            self._set_actions(source=False, task=has_segment, decision=False,
                              suggestion=False, edit=has_segment)
            self.review_button.setText(i18n.tr("重新审校本段"))
            self._set_button_kind(self.review_button, "secondary", "_review_kind")
            self._set_button_kind(self.edit_button, "secondary", "_edit_kind")
            for button in (self.edit_button, self.review_button, self.retranslate_button):
                button.setEnabled(not self._busy)
            self.hint.setText("")
            self._sync_shortcut_hint()
            return
        task = kind in _REVIEW_TASK_KINDS
        source = (not task) and self._is_source_item(item)
        decidable = bool(item.get("decidable"))
        core_finding = bool(item.get("core_finding"))
        # 只有"人工确认型"的核心发现项和旧式发现项能记人工决定；
        # 纯建议（不阻止交付）只能看、改、应用。
        decision = (not task) and (not source) and decidable and (
            (not core_finding) or bool(item.get("requires_human_confirmation")))
        suggestion = (not task) and (not source) and bool(
            str(item.get("suggested_target") or "").strip()) and has_segment
        self._set_actions(source=source, task=task, decision=decision,
                          suggestion=suggestion, edit=has_segment and not task)
        # 未解决的阻断项优先修改，不把人工结项当作默认动作。
        # 有建议 → 暂存候选；整段未翻译、或无法安全记录人工决定（证据/定位不足）→
        # 主行动是“修改译文”。
        target_text = str(item.get("target") or "").strip()
        informational = str(item.get("severity") or "") == "informational"
        completion_finding = (item.get("category") == "translation_completion"
                              and not item.get("decision"))
        staged = (item.get("triage_candidate_id") and not item.get("triage_committed")
                  and item.get("triage_candidate_status") == "pending")
        term_conflict = bool(item.get("term_card") and any(
            row.get("target") and not row.get("uses_frozen", True)
            for row in item.get("term_segments") or []))
        edit_primary = (not informational and not suggestion and not source and not task and has_segment
                        and (self._group_of(item) == "must" or not target_text
                             or completion_finding or staged or not decidable
                             or item.get("category") == "style"))
        self._set_button_kind(
            self.apply_button, "primary" if suggestion and not informational else "secondary", "_apply_kind")
        self._set_button_kind(
            self.edit_button, "primary" if edit_primary else "secondary", "_edit_kind")
        self._set_button_kind(
            self.confirm_button,
            "primary" if (decision and not informational and not suggestion
                          and not edit_primary and not term_conflict)
            else "secondary", "_confirm_kind")
        self._set_button_kind(self.review_button,
                              "primary" if task and has_segment and not informational else "secondary",
                              "_review_kind")
        self._set_button_kind(self.confirm_source_button,
                              "primary" if source and not informational else "secondary",
                              "_source_kind")
        if task:
            self.review_button.setText(i18n.tr({
                "failed": "重试审校本段", "stale": "重新审校本段",
                "missing": "审校本段", "skipped": "审校本段"}[kind]))
            self.edit_button.setVisible(has_segment)
        enabled = not self._busy
        self.apply_button.setEnabled(enabled and suggestion)
        self.open_button.setEnabled(enabled and decision)
        self.confirm_button.setEnabled(enabled and decision)
        self.preserve_button.setEnabled(enabled and decision)
        self.review_button.setEnabled(enabled and task and has_segment)
        self.edit_button.setEnabled(enabled and has_segment)
        self.retranslate_button.setEnabled(enabled and has_segment and not task)
        self.confirm_source_button.setEnabled(
            enabled and source and has_segment
            and self.source_confirm_box.isChecked()
            and bool(self.source_note_edit.text().strip()))
        self._sync_shortcut_hint()
        if source:
            self.hint.setText(i18n.tr(
                '这段在 OCR 清洗前后都疑似残片。请先回看 PDF 原页确认它确实是正文；'
                '核对前不会把它发给翻译或审校模型。'))
        elif kind == "skipped":
            self.hint.setText(i18n.tr(
                '这段按策略跳过，没有独立语义审校结论；跳过不等于审校通过。'
                '如需覆盖本段，可单独运行审校。'))
        elif item.get("invariant"):
            self.hint.setText(i18n.tr(
                '这是交付完整性检查：译文本身不能直接交付。改好译文或重译本段后会自动放行导出。'))
        elif not decidable and kind == "finding":
            self.hint.setText(i18n.tr(
                '此发现来自临时定位，无法安全记录人工决定；请先修改译文或重新审校该段。'))
        elif kind == "finding" and not decision and not suggestion:
            self.hint.setText(i18n.tr(
                '该建议不需要人工决定，也不会阻止交付；可修改译文，或处理下一项。'))
        elif decision:
            self.hint.setText(i18n.tr('确认已解决或保留当前译文会结束此项，不会修改译文。'))
        else:
            self.hint.setText("")

    def shortcut_handlers(self) -> dict:
        """测试 / 调用方用：键位 → 动作。N=下一项 A=暂存建议 O=确认问题存在
        C=确认已解决 K=保留当前译文 E=修改译文。"""
        return dict(self._shortcut_handlers)

    def _typing(self) -> bool:
        """焦点在文本输入控件里：快捷键让位给打字。"""
        focus = QApplication.focusWidget()
        return isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit, QComboBox))

    def _sync_shortcut_focus(self, *_args) -> None:
        # A guarded QShortcut still consumes the key before its handler runs.
        # Disable it while typing so letters reach the editor in the first place.
        enabled = not self._typing()
        for key, shortcut in self._shortcuts.items():
            shortcut.setEnabled(enabled and not self._hint_cells["review_" + key].isHidden())

    def _visible_index(self) -> int:
        """当前列表行在 ``_visible`` 里的下标；分组标题行不算（返回 -1）。"""
        row = self.list.currentRow()
        seen = -1
        for position in range(self.list.count()):
            if self.list.item(position).data(Qt.ItemDataRole.UserRole):
                seen += 1
                if position == row:
                    return seen
        return -1

    def _advance_to_next_item(self) -> None:
        index = self._visible_index()
        if 0 <= index + 1 < len(self._visible):
            self.list.setCurrentRow(self._list_row(index + 1))

    def _goto_next_item(self) -> None:
        if self._typing():
            return
        self._advance_to_next_item()

    def _next_item_id(self) -> str:
        index = self._visible_index()
        if 0 <= index + 1 < len(self._visible):
            return str(self._visible[index + 1].get("id") or "")
        return ""

    def consume_advance_hint(self) -> bool:
        """窗口层在**动作成功**后调用：前进到处置前记下的下一项。

        动作失败时窗口层不调用——队列停在原地，未处理的发现项不会被跳过，
        也不会被顺手标成已解决。"""
        hint, self._advance_hint = self._advance_hint, ""
        return bool(hint) and self.select_item_id(hint)

    # ================= 信号 =================
    def _sync_confirm_accessibility(self, *, armed: bool, message: str = "") -> None:
        """Keep the screen-reader description and live announcement in step (#897)."""
        detail = self.confirm_button.toolTip() or self.confirm_button.text()
        self.confirm_button.setAccessibleDescription(
            f"{detail} ({self._hint_cells['review_confirm'].text()})")
        if armed:
            self.hint.setAccessibleName(message)
            self.hint.setAccessibleDescription(message)
            self._announce_confirm(message)
        else:
            self.hint.setAccessibleName("")
            self.hint.setAccessibleDescription("")

    def _announce_confirm(self, message: str) -> None:
        """Live-region announcement; older Qt/PySide versions safely skip it."""
        if QAccessible is None or QAccessibleAnnouncementEvent is None:
            return
        try:
            QAccessible.updateAccessibility(
                QAccessibleAnnouncementEvent(self, message))
        except Exception:  # noqa: BLE001 - accessibility must never break the dialog
            return

    def _arm_confirm(self, item_id: str) -> None:
        """First invocation of 「确认已解决」: show the consequence, wait for a second."""
        prompt = i18n.tr(
            '再点一次「确认已解决」：只记录人工判断，不修改译文；4 秒内有效。')
        self._confirm_armed_id = item_id
        self._confirm_hint_before = self.hint.text()
        self.confirm_button.setText(i18n.tr('再次确认已解决'))
        self.confirm_button.setToolTip(
            i18n.tr('再点一次才会记录；确认不会修改译文。'))
        self.hint.setText(prompt)
        self._sync_confirm_accessibility(armed=True, message=prompt)
        self._confirm_timer.start()

    def _reset_confirm_arm(self) -> None:
        """Undo the first click when the timer expires, the selection moves or the page refreshes."""
        timer = getattr(self, "_confirm_timer", None)
        if self._confirm_armed_id is None and (
                timer is None or not timer.isActive()):
            return
        self._confirm_armed_id = None
        if timer is not None:
            timer.stop()
        self.confirm_button.setText(i18n.tr('确认已解决'))
        self.confirm_button.setToolTip(
            i18n.tr('当前译文已经满足这一项要求（不修改译文）'))
        if self._confirm_hint_before is not None:
            self.hint.setText(self._confirm_hint_before)
            self._confirm_hint_before = None
        self._sync_confirm_accessibility(armed=False)

    def _emit_resolve(self, action: str) -> None:
        item = self.selected_item()
        if not item:
            return
        if action == "human_fixed":
            item_id = str(item.get("id") or "")
            if not item_id:
                return
            if self._confirm_armed_id != item_id:
                self._arm_confirm(item_id)
                return
            self._reset_confirm_arm()
        else:
            self._reset_confirm_arm()
        self._advance_hint = self._next_item_id()
        self.resolveRequested.emit(
            [str(item.get("finding_id") or "")], action, self.note_edit.text().strip())

    def _emit_apply(self) -> None:
        self._reset_confirm_arm()
        item = self.selected_item()
        if item:
            self._advance_hint = self._next_item_id()
            self.applySuggestionRequested.emit(dict(item), self.note_edit.text().strip())

    def _emit_edit(self) -> None:
        self._reset_confirm_arm()
        item = self.selected_item()
        if isinstance(item.get("segment_index"), int):
            self.editRequested.emit(int(item["segment_index"]))

    def _emit_review(self) -> None:
        self._reset_confirm_arm()
        item = self.selected_item()
        if isinstance(item.get("segment_index"), int):
            self.reviewRequested.emit([int(item["segment_index"])])

    def _emit_retranslate(self) -> None:
        self._reset_confirm_arm()
        item = self.selected_item()
        if isinstance(item.get("segment_index"), int):
            self.retranslateRequested.emit(int(item["segment_index"]))

    def _emit_confirm_source(self) -> None:
        self._reset_confirm_arm()
        item = self.selected_item()
        if isinstance(item.get("segment_index"), int):
            self.confirmSourceRequested.emit(
                int(item["segment_index"]), self.source_note_edit.text().strip())

    # 测试辅助
    def select_item_id(self, item_id: str) -> bool:
        for attempt in range(2):
            for position, item in enumerate(self._visible):
                if item.get("id") == item_id:
                    self.list.setCurrentRow(self._list_row(position))
                    return True
            # 目标不在展开的组里（例如跳到一条仅供参考的项）：展开它所在的组再找。
            if attempt:
                break
            target = next((item for item in list(self._items) + list(self._handled)
                           if item.get("id") == item_id), None)
            if target is None:
                break
            key = self._group_of(target)
            if self._expanded.get(key):
                break
            self._expanded[key] = True
            self._rebuild_list()
        return False
