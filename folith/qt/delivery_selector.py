"""Format chips shared by Setup and Delivery."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from . import components, i18n, style, theme
from .delivery_summary import DeliverySummaryRow

_GROUPS = (
    ("translation_items", "译文文件"),
    ("asset_items", "语言资产"),
    ("research_items", "研究产物"),
)
_GROUPED_OUTPUTS = {
    "deliver_pdf": "deliver_plain_docx",
    "deliver_original_docx": "deliver_original_pdf",
}


def source_reasons(*, is_pdf: bool, is_docx: bool) -> dict[str, str]:
    reasons = {}
    if not is_pdf:
        reasons["deliver_original_pdf"] = i18n.tr('仅 PDF 原文支持原版式 PDF。')
    if not is_docx:
        reasons["deliver_original_docx"] = i18n.tr('仅 DOCX 任务可用：需要原 DOCX 文件作为写回基础。')
    return reasons


class _OutputRow(QWidget):
    def __init__(self, title: str) -> None:
        super().__init__()
        self.title = title
        column = QVBoxLayout(self)
        column.setContentsMargins(theme.SPACE["sm"], theme.SPACE["xs"],
                                  theme.SPACE["sm"], theme.SPACE["xs"])
        column.setSpacing(theme.SPACE["xxs"])
        self.chips = QHBoxLayout()
        column.addLayout(self.chips)
        self.chips.setSpacing(theme.SPACE["xs"])
        label = QLabel(title)
        label.setObjectName("rowTitle")
        label.setWordWrap(True)
        self.chips.addWidget(label, 1)

        self.reason = QLabel()
        self.reason.setObjectName("hint")
        self.reason.setWordWrap(True)
        self.reason.hide()
        column.addWidget(self.reason)
        self.keys: list[str] = []


class DeliverySelector(QWidget):
    """Edit the established output keys and summarize the selected files."""

    changed = Signal()

    def __init__(self, summary_row: DeliverySummaryRow, parent=None) -> None:
        super().__init__(parent)
        self.summary_row = summary_row
        self.summary_row.chevron.hide()
        self.presets = style.SegmentedControl([])
        self.presets.setAccessibleName(i18n.tr('交付方案'))
        self.presets.changed.connect(self.apply_preset)
        self.buttons: dict[str, QToolButton] = {}
        self.rows: dict[str, _OutputRow] = {}
        self.groups: dict[str, QWidget] = {}
        self._items: dict[str, dict] = {}
        self._research_keys: set[str] = set()
        self._groups: dict[str, components.FormGroup] = {}
        self._preset_labels: dict[str, str] = {}
        self._preset_configs: dict[str, dict] = {}
        self._config: dict = {}
        self._unavailable: dict[str, str] = {}
        self._locked: dict[str, str] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE["sm"])
        layout.addWidget(self.presets)
        layout.addWidget(self.summary_row)
        for key, title in _GROUPS:
            holder = QWidget()
            group_layout = QVBoxLayout(holder)
            group_layout.setContentsMargins(0, 0, 0, 0)
            group_layout.setSpacing(theme.SPACE["xs"])
            group_layout.addWidget(style.SectionLabel(i18n.tr(title)))
            group = components.FormGroup()
            group_layout.addWidget(group)
            layout.addWidget(holder)
            self.groups[key] = holder
            self._groups[key] = group
        self.groups["research_items"].hide()

    def set_choices(self, choices: dict) -> None:
        self._preset_labels = {
            str(item["key"]): i18n.tr(str(item["label"]))
            for item in choices.get("delivery_presets") or []
        }
        self._preset_configs = choices.get("delivery_preset_configs") or {}
        preset = self.presets.value()
        self.presets.set_options(list(self._preset_labels.items()))
        self.presets.set_value(preset)
        self.buttons.clear()
        self.rows.clear()
        self._items.clear()
        self._research_keys = {item["key"] for item in choices.get("research_items") or []}
        titles = {
            "deliver_original_pdf": i18n.tr('原版式译文'),
            "enable_annotate": i18n.tr('术语与注释版'),
        }
        for group_key, group in self._groups.items():
            group.clear()
            for item in choices.get(group_key) or []:
                key = item["key"]
                row_key = _GROUPED_OUTPUTS.get(key, key)
                if row_key not in self.rows:
                    row = _OutputRow(titles.get(row_key) or i18n.tr(item["title"]))
                    self.rows[row_key] = row
                    group.add_row(row)
                row = self.rows[row_key]
                row.keys.append(key)
                self._items[key] = item
                chip = QToolButton()
                chip.setObjectName("toolbarButton")
                chip.setText(item.get("format") or item["file_units"][0][0])
                chip.setAccessibleName(i18n.tr('{v0}（{v1}）', v0=row.title, v1=chip.text()))
                chip.setCheckable(True)
                chip.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.toggled.connect(lambda checked, k=key: self._toggle(k, checked))
                row.chips.addWidget(chip)
                self.buttons[key] = chip

    def load(self, config: dict, *, unavailable: dict[str, str],
             locked: dict[str, str] | None = None, preset: str | None = None) -> None:
        self._unavailable = unavailable
        self._locked = locked or {}
        self._config = self._normalize(config)
        if preset is None:
            preset = next((key for key, values in self._preset_configs.items()
                           if all(bool(self._config.get(name)) == bool(value)
                                  for name, value in self._normalize(values).items())),
                          "custom")
        self.presets.set_value(preset)
        self.refresh()

    def _normalize(self, values: dict) -> dict:
        config = dict(values)
        for key in self.buttons:
            config[key] = (key in self._locked or (key not in self._unavailable
                                                   and bool(values.get(key))))
        if ("enable_annotate" in self.buttons and "enable_annotate" not in self._locked
                and not config.get("deliver_bilingual_docx")):
            config["enable_annotate"] = False
        return config

    def config(self) -> dict:
        return dict(self._config)

    def apply_preset(self, key: str) -> None:
        if key in self._preset_configs:
            self._config = self._normalize(dict(self._config, **self._preset_configs[key]))
        self.presets.set_value(key)
        self.refresh()
        self.changed.emit()

    def _toggle(self, key: str, checked: bool) -> None:
        if not self.buttons[key].isEnabled():
            self.refresh()
            return
        self._config = self._normalize(dict(self._config, **{key: checked}))
        self.presets.set_value("custom")
        self.refresh()
        self.changed.emit()

    def set_research_visible(self, visible: bool) -> None:
        self.groups["research_items"].setVisible(visible)

    def refresh(self) -> None:
        reasons = dict(self._unavailable, **self._locked)
        if not self._config.get("deliver_bilingual_docx") and "enable_annotate" not in reasons:
            reasons["enable_annotate"] = i18n.tr('先选择双语对照 DOCX。')
        for row in self.rows.values():
            lines = []
            for key in row.keys:
                chip = self.buttons[key]
                reason = reasons.get(key, "")
                with QSignalBlocker(chip):
                    chip.setChecked(bool(self._config.get(key)))
                chip.setEnabled(not reason)
                chip.setToolTip(reason or i18n.tr(self._items[key]["detail"]))
                chip.setAccessibleDescription(chip.toolTip())
                if reason:
                    lines.append(f"{chip.text()} · {reason}" if len(row.keys) > 1 else reason)
            row.reason.setText(" · ".join(lines))
            row.reason.setVisible(bool(lines))
        self.summary_row.set_summary(
            self._preset_labels.get(self.presets.value(), i18n.tr('自定义')),
            self.file_summary())

    def file_summary(self, *, formats: bool = True) -> str:
        counts: dict[str, int] = {}
        hidden = self.groups["research_items"].isHidden()
        for key, item in self._items.items():
            if not self._config.get(key) or (hidden and key in self._research_keys):
                continue
            for kind, amount in item["file_units"]:
                counts[kind] = counts.get(kind, 0) + amount
        if not counts:
            return i18n.tr('尚未选择交付文件')
        summary = i18n.tr('将生成 {count} 个文件', count=sum(counts.values()))
        if formats:
            summary += " · " + " · ".join(f"{kind} ×{count}" for kind, count in counts.items())
        return summary
