"""译前准备面板：导入之后、开始翻译之前，译者表达意图的唯一位置。

设计要点
--------

* **和 Streamlit 的「新建翻译任务」向导对齐**（app.py，四步向导的 01–03 步）。
  翻译模式、批次大小档、交付方案与产物清单都来自
  :mod:`folith.application.task_setup`，和 Web 端是同一份真源；这里只负责把它
  排成桌面端的形态，不再抄第二份常量。
* **面板是"决定"，不是"显示"**。它写回任务的那一步必须走共享命令
  ``application.commands.apply_task_setup``（经 adapter 暴露），因为
  ``resolve_effective_settings`` 让任务已保存的决定优先——面板只改自己的临时值
  会被任务本身忽略，用户选了产物却拿到导入时的默认值。
* **左边是这份文档，右边是要做的决定**。左栏：整张封面、一行篇幅、翻译范围和项目
  （:mod:`doc_overview`、:mod:`prepare_side`）。右栏：语言 → 翻译模式 → 主要成品 →
  辅助产物 → 高级设置（默认收起，标题后面写着现在的取值）。
* **不相干的东西不长一个样**。翻译风格和术语库是标题行上的两个小入口
  （:mod:`prepare_entries`），成品是带缩略图的卡片（:mod:`delivery_cards`），高级设置是
  三段流程、一行小控件和识别方式（:mod:`advanced_settings`）；不要把它们都排成「名称 取值 箭头」。
* **每个决定只写自己的字段**。「翻译模式」与「交付内容」是两组互不覆盖的用户决定：
  换模式只改策略模板，绝不动用户挑好的产物清单（见 :meth:`TaskSetupPanel._on_strategy_preset`）——
  "初始默认值"由 ``adapter.task_setup_view`` 的 pending 分支负责，与"用户改过的值"是两件事。
* 样式在 :mod:`setting_style`，颜色只取 token。
* **显示名可以翻译，取值一个都不许动**：目录里的标签统一经 ``i18n.tr()`` 显示，
  写回任务/序列化的永远是键或 ``currentData()``；语言自称与项目名（用户数据）
  刻意不过 i18n。
* 并发数用 :class:`components.RollingCounter`（主题化滚轮数字调节器，支持点击、
  长按加速、上下拖拽甩动与键盘调节），不再使用原生 QSpinBox 或离散下拉框。
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QScrollArea, QSizePolicy, QSlider, QVBoxLayout, QWidget,
)

from . import adapter
from .advanced_settings import (EvenRow, FieldCombo, FieldRow, LanguageFieldCombo, OcrSource,
                                OutlineLink, ReviewScope, SettingCheck, SettingRadio, StageCard,
                                TextAction, explain, group_heading)
from .batch_size_control import BatchSizeControl, hint_text as batch_hint_text
from . import components
from . import i18n
from .language_picker import LanguageComboBox
from . import icons
from .delivery_selector import (DeliverySelector, apply_remembered_selection,
                                remember_selection, source_reasons)
from .delivery_summary import DeliverySummaryRow
from .doc_overview import DocumentOverview
from .mode_switch import MODE_STEPS, ModeSwitch, steps_text
from .model_family_hint import ReviewFamilyHint
from .precedent_cards import PrecedentCardsPanel
from .setting_rows import DirectionArrow, RowPicker
from .setup_footer import SetupFooter
from folith import model_family
from folith.application.task_setup import (
    resolve_usage_cap_default as _resolve_usage_cap_default,
)
from folith.application import workspace as _ws
from .scan_choice import ScanChoiceCard
from .source_outline_panel import SourceOutlineSection
from . import style as style_module
from .pair_grid import TitleChips
from .prepare_entries import EntrySection
from .prepare_side import planned_ranges
from .usage_cap_panel import UsageCapChoice, UsageCapEditor, cap_summary
from .workbench_footer import FooterDock
from . import theme as theme_module
from .workers import TaskRunner

#: 理论框架下拉框的取值。显示"自动推荐（建议）"，落库的是核心认识的那句话
#: （与 app.py 的 `_render_delivery_research_details` 同一套映射）。
_THEORY_CHOICES: tuple[tuple[str, str], ...] = (
    ("自动推荐（建议）", "基于文本特征、案例证据与可用文献自动推荐理论框架"),
    ("目的论 (Skopos Theory)", "目的论 (Skopos Theory)"),
    ("交际翻译与语义翻译 (Newmark)", "交际翻译与语义翻译 (Newmark)"),
    ("功能对等理论 (Nida)", "功能对等理论 (Nida)"),
    ("文本类型理论 (Reiss)", "文本类型理论 (Reiss)"),
    ("生态翻译学 (Hu Gengshen)", "生态翻译学 (Hu Gengshen)"),
)


#: 面板能改的策略字段。预设之间的差异**只在这些字段上比较** —— 预设里若有这个
#: 面板没暴露的键（未来的新开关），把它算成"用户改过"会让"已自定义"常年亮着。
_MANAGED_STRATEGY_KEYS: tuple[str, ...] = (
    "auto_term", "use_tm", "enable_understanding", "enable_review",
    # #650: not part of any preset — it is the opt-in on top of 审校 — but the
    # estimate and the panel round-trip both need it.
    "full_review",
    "strict_terminology_governance", "segmentation_mode",
    "translation_concurrency", "batch_profile", "knowledge_feedback",
)

class ElidedLabel(QLabel):
    """单行文案：宽度不够时**省略**，而不是把字切掉。

    为什么需要它：``QLabel`` 的 ``minimumSizeHint`` 是整行文字的宽度，放进一个宽度
    由布局分配的控件里（三个选项等分一行）时，窄一点就只剩"硬裁"——文字被切在半途，
    看起来像排版坏了。长语言（德语/俄语）与窄窗正是会碰到这个的组合。

    做法：横向 ``Ignored`` 把"我需要的宽度"从布局里摘掉（否则省略后 sizeHint 变小、
    布局再分配、再省略，来回抖），再按实际宽度取 ``elidedText``。完整文案仍可从
    按钮的 tooltip 读到。
    """

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(str(text), parent)
        self._full_text = str(text)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, value: str) -> None:  # noqa: N802 - Qt 命名
        """设置**完整**文案；要不要省略由 :meth:`_apply_elide` 按当前宽度决定。

        ⚠️ 覆写 ``setText`` 是必须的：折叠摘要这类文案会在载入/切换模式时改写，
        若只更新显示的那一行，``fullText()`` 与 tooltip 就会停在旧内容上。
        """
        self._full_text = str(value)
        self._apply_elide()

    def fullText(self) -> str:
        """未经省略的原文（自动化断言用）。"""
        return self._full_text

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._apply_elide()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        width = self.width()
        if width <= 0:
            # 还没排过版：先放完整文案，等价于"装得下"。
            super().setText(self._full_text)
            return
        fitted = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, width)
        if fitted != self.text():
            super().setText(fitted)


class DisclosureSection(QWidget):
    """紧凑折叠区块：标题 + **常驻摘要**（+ 可选警示）→ 展开才是正文。

    折叠头和上下的 :class:`components.FormRow` 是同一种行：静止时没有盒子，悬停时文字
    变深，焦点态由 QSS 自己画。

    与"只显示一个小箭头"的做法有两处刻意的差别：

    * **收起时也要读得懂**：摘要常驻在标题右侧（如 ``视觉理解 · 自动判断``），它是
      "这个文档现在按什么方式读"的答案 —— 不该要用户先展开才能知道；
    * **可执行的错误不藏在关着的区块里**：:meth:`set_warning` 把一条短警示挂在标题
      右侧（danger 色），收起状态下同样可见。

    折叠头是 ``QPushButton``（可 Tab、空格开合、有 ``accessibleName``），不是只有
    箭头能点。
    """

    toggled = Signal(bool)

    def __init__(self, title: str, parent: QWidget | None = None, *,
                 heading: bool = False) -> None:
        """``heading``：这一行是一个小标题，摘要紧跟在标题后面，展开后收起。"""
        super().__init__(parent)
        self._heading = bool(heading)
        self.button = QPushButton()
        self.button.setObjectName("settingsGroupHeader")
        self.button.setMinimumHeight(components.FORM_ROW_HEIGHT)
        self.button.setCheckable(True)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setAccessibleName(title)
        self.title_label = QLabel(title)
        if heading:
            style_module.set_text_role(self.title_label, "section")
        else:
            self.title_label.setObjectName("rowTitle")
        self.summary_label = ElidedLabel("")
        self.summary_label.setObjectName("rowHint" if heading else "rowValue")
        self.summary_label.setAlignment((Qt.AlignmentFlag.AlignLeading if heading
                                         else Qt.AlignmentFlag.AlignTrailing)
                                        | Qt.AlignmentFlag.AlignVCenter)
        self.warning_label = QLabel("")
        self.warning_label.setObjectName("statusError")
        self.warning_label.setVisible(False)
        self.chevron = icons.IconLabel("chevron-down", 12, "library-ink-2")

        row = QHBoxLayout(self.button)
        row.setContentsMargins(0, theme_module.SPACE["xs"], 0, theme_module.SPACE["xs"])
        row.setSpacing(theme_module.SPACE["md" if heading else "sm"])
        row.addWidget(self.title_label)
        row.addWidget(self.summary_label, 1)
        row.addStretch(0)
        row.addWidget(self.warning_label, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.chevron, 0, Qt.AlignmentFlag.AlignVCenter)

        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, theme_module.SPACE["xs"], 0, theme_module.SPACE["lg"])
        self.body_layout.setSpacing(theme_module.SPACE["sm"])

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.button)
        column.addWidget(self.body)

        self.button.toggled.connect(self._sync)
        self._sync(False)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.button.hasFocus() and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.button.click()
            event.accept()
            return
        super().keyPressEvent(event)

    def _sync(self, expanded: bool) -> None:
        self.body.setVisible(bool(expanded))
        if self._heading:
            policy = self.summary_label.sizePolicy()
            policy.setRetainSizeWhenHidden(True)      # 箭头留在末端，不跟着摘要挪动
            self.summary_label.setSizePolicy(policy)
            self.summary_label.setVisible(not expanded)
        self.chevron.set_icon("chevron-up" if expanded else "chevron-down", "library-ink-2")
        self.toggled.emit(bool(expanded))

    def set_summary(self, text: str) -> None:
        """收起状态下也看得见的一行答案。"""
        self.summary_label.setText(str(text or ""))
        self.summary_label.setToolTip(str(text or ""))

    def set_warning(self, text: str) -> None:
        """可执行的警示：挂在标题右侧，**不随折叠消失**。空串表示没有警示。"""
        value = str(text or "")
        self.warning_label.setText(value)
        self.warning_label.setVisible(bool(value))
        self.warning_label.setToolTip(value)

    def is_expanded(self) -> bool:
        return self.button.isChecked()


def _compact_count(value: int) -> str:
    """3.4 万 / 34k：中文界面按万，其余按 k / M。"""
    value = max(0, int(value or 0))
    if i18n.language().startswith("zh"):
        if value < 10000:
            return format(value, ",")
        return f"{value / 10000:.1f}".rstrip("0").rstrip(".") + " 万"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    return f"{round(value / 1000)}k" if value >= 1000 else str(value)


def _duration(minutes: float) -> str:
    minutes = float(minutes or 0)
    if minutes < 1:
        return i18n.tr('不到 1 分钟')
    if minutes < 90:
        return i18n.tr('约 {v0} 分钟', v0=int(round(minutes)))
    return i18n.tr('约 {v0} 小时', v0=f"{minutes / 60:.1f}".rstrip("0").rstrip("."))


class TaskSetupPanel(QWidget):
    """译前准备：输入与上下文 / 翻译设置 / 交付内容 / 开始翻译。"""

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        """不低于**自然宽度**：这一页是竖排表单，比它自己算出来的宽度更窄时，语言
        下拉、模式卡和说明会被横向切掉，又没有横向滚动条可救（复审实测中文能缩到
        438、俄语 556）。高度仍按布局的来（纵向可滚动）。
        """
        hint = super().minimumSizeHint()
        width = max(hint.width(), self.sizeHint().width())
        return QSize(width, hint.height())

    startRequested = Signal(dict)
    #: 「归入项目」旁边的新建入口。面板自己**不建**项目：创建会写盘、要弹名称输入框、
    #: 还要刷新首页的项目列表，那些都是 window 的职责（它持有对话框与其它页面）。
    #: 面板只负责发出意图，再由 window 调 `add_project()` 把结果填回来。
    createProjectRequested = Signal()
    #: 译前翻译范围入口（#28）：结构区块只发意图，对话框与状态变更在 window。
    scopeRequested = Signal()
    termbaseAddRequested = Signal()
    styleProfileRequested = Signal()
    profileEditRequested = Signal()
    connectionSettingsRequested = Signal()
    termbaseRemoveRequested = Signal()
    literatureAddRequested = Signal()
    literatureRemoveRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # 整页是一块白底（和任务库、交付页同一种）；滚动区的 viewport 是透明的，底色在这里画。
        self.setObjectName("setupPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._choices: dict = {}
        self._view: dict = {}
        self._loading = False
        #: 用户已主动修改过的字段组：``"delivery"`` 和 ``"strategy"``。
        #: 同一任务的后台刷新遇到脏字段时跳过对应控件，避免覆盖未提交的编辑。
        #: 切换到不同任务时在 ``load()`` 里清零。
        self._dirty: set[str] = set()
        #: ``_dirty`` 所属的任务 ID（切任务时用来判断是否要清零）。
        self._dirty_job: str = ""
        # 模式成本预估：原文的段数与字符数在后台读一次（每个任务一次）。
        self._size: dict = {}
        self._size_job = ""
        self._usage_cap_default_rule: dict | None = None
        self._usage_cap_default_persisted: dict | None = None
        self._usage_cap_note = ""
        #: 用户在这一页选的是哪一种；空串时由已保存的上限推出来。
        self._usage_cap_mode = ""
        self._local_cost = False
        self._size_runner = TaskRunner(self, max_threads=1)
        #: 当前任务是不是 PDF。扫描件识别整块只对 PDF 出现（见 `_sync_ocr_visibility`）。
        self._is_pdf = False
        #: 文字层质量后台检查的任务 ID 与最近一次结果。
        self._tlq_job: str = ""
        self._scan_quality: dict = {}

        # 两栏：左边是这份文档（agent 读到了什么），右边是要做的决定。
        # 右栏自上而下按"必须 → 常用 → 可以不管"排列，「开始翻译」紧跟在决定之后。
        # F5（2026-11-04 UI 审查）：主行动「开始翻译」原来跟着内容一起滚，1238×720 的
        # 首屏看不到它——而它是整个任务的起点。现在内容放进面板**自己的**滚动区，
        # 主行动条留在滚动区外吸底：矮窗口滚的是内容，按钮的位置不动。
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.body = QWidget()
        self.body.setObjectName("transparent")
        page = QHBoxLayout(self.body)
        page.setContentsMargins(theme_module.SPACE["xl"], theme_module.SPACE["md"],
                                theme_module.SPACE["xl"], theme_module.SPACE["xl"])
        page.setSpacing(theme_module.SPACE["xxl"])
        # 两栏作为一个整体居中：宽屏上左右留白对称，内容不贴在一边。
        page.addStretch(1)
        self.overview = DocumentOverview()
        page.addWidget(self.overview, 0, Qt.AlignmentFlag.AlignTop)
        content = QWidget()
        content.setMinimumWidth(420)
        content.setMaximumWidth(660)
        # 先把右栏放宽到上限，再把剩下的分给两边留白。
        page.addWidget(content, 100, Qt.AlignmentFlag.AlignTop)
        page.addStretch(1)
        column = QVBoxLayout(content)
        # 封面四周给影子留了一圈，右栏从同样的高度开始，第一行才和封面顶边对齐。
        column.setContentsMargins(0, theme_module.SPACE["xs"], 0, 0)
        column.setSpacing(theme_module.SPACE["lg"] + 2)

        self.target_box = LanguageComboBox()
        self.target_box.setEditable(True)
        self.target_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.target_box.setAccessibleName(i18n.tr('目标语言'))
        self._build_scope_and_project()
        self._build_glossary_section()
        self._build_style_card()
        self._build_execution_options()
        options = self._build_options()
        # ① 语言：原文默认「自动识别」；智能画像识别出来后先填上，用户看到不对再改。
        self.source_box = LanguageComboBox()
        self.source_box.setAccessibleName(i18n.tr('原文语言'))
        self.source_box.setToolTip(i18n.tr(
            '读扫描页时会告诉视觉模型这是哪种语言；共用一套字母的语言'
            '（如阿拉伯语、乌尔都语、波斯语、维吾尔语）明确指定后误读更少。'))
        self.source_box.addItem(i18n.tr('自动识别'), "")
        self.source_box.activated.connect(lambda _index: self._source_picked_by_user())
        self.source_box.currentIndexChanged.connect(lambda _index: self._source_changed())
        self._source_user_set = False
        pair = QGridLayout()
        column.addLayout(pair)
        pair.setHorizontalSpacing(theme_module.SPACE["md"])
        pair.setVerticalSpacing(theme_module.SPACE["xs"])
        for col, box in ((0, self.source_box), (2, self.target_box)):
            caption = QLabel(box.accessibleName())
            caption.setObjectName("groupHeader")
            caption.setBuddy(box)
            pair.addWidget(caption, 0, col)
            box.setObjectName("languagePicker")
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            pair.addWidget(box, 1, col)
            pair.setColumnStretch(col, 1)
        pair.addWidget(DirectionArrow(), 1, 1, Qt.AlignmentFlag.AlignCenter)
        self.source_hint = QLabel(i18n.tr('由智能画像识别，可修改'))
        self.source_hint.setObjectName("rowHint")
        self.source_hint.setWordWrap(True)
        self.source_hint.hide()
        pair.addWidget(self.source_hint, 2, 0)
        # 扫描件的文字层不可靠时，先让用户决定用哪一份识别结果。
        self.scan_choice_card = ScanChoiceCard()
        self.scan_choice_card.choiceChanged.connect(self._on_scan_choice_changed)
        column.addWidget(self.scan_choice_card)
        # ② 翻译模式：快速 / 标准 / 精细
        column.addWidget(self._build_strategy_card())
        # ③ 交付内容（#836 常驻展开，不藏进二级折叠）
        self.delivery_card = self._build_delivery_section()
        column.addWidget(self.delivery_card)
        # ④ 上次的判断（有才出现）与高级设置：可以不管的都在这里，收起时写着现在的取值
        column.addWidget(options)
        column.addStretch(1)

        # 滚动区：内容比窗口高时自己滚，不把窗口顶出屏幕。
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.setWidget(self.body)
        root.addWidget(self.scroll, 1)

        # 吸底动作条：它不属于滚动内容，滚多远都在。
        # #473: a same-family reviewer is a courtesy hint above the start button.
        self.review_family_hint = ReviewFamilyHint()
        self._connection_problem = ""
        self.footer_bar = SetupFooter()
        self.start_button = self.footer_bar.start_button
        self.start_button.clicked.connect(self._start_clicked)
        self.approval_box.toggled.connect(lambda on: self.start_button.setText(
            i18n.tr('开始并等待审批') if on else i18n.tr('开始翻译')))
        self.connection_note = self.footer_bar.connection_note
        self.connection_button = self.footer_bar.connection_button
        self.connection_button.clicked.connect(self.connectionSettingsRequested.emit)
        self.delivery_footer_label = self.footer_bar.files_label
        root.addWidget(FooterDock(self.review_family_hint, self.footer_bar,
                                  margin=theme_module.SPACE["xl"]))

        # 示例译文跟着目标语言走（只有简体中文 / 日语 / 西班牙语有示例）。
        self.target_box.currentTextChanged.connect(lambda _text: self._sync_style_samples())
        self._sync_style_samples()

        # 高级项改动后重新计算"与预设相差几项"，并联动研究产物的可见性。
        self.auto_term_box.stateChanged.connect(self._on_advanced_changed)
        self.tm_box.stateChanged.connect(self._on_advanced_changed)
        self.review_box.stateChanged.connect(self._on_review_changed)
        self.full_review_box.toggled.connect(self._on_advanced_changed)
        self.strict_terms_box.stateChanged.connect(self._on_advanced_changed)
        self.knowledge_box.stateChanged.connect(self._on_advanced_changed)
        self.understanding_box.stateChanged.connect(self._on_advanced_changed)
        self.seg_mode_seg.changed.connect(self._on_advanced_changed)
        self.concurrency_box.valueChanged.connect(self._on_advanced_changed)
        self.batch_seg.changed.connect(self._on_advanced_changed)

    # ================= 构建 =================

    def _build_scope_and_project(self) -> None:
        """左栏封面下面的两项：翻译范围（打开范围对话框）和归入项目（选择或新建）。

        建项目会写盘、要弹名称输入框，所以这里只发意图，由 window 建好再调 `add_project()`。
        """
        # 原文结构（#27，只读）+ 译前范围入口（#28）：左栏的范围条用同一份大纲。
        self.source_section = SourceOutlineSection()
        self.source_section.scopeRequested.connect(self.scopeRequested.emit)
        self.source_section.outlineChanged.connect(self._sync_scope_entry)
        self.scope_entry = self.overview.scope_entry
        self.scope_entry.clicked.connect(self.scopeRequested.emit)
        self.scope_entry.setEnabled(False)
        self.project_box = self.overview.project_tag
        self.project_box.setAccessibleName(i18n.tr('归入项目'))
        self.project_box.currentIndexChanged.connect(self._on_project_changed)
        self.new_project_button = self.project_box.new_button
        self.new_project_button.setAccessibleName(i18n.tr('新建项目…'))
        self.new_project_button.setToolTip(i18n.tr('创建新项目，并把它选为本次任务的归属。'))
        self.new_project_button.clicked.connect(lambda: self.createProjectRequested.emit())

    def _sync_scope_entry(self) -> None:
        self.scope_entry.set_outline(self.source_section.outline().get("nodes") or [])
        self.scope_entry.setEnabled(self.source_section.scope_button.isEnabled())

    def _build_options(self) -> QWidget:
        """报告设置（只在写报告时）、上次的判断、高级设置。"""
        group = components.FormGroup()
        group.add_row(self._build_literature_row())
        group.add_row(self._build_theory_row())
        self.precedent_cards = PrecedentCardsPanel(self)
        group.add_row(self.precedent_cards)
        group.add_row(self.advanced_section)
        self.options_group = group
        return group

    def _mode_options(self) -> list[dict]:
        """翻译模式开关的数据：**键**是核心的预设键，步骤读预设里的真实开关。"""
        options: list[dict] = []
        for item in self._choices.get("strategy_presets") or []:
            key = str(item.get("key") or "")
            if not key:
                continue
            config = dict(item.get("config") or {})
            options.append({
                "key": key,
                "label": i18n.tr(str(item.get("label") or key)),
                "description": i18n.tr(str(item.get("description") or "")),
                "steps": tuple((i18n.tr(label), bool(config.get(flag)))
                               for label, flag in MODE_STEPS) if config else (),
            })
        return options

    def _build_glossary_section(self) -> None:
        """术语库：标题行上的小入口；点开是当前用的术语库和添加 / 移除。"""
        hint = i18n.tr('可选：添加术语库（Excel / CSV / TBX）或翻译记忆（TMX），用于保持术语与专名一致。')
        self.glossary_section = EntrySection(i18n.tr('术语库'), "book")
        self.glossary_section.button.set_hint(hint)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        row = QHBoxLayout()
        self.glossary_section.body_layout.addLayout(row)
        row.setSpacing(theme_module.SPACE["sm"])
        copy = QVBoxLayout()
        row.addLayout(copy, 1)
        copy.setSpacing(theme_module.SPACE["xxs"])
        self.glossary_value = ElidedLabel("—")
        self.glossary_value.setObjectName("rowTitle")
        copy.addWidget(self.glossary_value)
        note = components.RowLabel(hint)
        note.setObjectName("rowHint")
        note.setWordWrap(True)
        copy.addWidget(note)
        self.glossary_add_button = QPushButton(i18n.tr('添加…'))
        style_module.set_button(self.glossary_add_button, "secondary", small=True)
        self.glossary_add_button.setToolTip(
            i18n.tr('支持 Excel、CSV、TBX（术语）和 TMX（翻译记忆）。'))
        self.glossary_add_button.clicked.connect(self.termbaseAddRequested.emit)
        self.glossary_remove_button = QPushButton(i18n.tr('移除'))
        style_module.set_button(self.glossary_remove_button, "quiet", small=True)
        self.glossary_remove_button.clicked.connect(self.termbaseRemoveRequested.emit)
        self.glossary_remove_button.setVisible(False)
        row.addWidget(self.glossary_remove_button, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.glossary_add_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def _build_literature_row(self) -> QWidget:
        """参考资料：报告引用的文献来源，只在要写报告时出现。"""
        self.literature_value = ElidedLabel("—")
        self.literature_value.setObjectName("rowValue")
        self.literature_value.setAlignment(Qt.AlignmentFlag.AlignTrailing
                                           | Qt.AlignmentFlag.AlignVCenter)
        self.literature_add_button = QPushButton(i18n.tr('添加参考资料…'))
        style_module.set_button(self.literature_add_button, "quiet", small=True)
        self.literature_add_button.setToolTip(i18n.tr(
            '支持 PDF、DOCX、Markdown、TXT、BibTeX / RIS（含 Zotero 导出）；也可导入已有文献证据注册表（.json）。'))
        self.literature_add_button.clicked.connect(self.literatureAddRequested.emit)
        self.literature_remove_button = QPushButton(i18n.tr('移除参考资料'))
        style_module.set_button(self.literature_remove_button, "quiet", small=True)
        self.literature_remove_button.clicked.connect(self.literatureRemoveRequested.emit)
        self.literature_remove_button.setVisible(False)
        self.literature_field = components.FormRow(
            i18n.tr('参考资料'), self.literature_add_button, self.literature_remove_button,
            value=self.literature_value,
            tooltip=i18n.tr('报告引用的文献来源；运行时解析并记录来源位置。'))
        self.literature_field.setVisible(False)
        return self.literature_field

    def _build_theory_row(self) -> QWidget:
        """报告的理论框架（与 Web 端"研究产物 → 报告设置"一致），同样只在要写报告时出现。"""
        self.theory_box = RowPicker()
        self.theory_box.setAccessibleName(i18n.tr('理论框架'))
        self.theory_field = components.FormRow(
            i18n.tr('理论框架'), self.theory_box,
            tooltip=i18n.tr('根据文本特征、案例证据与可用文献确定；仅在证据充分时使用。'))
        self.theory_field.setVisible(False)
        return self.theory_field

    def _build_document_section(self) -> QWidget:
        """「文档识别」：扫描件怎么读成文字。只对 PDF 有意义，其他原文不显示这一项。

        这里刻意不叫「OCR」：默认走的是**视觉理解**，它恰恰由 ``ocr_backend == "online"``
        触发；用 OCR 当区块名会让用户以为自己的选择没生效。
        """
        section = QWidget()
        section.setObjectName("transparent")
        column = QVBoxLayout(section)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme_module.SPACE["xs"] + 2)
        heading = group_heading(i18n.tr('文档识别'))
        self.outline_link = heading.add(OutlineLink(self.source_section.section))
        column.addWidget(heading)

        # 真值是 ocr_backend_box（不显示）：两个单选框和「引擎」只是它的两半。
        self.ocr_box = QWidget()
        self.ocr_box.setObjectName("transparent")
        column.addWidget(self.ocr_box)
        ocr_layout = QVBoxLayout(self.ocr_box)
        ocr_layout.setContentsMargins(0, 0, 0, 0)
        ocr_layout.setSpacing(theme_module.SPACE["sm"])
        self.ocr_backend_box = style_module.ComboBox(self.ocr_box)
        self.ocr_backend_box.hide()
        self.ocr_vision_radio = SettingRadio(i18n.tr('视觉理解'), i18n.tr(
            '把页面图像交给模型直接读成结构，需要可用的模型连接。只影响没有文本层的页面。'))
        self.ocr_local_radio = SettingRadio(i18n.tr('本机 OCR'), i18n.tr(
            '用本机引擎识别文字，不走视觉理解。只影响没有文本层的页面。'))
        self._ocr_sources = QButtonGroup(self)
        for button in (self.ocr_vision_radio, self.ocr_local_radio):
            self._ocr_sources.addButton(button)
        self._ocr_sources.buttonClicked.connect(lambda _button: self._pick_ocr_source())

        when = QWidget()
        when.setObjectName("transparent")
        when_row = QHBoxLayout(when)
        when_row.setContentsMargins(0, 0, 0, 0)
        when_row.setSpacing(theme_module.SPACE["sm"])
        when_label = QLabel(i18n.tr('何时识别'))
        when_label.setObjectName("rowHint")
        when_row.addWidget(when_label)
        self.ocr_mode_box = style_module.ComboBox()
        self.ocr_mode_box.setAccessibleName(i18n.tr('何时识别'))
        when_row.addWidget(self.ocr_mode_box)
        ocr_layout.addWidget(OcrSource((self.ocr_vision_radio, self.ocr_local_radio), when))

        # 引擎、语言、精度只有本机 OCR 用得上（视觉理解固定按 150 DPI 送图）。
        self.ocr_engine_box = FieldCombo()
        self.ocr_engine_box.set_caption(i18n.tr('引擎'))
        self.ocr_engine_box.activated.connect(lambda _index: self._pick_ocr_source())
        self.ocr_language_box = LanguageFieldCombo()
        self.ocr_language_box.set_caption(i18n.tr('识别语言'))
        explain(self.ocr_language_box, i18n.tr('必须与扫描文字一致，不会自动检测。'))
        self.ocr_quality_box = FieldCombo()
        self.ocr_quality_box.set_caption(i18n.tr('精度'))
        self.ocr_local_row = EvenRow(
            self.ocr_engine_box, self.ocr_language_box, self.ocr_quality_box)
        ocr_layout.addWidget(self.ocr_local_row)
        self.ocr_warning = QLabel("")
        self.ocr_warning.setObjectName("statusError")
        self.ocr_warning.setWordWrap(True)
        self.ocr_warning.setVisible(False)
        ocr_layout.addWidget(self.ocr_warning)

        self.ocr_backend_box.currentIndexChanged.connect(
            lambda _index: self._sync_ocr_visibility())
        self.ocr_language_box.currentIndexChanged.connect(
            lambda _index: self._sync_ocr_warning())
        self.ocr_mode_box.currentIndexChanged.connect(self._on_ocr_mode_changed)
        self.ocr_box.setVisible(False)
        return section

    def _pick_ocr_source(self) -> None:
        """单选框 / 引擎 → 真值（``ocr_backend_box``）。"""
        value = "online"
        if self.ocr_local_radio.isChecked():
            value = str(self.ocr_engine_box.currentData() or "tesseract")
        index = self.ocr_backend_box.findData(value)
        if index >= 0:
            self.ocr_backend_box.setCurrentIndex(index)

    def _fill_ocr_engines(self) -> None:
        """「引擎」只列本机的两种；没装的不能选。"""
        box = self.ocr_engine_box
        box.clear()
        for row in range(self.ocr_backend_box.count()):
            value = str(self.ocr_backend_box.itemData(row) or "")
            if value == "online":
                continue
            box.addItem(self.ocr_backend_box.itemText(row).rpartition(" · ")[2], value)
            usable = self.ocr_backend_box.model().item(row).isEnabled()
            box.model().item(box.count() - 1).setEnabled(usable)
        usable = [row for row in range(box.count()) if box.model().item(row).isEnabled()]
        if usable:
            box.setCurrentIndex(usable[0])

    def _build_strategy_card(self) -> QWidget:
        """翻译模式：快速 / 标准 / 精细。标题右边是翻译风格和术语库两个小入口。"""
        card = QWidget()
        body = QVBoxLayout(card)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme_module.SPACE["sm"])
        heading = style_module.set_text_role(QLabel(i18n.tr('翻译模式')), "section")
        self.mode_heading = TitleChips(heading, gap=theme_module.SPACE["lg"])
        body.addWidget(self.mode_heading)
        for section, other in ((self.style_section, self.glossary_section),
                               (self.glossary_section, self.style_section)):
            self.mode_heading.add(section.button)
            body.addWidget(section)
            # 同一时间只展开一个。
            section.toggled.connect(lambda opened, rest=other: rest.button.setChecked(False)
                                    if opened else None)

        # 一行开关，下面只说这一档会做什么、大约多少次调用（读真实配置，不读模式名）。
        self.mode_selector = ModeSwitch()
        self.mode_selector.setAccessibleName(i18n.tr('翻译模式'))
        self.mode_selector.changed.connect(self._on_strategy_preset)
        body.addWidget(self.mode_selector)
        self.mode_captions = QHBoxLayout()
        body.addLayout(self.mode_captions)
        self.mode_captions.setSpacing(2)
        self.mode_summary = QLabel("")
        self.estimate_label = QLabel("")
        for label in (self.mode_summary, self.estimate_label):
            label.setObjectName("rowHint")
            label.setWordWrap(True)
            body.addWidget(label)
        self.estimate_label.hide()

        return card

    def _build_execution_options(self) -> None:
        """高级设置（默认收起）：翻译流程、切分与请求、文档识别，三块各有各的样子。

        模式已经是其中大部分的模板，多数人不需要逐项改；收起时标题后面写着现在的取值。
        """
        self.advanced_section = DisclosureSection(i18n.tr('高级设置'), heading=True)
        self.advanced_toggle = self.advanced_section.button
        self.advanced_label = self.advanced_section.title_label
        self.advanced_chevron = self.advanced_section.chevron
        self.advanced_body = self.advanced_section.body
        self.advanced_toggle.setToolTip(i18n.tr('展开或收起审校与执行参数'))
        self.advanced_section.toggled.connect(lambda _on: self._sync_ocr_warning())
        body = self.advanced_section.body_layout
        body.setSpacing(theme_module.SPACE["sm"])

        # ---- 翻译流程：译前 → 翻译中 → 译后 ------------------------------------
        # 自定义状态只在**实际生效的配置**与所选模式不同时亮出来，同时给出退回默认的出口。
        self.workflow_heading = group_heading(i18n.tr('翻译流程'))
        self.strategy_note = QLabel(i18n.tr('已自定义'))
        self.strategy_note.setObjectName("rowHint")
        self.restore_button = TextAction(i18n.tr('恢复默认'))
        self.restore_button.clicked.connect(self._restore_strategy_preset)
        for chip in (self.strategy_note, self.restore_button):
            self.workflow_heading.add(chip).setVisible(False)
        body.addWidget(self.workflow_heading)

        self.understanding_box = SettingCheck(
            i18n.tr('建立文档画像'), i18n.tr('先分析全文，术语与上下文更准；更慢'))
        self.auto_term_box = SettingCheck(
            i18n.tr('自动识别术语'), i18n.tr('提取关键术语，保持译名一致'))
        self.strict_terms_box = SettingCheck(
            i18n.tr('确认并锁定术语'), i18n.tr('确认候选术语，锁定要沿用的译名'))
        self.approval_box = SettingCheck(
            i18n.tr('审批全书设定集'),
            i18n.tr('抽完术语后先停下，等你批准全书设定集再开始翻译。'))
        self.approval_box.stateChanged.connect(self._on_approval_changed)
        self.tm_box = SettingCheck(
            i18n.tr('使用翻译记忆'), i18n.tr('参考已保存的历史译文'))
        self.knowledge_box = SettingCheck(
            i18n.tr('每批知识反馈'),
            i18n.tr('每批译完后记下专名与候选术语，保持前后译名一致；关闭可省约 15% token'))
        self.review_box = SettingCheck(
            i18n.tr('自动审校'), i18n.tr('完成初译后进行额外检查'))
        self.review_scope = ReviewScope()
        self.full_review_box = self.review_scope.every
        self.stage_card = StageCard()
        self.stage_card.add_stage(i18n.tr('译前'), self.understanding_box, self.auto_term_box,
                                  self.strict_terms_box, self.approval_box)
        self.stage_card.add_stage(i18n.tr('翻译中'), self.tm_box, self.knowledge_box)
        self.stage_card.add_stage(i18n.tr('译后'), self.review_box, self.review_scope)
        self._sync_full_review_enabled()
        body.addWidget(self.stage_card)

        # ---- 切分与请求：一行四个小控件 ----------------------------------------
        body.addSpacing(theme_module.SPACE["sm"])
        body.addWidget(group_heading(i18n.tr('切分与请求')))
        self.request_row = FieldRow()
        body.addWidget(self.request_row)
        self.seg_mode_seg = style_module.SegmentedControl([
            ("sentence", i18n.tr('按句')),
            ("paragraph", i18n.tr('按段')),
            ("lines", i18n.tr('保留换行（诗歌/歌词/剧本）'))])
        self.request_row.add(
            i18n.tr('文本切分方式'), self.seg_mode_seg,
            i18n.tr('按句提供主流 CAT 工具的逐句对照；按段保留清洗后的整段；'
                    'TXT 诗歌/歌词/剧本可显式保留换行，每个非空行保持行结构，'
                    '空行分诗节。默认关闭。'))
        self.batch_seg = BatchSizeControl()
        self.batch_seg.changed.connect(lambda _v: self._sync_batch_hint())
        self.batch_hint = self.batch_seg.hint
        self.request_row.add(i18n.tr('批次大小'), self.batch_seg)
        self.concurrency_box = components.RollingCounter(
            4, minimum=1, maximum=16, step=1, size="md", show_separator=False)
        self.concurrency_box.setAccessibleName(i18n.tr('并发请求数'))
        self.request_row.add(
            i18n.tr('并发请求数'), self.concurrency_box,
            i18n.tr('同时请求的批次数；提高并发可能加速，也可能影响上下文衔接。重视连续性可选 1。'))
        # 用量上限：不限 / 固定次数 / 按预估；后两种在下面一行给出数字。
        self.usage_cap_choice = UsageCapChoice()
        self.usage_cap_choice.changed.connect(self._pick_usage_cap_mode)
        self.usage_cap_row = self.request_row.add(
            i18n.tr('用量上限'), self.usage_cap_choice,
            ('' if i18n.language().startswith('zh') else ' ').join((
                i18n.tr('到 80% 提醒你，到上限停下，译好的都保留。'), i18n.tr('失败重试也算次数。'))))
        body.addWidget(self.batch_seg.detail)
        self.usage_cap_panel = UsageCapEditor()
        self.usage_cap_panel.changed.connect(self._on_usage_cap_changed)
        self.usage_cap_panel.setVisible(False)
        body.addWidget(self.usage_cap_panel)

        # ---- 原文怎么读：扫描件的识别方式（只有 PDF）和读到的结构 -----------------
        body.addSpacing(theme_module.SPACE["sm"])
        self.doc_section = self._build_document_section()
        body.addWidget(self.doc_section)
        body.addWidget(self.source_section)

    def _build_style_card(self) -> None:
        """翻译风格：标题行上的小入口（默认收起，取值是当前风格）。

        风格不是核心设置：足够强的模型会自己判断语气与措辞，所以默认「沿用设置」，
        入口上只读出答案。展开后是风格卡片、「智能画像」、所选风格的一句示例
        和一行可选的补充约束——不再有人工调节的滑块。

        真值仍是 ``style_box``（隐藏的下拉框，"沿用设置"在第 0 项）；四个强度值
        （``style_sliders``）保留为**不显示**的内部状态：选中风格时自动放到该风格的
        默认位置，随任务配置一起保存，配置格式与旧版一致。
        """
        from . import style_cards

        self.style_section = EntrySection(i18n.tr('翻译风格'), "feather")
        self._style_recommendation: dict = {}
        section = self.style_section
        inner = section.body_layout
        inner.setSpacing(theme_module.SPACE["md"])

        # ---- 入口：智能画像 / 沿用设置（说明进悬停提示） ------------------------
        self.style_profile_button = QPushButton(i18n.tr('智能画像'))
        style_module.set_button(self.style_profile_button, "plain")
        self.style_profile_button.setIcon(icons.icon("sparkles", 14, "accent"))
        self.style_profile_button.setToolTip(
            i18n.tr('抽样读几段原文，让模型推荐适合的风格（需要一次模型调用）'))
        self.style_profile_button.clicked.connect(self.styleProfileRequested.emit)
        self.style_inherit_button = QPushButton(i18n.tr('沿用设置'))
        style_module.set_button(self.style_inherit_button, "plain")
        self.style_inherit_button.setCheckable(True)
        self.style_inherit_button.setToolTip(i18n.tr('沿用设置里的风格规则'))
        self.style_inherit_button.clicked.connect(lambda: self.style_box.setCurrentIndex(0))
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        actions = QHBoxLayout()
        inner.addLayout(actions)
        actions.setSpacing(theme_module.SPACE["md"])
        actions.addStretch(1)
        actions.addWidget(self.style_profile_button)
        actions.addWidget(self.style_inherit_button)

        # 推荐结果只在用过「智能画像」之后才出现。
        self.style_accept_button = QPushButton(i18n.tr('接受推荐'))
        style_module.set_button(self.style_accept_button, "primary")
        self.style_accept_button.clicked.connect(self._accept_style_recommendation)
        self.style_accept_button.setVisible(False)
        self.style_status = QLabel("")
        self.style_status.setObjectName("hint")
        self.style_status.setWordWrap(True)
        self.style_status.setVisible(False)
        reco_row = QHBoxLayout()
        inner.addLayout(reco_row)
        reco_row.setSpacing(theme_module.SPACE["md"])
        reco_row.addWidget(self.style_status, 1)
        reco_row.addWidget(self.style_accept_button, 0, Qt.AlignmentFlag.AlignVCenter)

        # 文档画像：模型把这份文档当成什么来译（领域 · 文本类型 · 读者 · 语域）。
        # 判断错了可以改；保存后翻译直接用它。
        self.profile_label = QLabel("")
        self.profile_label.setObjectName("hint")
        self.profile_label.setWordWrap(True)
        self.profile_edit_button = QPushButton(i18n.tr('修改画像…'))
        style_module.set_button(self.profile_edit_button, "plain")
        self.profile_edit_button.clicked.connect(self.profileEditRequested.emit)
        self.profile_row = QWidget()
        profile_row = QHBoxLayout(self.profile_row)
        profile_row.setContentsMargins(0, 0, 0, 0)
        profile_row.setSpacing(theme_module.SPACE["md"])
        profile_row.addWidget(self.profile_label, 1)
        profile_row.addWidget(self.profile_edit_button, 0, Qt.AlignmentFlag.AlignVCenter)
        inner.addWidget(self.profile_row)
        self._suggested_profile: dict = {}
        self._sync_profile_row()

        # ---- 风格卡片 ----------------------------------------------------------
        self.style_box = style_module.ComboBox()
        self.style_box.addItem(i18n.tr('沿用设置里的风格规则'), "")
        choices = adapter.style_profile_choices()
        for choice in choices:
            self.style_box.addItem(i18n.tr_dynamic(choice["name"]), choice["id"])
            self.style_box.setItemData(self.style_box.count() - 1,
                                       i18n.tr_dynamic(choice["summary"]), Qt.ItemDataRole.ToolTipRole)
        self.style_box.setVisible(False)
        self.style_box.currentIndexChanged.connect(self._style_changed)
        self.style_cards = style_cards.StyleCardGrid(choices)
        self.style_cards.picked.connect(self._pick_style_card)
        inner.addWidget(self.style_cards)

        # 示例：只显示**选中**风格的那一句（原文在悬停提示里）。
        sample_caption = QLabel(i18n.tr('示例'))
        sample_caption.setObjectName("faint")
        self.style_sample = QLabel("")
        self.style_sample.setObjectName("styleSample")
        self.style_sample.setWordWrap(True)
        self.style_sample.setTextFormat(Qt.TextFormat.PlainText)
        self.style_sample.setToolTip(
            i18n.tr('示例原文：{v0}', v0=style_cards.SAMPLE_SOURCE))
        self.style_sample_row = QWidget()
        sample_row = QHBoxLayout(self.style_sample_row)
        sample_row.setContentsMargins(0, 0, 0, 0)
        sample_row.setSpacing(theme_module.SPACE["md"])
        sample_row.addWidget(sample_caption, 0, Qt.AlignmentFlag.AlignTop)
        sample_row.addWidget(self.style_sample, 1)
        inner.addWidget(self.style_sample_row)

        # 文学风格英译中规则说明（仅文学 + 英文源 + 简体中文时显示）。
        self.style_rules_note = QLabel("")
        self.style_rules_note.setObjectName("hint")
        self.style_rules_note.setWordWrap(True)
        self.style_rules_note.setTextFormat(Qt.TextFormat.PlainText)
        self.style_rules_note.setVisible(False)
        inner.addWidget(self.style_rules_note)

        # ---- 补充约束（可选；占位文字就是说明） -----------------------------------
        self.style_custom = QLineEdit()
        self.style_custom.setPlaceholderText(
            i18n.tr('例如：产品名保留原文；界面名称加引号；不使用感叹号。'))
        self.style_custom.setToolTip(i18n.tr('补充风格约束（可选）'))
        self.style_custom.textChanged.connect(self._style_changed)
        inner.addWidget(self.style_custom)

        # ---- 风格强度：内部状态，不显示 ------------------------------------------
        self.style_sliders: dict[str, QSlider] = {}
        for key, caption, default in adapter.STYLE_ADJUSTMENTS:
            slider = QSlider(Qt.Orientation.Horizontal, section)
            slider.setRange(0, 100)
            slider.setValue(default)
            slider.setAccessibleName(i18n.tr(caption))
            slider.setVisible(False)
            slider.valueChanged.connect(self._style_changed)
            self.style_sliders[key] = slider

        self._sync_style_samples()
        self._style_changed()

    def _pick_style_card(self, style_id: str) -> None:
        index = self.style_box.findData(style_id)
        if index < 0:
            return
        if index == self.style_box.currentIndex():
            return
        self.style_box.setCurrentIndex(index)
        self._apply_style_preset(style_id)

    def _apply_style_preset(self, style_id: str) -> None:
        """选中一种风格时，四个微调滑块回到这种风格的特征位置（等级 × 20）。"""
        from . import style_cards

        levels = style_cards.trait_levels(style_cards.profile_params(style_id))
        for key, slider in self.style_sliders.items():
            if key in levels:
                slider.setValue(levels[key] * 20)

    def _sync_style_samples(self) -> None:
        from . import style_cards

        lang = style_cards.sample_language(self.target_box.currentText()) \
            if hasattr(self, "target_box") else ""
        self.style_cards.set_sample_language(lang)
        self._sync_style_sample()
        self._sync_style_rules_note()

    def _sync_style_rules_note(self) -> None:
        from folith import style_profile as _style_profile

        if not hasattr(self, "style_rules_note"):
            return
        active = (hasattr(self, "target_box") and hasattr(self, "source_box")
                  and str(self.style_box.currentData() or "") == "literary"
                  and _style_profile.literary_zh_rules_active(
                      self.target_box.currentText().strip(),
                      str(self.source_box.currentData() or "")))
        if not active:
            self.style_rules_note.clear()
            self.style_rules_note.setVisible(False)
            return
        heading = i18n.tr_dynamic(_style_profile.LITERARY_ZH_HEADING)
        rules = "\n".join(i18n.tr_dynamic(rule) for rule in _style_profile.LITERARY_ZH_RULES)
        self.style_rules_note.setText(f"{heading}\n{rules}")
        self.style_rules_note.setVisible(True)

    def _sync_style_sample(self) -> None:
        """示例只跟着选中的风格走；沿用设置或目标语言没有示例时整行收起。"""
        text = self.style_cards.sample_for(str(self.style_box.currentData() or ""))
        self.style_sample.setText(text)
        self.style_sample_row.setVisible(bool(text))

    def _style_changed(self, *_args) -> None:
        chosen = bool(self.style_box.currentData())
        for slider in self.style_sliders.values():
            slider.setEnabled(chosen)
        self.style_custom.setEnabled(chosen)
        if hasattr(self, "style_cards"):
            self.style_cards.set_selected(str(self.style_box.currentData() or ""))
            self.style_inherit_button.setChecked(not chosen)
            self._sync_style_sample()
            self._sync_style_rules_note()
        # 没有手动选风格时，风格来自智能画像的分析建议（摘要说出这一点，而不是"沿用设置"）。
        self.style_section.set_summary(
            self.style_box.currentText() if chosen else i18n.tr('智能画像建议'), active=chosen)

    def style_selection(self) -> dict | None:
        """用户选定的风格（没选返回 ``None``，沿用设置里的规则）。"""
        base = str(self.style_box.currentData() or "")
        if not base:
            return None
        return {"selected": base, "source": "user_override",
                "adjustments": {key: slider.value() for key, slider in self.style_sliders.items()},
                "custom_rules": self.style_custom.text().strip(),
                "target_lang": self.target_box.currentText().strip(),
                "source_lang": str(self.source_box.currentData() or "")}

    # -- 原文语言 ------------------------------------------------------------
    def _source_picked_by_user(self) -> None:
        """用户亲手选过：之后的识别结果不再覆盖，"由智能画像识别"的提示也收起。"""
        self._source_user_set = True
        self.source_hint.setVisible(False)

    def _source_changed(self) -> None:
        value = str(self.source_box.currentData() or "")
        if hasattr(self, "style_rules_note"):
            self._sync_style_rules_note()
        if hasattr(self, "batch_hint"):
            self._sync_batch_hint()
        # 左栏的元信息跟着说"原文：…"（自动识别时不说）。
        if hasattr(self, "overview"):
            self.overview.set_document(self.overview._job_id, self.overview._filename,
                                       source_lang=value)
        # 本机 OCR 还没指定识别语言时，顺手用这门语言的语言包（只在列表里有它时）。
        from folith import source_languages as _source_languages

        code = _source_languages.ocr_code(value)
        if code and not str(self.ocr_language_box.currentData() or "").strip():
            index = self.ocr_language_box.findData(code)
            if index >= 0:
                self.ocr_language_box.setCurrentIndex(index)

    def apply_detected_source_language(self, value: str) -> bool:
        """智能画像识别出的原文语言：用户还没亲手选过时才填上，并说明来源。"""
        from folith import source_languages as _source_languages

        value = _source_languages.match(value)
        if not value or self._source_user_set:
            return False
        index = self.source_box.findData(value)
        if index < 0:
            return False
        self.source_box.setCurrentIndex(index)
        self.source_hint.setVisible(True)
        return True

    def set_style_recommendation(self, result: dict) -> None:
        """窗口层把智能画像的结果交回来：显示理由，并给出「接受推荐」。"""
        self.apply_detected_source_language(str((result or {}).get("source_language") or ""))
        recommendation = dict((result or {}).get("recommendation") or {})
        self._style_recommendation = recommendation
        self.style_profile_button.setEnabled(True)
        failed = bool((result or {}).get("failed"))
        names = {item["id"]: item["name"] for item in adapter.style_profile_choices()}
        style_id = str(recommendation.get("recommended_style") or "general")
        reasons = [str(r) for r in recommendation.get("reasons") or []][:3]
        head = i18n.tr('推荐风格：{v0}（置信度 {v1}）',
                       v0=i18n.tr_dynamic(names.get(style_id, style_id)),
                       v1=f"{float(recommendation.get('confidence') or 0):.2f}")
        self.style_status.setText(" · ".join([head] + reasons))
        self.style_status.setVisible(True)
        self._suggested_profile = dict((result or {}).get("document_profile") or {})
        self._sync_profile_row()
        # 失败降级的"通用风格"不是推荐，不给「接受」
        self.style_accept_button.setVisible(not failed)

    def set_review_family_hint(self, config) -> None:
        """#473: non-blocking same-family reviewer hint for the current config."""
        self.review_family_hint.set_hint(model_family.hint_for_config(config))

    def set_connection_problem(self, problem: str) -> None:
        """模型连接的问题（空 = 可用）：开始翻译需要它。"""
        self.connection_note.setText(i18n.tr('还不能翻译：{v0}', v0=i18n.tr_dynamic(problem))
                                     if problem else "")
        self.footer_bar.show_problem(bool(problem))
        # 做不了的事不该是一个可点的蓝色主按钮：旁边已经说了原因和去哪里配置。
        self._connection_problem = str(problem or "")
        self._sync_start_enabled()

    def document_profile(self) -> dict:
        """当前该显示/编辑的画像：用户保存过的优先，否则是智能画像的建议。"""
        saved = dict((self._view or {}).get("document_profile") or {})
        return saved if adapter.profile_summary(saved) else dict(self._suggested_profile)

    def _sync_profile_row(self) -> None:
        saved = adapter.profile_summary((self._view or {}).get("document_profile"))
        suggested = adapter.profile_summary(self._suggested_profile)
        if saved:
            text = i18n.tr('文档画像（已保存）：{v0}', v0=saved)
        elif suggested:
            text = i18n.tr('文档画像（智能画像建议）：{v0}', v0=suggested)
        else:
            text = i18n.tr('文档画像：还没有。开始翻译时会自动分析，也可以先自己填写。')
        self.profile_label.setText(text)

    def reset_style_profile(self) -> None:
        """切换任务时清掉上一个任务的智能画像状态（面板是各任务共用的）。"""
        self._style_recommendation = {}
        self._suggested_profile = {}
        self._sync_profile_row()
        self.style_profile_button.setEnabled(True)
        self.style_accept_button.setVisible(False)
        self.style_status.setText("")
        self.style_status.setVisible(False)

    def set_style_busy(self, busy: bool) -> None:
        self.style_profile_button.setEnabled(not busy)
        if busy:
            self.style_status.setText(i18n.tr('正在读取原文并分析风格…'))
            self.style_status.setVisible(True)
    
    def _accept_style_recommendation(self) -> None:
        style_id = str(self._style_recommendation.get("recommended_style") or "")
        index = self.style_box.findData(style_id)
        if index >= 0:
            self.style_box.setCurrentIndex(index)
            self._apply_style_preset(style_id)
            self.style_section.button.setChecked(True)

    def _build_delivery_section(self) -> QWidget:
        """「交付内容」：常驻展开（#836），每行一种内容，右边是格式。"""
        section = QWidget()
        body = QVBoxLayout(section)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme_module.SPACE["sm"])
        self.delivery_title_label = QLabel(i18n.tr('交付内容'))
        self.delivery_title_label.setObjectName("groupHeader")
        # 交付选择内部已分「主要成品」与「辅助产物」两组小标题，不再叠加重复总标题。
        self.delivery_title_label.hide()
        body.addWidget(self.delivery_title_label)
        # #759: the setup page keeps exactly one summary line — in the footer.
        self.delivery_summary_row = DeliverySummaryRow()
        self.delivery_selector = DeliverySelector(self.delivery_summary_row,
                                                  show_summary=False)
        self.delivery_selector.changed.connect(self._on_delivery_changed)
        body.addWidget(self.delivery_selector)
        self._delivery_boxes = self.delivery_selector.buttons
        self.delivery_summary = QLabel("", section)
        self.delivery_summary.hide()
        return section

    def footer_bar_widget(self) -> QWidget:
        """吸底动作条（主按钮 + 连接提示）。

        它已经不在滚动内容里（F5），外层不需要再搬动它；保留这个取值口给测试与
        ``qt_review_layout_a11y`` 这类需要量它位置的用例。
        """
        return self.footer_bar

    # ================= 数据 =================

    def set_choices(self, choices: dict) -> None:
        """填目录（adapter.setup_choices()）：预设、产物清单、OCR、项目、目标语言。

        ⚠️ **只有显示名走 `i18n.tr()`，取值一律原样保留。** 目录里的标签是中文原文，
        译名是给人看的；写回任务的是 `currentData()` / `key`。这样把界面语言换成英语
        不会把序列化取值也改掉（"不要用翻译后的显示串当持久标识"）。

        例外是**语言自称**（简体中文 / English / 日本語 / العربية…）：把语言名翻成
        界面语言是"翻译了不该翻译的东西"，所以那一组原样显示。
        """
        self._choices = dict(choices or {})
        self._loading = True
        try:
            self.target_box.clear()
            for lang in self._choices.get("target_languages") or []:
                self.target_box.add_language(str(lang), str(lang))
            while self.source_box.count() > 1:
                self.source_box.removeItem(1)
            from folith import source_languages as _source_languages

            for lang in self._choices.get("source_languages") or []:
                self.source_box.add_language(_source_languages.display_name(lang), str(lang))
            self.set_projects(self._choices.get("projects") or [])
            self.ocr_language_box.clear()
            for label, value in self._choices.get("ocr_languages") or []:
                # 语言自称：见方法文档的例外说明。
                self.ocr_language_box.add_language(
                    str(label) if value else i18n.tr(str(label)), str(value))
            if not self.ocr_language_box.count():
                for label, value in _fallback_ocr_languages():
                    self.ocr_language_box.add_language(label, value)
            self._fill_combo(self.ocr_mode_box, self._choices.get("ocr_modes") or [])
            self._fill_combo(self.ocr_backend_box,
                             self._choices.get("ocr_backends") or [])
            local_index = self.ocr_backend_box.findData("tesseract")
            if local_index >= 0:
                from . import adapter
                self.ocr_backend_box.model().item(local_index).setEnabled(bool(adapter.core._find_tesseract()))
            self._fill_ocr_engines()
            self._fill_combo(self.ocr_quality_box,
                             self._choices.get("ocr_quality") or [])
            self.theory_box.clear()
            for label, value in _THEORY_CHOICES:
                self.theory_box.addItem(i18n.tr(label), value)
            self.mode_selector.set_options(self._mode_options())
            while self.mode_captions.count():
                label = self.mode_captions.takeAt(0).widget()
                label.hide()
                label.deleteLater()
            self.batch_seg.set_options([
                (str(profile["key"]),
                 i18n.tr(str(profile.get("label") or profile["key"])))
                for profile in self._choices.get("batch_profiles") or []])
            self.delivery_selector.set_choices(self._choices)
        finally:
            self._loading = False

    def set_projects(self, projects: list[dict]) -> None:
        """只刷新「归入项目」下拉框，并保留当前选中的项目（项目页新建/改名/归档/删除之后）。

        不动面板的其他选择：重建整个面板会抹掉用户在策略/交付上刚做的调整。
        """
        keep = self.project_box.currentData()
        was_loading = self._loading
        self._loading = True
        try:
            self.project_box.clear()
            # 「未分类」（系统工作区）必须排第一：`_set_combo_data` 找不到条目时会落到
            # 第 0 项，而第 0 项若不是未分类，一个项目已归档的任务就会被**静默改归**到
            # 磁盘顺序上的第一个项目。未分类经共享命令归一成 `None`（"没有长期归属"），
            # 所以这个落点是安全的。
            for project in sorted(projects or [], key=lambda item: not item.get("is_system")):
                # ⚠️ 项目名是**用户数据**，绝不能进 i18n：一个叫「标准」的项目会被
                # 静默改写成 "Standard"。只有系统工作区「未分类」和兜底占位符是界面文案。
                name = str(project.get("name") or i18n.tr('未命名项目'))
                if project.get("is_system"):
                    name = i18n.tr('未分类')
                self.project_box.addItem(
                    name,
                    project.get("project_id"))
            index = self.project_box.findData(keep) if keep is not None else -1
            self.project_box.setCurrentIndex(max(index, 0))
        finally:
            self._loading = was_loading

    def add_project(self, project_id: str, name: str) -> bool:
        """把刚新建的项目加入选择器并选中它（window 建完之后调回来）。

        只动「归入项目」这一个下拉框。**不能**用 `load()` 刷新：那会把面板整体重建成
        任务的已保存选择，连带抹掉用户刚在策略/交付上做的调整。返回是否选中成功。
        """
        key = str(project_id or "").strip()
        if not key:
            return False
        index = self.project_box.findData(key)
        if index < 0:
            self.project_box.addItem(str(name or i18n.tr('未命名项目')), key)
            index = self.project_box.count() - 1
        self.project_box.setCurrentIndex(index)
        return True

    def _fill_combo(self, box: QComboBox, items: list[dict]) -> None:
        """把 ``{label, value}`` 目录填进下拉框：标签翻译、取值原样。"""
        box.clear()
        for item in items:
            box.addItem(i18n.tr(str(item.get("label") or item.get("value") or "")),
                        item.get("value"))

    def load(self, view: dict) -> None:
        """按视图回填控件（adapter.task_setup_view()）。

        **脏字段保护**：用户在面板上主动修改过的字段组（``"strategy"``、
        ``"delivery"``）被记录在 ``_dirty`` 集合里；同一任务的后台轮询调用
        到这里时，脏字段组**不会**被视图数据覆盖，已修改的控件状态保持不变。
        切换到不同任务时 ``_dirty`` 被清零，面板做完整回填。

        显式触发的刷新（添加术语库 / 参考文件 / 风格档等）同样会调用这里，
        但它们只改了术语库 / 参考文件 / 风格字段——这些字段不受脏保护，
        会正确反映最新保存值；脏的交付 / 策略选择仍然保留。
        """
        job_id = str(view.get("job_id") or "")
        # 切换任务时清零脏状态，确保新任务得到完整回填。
        if job_id != self._dirty_job:
            self._dirty.clear()
            self._dirty_job = job_id
            self._usage_cap_default_persisted = None
            self._usage_cap_mode = UsageCapChoice.UNLIMITED
        self._view = dict(view or {})
        self._sync_profile_row()
        self._request_source_size(job_id)
        # 原文结构（#27，只读）：结构在后台线程本地解析，按源文件身份缓存。
        self.source_section.load(job_id,
                                  str(self._view.get("filename") or ""),
                                  self._view)
        self._loading = True
        try:
            # 左栏：这份文档本身（封面、篇幅、需要注意的地方）。
            self.overview.set_document(
                job_id, str(self._view.get("filename") or ""),
                source_lang=str(self._view.get("source_lang") or ""),
                target_lang=str(self._view.get("target_lang") or ""))
            strategy = self._view.get("strategy") or {}
            self._set_combo_data(self.target_box, self._view.get("target_lang"))
            from folith import source_languages as _source_languages

            saved_source = _source_languages.match(self._view.get("source_lang"))
            index = self.source_box.findData(saved_source) if saved_source else 0
            self.source_box.setCurrentIndex(max(index, 0))
            # 任务里已经保存过原文语言 = 用户（或上次的准备）确认过，识别结果不再覆盖它。
            self._source_user_set = bool(saved_source)
            self.source_hint.setVisible(False)
            self._set_combo_data(self.project_box, self._view.get("project_id"))
            if "approval" not in self._dirty:
                self.approval_box.setChecked(bool(
                    self._view.get("book_bible_approval_enabled")))
            count = int(self._view.get("glossary_count") or 0)
            name = str(self._view.get("glossary_name") or "")
            if count and name:
                glossary_text = i18n.tr('{name} · {count} 条术语', name=name, count=count)
            elif count:
                glossary_text = i18n.tr('已添加 · {count} 条术语', count=count)
            else:
                # 取值只说状态；"可选、用于保持术语一致"在这一行的悬停提示里。
                glossary_text = i18n.tr('未使用')
            self.glossary_value.setText(glossary_text)
            self.glossary_value.setToolTip(glossary_text)
            self.glossary_section.set_summary(glossary_text, active=bool(count))
            self.glossary_add_button.setText(i18n.tr('更换…') if count else i18n.tr('添加…'))
            self.glossary_remove_button.setVisible(bool(count))
            literature = int(self._view.get("literature_count") or 0)
            names = [str(n) for n in self._view.get("literature_names") or []]
            if literature:
                label = names[0] if len(names) == 1 else (
                    i18n.tr('{name} 等 {count} 个文件', name=names[0], count=len(names))
                    if names else "")
                self.literature_value.setText(
                    i18n.tr('{label} · {count} 条来源', label=label, count=literature)
                    if label else i18n.tr('{count} 条来源', count=literature))
            else:
                self.literature_value.setText(i18n.tr('未添加（可选）'))
            self.literature_remove_button.setVisible(bool(literature))

            # 策略开关：用户已主动修改过时跳过，避免后台刷新覆盖未提交的编辑。
            if "strategy" not in self._dirty:
                self.understanding_box.setChecked(bool(strategy.get("enable_understanding")))
                self.auto_term_box.setChecked(bool(strategy.get("auto_term")))
                self.tm_box.setChecked(bool(strategy.get("use_tm")))
                self.review_box.setChecked(bool(strategy.get("enable_review")))
                self.full_review_box.setChecked(bool(strategy.get("full_review")))
                self._sync_full_review_enabled()
                self.strict_terms_box.setChecked(
                    bool(strategy.get("strict_terminology_governance")))
                self.knowledge_box.setChecked(bool(strategy.get("knowledge_feedback", True)))
                self.concurrency_box.setValue(
                    int(strategy.get("translation_concurrency") or 4), animate=False)
                is_txt_source = str(self._view.get("filename") or "").lower().endswith(".txt")
                lines_button = self.seg_mode_seg.button("lines")
                if lines_button is not None:
                    lines_button.setVisible(is_txt_source)
                if not is_txt_source and self.seg_mode_seg.value() == "lines":
                    self.seg_mode_seg.set_value("sentence")
                self.seg_mode_seg.set_value(
                    str(strategy.get("segmentation_mode") or "sentence"))
                self.batch_seg.set_value(str(strategy.get("batch_profile") or "保守"))
                self.mode_selector.set_value(str(self._view.get("strategy_preset") or ""))

            # A poll can refresh availability while retaining this task's pending edits.
            is_pdf = bool(self._view.get("is_pdf"))
            self._is_pdf = is_pdf
            is_docx = bool(self._view.get("is_docx"))
            is_markdown = bool(self._view.get("is_markdown"))
            edited = "delivery" in self._dirty
            if edited:
                delivery_config = self.delivery_selector.config()
            elif self._view.get("pending"):
                # #759: a brand-new task starts from the outputs the user picked
                # last time (client preference), not from a preset.
                delivery_config = apply_remembered_selection(
                    self._view.get("delivery") or {})
            else:
                delivery_config = dict(self._view.get("delivery") or {})
            self.delivery_selector.load(
                delivery_config,
                unavailable=source_reasons(
                    is_pdf=is_pdf, is_docx=is_docx, is_markdown=is_markdown),
                source={"is_pdf": is_pdf, "is_docx": is_docx,
                        "is_markdown": is_markdown})
            self._set_combo_data(self.theory_box, self._view.get("translation_theory"))

            if is_pdf and "ocr" not in self._dirty:
                ocr = self._view.get("ocr") or {}
                language = str(ocr.get("language") or "")
                if self.ocr_language_box.findData(language) < 0:
                    # 列表里没有的语言包（用户自己装的）：照样显示、照样保存。
                    self.ocr_language_box.add_language(
                        language or i18n.tr('未指定'), language)
                self._set_combo_data(self.ocr_language_box, language)
                self._set_combo_data(self.ocr_mode_box,
                                     _normalize_ocr_mode(ocr.get("mode")))
                self._set_combo_data(self.ocr_backend_box,
                                     ocr.get("backend") or "online")
                self._set_combo_data(self.ocr_quality_box,
                                     ocr.get("quality") or "standard")
            self._sync_ocr_visibility()
            self._sync_strategy_note()
            self._sync_batch_hint()
            self._sync_research_visibility()
            self._sync_style_rules_note()
        finally:
            self._loading = False
        self.precedent_cards.load(self._view)
        if "usage_caps" not in self._dirty:
            self._load_usage_caps()
        else:
            self._sync_usage_cap_summary()

    def _set_combo_data(self, box: QComboBox, value) -> None:
        """按**取值**选中条目；未知取值直接显示（可编辑下拉框保留用户输入）。"""
        index = box.findData(value)
        if index >= 0:
            box.setCurrentIndex(index)
            return
        if box.isEditable():
            box.setEditText("" if value is None else str(value))
        elif box.count():
            box.setCurrentIndex(0)

    # ================= 交互 =================

    def _on_project_changed(self, _index: int) -> None:
        """A user project pick is a preparation edit; loading is not."""
        if self._loading:
            return
        self._dirty.add("project")

    def _on_approval_changed(self, *_args) -> None:
        """The task-only approval switch is a preparation edit; loading is not."""
        if self._loading:
            return
        self._dirty.add("approval")

    def _pick_usage_cap_mode(self, mode: str) -> None:
        """用户选了一种上限。「按预估」之后跟着预估走，换模式、改范围都会重新算。"""
        self._usage_cap_mode = mode
        panel = self.usage_cap_panel
        if mode == UsageCapChoice.ESTIMATE:
            self._sync_usage_cap_estimate()
            panel.apply_multiplier()
        elif mode == UsageCapChoice.UNLIMITED:
            panel.unset()
        self._sync_usage_cap_summary()
        if mode == UsageCapChoice.FIXED:
            panel.calls_edit.setFocus()
        if mode:
            # Wait for the scroll area to lay out the newly visible fields.
            QTimer.singleShot(0, self, self._reveal_usage_cap)

    def _reveal_usage_cap(self) -> None:
        if self.usage_cap_panel.isVisible():
            self.scroll.ensureWidgetVisible(self.usage_cap_panel, 0, theme_module.SPACE["sm"])

    def _shown_usage_cap_mode(self) -> str:
        if self._usage_cap_mode:
            return self._usage_cap_mode
        rule = self._usage_cap_default_rule or {}
        if "usage_caps" not in self._dirty and str(rule.get("mode") or "") in ("1.5", "2"):
            return UsageCapChoice.ESTIMATE
        if self.usage_cap_panel.caps or self._usage_cap_note or self.usage_cap_panel.invalid():
            return UsageCapChoice.FIXED
        return UsageCapChoice.UNLIMITED

    def open_usage_cap_panel(self) -> None:
        """展开高级设置，露出上限的两个数字。"""
        self.advanced_toggle.setChecked(True)
        if not self._shown_usage_cap_mode():
            self._usage_cap_mode = UsageCapChoice.FIXED
        self._sync_usage_cap_summary()
        self.usage_cap_panel.calls_edit.setFocus()
        QTimer.singleShot(0, self, self._reveal_usage_cap)

    def block_invalid_usage_cap(self) -> bool:
        """Refuse Start while a cap field holds an unacceptable value."""
        panel = getattr(self, "usage_cap_panel", None)
        if panel is None or not panel.invalid():
            return False
        self.open_usage_cap_panel()
        panel.focus_invalid()
        return True

    def _on_usage_cap_changed(self) -> None:
        if self._loading:
            return
        self._dirty.add("usage_caps")
        panel = self.usage_cap_panel
        self._usage_cap_note = str(panel.reason or "")
        if panel.typed:
            self._usage_cap_mode = UsageCapChoice.FIXED      # 亲手改了数字，不再跟着预估
        self._sync_usage_cap_summary()

    def _usage_cap_estimate_calls(self) -> int:
        if not self._size:
            return 0
        try:
            return int(self._current_estimate().get("calls") or 0)
        except Exception:  # noqa: BLE001 - the row must never fail layout
            return 0

    def _load_usage_caps(self) -> None:
        """Fill the cap row from the saved task state, else its snapshotted default."""
        if not hasattr(self, "usage_cap_panel"):
            return
        if "usage_caps" in self._dirty:
            self._sync_usage_cap_estimate()
            self._sync_usage_cap_summary()
            return
        saved = self._view.get("usage_caps")
        rule = self._view.get("usage_cap_default")
        self._usage_cap_default_rule = (
            dict(rule) if isinstance(rule, dict) and rule else None)
        self._usage_cap_note = ""
        self._usage_cap_default_persisted = None
        if saved is not None:
            self.usage_cap_panel.set_caps(saved)
        elif self._usage_cap_default_rule:
            self._refresh_default_usage_cap(force=True)
        else:
            self.usage_cap_panel.set_caps(None)
        self._sync_usage_cap_estimate()
        self._sync_usage_cap_summary()

    def _sync_usage_cap_estimate(self) -> None:
        if not hasattr(self, "usage_cap_panel"):
            return
        calls = self._usage_cap_estimate_calls()
        self.usage_cap_panel.set_estimate(calls)
        if (self._usage_cap_default_rule is not None
                and "usage_caps" not in self._dirty):
            self._refresh_default_usage_cap()

    def _usage_cap_reason_text(self, reason: str) -> str:
        if reason == "no_estimate":
            return i18n.tr('没有预估，暂不设上限；开始前可手动填写。')
        if reason == "invalid_fixed":
            return i18n.tr('固定次数无效，暂不设上限；开始前可手动填写。')
        return ""

    def _refresh_default_usage_cap(self, *, force: bool = False) -> None:
        rule = self._usage_cap_default_rule
        if not rule or "usage_caps" in self._dirty:
            return
        resolved = _resolve_usage_cap_default(rule, self._usage_cap_estimate_calls())
        caps = ({"max_calls": resolved["max_calls"], "max_tokens": None}
                if resolved.get("max_calls") else None)
        reason = str(resolved.get("reason") or "")
        note = self._usage_cap_reason_text(reason)
        current = self.usage_cap_panel.caps
        if force or current != caps or reason != self._usage_cap_note:
            self._usage_cap_note = reason
            self.usage_cap_panel.set_caps(
                caps, note=note, error=bool(reason), reason=reason)
        self._sync_usage_cap_summary()
        if caps and caps != self._usage_cap_default_persisted:
            job_id = str(self._view.get("job_id") or "")
            if job_id and not self._view.get("started"):
                from folith import usage_caps
                try:
                    if usage_caps.set_caps(
                            job_id, max_calls=caps["max_calls"], max_tokens=None):
                        self._usage_cap_default_persisted = dict(caps)
                except Exception:  # noqa: BLE001 - resolve again on the next refresh
                    pass

    def usage_cap_summary(self) -> str:
        """现在的上限：「不限」「33 次」「不限（没有预估）」。"""
        caps, note = self.usage_cap_panel.caps, self._usage_cap_note
        if caps is None and note:
            return (i18n.tr('不限（没有预估）') if note == "no_estimate"
                    else i18n.tr('不限（固定次数无效）'))
        return cap_summary(caps)

    def _sync_usage_cap_summary(self) -> None:
        if not hasattr(self, "usage_cap_panel"):
            return
        mode = self._shown_usage_cap_mode()
        self.usage_cap_choice.set_value(mode)
        self.usage_cap_choice.setAccessibleDescription(self.usage_cap_summary())
        self.usage_cap_panel.setVisible(bool(mode))
        self._sync_advanced_summary()

    def _sync_advanced_summary(self) -> None:
        """高级设置收起时的一行：用量 · 并发 · 切分；改过模式默认值时先说「自定义」。"""
        if not hasattr(self, "advanced_section"):
            return
        mode = self.mode_selector.value()
        preset = self._preset_config(mode)
        changed = not preset or any(self._strategy_value(name) != preset[name]
                                    for name in _MANAGED_STRATEGY_KEYS if name in preset)
        segmentation = {"sentence": i18n.tr('按句切分'), "paragraph": i18n.tr('按段切分'),
                        "lines": i18n.tr('保留换行')}.get(self.seg_mode_seg.value(), "")
        self.advanced_section.set_summary(" · ".join(part for part in (
            i18n.tr('自定义') if changed and self._choices else "",
            i18n.tr('用量{v0}', v0=self.usage_cap_summary()),
            i18n.tr('并发 {v0}', v0=int(self.concurrency_box.value() or 4)),
            segmentation) if part))

    def _on_strategy_preset(self, key: str) -> None:
        """选一个翻译模式 = 把该模式的模板套上去。

        ⚠️ **只改模式自己拥有的那组字段。** 交付方案是另一套预设（「交付内容」有自己的
        方案选择），两者是各自独立的用户决定：换模式顺手把用户挑好的 DOCX / PDF /
        EPUB / 术语产物重置掉，等于让一个决定悄悄覆盖另一个决定。

        这条与 Web 向导**不同**，差异是有理由的：Web 的 `_apply_preset` 会把交付重置为
        标准交付，因为那边的交付是**下一步**、当时还不存在用户的决定；桌面面板把两个
        决定放在同一屏，用户改完交付再回头换模式时，交付必须留着。

        初始默认值仍然按产品规则给出（新任务开在 标准 + 标准交付）—— 那是
        `adapter.task_setup_view` 的 pending 分支，不是这里。"默认值"与"用户改过的值"
        是两件事，这条修复守的是后者。
        """
        if self._loading:
            return
        preset = self._preset_config(key)
        if not preset:
            return
        self._dirty.add("strategy")  # 用户主动选了翻译模式
        self._loading = True
        try:
            self._apply_strategy_config(preset)
        finally:
            self._loading = False
        self._sync_strategy_note()

    def _apply_strategy_config(self, preset: dict) -> None:
        """把预设模板套到各项控件上（调用方负责 ``_loading`` 与收尾刷新）。"""
        self.auto_term_box.setChecked(bool(preset.get("auto_term")))
        self.tm_box.setChecked(bool(preset.get("use_tm")))
        self.review_box.setChecked(bool(preset.get("enable_review")))
        # 预设不含「每段都送独立审校」：换模式时不替用户打开/关闭它，只在
        # 审校被关掉时置灰（见 ``_sync_full_review_enabled``）。
        self._sync_full_review_enabled()
        self.understanding_box.setChecked(bool(preset.get("enable_understanding")))
        self.strict_terms_box.setChecked(
            bool(preset.get("strict_terminology_governance")))
        self.knowledge_box.setChecked(bool(preset.get("knowledge_feedback", True)))
        self.seg_mode_seg.set_value(str(preset.get("segmentation_mode") or "sentence"))
        self.concurrency_box.setValue(
            int(preset.get("translation_concurrency") or 4))
        self.batch_seg.set_value(str(preset.get("batch_profile") or "保守"))
        self._sync_batch_hint()
        self._sync_research_visibility()
        self._sync_ocr_warning()

    def _restore_strategy_preset(self) -> None:
        """把当前模式的默认配置重新套回去。

        **只动策略**：交付方案是另一套预设（「交付内容」有自己的方案选择），
        一个"恢复本模式默认"的动作不该顺手改掉用户挑好的产物清单。
        """
        preset = self._preset_config(self.mode_selector.value())
        if not preset:
            self._sync_strategy_note()
            return
        self._dirty.add("strategy")  # 用户主动恢复了策略默认值
        self._loading = True
        try:
            self._apply_strategy_config(preset)
        finally:
            self._loading = False
        self._sync_strategy_note()

    def _on_delivery_changed(self) -> None:
        if not self._loading:
            self._dirty.add("delivery")
            self._sync_research_visibility()

    def _sync_mode_summary(self) -> None:
        """翻译模式下方的说明：只写选中的卡片上没有的事。

        没改过的模式，步骤和成本都已经写在卡片（和它的提示）里，这里不重复；
        改过或对不上任何模式时，卡片说的不再是实际配置，才写出步骤与预估。
        """
        if not hasattr(self, "mode_summary"):
            return
        preset = self._preset_config(self.mode_selector.value())
        custom = not preset or any(
            self._strategy_value(name) != preset[name]
            for name in _MANAGED_STRATEGY_KEYS if name in preset)
        parts = []
        if custom:
            parts.append(steps_text({i18n.tr(label): bool(self._strategy_value(flag))
                                     for label, flag in MODE_STEPS}))
        if self.review_box.isChecked():
            parts.append(i18n.tr('每段都送独立审校') if self.full_review_box.isChecked()
                         else i18n.tr('仅送审有风险的批次'))
        estimate = self._current_estimate()
        if self._local_cost and estimate.get("calls"):
            parts.append(i18n.tr('翻译使用本地连接'))
        text = " · ".join(parts)
        self.mode_summary.setText(text)
        self.mode_summary.setVisible(bool(text))
        estimate_text = ""
        if custom and estimate.get("calls"):
            estimate_text = i18n.tr('预估：约 {v0} 次模型调用 · 输入约 {v1} token · {v2}',
                                    v0=format(estimate["calls"], ","),
                                    v1=_compact_count(estimate["input_tokens"]),
                                    v2=_duration(estimate["minutes"]))
        self.estimate_label.setText(estimate_text)
        self.estimate_label.setVisible(bool(estimate_text))
        self.estimate_label.setToolTip(self._estimate_basis())
        if hasattr(self, "usage_cap_panel"):
            self.usage_cap_panel.set_estimate(int(estimate.get("calls") or 0))
            if not self._loading and self._usage_cap_default_rule is not None:
                self._refresh_default_usage_cap()
            if self._usage_cap_mode == UsageCapChoice.ESTIMATE and not self._loading:
                self.usage_cap_panel.apply_multiplier()

    # ---- 模式成本预估 ----------------------------------------------------------
    def refresh_scope_estimate(self, job_id: str) -> None:
        """范围修改后，同一任务也必须重新读取预估；普通轮询仍复用缓存。"""
        if job_id != str(self._view.get("job_id") or ""):
            return
        self._size_job = ""
        self._request_source_size(job_id)

    def _request_source_size(self, job_id: str) -> None:
        if job_id == self._size_job:
            return
        self._size_job = job_id
        self._size = {}
        self.scope_entry.set_excluded([])
        self.mode_selector.set_estimates({})
        # Reset the scan-choice state whenever the source task changes.
        self._tlq_job = ""
        self._scan_quality = {}
        self.scan_choice_card.setVisible(False)
        if not job_id or self._view.get("started"):
            return
        self._size_runner.submit(
            adapter.source_size, job_id, label="source-size",
            on_done=lambda size, job=job_id: self._source_size_ready(job, size),
            on_error=lambda *_args: None)
        self._size_runner.submit(
            _planned_exclusions, job_id, label="scope-plan",
            on_done=lambda ranges, job=job_id: self.scope_entry.set_excluded(ranges)
            if job == self._size_job else None,
            on_error=lambda *_args: None)
        # Background text-layer quality check: only for PDF sources.
        if bool(self._view.get("is_pdf")):
            self._tlq_job = job_id
            self._size_runner.submit(
                _ws.pdf_text_layer_quality, job_id, label="tlq-check",
                on_done=lambda report, job=job_id: self._scan_quality_ready(job, report),
                on_error=lambda *_args: None)

    def _scan_quality_ready(self, job_id: str, report) -> None:
        """Background text-layer check finished; update the scan-choice card."""
        if job_id != self._tlq_job:
            return
        self._scan_quality = dict(report or {})
        self._sync_scan_choice()

    def set_local_cost(self, is_local: bool) -> None:
        """只描述翻译连接。审校和辅助用途可能另用付费服务。"""
        flag = bool(is_local)
        if flag == self._local_cost:
            return
        self._local_cost = flag
        self._sync_batch_hint()
        if self._size:
            self._apply_mode_estimates()
        self._sync_mode_summary()

    def _estimate_basis(self) -> str:
        """预估是怎么算出来的；还没有字数时为空。"""
        if not self._size:
            return ""
        tip = i18n.tr('按本文约 {v0} 段、{v1} 字符和基准实测比例估算，只计输入 token；'
                      '术语多、上下文长时实际会更高。',
                      v0=format(self._size.get("segments", 0), ","),
                      v1=format(self._size.get("chars", 0), ","))
        if self._size.get("approximate"):
            tip += i18n.tr('扫描页按每页约 1,800 字估算。')
        return tip

    def _apply_mode_estimates(self) -> None:
        local_suffix = (" · " + i18n.tr('翻译使用本地连接')) if self._local_cost else ""
        self.mode_selector.set_estimates({
            key: (i18n.tr('{v0} token', v0=_compact_count(value["input_tokens"])) + local_suffix,
                  _duration(value["minutes"]),
                  i18n.tr('约 {v0} 次调用', v0=format(value["calls"], ",")))
            for key, value in adapter.strategy_estimates(
                self._size, is_local=self._local_cost).items()
            if value.get("calls")}, self._estimate_basis())

    def _source_size_ready(self, job_id: str, size) -> None:
        if job_id != self._size_job:
            return  # the panel moved on to another task meanwhile
        self._size = dict(size or {})
        self.overview.set_size(self._size)
        self._apply_mode_estimates()
        self._sync_mode_summary()

    def _current_estimate(self) -> dict:
        if not self._size:
            return {}
        strategy = {key: self._strategy_value(key) for key in _MANAGED_STRATEGY_KEYS}
        return adapter.strategy_estimate(strategy, self._size.get("segments", 0),
                                         self._size.get("chars", 0))

    def source_size(self) -> dict:
        return dict(self._size)

    def _sync_strategy_note(self) -> None:
        """自定义状态：由**实际生效的配置**推出来，不是"某个控件响过信号"。

        差异只在 :data:`_MANAGED_STRATEGY_KEYS`（这个面板真的暴露的字段）上比较：
        预设里若多出一个面板没有的开关，把它算进来会让状态常年显示"已自定义"。
        """
        self._sync_mode_summary()
        key = self.mode_selector.value()
        preset = self._preset_config(key)
        changed = not preset or any(self._strategy_value(name) != preset[name]
                                    for name in _MANAGED_STRATEGY_KEYS if name in preset)
        self._sync_advanced_summary()
        # 配置对应不上任何预设（任务从别处带来的配置）时，没有可退回的默认值。
        self.strategy_note.setToolTip(
            i18n.tr('{label}模式 · 已自定义', label=self._preset_label(key)) if preset
            else i18n.tr('当前配置不对应任何预设；可直接调整下面的选项。'))
        self.restore_button.setToolTip(
            i18n.tr('恢复「{label}」默认', label=self._preset_label(key)) if preset else "")
        self.strategy_note.setVisible(changed)
        self.restore_button.setVisible(changed and bool(preset))

    def _on_review_changed(self, *_args) -> None:
        self._sync_full_review_enabled()
        self._on_advanced_changed()

    def _sync_full_review_enabled(self) -> None:
        """审校关掉时，"每段都送"没有意义：收起来，并退回默认。"""
        enabled = self.review_box.isChecked()
        self.full_review_box.setEnabled(enabled)
        self.review_scope.setVisible(enabled)
        if not enabled:
            self.full_review_box.setChecked(False)

    def _on_advanced_changed(self, *_args) -> None:
        if self._loading:
            return
        self._dirty.add("strategy")  # 用户手动改了策略开关或下拉框
        self._sync_strategy_note()

    def _strategy_value(self, key: str):
        return {
            "auto_term": self.auto_term_box.isChecked(),
            "use_tm": self.tm_box.isChecked(),
            "enable_understanding": self.understanding_box.isChecked(),
            "enable_review": self.review_box.isChecked(),
            "full_review": self.full_review_box.isChecked(),
            "strict_terminology_governance": self.strict_terms_box.isChecked(),
            "segmentation_mode": self.seg_mode_seg.value(),
            "translation_concurrency": int(self.concurrency_box.value() or 4),
            "batch_profile": self.batch_seg.value(),
            "knowledge_feedback": self.knowledge_box.isChecked(),
        }.get(key)

    def _sync_batch_hint(self) -> None:
        """「适合多大上下文的模型」：跟着批次大小、原文语言和是否本机模型变。"""
        from folith import source_languages as _source_languages

        self.batch_seg.set_hint(batch_hint_text(
            self.batch_seg.chars(),
            _source_languages.ocr_code(str(self.source_box.currentData() or "")) or "",
            is_local=self._local_cost))

    def _is_local_ocr(self) -> bool:
        """提取来源是不是本机 OCR（决定 `识别精度` 有没有意义、要不要警示语言）。"""
        return str(self.ocr_backend_box.currentData() or "online") \
            in ("tesseract", "paddle")

    def _sync_ocr_visibility(self) -> None:
        """真值 → 界面：引擎、语言、精度只在本机 OCR 时出现。

        视觉理解在 core 里固定 ``dpi=150``，把 220/300/350 留在那条路径上就是一个
        "转了没反应"的旋钮。原文结构：PDF 从标题右端的链接打开，其他原文自己占一行。
        """
        self.ocr_box.setVisible(self._is_pdf)
        self.doc_section.setVisible(self._is_pdf)
        self.source_section.section.button.setVisible(not self._is_pdf)
        local = self._is_local_ocr()
        (self.ocr_local_radio if local else self.ocr_vision_radio).setChecked(True)
        if local:
            index = self.ocr_engine_box.findData(self.ocr_backend_box.currentData())
            self.ocr_engine_box.setCurrentIndex(index)
        self.ocr_local_row.setVisible(local)
        self._sync_ocr_warning()

    def _sync_ocr_warning(self) -> None:
        """本机 OCR 没指定识别语言时，核心会静默退回英语，不提醒就要到译文出来才发现。

        高级设置收起时挂在它的标题右侧，展开后写在识别语言下面。
        """
        warning = ""
        if self._is_pdf and self._is_local_ocr() and not str(
                self.ocr_language_box.currentData() or "").strip():
            warning = i18n.tr('未指定识别语言，本机 OCR 会退回英语')
        opened = self.advanced_section.is_expanded()
        self.ocr_warning.setText(warning)
        self.ocr_warning.setVisible(bool(warning))
        self.advanced_section.set_warning("" if opened else warning)

    # ── Scan text-layer choice ────────────────────────────────────────────

    def _sync_scan_choice(self) -> None:
        """Show the card and pick the cautious default when the scan is uncertain."""
        report = self._scan_quality
        show = (bool(report.get("scan_choice_required"))
                and not bool(self._view.get("started")))
        self.scan_choice_card.setVisible(show)
        if not show:
            return
        self.scan_choice_card.set_report(report)
        mode = str(self.ocr_mode_box.currentData() or "auto")
        if mode == "off":
            self.scan_choice_card.set_choice("layer")
            return
        if mode != "force":
            self._dirty.add("ocr")
            self._set_ocr_mode("force")
        self.scan_choice_card.set_choice("ocr")

    def _set_ocr_mode(self, value: str) -> None:
        index = self.ocr_mode_box.findData(value)
        if index < 0:
            return
        self.ocr_mode_box.blockSignals(True)
        try:
            self.ocr_mode_box.setCurrentIndex(index)
        finally:
            self.ocr_mode_box.blockSignals(False)

    def _on_scan_choice_changed(self, value: str) -> None:
        self._dirty.add("ocr")
        if str(value) == "ocr":
            self._set_ocr_mode("force")
        else:
            # Keep an explicit "text layer only" choice instead of weakening
            # it to "auto" just because the user re-clicked the layer option.
            current = str(self.ocr_mode_box.currentData() or "auto")
            self._set_ocr_mode("off" if current == "off" else "auto")

    def _on_ocr_mode_changed(self, _index: int) -> None:
        if self._loading:
            return
        self._dirty.add("ocr")
        if not self.scan_choice_card.isVisible():
            return
        mode = str(self.ocr_mode_box.currentData() or "auto")
        self.scan_choice_card.set_choice("ocr" if mode == "force" else "layer")

    def _sync_research_visibility(self) -> None:
        """研究产物只在研究级策略下出现（与 Web 端的 `_research_outputs_visible` 一致）。"""
        visible = False
        for item in self._choices.get("research_strategy_presets") or []:
            if str(item) == self.mode_selector.value():
                visible = True
                break
        visible = visible or self._report_box_checked()
        self.delivery_selector.set_research_visible(visible)
        self.theory_field.setVisible(bool(visible and self._report_box_checked()))
        self.literature_field.setVisible(bool(visible and self._report_box_checked()))
        self._sync_delivery_summary()

    def _sync_delivery_summary(self) -> None:
        self.delivery_selector.refresh()
        count = self.delivery_selector.file_summary(formats=False)
        detail = self.delivery_selector.file_summary()
        self.delivery_summary.setText(detail)
        # #836: delivery is an always-expanded section; its accessible name
        # carries the live summary while the bottom fixed bar stays the only visible count.
        self.delivery_card.setAccessibleName(f"{i18n.tr('交付内容')} · {detail}")
        # #759/CX-94: the bottom fixed bar is the only place the file count is shown.
        self.delivery_footer_label.setText(count)
        self.delivery_footer_label.setToolTip(detail)
        self._sync_start_enabled()

    def _sync_start_enabled(self) -> None:
        """#759: no delivery file chosen means the start action cannot run."""
        has_files = self.delivery_selector.has_selection()
        self.start_button.setEnabled(not self._connection_problem and has_files)
        if self._connection_problem:
            self.start_button.setToolTip(self.connection_note.text())
        elif has_files:
            self.start_button.setToolTip("")
        else:
            self.start_button.setToolTip(i18n.tr('至少选择一个交付文件'))

    def _start_clicked(self) -> None:
        if self.block_invalid_usage_cap():
            return
        remember_selection(self.delivery_selector.config(),
                           usable_keys=self.delivery_selector.usable_keys())
        self.startRequested.emit(self.payload())

    def _report_box_checked(self) -> bool:
        return bool(self.delivery_selector.config().get("enable_report"))

    # ================= 输出 =================

    def payload(self) -> dict:
        """面板当前选择的纯值（交给 adapter.apply_task_setup）。"""
        delivery = self.delivery_selector.config()
        theory = self.theory_box.currentData()
        if theory is None:
            theory = str(self._view.get("translation_theory") or "")
        payload = {
            "filename": str(self._view.get("filename") or ""),
            "is_pdf": bool(self._view.get("is_pdf")),
            "target_lang": self.target_box.currentText().strip(),
            "source_lang": str(self.source_box.currentData() or ""),
            "project_id": self.project_box.currentData(),
            "book_bible_approval_enabled": self.approval_box.isChecked(),
            "strategy_preset": str(self.mode_selector.value() or ""),
            "strategy": {
                "auto_term": self.auto_term_box.isChecked(),
                "use_tm": self.tm_box.isChecked(),
                "enable_understanding": self.understanding_box.isChecked(),
                "enable_review": self.review_box.isChecked(),
                # #650: "review every batch" only means something when the
                # review pass is on, so the two are saved as one decision.
                "full_review": bool(self.review_box.isChecked()
                                    and self.full_review_box.isChecked()),
                "strict_terminology_governance": self.strict_terms_box.isChecked(),
                "segmentation_mode": str(self.seg_mode_seg.value() or "sentence"),
                "translation_concurrency": int(self.concurrency_box.value() or 4),
                "batch_profile": str(self.batch_seg.value() or "保守"),
                "knowledge_feedback": self.knowledge_box.isChecked(),
            },
            "delivery": delivery,
            "translation_theory": str(theory),
            "style_rules": (adapter.style_rules_from_selection(self.style_selection())
                            if self.style_selection() else str(self._view.get("style_rules") or "")),
            "style_selection": self.style_selection(),
            "ocr": {
                "language": str(self.ocr_language_box.currentData() or ""),
                "mode": str(self.ocr_mode_box.currentData() or "auto"),
                "backend": str(self.ocr_backend_box.currentData() or "online"),
                "quality": str(self.ocr_quality_box.currentData() or "standard"),
            },
        }
        if ("usage_caps" in self._dirty
                and hasattr(self, "usage_cap_panel")):
            payload["usage_caps"] = self.usage_cap_panel.caps
        return payload

    # ================= 小工具 =================

    def _preset_config(self, key: str) -> dict:
        for preset in self._choices.get("strategy_presets") or []:
            if str(preset["key"]) == key:
                return dict(preset.get("config") or {})
        return {}

    def _preset_label(self, key: str) -> str:
        for preset in self._choices.get("strategy_presets") or []:
            if str(preset["key"]) == key:
                # 显示名走 i18n；模式**键**（key）永远是内部取值，不进这里。
                return i18n.tr(str(preset.get("label") or key))
        return key

    # 供 window 使用：只读地暴露"是否允许开始"
    def is_ready(self) -> bool:
        return bool(self.target_box.currentText().strip())


def _planned_exclusions(job_id: str) -> list[tuple[int, int]]:
    """后台线程：这个任务开始前已计划排除的段落区间。"""
    return planned_ranges(adapter.load_state(job_id))


def _normalize_ocr_mode(value) -> str:
    text = str(value or "").strip()
    return text or "auto"


def _fallback_ocr_languages() -> tuple[tuple[str, str], ...]:
    return (("自动：简体中文 + English", "chi_sim+eng"),
            ("简体中文", "chi_sim"), ("English", "eng"), ("العربية", "ara"))
