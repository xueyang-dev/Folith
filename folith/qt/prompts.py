"""应用自己的对话框：确认 / 通知 / 文本输入 / 等待指示。

为什么不用 `QMessageBox` / `QInputDialog` / `QProgressDialog`：

* 它们是系统外观，按钮文字、危险语义、详情区都只能靠 `SetStandardButtons` 拼，
  与产品主题（日间/夜间）割裂——同一个"确认冻结交付"在深色主题下是
  一块系统灰；
* 危险动作（永久删除）需要**实心的危险色主按钮**，系统对话框给不了；
* 详情（诊断 JSON、异常堆栈）需要一个默认收起、可切换的只读区；
* 显示入口统一到这几个类之后，自动化路径也更不容易漏（此前 `create_project`
  与 `show_tools` 就没有自动化守卫）。

文件/文件夹选择面板**保留系统原生**（`QFileDialog`）：macOS 用户对它有一致的期待，
自绘一个文件浏览器只会更差。这里换掉的是"应用自己的提示与确认"。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QTextBrowser, QVBoxLayout, QWidget,
)

from .components import IconBadge, ProgressTrack
from . import feedback_style
from . import i18n
from . import icons
from . import style as style_module
from . import theme as theme_module

class _BaseDialog(QDialog):
    """所有应用内对话框的骨架：标题行（图标 + 标题）、正文、详情区、按钮行。"""

    def __init__(self, parent: QWidget | None, title: str, *,
                 tone: str = "info", width: int = 460) -> None:
        super().__init__(parent)
        self.setObjectName("promptDialog")
        self.setWindowTitle(title)
        self.setMinimumWidth(width)
        self.setModal(True)

        # 内容直接落在窗口面上：窗口自己就是那张纸，里面不再套一张带边框和投影的卡片。
        self._card = QWidget()
        self._card.setObjectName("transparent")
        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(theme_module.SPACE["xl"], theme_module.SPACE["lg"],
                                       theme_module.SPACE["xl"], theme_module.SPACE["lg"])
        card_layout.setSpacing(theme_module.SPACE["sm"])

        symbol, _, _ = feedback_style.TONES.get(tone, feedback_style.TONES["info"])
        self._icon = IconBadge(symbol, "accent" if tone == "info" else tone, size=32)
        self._title = QLabel(title)
        self._title.setObjectName("sectionTitle")
        self._title.setWordWrap(True)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        head = QHBoxLayout()
        card_layout.addLayout(head)
        head.setSpacing(theme_module.SPACE["sm"])
        head.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self._title, 1)

        self._message = QLabel("")
        self._message.setWordWrap(True)
        self._message.setTextFormat(Qt.TextFormat.PlainText)
        self._message.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)

        # 正文区：子类要插入自己的控件（例如文本输入框）时插在这里，
        # 而不是卡片最后——否则输入框会落在按钮**下面**。
        self._body = QVBoxLayout()
        card_layout.addLayout(self._body)
        self._body.setSpacing(theme_module.SPACE["sm"])
        self._body.addWidget(self._message)

        self._detail_view = QTextBrowser()
        self._detail_view.setObjectName("dialogDetail")
        self._detail_view.setMinimumHeight(120)
        self._detail_view.setVisible(False)
        self._detail_button = QPushButton(i18n.tr('显示详情'))
        style_module.set_button(self._detail_button, "plain")
        self._detail_button.setCheckable(True)
        self._detail_button.setVisible(False)
        self._detail_button.toggled.connect(self._toggle_detail)
        self._body.addWidget(self._detail_button, 0, Qt.AlignmentFlag.AlignLeft)
        self._body.addWidget(self._detail_view)

        card_layout.addSpacing(theme_module.SPACE["xs"])
        self._buttons = QHBoxLayout()
        self._buttons.setSpacing(theme_module.SPACE["sm"])
        self._buttons.addStretch(1)
        card_layout.addLayout(self._buttons)
        self._card_layout = card_layout

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._card)

    # -- 内容 -------------------------------------------------------------
    def set_message(self, text: str) -> None:
        self._message.setText(text)

    def set_detail(self, text: str) -> None:
        if not str(text or "").strip():
            self._detail_button.setVisible(False)
            self._detail_view.setVisible(False)
            return
        self._detail_view.setPlainText(str(text))
        self._detail_button.setVisible(True)

    def _toggle_detail(self, shown: bool) -> None:
        self._detail_view.setVisible(bool(shown))
        self._detail_button.setText(i18n.tr("隐藏详情") if shown else i18n.tr("显示详情"))

    def add_button(self, label: str, slot, *, primary: bool = False,
                   danger: bool = False, default: bool = False) -> QPushButton:
        button = QPushButton(label)
        kind = "danger" if danger else "primary" if primary else "secondary"
        style_module.set_button(button, kind, large=True)
        button.clicked.connect(slot)
        button.setDefault(default)
        self._buttons.addWidget(button)
        return button


class ConfirmDialog(_BaseDialog):
    """确认：一个主按钮 + 一个取消按钮；危险动作的主按钮是实心危险色。

    危险动作的回车与初始焦点落在**取消**上：弹窗一出现就按回车（或手快连按两下）
    不能把任务永久删掉，确认必须明确点到红色按钮上。
    """

    def __init__(self, parent: QWidget | None, title: str, message: str, *,
                 yes: str = "确定", no: str = "取消", detail: str = "",
                 tone: str = "info") -> None:
        super().__init__(parent, title, tone=tone)
        self.set_message(message)
        self.set_detail(detail)
        self._accepted = False
        danger = tone == "danger"
        self.no_button = self.add_button(no, self.reject, default=danger)
        self.yes_button = self.add_button(
            yes, self._accept, primary=not danger, danger=danger, default=not danger)
        (self.no_button if danger else self.yes_button).setFocus()

    def _accept(self) -> None:
        self._accepted = True
        self.accept()

    @property
    def accepted_by_user(self) -> bool:
        return self._accepted

    @classmethod
    def ask(cls, parent: QWidget | None, title: str, message: str, *,
            yes: str = "确定", no: str = "取消", detail: str = "",
            tone: str = "info") -> bool:
        dialog = cls(parent, title, message, yes=yes, no=no, detail=detail,
                     tone=tone)
        dialog.exec()
        return dialog.accepted_by_user


class ChoiceDialog(_BaseDialog):
    """多选一：每个选项一个按钮（第一个是默认主按钮），再加一个取消。

    ``ask`` 返回被点的选项序号；取消 / 关闭窗口返回 ``None``。
    """

    def __init__(self, parent: QWidget | None, title: str, message: str, *,
                 options: list[str], cancel: str = "取消") -> None:
        super().__init__(parent, title, tone="info")
        self.set_message(message)
        self.set_detail("")
        self.choice: int | None = None
        self.cancel_button = self.add_button(cancel, self.reject)
        self.option_buttons = []
        for index, label in enumerate(options):
            button = self.add_button(
                label, lambda _checked=False, i=index: self._pick(i),
                primary=index == 0, default=index == 0)
            self.option_buttons.append(button)
        if self.option_buttons:
            self.option_buttons[0].setFocus()

    def _pick(self, index: int) -> None:
        self.choice = index
        self.accept()

    @classmethod
    def ask(cls, parent: QWidget | None, title: str, message: str, *,
            options: list[str], cancel: str = "取消") -> int | None:
        dialog = cls(parent, title, message, options=options, cancel=cancel)
        dialog.exec()
        return dialog.choice


class NoticeDialog(_BaseDialog):
    """通知：只有一个关闭按钮；`detail` 默认收起。"""

    def __init__(self, parent: QWidget | None, title: str, message: str, *,
                 tone: str = "info", detail: str = "", ok: str = "关闭") -> None:
        super().__init__(parent, title, tone=tone)
        self.set_message(message)
        self.set_detail(detail)
        self.close_button = self.add_button(ok, self.accept, primary=True,
                                            default=True)
        self.close_button.setFocus()

    @classmethod
    def notify(cls, parent: QWidget | None, title: str, message: str, *,
               tone: str = "info", detail: str = "", ok: str = "关闭") -> None:
        """注意不能叫 `show`：那会盖掉 QDialog.show()，子类自己的显示方法就没了。"""
        cls(parent, title, message, tone=tone, detail=detail, ok=ok).exec()


class TextInputDialog(_BaseDialog):
    """文本/名称输入：标签在输入框上方（与设置页同一套表单排版）。"""

    def __init__(self, parent: QWidget | None, title: str, label: str, *,
                 text: str = "", placeholder: str = "", ok: str = "确定",
                 tone: str = "info") -> None:
        super().__init__(parent, title, tone=tone, width=420)
        self.set_message(label)
        self.edit = QLineEdit(text)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setMinimumWidth(320)
        self._body.addWidget(self.edit)
        self.cancel_button = self.add_button(i18n.tr('取消'), self.reject)
        self.ok_button = self.add_button(ok, self.accept, primary=True,
                                         default=True)
        self.edit.returnPressed.connect(self.accept)
        self.edit.setFocus()
        self.edit.selectAll()

    def value(self) -> str:
        return self.edit.text()

    @classmethod
    def get_text(cls, parent: QWidget | None, title: str, label: str, *,
                 text: str = "", placeholder: str = "", ok: str = "确定",
                 tone: str = "info") -> tuple[str, bool]:
        dialog = cls(parent, title, label, text=text, placeholder=placeholder,
                     ok=ok, tone=tone)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        return dialog.value(), bool(accepted)


class BusyDialog(QDialog):
    """等待指示器：必须留一条出路（旧缺陷：无按钮的应用级模态会锁死应用）。

    只有一个「在后台运行」按钮——点它只是隐藏这个框，工作照常在 worker 里继续。
    """

    def __init__(self, parent: QWidget | None, message: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(i18n.tr('请稍候'))
        self.setMinimumWidth(360)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setModal(True)
        self.setObjectName("promptDialog")

        card = QWidget()
        card.setObjectName("transparent")
        column = QVBoxLayout(card)
        column.setContentsMargins(theme_module.SPACE["xl"], theme_module.SPACE["lg"],
                                  theme_module.SPACE["xl"], theme_module.SPACE["lg"])
        column.setSpacing(theme_module.SPACE["sm"])
        row = QHBoxLayout()
        column.addLayout(row)
        row.setSpacing(theme_module.SPACE["sm"])
        icon = icons.IconLabel("clock", 18, "accent")
        label = QLabel(message)
        label.setWordWrap(True)
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(label, 1)
        self.progress = ProgressTrack()
        self.progress.setAccessibleName(message)
        self.progress.setRange(0, 0)          # 不确定进度
        self.run_button = QPushButton(i18n.tr('在后台运行'))
        run_button_row = QHBoxLayout()
        column.addLayout(run_button_row)
        run_button_row.addStretch(1)
        run_button_row.addWidget(self.run_button)
        column.addWidget(self.progress)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        # 点「在后台运行」= 隐藏这个框，任务继续跑（不是取消）。
        self.run_button.clicked.connect(self.hide)
