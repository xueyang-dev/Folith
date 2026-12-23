"""翻译模式：一行里选一档（译前准备和设置的默认值共用）。

名称在开关上，这一档会做什么、大约多少次调用由页面写在下面一行；完整说明在悬停提示和
读屏描述里。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QSizePolicy, QWidget

from . import i18n
from . import style as style_module


#: 模式做的四件事：（名称, 预设里的开关）。名称和「高级设置」里的开关一字不差。
MODE_STEPS: tuple[tuple[str, str], ...] = (
    ("建立文档画像", "enable_understanding"),
    ("自动识别术语", "auto_term"),
    ("使用翻译记忆", "use_tm"),
    ("译后自动审校", "enable_review"),
)


def mode_options(modes) -> list[dict]:
    """（名称, 预设键）→ 开关的数据；步骤读预设里的真实开关，不读模式名。"""
    from folith.application.task_setup import STRATEGY_PRESETS

    return [{"key": key, "label": i18n.tr(label),
             "steps": tuple((i18n.tr(name), bool(STRATEGY_PRESETS.get(key, {}).get(flag)))
                            for name, flag in MODE_STEPS)} for label, key in modes]


def steps_text(steps: dict[str, bool]) -> str:
    """「建立文档画像、自动识别术语 · 不含译后自动审校」。"""
    included = "、".join(name for name, on in steps.items() if on)
    excluded = "、".join(name for name, on in steps.items() if not on)
    return " · ".join(part for part in (
        included, i18n.tr('不含{v0}', v0=excluded) if excluded else "") if part)


class ModeSegment(style_module.ElideButton):
    """开关上的一档。"""

    def __init__(self, key: str, label: str, description: str = "",
                 steps: tuple[tuple[str, bool], ...] = (), parent: QWidget | None = None) -> None:
        super().__init__(label, parent)
        self.setObjectName("segment")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(label)
        # 省略逻辑在构造时就量过一次字，样式表那时已按「没有名字」解析过，这里重来一次。
        style_module.repolish(self)
        self.key = str(key)
        #: 工作流步骤（键是**已翻译**的步骤名）→ 这一档做不做。
        self.steps: dict[str, bool] = {name: bool(on) for name, on in steps}
        self._description = str(description or "")
        self._estimate = ""
        self._sync_tip()

    def description(self) -> str:
        return self._description

    def estimate(self) -> str:
        return self._estimate

    def set_estimate(self, tokens: str, duration: str = "", calls: str = "") -> None:
        """这一档在这份文档上的大约成本；空串表示还不知道。"""
        self._estimate = " · ".join(part for part in (calls, tokens, duration) if part)
        self._sync_tip()

    def _sync_tip(self) -> None:
        included = " · ".join(name for name, on in self.steps.items() if on)
        tip = "\n".join(part for part in (self.text(), self._description, included,
                                          self._estimate) if part)
        self.setToolTip(tip)
        self.setAccessibleDescription(tip)


class ModeSwitch(QFrame):
    """等宽的一行开关。

    ``changed`` 只在用户真的换了一档时发出；``value()`` 为空表示当前配置不对应任何一档
    （用户逐项改过），这时哪一档都不亮。
    """

    changed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("segmentTrack")
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._options: dict[str, ModeSegment] = {}
        self._value = ""
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(2, 2, 2, 2)
        self._row.setSpacing(2)

    def set_options(self, options: list[dict]) -> None:
        """每项 ``{"key", "label", "description", "steps": ((名称, 做不做), …)}``。"""
        for button in self._options.values():
            self._group.removeButton(button)
            self._row.removeWidget(button)
            button.hide()      # 先藏，再脱离父级（见 segment_assist._clear）
            button.setParent(None)
            button.deleteLater()
        self._options = {}
        self._value = ""
        for item in options:
            key = str(item.get("key") or "")
            if not key:
                continue
            button = ModeSegment(key, str(item.get("label") or key),
                                 str(item.get("description") or ""),
                                 tuple(item.get("steps") or ()), self)
            button.clicked.connect(lambda _checked=False, k=key: self._pick(k))
            self._group.addButton(button)
            self._row.addWidget(button, 1)
            self._options[key] = button

    def options(self) -> tuple[str, ...]:
        return tuple(self._options)

    def button(self, key: str) -> ModeSegment | None:
        return self._options.get(key)

    def set_estimates(self, texts: dict[str, tuple[str, str, str]]) -> None:
        """每一档的（token, 耗时, 调用次数）；空字典表示清掉。"""
        for key, button in self._options.items():
            button.set_estimate(*texts.get(key, ("", "", "")))

    def value(self) -> str:
        return self._value

    def steps(self) -> dict[str, bool]:
        """选中的那一档做哪几步；一档都没选时为空。"""
        button = self._options.get(self._value)
        return dict(button.steps) if button is not None else {}

    def set_value(self, key: str) -> None:
        """选中一档；空值表示一档都不选。不发 ``changed``。"""
        key = str(key or "")
        if key == self._value:
            return
        if not key:
            self._group.setExclusive(False)
            for button in self._options.values():
                button.setChecked(False)
            self._group.setExclusive(True)
            self._value = ""
            return
        button = self._options.get(key)
        if button is not None:
            button.setChecked(True)
            self._value = key

    def _pick(self, key: str) -> None:
        if key != self._value:
            self._value = key
            self.changed.emit(key)
