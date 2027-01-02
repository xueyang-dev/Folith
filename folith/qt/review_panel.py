"""审校页：队列 + 详情 + 人工处置。

旧界面里审校发现项可以由人逐条处理（应用建议、确认已解决、保留当前译文、
回看原页后确认原文）；Qt 工作台原来只在检查器里只读地列出它们，于是一条
误报就能永远挡住交付。这个面板把处置放回界面。

"确认问题存在"与"确认已解决"是两件事：前者只记录人的判断，发现项保持待处理、
仍挡住交付；后者才结束它。两个按钮不能合并成一个含混的动作。

选中的项有 PDF 原页时，正文右边并排一份 ``PdfPanel``（与翻译页同一个部件），跟着翻到那一段
并高亮：判断「这段到底该不该改」时，不用先跳到翻译页去看。

版面在 :mod:`folith.qt.review_layout`，这里是状态和规则。
只做展示与发出信号：队列由 :func:`adapter.review_queue` 给出（复用
``folith.workbench_view``，不另写一套规则），真正写状态的是窗口层调用的适配器。
"""
from __future__ import annotations

import hashlib
import json
import marshal
import threading

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QShortcut
try:  # Qt 6.8+ has the live-region event; older PySide6 keeps the text-only path.
    from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
except ImportError:  # pragma: no cover - selected by the installed PySide6
    QAccessible = None
    QAccessibleAnnouncementEvent = None
from PySide6.QtWidgets import (
    QApplication, QComboBox, QLineEdit, QPlainTextEdit, QTabWidget, QTextEdit,
    QWidget,
)

from . import components, i18n
from . import platform_ui
from . import review_layout
from . import style as style_module
from . import theme as theme_module
from .review_queue_list import AUDIT_KEY_ROLE, ITEM_ID_ROLE
from folith import segment_risk as _segment_risk

#: 左栏分组（xueyang-dev/Folith#102），一次看一组。「自动处理（审计）」（#289）只在
#: 打开 QA 分诊后出现；它是同一个审校页里的一组，不是新页面、不是新窗口。
GROUP_ORDER = ("must", "suggested", "reference", "auto")

#: 哪些操作对哪一类项目有意义（#767）。键位和文字都来自
#: :data:`folith.qt.platform_ui.REVIEW_ACTIONS`；这里只说作用范围。译名冲突由它自己的
#: 「统一 N 段译名」回答，A/O/C/K/E 作用在发现项的决定上，对它没有意义。
_ACTION_SCOPES: dict[str, tuple[str, ...]] = {
    "review_previous": ("finding", "conflict", "audit"),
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

#: 摘要不超过这么多字就直接当标题。
TITLE_LIMIT = 48
#: 说明和下面的小标题之间空一点；空段落在 Qt 里没有高度，要放一个字符。
_GAP = '<p style="margin:0;font-size:12px">&nbsp;</p>'
#: 理由不超过这么多字，才跟在「旧 → 新」后面同一行。
NOTE_LIMIT = 40

#: 术语卡详情里最多并排列出的段落数；再多就只报数。
TERM_ROWS_SHOWN = 40


def _escape(text: object) -> str:
    return (str(text or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _stable_digest(value: object) -> str:
    """内容摘要，只在本进程里比较。上万项时 marshal 比 JSON 快几倍；它不认的类型才退回 JSON。"""
    try:
        raw = marshal.dumps(value, 2)       # 2：不写对象引用，同样的内容一定得到同样的字节
    except ValueError:
        try:
            raw = json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), default=repr).encode("utf-8")
        except (TypeError, ValueError):
            raw = repr(value).encode("utf-8", "replace")
    return hashlib.blake2b(raw, digest_size=16).hexdigest()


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
    """术语卡的标题：术语和锁定译法；影响几段写在下一行。"""
    source = str(item.get("term_source") or "").strip()
    target = str(item.get("term_target") or "").strip()
    if source and target:
        return f"{source} → {target}"
    if source:
        return i18n.tr('术语「{v0}」', v0=source)
    return i18n.tr_dynamic(str(item.get("title") or ""))


def _colour(name: str) -> str:
    """正文里用的颜色：正文画在 ``bg-library`` 上，半透明的按它折成实色。"""
    return style_module.html_color(name, over="bg-library")


def _field(name: str, value: str) -> str:
    """「名称：内容」一行；``name`` 自己带冒号。"""
    return (f'<p style="margin:0 0 4px 0"><span style="color:{_colour("library-ink-2")}">'
            f"{_escape(name)}</span>{_escape(value)}</p>")


def _decision_reference_rows(frozen: str, previous: str, total: int) -> list[str]:
    """两类术语卡共用的决定参考：锁定译法、旧译法、影响段落（#277）。

    过期译法卡（#102）与概念决策卡都走这里，避免各写一套。缺值不占位：
    没有锁定译法、或旧译法与锁定译法一致时就不画那一行——不留一个空字段
    冒充有值。
    """
    sep = _colon()
    rows = []
    if frozen:
        rows.append(_field(i18n.tr('锁定译法') + sep, frozen))
    if previous and previous != frozen:
        rows.append(_field(i18n.tr('旧译法') + sep, previous))
    rows.append(_field(i18n.tr('影响段落') + sep, i18n.tr('{v0} 段', v0=total)))
    return rows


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


def _findings_summary_text(view: dict) -> str:
    """Unified unresolved findings summary from ``state.findings`` (#880/#886).

    Shows explicit counts whenever findings exist, or when review actually
    completed full coverage with 0 unresolved findings.  Hides the count on
    unreviewed or partially reviewed tasks that have 0 findings so "0" never
    sits beside "尚未审校" or incomplete coverage.
    """
    counts = (view or {}).get("queue_counts") or {}
    blocking = int(counts.get("blocking") or 0)
    actionable = int(counts.get("actionable") or 0)
    informational = int(counts.get("informational") or 0)
    total = blocking + actionable + informational
    if total == 0:
        readiness = (view or {}).get("readiness") or {}
        status = str(readiness.get("status") or "")
        coverage_complete = readiness.get("coverage_complete")
        if coverage_complete is None:
            coverage_complete = status == "current" and not readiness.get("skipped_count")
        has_reviewed_count = "reviewed_count" in readiness
        reviewed_count = int(readiness.get("reviewed_count") or 0)
        fully_checked = (
            status == "current"
            and bool(coverage_complete)
            and (reviewed_count > 0 if has_reviewed_count else True)
        )
        if not fully_checked:
            return ""
    return i18n.tr(
        "告警统计：{v0} 条（阻断 {v1} · 建议 {v2} · 参考 {v3}）",
        v0=total, v1=blocking, v2=actionable, v3=informational,
    )


def _risk_summary_text(view: dict) -> str:
    """有几段带风险信号；是哪几段、为什么在悬停提示里。没有信号就不写。"""
    flagged = list((view.get("segment_risk") or {}).get("flagged") or [])
    return i18n.tr("审校风险提示：{v0} 段带有风险信号", v0=len(flagged)) if flagged else ""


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
        self.setObjectName("reviewPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._view: dict = {}
        self._items: list[dict] = []
        self.pending_segments = 0
        self._visible: list[dict] = []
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
        self._group = "must"            # 左栏现在看的是哪一组
        self._initialised = False
        self._busy = False
        # 内嵌原页：另一份 PdfPanel 实例（翻译页那份挂在它自己的分栏里，带不动）。
        self._pdf_ok = False
        self._pdf_closed = False
        self._pdf_index = -1        # 最近定位过的段；不变就不重新渲染一页
        self._pdf_stale = False     # 收起再打开：重新定位一次
        self._state: dict = {}      # 任务状态：定位原文位置用（不每次重读）
        self._advance_hint = ""         # 处置成功后要去的下一项（窗口层消费）

        # 证据默认收着；用户展开过就记住，换一项、刷新都不变（#767）。
        self._evidence_open = False
        self._explainer = None
        self._explain_ticket = 0
        self._explainFinished.connect(self._apply_explanation)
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

        review_layout.build(self)
        self._action_buttons = {
            "review_previous": self.previous_button, "review_next": self.next_button,
            "review_apply": self.apply_button, "review_open": self.open_button,
            "review_confirm": self.confirm_button, "review_keep": self.preserve_button,
            "review_edit": self.edit_button,
        }
        self._live: set[str] = set()

        # 键盘连续处理（issue #98）：看 → 决定 → 下一项不离开键盘。守卫只挂
        # 在快捷键上：焦点在文本输入里（正在写备注）时不触发；按钮点击不走
        # 这个守卫——全局焦点在段编辑器里时点按钮必须照常生效。
        def handler(action):
            def run():
                if action in self._live and not self._typing():
                    self._action_buttons[action].click()
            return run

        self._shortcut_handlers = {}
        self._shortcuts = {}
        for action, _label in platform_ui.REVIEW_ACTIONS:
            key = action.removeprefix("review_")
            self._shortcut_handlers[key] = handler(action)
            shortcut = QShortcut(platform_ui.shortcut(action), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(self._shortcut_handlers[key])
            self._shortcuts[key] = shortcut
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._sync_shortcut_focus)
        self._sync_shortcut_focus()

        self._render_detail()
        self._sync_accessibility()

    @staticmethod
    def group_label(key: str) -> str:
        return GROUP_LABELS[key]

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
        for action, widget in self._action_buttons.items():
            detail = widget.accessibleName() or widget.toolTip() or widget.text()
            if widget not in (self.previous_button, self.next_button):
                detail = widget.toolTip() or widget.text()
            widget.setAccessibleDescription(f"{detail} ({components.key_hint_text(action)})")
        self.action_bar.setAccessibleName(i18n.tr('键盘快捷键：{v0}', v0=' · '.join(
            f"{i18n.tr(label)} ({components.key_hint_text(action)})"
            for action, label in platform_ui.REVIEW_ACTIONS)))
        self.setAccessibleName(i18n.tr('审校工作台'))
        chain = (*self.nav.values(), self.risk_filter.button, self.list, self.source_button,
                 self.source_confirm_box, self.source_note_edit, self.evidence_toggle,
                 self.ai_explain_button, self.explain_copy, self.explain_retry, self.note_edit,
                 self.previous_button, self.next_button, self.action_bar.more_button,
                 self.preserve_button, self.confirm_button, self.edit_button,
                 self.review_button, self.audit_revoke_button, self.confirm_source_button,
                 self.unify_button, self.apply_button)
        for current, following in zip(chain, chain[1:]):
            QWidget.setTabOrder(current, following)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """翻到这一页时，原来的焦点跟着上一页消失，Qt 会随手给第一个控件：改给清单。"""
        super().showEvent(event)
        QTimer.singleShot(0, self, self._focus_queue)

    def _focus_queue(self) -> None:
        if QApplication.focusWidget() in self.nav.values() and self.list.isVisible():
            self.list.setFocus(Qt.FocusReason.OtherFocusReason)

    # ================= 数据 =================
    def view(self) -> dict:
        """最近一次 `apply` 收到的视图（阶段步骤条与它共用同一份审校投影）。"""
        return self._view

    def pending_label(self, required_items: int) -> str:
        """Count unreviewed segments separately from findings on those segments."""
        if self.pending_segments:
            return i18n.tr("待审校 {n} 段", n=self.pending_segments)
        return i18n.tr("{count} 待核", count=required_items)

    def bind_job(self, job_id: str) -> None:
        """Clear the one-shot triage feedback when the task changes (C-46)."""
        current = getattr(self, "_feedback_job", "")
        if current and job_id != current:
            self.triage_toggle.clear_feedback()
            self._triage_feedback_state = None
            self._initialised = False       # 换了任务：重新挑一组打开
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
        for action in (self.concept_action, self.consistency_repair_action,
                       self.batch_unify_action):
            action.setEnabled(not busy)
        # 批量统一：有 ≥2 条符合默认勾选条件的未处理 entity_conflict 才出现。
        from .batch_unify_dialog import should_default_check
        entities = list(self._view.get("entities") or [])
        self.tools.set_batch(sum(1 for e in entities if should_default_check(e)[0]))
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
        # RTL：整块面板按界面语言镜像（两栏的顺序、对齐、阅读方向都跟着走）。
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft
                                if i18n.language().startswith("ar")
                                else Qt.LayoutDirection.LeftToRight)
        self._group_summaries = {
            str(group.get("group_id") or ""): dict(group)
            for group in (self._view.get("finding_groups") or [])}
        readiness = self._view.get("readiness") or {}
        headline, detail = _coverage_texts(self._view)
        # 投影里的中文来自 folith/workbench_view.py（业务层，不走 Qt 的 tr）：
        # 显示前过一遍 tr_dynamic，外语界面才不会露中文。
        self.headline.setText(i18n.tr_dynamic(headline))
        self.detail.setText(detail)
        self.headline.setVisible(bool(headline))
        self.detail.setVisible(bool(detail))
        summary_text = _findings_summary_text(self._view)
        self.findings_summary.setText(summary_text)
        self.findings_summary.setAccessibleName(summary_text)
        self.findings_summary.setVisible(bool(summary_text))
        risk_text = _risk_summary_text(self._view)
        self.risk_hint.setText(risk_text)
        self.risk_hint.setToolTip(_risk_tooltip(self._view))
        self.risk_hint.setAccessibleName(risk_text)
        self.risk_hint.setVisible(bool(risk_text))
        pending = {item["segment_index"] for item in self._items
                   if item.get("kind") in _REVIEW_TASK_KINDS and not item.get("handled")
                   and isinstance(item.get("segment_index"), int) and self._group_of(item) == "must"}
        self.pending_segments = len(pending)
        blockers = self._view.get("delivery_blockers")
        parts = []
        if pending:
            parts.append(i18n.tr("待审校 {n} 段", n=self.pending_segments))
        if blockers:
            parts.append(i18n.tr("交付阻断 {n} 项", n=blockers))
        self.queue_summary.setText(" · ".join(parts))
        self.queue_summary.setVisible(bool(parts))
        counts = self._group_counts()
        if not self._initialised:
            # 第一次打开：有「必须处理」就看它；没有就看第一个有内容的组。
            self._initialised = True
            self._group = next((key for key in GROUP_ORDER if counts.get(key)), "must")
        # 这一组的最后一项刚处理完：去看建议；没有建议就跟着它去「已处理」，
        # 可以直接回到译文纠正误判。
        if (previous_item and not previous_item.get("handled") and not counts.get("must")
                and any(row.get("id") == self._selected_id for row in self._handled)):
            self._group = "suggested" if counts.get("suggested") else "reference"
        if self._group == "auto" and not self._triage_on:
            self._group = "must"
        self._sync_nav(counts)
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
        self.risk_filter.set_counts((self._view.get("review_queues") or {}).get("counts") or {})
        self._sync_empty(readiness)
        self._sync_actions()

    def _item_kind(self, item: dict) -> str:
        """Which shortcut family applies to this item (#767)."""
        if not item:
            return ""
        if item.get("triage_record_key"):
            return "audit"
        return "conflict" if self._entity_for(item) else "finding"

    def live_actions(self) -> list[str]:
        """现在按键有反应的操作，按 ``REVIEW_ACTIONS`` 的顺序。"""
        return [action for action, _label in platform_ui.REVIEW_ACTIONS if action in self._live]

    def _sync_actions(self) -> None:
        """底栏跟着选中的项走：能用的才亮、才接快捷键（#767）。"""
        item = self.selected_item() or self._auto_by_key.get(self._selected_audit_key, {})
        kind = self._item_kind(item)
        self.action_bar.set_position(self.list.currentRow() if item else -1, self.list.count())
        self._live = {
            action for action, button in self._action_buttons.items()
            if kind in _ACTION_SCOPES[action] and not button.isHidden() and button.isEnabled()}
        for action, button in self._action_buttons.items():
            cap = getattr(button, "key_hint", None)
            if cap is not None:
                cap.setVisible(action in self._live)
        self.action_bar.setVisible(bool(item))
        self.action_bar.arrange()
        self.hint.setVisible(bool(self.hint.text()))
        self.footer_dock.setVisible(bool(item or self.hint.text()))
        self.list.setAccessibleDescription(" · ".join(
            f"{components.key_hint_text(action)} "
            f"{self._action_buttons[action].text() or self._action_buttons[action].accessibleName()}"
            for action in self.live_actions()))
        self._sync_shortcut_focus()

    def has_primary(self) -> bool:
        """底栏现在有没有实心按钮（顶栏的主按钮据此退成灰的）。"""
        return (not self.content.isHidden() and not self.action_bar.isHidden()
                and self.action_bar.primary() is not None) or not self.empty_state.isHidden()

    def _sync_empty(self, readiness: dict) -> None:
        """队列整个是空的：整页换成一个空状态，最多一个动作。

        #289: 人工队列空但审计列表非空时**不算空**——审计项必须仍然可达，
        不能整页换成空状态把它们藏起来。
        """
        empty = not self._items and not self._handled and not self._auto
        self.content.setVisible(not empty)
        if not empty:
            self.empty_state.setVisible(False)
            self.tools.sync()
            return
        status = str(readiness.get("status") or "")
        title, hint = _coverage_texts(self._view)
        title = title or i18n.tr('尚未审校')
        summary_text = _findings_summary_text(self._view)
        combined_hint = f"{hint}\n{summary_text}" if (hint and summary_text) else (hint or summary_text)
        # 审校已完成：没有要做的事，就不给按钮。
        self.empty_state.set_text(title, combined_hint)
        coverage_complete = readiness.get("coverage_complete")
        if coverage_complete is None:
            coverage_complete = status == "current" and not readiness.get("skipped_count")
        done = status == "not_required" or (
            bool(readiness.get("ready")) and bool(coverage_complete))
        self.empty_state.set_action("" if done else i18n.tr('审校全部段落'))
        self.empty_state.setEnabled(not self._busy)
        self.empty_state.setVisible(True)
        self.tools.sync()

    def _group_counts(self) -> dict:
        counts = self._view.get("group_counts") or {}
        if counts:
            return {key: int(counts.get(key) or 0) for key in GROUP_ORDER}
        rows = list(self._items) + list(self._handled)
        result = {key: sum(self._group_of(item) == key for item in rows)
                  for key in GROUP_ORDER}
        result["auto"] = len(self._auto)
        return result

    def _sync_nav(self, counts: dict) -> None:
        """左栏三行的数量全部来自投影；没打开自动处理时不显示那一行，免得多一个 0。"""
        for key, item in self.nav.items():
            item.set_count(int(counts.get(key) or 0))
            item.setVisible(key != "auto" or self._triage_on)
            item.setChecked(key == self._group)

    def show_group(self, key: str) -> None:
        """点左栏的一行：清单换成这一组。"""
        self._group = key
        self._sync_nav(self._group_counts())
        self._rebuild_list()

    def _risk_changed(self, _key: str) -> None:
        """换了风险档位；开着的这一组里没有这一档时，去第一个有的组。"""
        self._group = next((group for group in (self._group, *GROUP_ORDER) if self._rows(group)),
                           self._group)
        self._sync_nav(self._group_counts())
        self._rebuild_list()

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
    def _section_rank_and_meta(item: dict, audit: bool = False) -> tuple[int, str, str, str]:
        """Classify a queue item into its problem-type section: (order, key, label, tone)."""
        if audit or item.get("triage_record_key"):
            return (0, "audit", i18n.tr("自动处理（审计）"), "info")
        if item.get("handled"):
            return (5, "handled", i18n.tr("已处理"), "ok")
        if item.get("severity") == "blocking" or item.get("finding_type") == "source_quality_gate":
            return (1, "blocking", i18n.tr("交付阻断"), "danger")
        if item.get("term_card") or item.get("entity_source"):
            return (2, "terms", i18n.tr("术语"), "info")
        if str(item.get("kind") or "") in _REVIEW_TASK_KINDS:
            return (3, "review_task", i18n.tr("待审校"), "warn")
        return (4, "suggested", i18n.tr("建议"), "muted")

    @classmethod
    def _row_section(cls, item: dict, audit: bool) -> tuple[str, str, str]:
        _order, key, label, tone = cls._section_rank_and_meta(item, audit=audit)
        return key, label, tone

    @classmethod
    def _sorted(cls, rows: list[dict]) -> list[dict]:
        return sorted(rows, key=lambda item: (
            cls._section_rank_and_meta(item)[0],
            item.get("priority", 9),
            item.get("segment_index") if isinstance(item.get("segment_index"), int) else 10**9,
            str(item.get("id") or "")))

    def _rows(self, group: str) -> list[dict]:
        """清单里该有的项：左栏的这一组，再按风险分级筛一遍。"""
        risk = self.risk_filter.value()
        if group == "auto":
            return list(self._auto) if risk == "all" else []
        rows = [item for item in self._items if risk == "all" or item.get("review_queue") == risk]
        if risk == "all":
            rows += self._handled
        return self._sorted([item for item in rows if self._group_of(item) == group])

    def _row_payload(self, item: dict, audit: bool) -> tuple[str, str]:
        """清单里一行的（文字，读屏文字）；只有要显示的行才会来问。"""
        return self._audit_payload(item) if audit else self._card_payload(item)

    def _rebuild_list(self) -> None:
        """换清单。没变的行留在原地；每一行写什么等它露出来再算（#1009、W-120）。"""
        rows = self._rows(self._group)
        previous = (self._selected_id, self._selected_audit_key)
        audit = self._group == "auto"
        was_blocked = self.list.signalsBlocked()
        self.list.blockSignals(True)
        try:
            self.list.replace(rows, audit=audit)
            self._visible = [] if audit else rows
            row = max(self.list.row_of(previous[1] if audit else previous[0]), 0 if rows else -1)
            self.list.setCurrentRow(row)
            chosen = self.list.model().ids()[row] if row >= 0 else ""
            self._selected_id = "" if audit else chosen
            self._selected_audit_key = chosen if audit else ""
            if (self._selected_id, self._selected_audit_key) != previous:
                self._reset_explanation()
        finally:
            self.list.blockSignals(was_blocked)
        self.count_label.setText(i18n.tr_n('共 {v0} 个问题', len(rows), v0=len(rows)) if rows else "")
        self.list.setVisible(bool(rows))
        self.empty_label.setVisible(not rows)
        self.empty_label.setText(
            i18n.tr('这一队没有项目。') if self._items or self._handled or self._auto
            else i18n.tr('审校队列是空的：没有需要人工处理的项目。'))
        self._render_detail()
        self._sync_actions()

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
        kind = str(item.get("kind") or "")
        # 单行摘录由委托按实际像素宽度做一次末尾省略，避免中间截断后再省略出现双省略号。
        source_excerpt = " ".join(str(item.get("source") or "").split())[:140]
        if kind in _REVIEW_TASK_KINDS:
            # 重复的「尚未审校 / 需重审」条目：第一行用段号区分，第二行优先呈现原文摘录。
            where = self._item_where(item)
            if where and where not in title:
                title = f"{where} · {title}" if title else where
            tags = []
            if source_excerpt:
                tags.append(source_excerpt)
            summary = _localized_finding_copy(item, "summary")
            if summary and summary not in title:
                tags.append(summary)
            second = " · ".join(dict.fromkeys(tag for tag in tags if tag))
            text = f"{title}\n{second}" if second else title
            return text, f"{title}. {second}".strip()

        tags = [self._item_where(item)]
        decision = i18n.tr_dynamic(str(item.get("decision_label") or ""))
        if decision and decision not in title:
            tags.append(decision)
        if self._triage_on and item.get("handled") and item.get("triage_actor_type"):
            # #289 D13: 人工决定与机器消解从此不同形——显示 actor_type，
            # 不显示 actor 字符串（"qa_triage" 不是人工决定）。
            tags.append(self._who_decided(item))
        # 严重度不写在行里：分组本身就是严重度（#767）。
        summary = _localized_finding_copy(item, "summary")
        if summary and summary not in title:
            tags.append(summary)
        elif source_excerpt and not item.get("term_card") and not item.get("entity_source"):
            tags.append(source_excerpt)
        if self._triage_on:
            # #289 D12: 重复的数字/单位/标记问题写上出现几次，不再是 N 行孤岛。
            tags.append(self._finding_group_copy(item))
        second = " · ".join(dict.fromkeys(tag for tag in tags if tag))
        text = f"{title}\n{second}" if second else title
        return text, f"{title}. {second}".strip()

    @staticmethod
    def _who_decided(item: dict) -> str:
        """「规则 · 证据核验安全」：谁产出的结论、结论是什么。"""
        actor = str(item.get("triage_actor_type") or "")
        disposition = str(item.get("triage_disposition") or "")
        parts = (i18n.tr(_ACTOR_TYPE_LABELS.get(actor, actor)),
                 i18n.tr_dynamic(str(_DISPOSITION_LABELS.get(disposition, disposition))))
        return " · ".join(part for part in parts if part)

    def _audit_payload(self, item: dict) -> tuple[str, str]:
        """#289: 自动处理的一条记录；证据、前后译文和撤销都在右边。"""
        title = self._item_title(item)
        second = " · ".join(part for part in (self._item_where(item), self._who_decided(item))
                            if part)
        return f"{title}\n{second}", f"{title} · {second} · {i18n.tr('自动处理（审计）')}"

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

    def _current_changed(self, row: int) -> None:
        # 人工处置项和审计行的标识分开放：选中审计记录只更新检查器，绝不进入人工决定循环。
        self._reset_confirm_arm()
        current = self.list.item(row)
        action_id = str(current.data(ITEM_ID_ROLE) or "") if current else ""
        audit_key = str(current.data(AUDIT_KEY_ROLE) or "") if current else ""
        self._selected_id = action_id
        self._selected_audit_key = "" if action_id else audit_key
        self.note_edit.clear()
        self.source_note_edit.clear()
        self.source_confirm_box.setChecked(False)
        # A different finding is a different explanation: drop the old text and
        # invalidate any in-flight request so a late reply cannot land here.
        self._reset_explanation()
        self._render_detail()
        self._sync_actions()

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
            return (f'{_escape(before)}<span style="background-color:{_colour("highlight-bg")};'
                    f'color:{_colour("highlight-ink")}">{_escape(span)}</span>{_escape(after)}')
        return _escape(text)

    @staticmethod
    def _item_title(item: dict) -> str:
        """问题是什么。名字和术语按名字列一行；是哪一段写在 :meth:`_item_where`。"""
        if item.get("term_card"):
            return _term_card_title(item)
        source = str(item.get("entity_source") or "")
        if source:
            return i18n.tr('译名不一致：{v0}', v0=source)
        summary = _localized_finding_copy(item, "summary")
        detail = i18n.tr_dynamic(str(item.get("identity_detail") or ""))
        if str(item.get("kind") or "") in _REVIEW_TASK_KINDS:
            return detail or summary
        if summary and len(summary) <= TITLE_LIMIT:
            return summary
        # 模型写的长句子不当标题：标题写类别，整句在正文里。
        return (i18n.tr_dynamic(str(item.get("category_label") or "")) or detail
                or i18n.tr_dynamic(str(item.get("title") or "")))

    @staticmethod
    def _item_where(item: dict) -> str:
        """「第 4 段等 6 段」「第 47 段 · “他”」。"""
        number = item.get("segment_number")
        if not isinstance(number, int):
            return ""
        where = i18n.tr('第 {v0} 段', v0=number)
        count = max(int(item.get("term_segment_total") or 0),
                    len(item.get("segment_indexes") or []))
        if count > 1:
            return i18n.tr('第 {v0} 段等 {v1} 段', v0=number, v1=count)
        span = str(item.get("identity_detail") or "")
        return f"{where} · {span}" if span.startswith("“") else where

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
            parts.append(_GAP)
            parts.append(_field(i18n.tr('术语') + sep, source))
        parts.extend(_decision_reference_rows(target, previous, total))
        status = i18n.tr_dynamic(str(item.get("decision_label") or item.get("status_label") or ""))
        if status:
            parts.append(_field(i18n.tr('状态') + sep, status))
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

    def _translation_html(self, item: dict, note: str = "") -> str:
        """原文、当前译文、建议，各有一个小标题；``note`` 接在建议后面。"""
        blocks: list[str] = []
        for label, key, span_key in (("原文", "source", "source_span"),
                                     ("当前译文", "target", "target_span")):
            value = str(item.get(key) or "").strip()
            if not value:
                if key != "target":
                    continue
                value = i18n.tr('（未翻译）')
            # 「（未翻译）」是界面文字，不是译文，不去里面找问题的位置。
            span = str(item.get(span_key) or "") if item.get(key) else ""
            blocks.append(self._block(label, self._highlight(value, span), value))
        suggested = str(item.get("suggested_target") or "").strip()
        if suggested:
            html = self._suggestion_html(item, suggested)
            if note:
                html += f'&nbsp;&nbsp; <span style="color:{_colour("library-ink-2")}">{_escape(note)}</span>'
            blocks.append(self._block("建议", html, suggested))
        return "".join(blocks)

    def _suggestion_html(self, item: dict, suggested: str) -> str:
        """只换掉一个词时写成「旧 → 新」；改得多就给整句。"""
        target = str(item.get("target") or "").strip()
        span = str(item.get("target_span") or "")
        before, found, after = target.partition(span) if span else ("", "", "")
        room = len(suggested) - len(before) - len(after)
        if (found and span != target and room > 0 and suggested.startswith(before)
                and suggested.endswith(after)):
            new = suggested[len(before):len(before) + room]
            muted = _colour("library-ink-2")
            return (f'<span style="color:{muted}"><s>{_escape(span)}</s>&nbsp; → &nbsp;</span>'
                    f"<b>{_escape(new)}</b>")
        return _escape(suggested)

    def _evidence_parts(self, item: dict) -> list[str]:
        """「证据」一行点开后的内容，一条一段；没有就是空的。"""
        sep = _colon()
        parts: list[str] = []
        if item.get("entity_source") and int(item.get("term_segment_total") or 0) > 0:
            parts.extend(_decision_reference_rows(
                str(item.get("term_frozen_target") or "").strip(),
                str(item.get("term_previous_target") or "").strip(),
                int(item.get("term_segment_total") or 0)))
        decision = i18n.tr_dynamic(str(item.get("decision_label") or ""))
        if decision:
            parts.append(_field(i18n.tr('已记录的决定') + sep, decision))
        group_copy = self._finding_group_copy(item)
        if group_copy:
            parts.append(f"<p>{_escape(group_copy)}</p>")
        for reason in (item.get("risk") or {}).get("reasons") or []:
            parts.append(_field(i18n.tr('风险原因') + sep, _risk_reason_line(reason)))
        return parts

    def _reset_explanation(self) -> None:
        """Forget the current explanation and invalidate anything in flight."""
        self._explain_ticket += 1
        self.explain_area.setVisible(False)
        self.explain_text.setPlainText("")
        for widget in (self.explain_text, self.explain_retry, self.explain_copy):
            widget.setVisible(False)
        self.explain_status.setText("")
        self.ai_explain_button.setChecked(False)
        self.ai_explain_button.setEnabled(True)

    def set_explainer(self, explainer) -> None:
        """Wire the read-only explainer (#525).

        ``explainer(item) -> dict`` runs on a worker thread and must return
        ``{"ok": bool, "text": str, "error": str, "cached": bool}``.  The view
        layer supplies it so this panel keeps owning no job state and no model
        configuration.
        """
        self._explainer = explainer

    def _explain_clicked(self, opened: bool) -> None:
        """点开这一行才请求；再点一次只是收起，已有的解读不重新请求。"""
        if opened and not self.explain_status.text():
            self._explain_selected()
            return
        self.explain_area.setVisible(opened)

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

    def _open_explanation(self) -> None:
        self.ai_explain_button.setChecked(True)
        self.explain_area.setVisible(True)

    def _show_explain_loading(self) -> None:
        self._open_explanation()
        self.explain_status.setText(i18n.tr("正在请求解读…"))
        self.explain_text.setVisible(False)
        self.explain_text.setPlainText("")
        self.explain_retry.setVisible(False)
        self.explain_copy.setVisible(False)
        self.ai_explain_button.setEnabled(False)

    def _show_explain_message(self, message: str, *, retry: bool) -> None:
        self._open_explanation()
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
            self._open_explanation()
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

    def _evidence_clicked(self, opened: bool) -> None:
        """用户展开过证据，就一直展开到用户收起为止（#767）。"""
        self._evidence_open = opened
        self.evidence_area.setVisible(opened)

    def _block(self, label: str, html: str, text: str) -> str:
        """一块正文：小标题 + 内容；``text`` 只用来判断书写方向。"""
        from folith.textual import text_direction
        attr = ' dir="rtl"' if text_direction(text, None) == "rtl" else ""
        return (f'<p style="font-size:{theme_module.FONT_SIZES["label"]}px;'
                f'color:{_colour("library-ink-2")};margin:0 0 4px 0">{_escape(i18n.tr(label))}</p>'
                f'<p{attr} style="margin:0 0 24px 0;line-height:150%">{html}</p>')

    def _set_item_title(self, text: str) -> None:
        """Set the detail title without letting an unbroken token widen the page."""
        title = str(text or "")
        # QLabel 按文字的方向对齐；标题要跟着界面方向，和下面几行同一条边。
        self.item_title.setAlignment(
            Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
            | (Qt.AlignmentFlag.AlignRight if self.isRightToLeft() else Qt.AlignmentFlag.AlignLeft))
        self.item_title.setText(title)
        self.item_title.setToolTip(title)
        self.item_title.setAccessibleName(title)

    def _set_meta(self, item: dict) -> None:
        """标题下面一行：在哪一段、影响几段、现在是什么状态。"""
        parts = [i18n.tr('第 {v0} 段', v0=item["segment_number"])
                 if isinstance(item.get("segment_number"), int) else ""]
        count = max(int(item.get("term_segment_total") or 0),
                    len(item.get("segment_indexes") or []))
        if count > 1:
            parts.append(i18n.tr('影响 {v0} 段', v0=count))
        parts.append(self._who_decided(item) if item.get("triage_record_key")
                     else self._item_status(item))
        text = " · ".join(part for part in parts if part and part != self.item_title.text())
        self.item_meta.setText(text)
        self.item_meta.setAccessibleName(text)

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
        self._set_item_title(self._item_title(item) or i18n.tr('自动处理'))
        disposition_name = i18n.tr_dynamic(str(_DISPOSITION_LABELS.get(
            str(item.get("triage_disposition") or ""),
            str(item.get("triage_disposition") or ""))))
        self._set_meta(item)
        # 审计记录不是人工决定项：隐藏全部人工处置按钮，只留撤销。
        self._set_actions(source=False, task=False, decision=False,
                          suggestion=False, edit=False)
        self.audit_revoke_button.setVisible(True)
        self.audit_revoke_button.setEnabled(not self._busy)
        self.unify_button.setVisible(False)
        self.ai_explain_button.setVisible(False)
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
        parts = [_field(i18n.tr('自动处理') + sep, disposition_name)]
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
            parts.append(_field(i18n.tr('状态') + sep, status))
        source = str(snap.get("source") or "")
        if source:
            parts.append(self._block("原文", _escape(source), source))
        if disposition != "verified_safe":
            for label, text in (("处理前译文", before), ("处理后译文", after),
                                ("当前译文", current)):
                if text:
                    parts.append(self._block(label, _escape(text), text))
        self.item_body.setHtml("".join(parts))
        evidence = []
        for entry in item.get("triage_evidence") or []:
            if isinstance(entry, dict):
                evidence.append(_field(i18n.tr('证据') + sep, " · ".join(
                    str(entry.get(key)) for key in ("kind", "ref", "detail") if entry.get(key))))
        if item.get("triage_candidate_id"):
            state = i18n.tr('已提交') if committed else i18n.tr('未提交')
            evidence.append(_field(i18n.tr('候选') + sep,
                                   f"{item['triage_candidate_id']} · {state}"))
        if snap.get("summary"):
            evidence.append(_field(i18n.tr('问题') + sep, str(snap["summary"])))
        # 看审计记录就是来看依据的：直接展开。
        self._set_evidence(evidence, opened=True)
        self._sync_source()         # 审计记录没有对应的可定位原文

    def _emit_audit_revoke(self) -> None:
        if self._busy or not self._selected_audit_key:
            return
        self.triageRevokeRequested.emit(self._selected_audit_key)

    def _render_detail_empty(self) -> None:
        self._set_item_title("")
        self.item_meta.setText("")
        self.item_body.setHtml("")
        self._set_evidence([])
        self._selected_id = ""
        self._selected_audit_key = ""
        self._set_actions(source=False, task=False, decision=False,
                          suggestion=False, edit=False)
        self.hint.setText("")
        self._sync_source()

    def _render_detail(self) -> None:
        self.selectionChanged.emit()
        if self._selected_audit_key:
            self.content_scroll.widget().setVisible(True)
            self._render_audit()
            return
        item = self.selected_item()
        self.content_scroll.widget().setVisible(bool(item))
        self.audit_revoke_button.setVisible(False)
        self.ai_explain_button.setVisible(bool(item))
        entity = self._entity_for(item)
        if entity:
            self.conflict.set_entity(entity, busy=self._busy)
        self.conflict.setVisible(bool(entity))
        self.unify_button.setVisible(bool(entity))
        if not item:
            self._render_detail_empty()
            return
        self._set_item_title(self._item_title(item))
        self._set_meta(item)
        # 术语卡的重点是「哪些段还在用旧译法」，不是某一段的问题描述。
        self.item_body.setHtml(self._term_html(item) if item.get("term_card")
                               else self._finding_html(item, bool(entity)))
        self._set_evidence(self._evidence_parts(item))
        self.item_body.setAccessibleDescription(" · ".join(
            value for value in (self.item_title.text(), self.item_meta.text(),
                                _localized_finding_copy(item, "summary")) if value))
        self._sync_buttons()
        self._sync_source()

    def _finding_html(self, item: dict, entity: bool) -> str:
        """问题（标题没写全时）→ 原文 / 当前译文 / 建议 → 原因和说明。"""
        sep = _colon()
        task_copy = _localized_task_copy(item)
        parts: list[tuple] = []
        said = [self.item_title.text()]
        for label, key in (("问题", "summary"), ("原因", "reason"),
                           ("说明", "explanation"), ("建议", "recommendation")):
            # 程序自有的确定性文案以中文为 i18n key，走 tr_dynamic 命中即本地化；
            # 模型/文档文本查不到 key，原样保留（不会被改写）。
            raw = str(item.get(key) or "").strip()
            value = (task_copy.get(key) or i18n.tr_dynamic(raw)) if raw else ""
            if value and not any(value in text for text in said):
                said.append(value)
                parts.append((key, _field(i18n.tr(label) + sep, value), value))
        # 只换一个词、理由也只有一句时，理由跟在「旧 → 新」后面，不另起一段。
        note = next((value for key, _html, value in parts if key == "reason"), "")
        if len(note) > NOTE_LIMIT or "<s>" not in self._suggestion_html(
                item, str(item.get("suggested_target") or "").strip()):
            note = ""
        parts = [(key, html) for key, html, _value in parts if not (note and key == "reason")]
        lead = "".join(html for key, html in parts if key == "summary")
        rest = "".join(html for key, html in parts if key != "summary")
        if (item.get("triage_candidate_id") and not item.get("triage_committed")
                and item.get("triage_candidate_status") == "pending"):
            lead += _field(i18n.tr('状态') + sep, i18n.tr('仅暂存未采用'))
        if lead:
            lead += _GAP
        tail = self._block("建议", "", "") if entity else ""
        return lead + self._translation_html(item, note) + rest + tail

    def _set_evidence(self, parts: list[str], *, opened: bool = False) -> None:
        """没有证据就没有这一行；有几条写在行末，点开才看。"""
        self.evidence_toggle.setVisible(bool(parts))
        self.evidence_toggle.set_value(i18n.tr_n('{v0} 条', len(parts), v0=len(parts)))
        shown = bool(parts) and (opened or self._evidence_open)
        self.evidence_toggle.setChecked(shown)
        self.evidence_body.setHtml("".join(parts))
        self.evidence_area.setVisible(shown)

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

    @staticmethod
    def _set_kind(button, kind: str) -> None:
        """只在层级真的变了时重新 polish（说明框每次输入都会走一遍这里）。"""
        if button.property("kind") == kind:
            return
        style_module.set_button(button, kind, large=True)
        if button.property("iconName"):
            style_module.set_button_icon(button, button.property("iconName"))

    def _sync_unify(self) -> None:
        """底栏的「统一 N 段译名」就是译名选择里的「确认」。"""
        self.unify_button.setText(self.conflict.confirm_text())
        self.unify_button.setEnabled(self.conflict.confirm_button.isEnabled())

    def _sync_buttons(self, *_args) -> None:
        item = self.selected_item()
        if not item:
            return
        if self._entity_for(item):
            self._set_actions(source=False, task=False, decision=False,
                              suggestion=False, edit=False)
            self.style_rule_button.setVisible(False)
            self.hint.setText("")
            self._sync_unify()
            self._sync_actions()
            return
        kind = str(item.get("kind") or "")
        index = item.get("segment_index")
        has_segment = isinstance(index, int)
        if item.get("handled"):
            self._set_actions(source=False, task=has_segment, decision=False,
                              suggestion=False, edit=has_segment)
            self.review_button.setText(i18n.tr("重新审校本段"))
            self._set_kind(self.review_button, "secondary")
            self._set_kind(self.edit_button, "secondary")
            for button in (self.edit_button, self.review_button, self.retranslate_button):
                button.setEnabled(not self._busy)
            self.hint.setText("")
            self._sync_actions()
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
        for button, primary in (
                (self.apply_button, suggestion and not informational),
                (self.edit_button, edit_primary),
                (self.confirm_button, decision and not informational and not suggestion
                 and not edit_primary and not term_conflict),
                (self.review_button, task and has_segment and not informational),
                (self.confirm_source_button, source and not informational)):
            self._set_kind(button, "primary" if primary else "secondary")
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
        self._sync_actions()

    def shortcut_handlers(self) -> dict:
        """测试 / 调用方用：操作 → 按下快捷键时做的事。"""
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
            shortcut.setEnabled(enabled and "review_" + key in self._live)

    def _step(self, by: int) -> None:
        row = self.list.currentRow() + by
        if 0 <= row < self.list.count():
            self.list.setCurrentRow(row)

    def _next_item_id(self) -> str:
        row = self.list.currentRow() + 1
        return str(self._visible[row].get("id") or "") if 0 < row < len(self._visible) else ""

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
            f"{detail} ({components.key_hint_text('review_confirm')})")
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

    @staticmethod
    def _term_not_using_target_total(item: dict) -> int:
        if not item.get("term_card"):
            return 0
        explicit = item.get("term_not_using_target_total")
        if isinstance(explicit, int) and not isinstance(explicit, bool):
            return max(0, explicit)
        rows = list(item.get("term_segments") or [])
        term_target = str(item.get("term_target") or "").strip()
        count = sum(1 for row in rows
                    if isinstance(row, dict) and term_target
                    and (not str(row.get("target") or "").strip()
                         or not row.get("uses_frozen")))
        total = int(item.get("term_segment_total") or 0)
        if rows and count == len(rows) and total > len(rows):
            return total
        return count

    def _arm_confirm(self, item_id: str, item: dict | None = None) -> None:
        """First invocation of 「确认已解决」: show the consequence, wait for a second."""
        pending = self._term_not_using_target_total(item or {})
        if pending > 0:
            prompt = i18n.tr(
                '还有 {v0} 段没有使用新译名，确认后不会修改译文', v0=pending)
        else:
            prompt = i18n.tr(
                '再点一次「确认已解决」：只记录人工判断，不修改译文；4 秒内有效。')
        self._confirm_armed_id = item_id
        self._confirm_hint_before = self.hint.text()
        self.confirm_button.setText(i18n.tr('再次确认已解决'))
        self.confirm_button.setToolTip(
            i18n.tr('再点一次才会记录；确认不会修改译文。'))
        self.hint.setText(prompt)
        self.hint.setVisible(True)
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
            self.hint.setVisible(bool(self._confirm_hint_before))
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
                self._arm_confirm(item_id, item)
                return
            self._reset_confirm_arm()
        else:
            self._reset_confirm_arm()
        self._advance_hint = self._next_item_id()
        finding_ids = [str(item.get("finding_id") or "")]
        if item.get("term_card"):
            grouped = [str(fid) for fid in item.get("finding_ids") or [] if fid]
            if grouped:
                finding_ids = grouped
        self.resolveRequested.emit(
            finding_ids, action, self.note_edit.text().strip())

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
        """选中一项；它在别的组、或者被风险筛选挡住时，先换过去再选。"""
        for _attempt in range(2):
            row = self.list.row_of(item_id) if self._visible else -1
            if row >= 0:
                self.list.setCurrentRow(row)
                return True
            target = next((item for item in [*self._items, *self._handled]
                           if item.get("id") == item_id), None)
            if target is None:
                return False
            self._selected_id = item_id
            self.risk_filter.choose("all")
            self.show_group(self._group_of(target))
        return False
